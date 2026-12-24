"""Misure tecniche del master sul file intero (SIP-0104, fase 1).

L'analisi loudness (SIP-0024) viene dal primo passaggio di loudnorm: LUFS
integrati, LRA e un true peak che sulle frequenze alte sovrastima (su una
sinusoide a 16 kHz legge +1,9 dB oltre il vero). Qui si misura il resto, sul
file intero e alla frequenza nativa:

- loudness momentary e short-term, dal filtro ebur128 di FFmpeg;
- per canale: sample peak, true peak con sovracampionamento 4x, RMS, DC
  offset, crest factor, clipping e campioni oltre il fondo scala;
- stereo: correlazione, bilanciamento e variazione di energia in mono;
- il true peak per blocchi da 100 ms, per sapere dove sono i picchi.

Tutto qui e' misurato. Le stime, per esempio il picco dopo un guadagno, si
calcolano altrove e si dichiarano come tali.
"""

from __future__ import annotations

import logging
import math
import re
import tempfile
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

from app.models import MasterTechnicalAnalysis, TrackMedia
from app.services import generation as g
from app.services import process, vault

log = logging.getLogger(__name__)

VERSION = "master-metrics-v1"

BLOCK_SECONDS = 0.1
CHUNK_SECONDS = 10
OVERSAMPLE = 4
# Il filtro di sovracampionamento guarda i campioni vicini: con questa
# sovrapposizione ogni pezzo vede gli stessi vicini che vedrebbe sul file
# intero, e il risultato non dipende da dove cade il taglio.
OVERLAP = 256
FILTER_WINDOW = ("kaiser", 10.0)

# Fondo scala di un PCM a 24 bit, meno un margine per la conversione in float.
CLIP_LEVEL = 0.9999
# Tre campioni consecutivi a fondo scala: un picco singolo puo' essere legittimo,
# una fila e' un'onda tagliata.
CLIP_RUN = 3
MAX_EVENTS = 50

# Spettro per bande musicali (fase 5): media su tutto il brano, non su una
# finestra. Bande di larghezza diversa si confrontano per ottava: densita' di
# potenza per la frequenza centrale, cioe' energia per unita' di frequenza
# logaritmica. Un rumore rosa vi risulta piatto.
SPECTRUM_NFFT = 8192
BANDS = (
    ("sub_bass", 20, 40),
    ("deep_bass", 40, 80),
    ("bass_body", 80, 150),
    ("warmth", 150, 250),
    ("build_up", 250, 500),
    ("low_mids", 500, 1000),
    ("definition", 1000, 2000),
    ("presence", 2000, 4000),
    ("attack", 4000, 6000),
    ("brilliance", 6000, 8000),
    ("detail", 8000, 12000),
    ("air", 12000, 16000),
    ("extension", 16000, 20000),
)

BAND_NAMES = {
    "sub_bass": "Sub-bass",
    "deep_bass": "Deep bass",
    "bass_body": "Bass body",
    "warmth": "Warmth",
    "build_up": "Build-up",
    "low_mids": "Low mids",
    "definition": "Definition",
    "presence": "Presence",
    "attack": "Attack",
    "brilliance": "Brilliance",
    "detail": "Detail",
    "air": "Air",
    "extension": "Upper extension",
}

FLOOR_DB = -120.0
# Sotto questo livello lo short-term e' silenzio, non musica (gate assoluto
# di EBU R128).
SHORT_TERM_GATE = -70.0
MIN_SECONDS = 1.0
MAX_CHANNELS = 8
TIMEOUT_SECONDS = 900

_SUMMARY = {
    "integrated_lufs": re.compile(r"^\s*I:\s*(-?[\d.]+|-inf)\s*LUFS", re.MULTILINE),
    "lra_lu": re.compile(r"^\s*LRA:\s*(-?[\d.]+)\s*LU", re.MULTILINE),
}


class MetricsError(RuntimeError):
    pass


def analysis_key(media: TrackMedia) -> str:
    return g.digest([VERSION, media.id, media.sha256])


def analysis_for(session, media: TrackMedia) -> MasterTechnicalAnalysis | None:
    return session.get(MasterTechnicalAnalysis, analysis_key(media))


def analysis_row(media: TrackMedia, metrics: dict) -> MasterTechnicalAnalysis:
    return MasterTechnicalAnalysis(
        key=analysis_key(media), media_id=media.id, version=VERSION, metrics=metrics
    )


def _db(amplitude: float) -> float:
    return round(20 * math.log10(amplitude), 2) if amplitude > 0 else FLOOR_DB


def _power_db(power: float) -> float:
    return round(10 * math.log10(power), 2) if power > 0 else FLOOR_DB


def _check() -> None:
    check = process.checkpoint.get()
    if check is not None:
        check()


def _probe(path: str) -> tuple[int, int]:
    result = process.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=sample_rate,channels",
            "-of",
            "default=noprint_wrappers=1",
            path,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    values = dict(
        line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
    )
    try:
        rate, channels = int(values["sample_rate"]), int(values["channels"])
    except (KeyError, ValueError) as exc:
        raise MetricsError("Formato audio non leggibile.") from exc
    if result.returncode or rate <= 0 or not 1 <= channels <= MAX_CHANNELS:
        raise MetricsError("Formato audio non leggibile.")
    return rate, channels


def _loudness(path: str) -> dict:
    """Momentary e short-term ogni 100 ms, piu' il riepilogo di ebur128.

    I picchi di ebur128 non servono: per blocco sono cumulativi (il massimo
    raggiunto fin li') e il suo true peak sovrastima come quello di loudnorm.
    """
    result = process.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-v",
            "info",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            path,
            "-map",
            "0:a:0",
            "-af",
            "ebur128=metadata=1,ametadata=print:file=-",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=TIMEOUT_SECONDS,
    )
    if result.returncode:
        raise MetricsError("Misura del loudness nel tempo non riuscita.")
    times: list[float] = []
    momentary: list[float] = []
    short_term: list[float] = []
    for line in result.stdout.splitlines():
        if line.startswith("frame:"):
            times.append(float(line.rsplit("pts_time:", 1)[1]))
        elif line.startswith("lavfi.r128.M="):
            momentary.append(float(line.split("=", 1)[1]))
        elif line.startswith("lavfi.r128.S="):
            short_term.append(float(line.split("=", 1)[1]))
    if not times or not len(times) == len(momentary) == len(short_term):
        raise MetricsError("Misura del loudness nel tempo non riuscita.")
    summary = {}
    for name, pattern in _SUMMARY.items():
        found = pattern.findall(result.stderr)
        value = float(found[-1]) if found else float("nan")
        summary[name] = round(value, 2) if math.isfinite(value) else None
    # Prima di 400 ms il momentary, e prima di 3 s lo short-term, non hanno
    # ancora una finestra piena: ebur128 scrive un valore di riempimento.
    m = [v for t, v in zip(times, momentary, strict=True) if t >= 0.4 - 1e-6]
    s = [v for t, v in zip(times, short_term, strict=True) if t >= 3.0 - 1e-6]
    s_seconds = [
        v
        for t, v in zip(times, short_term, strict=True)
        if t >= 3.0 - 1e-6 and abs(t - round(t)) < 1e-6
    ]
    gated = [v for v in s if v > SHORT_TERM_GATE]

    def peak(values: list[float]) -> float | None:
        best = max(values, default=None)
        return round(best, 2) if best is not None and best > SHORT_TERM_GATE else None

    def percentile(q: float) -> float | None:
        return round(float(np.percentile(gated, q)), 2) if gated else None

    return {
        **summary,
        "momentary_max_lufs": peak(m),
        "short_term_max_lufs": peak(s),
        "short_term_p10_lufs": percentile(10),
        "short_term_p50_lufs": percentile(50),
        "short_term_p95_lufs": percentile(95),
        # Una lettura al secondo, dal terzo: basta per un grafico nel tempo.
        "short_term_series": [round(max(v, SHORT_TERM_GATE), 1) for v in s_seconds],
    }


def _runs(mask: np.ndarray, carry: int, last: bool) -> tuple[list[tuple[int, int]], int]:
    """Le file di campioni in clipping, anche a cavallo tra due pezzi.

    Restituisce (inizio, lunghezza) delle file concluse, con l'inizio relativo
    al pezzo (negativo se la fila era cominciata prima), e la lunghezza della
    fila ancora aperta alla fine del pezzo.
    """
    edges = np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))
    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1)
    runs = [(int(a), int(b - a)) for a, b in zip(starts, ends, strict=True)]
    if carry:
        if runs and runs[0][0] == 0:
            runs[0] = (-carry, runs[0][1] + carry)
        else:
            runs.insert(0, (-carry, carry))
    if runs and not last and runs[-1][0] + runs[-1][1] == len(mask):
        return runs[:-1], runs[-1][1]
    return runs, 0


def _bands(power: np.ndarray, rate: int) -> list[dict]:
    """Livello per ottava di ogni banda, in dB rispetto alla banda piu' forte.

    Una banda oltre la frequenza di Nyquist del file non c'e': resta senza
    valore invece di sembrare un vuoto.
    """
    hz_per_bin = rate / SPECTRUM_NFFT
    nyquist = rate / 2
    raw: list[float | None] = []
    for _, low, high in BANDS:
        first, last = math.ceil(low / hz_per_bin), math.floor(high / hz_per_bin)
        if high > nyquist or last < first:
            raw.append(None)
            continue
        density = float(power[first : last + 1].mean())
        center = math.sqrt(low * high)
        raw.append(10 * math.log10(density * center) if density > 0 else None)
    top = max((value for value in raw if value is not None), default=None)
    return [
        {
            "key": key,
            "name": BAND_NAMES[key],
            # Etichetta corta sotto la barra: la frequenza da cui parte.
            "label": f"{low // 1000}k" if low >= 1000 else str(low),
            "low_hz": low,
            "high_hz": high,
            "level_db": round(value - top, 1)
            if value is not None and top is not None
            else None,
        }
        for (key, low, high), value in zip(BANDS, raw, strict=True)
    ]


def _signal(path: str, rate: int, channels: int, workdir: Path) -> dict:
    pcm = workdir / "master.f32"
    result = process.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            path,
            "-map",
            "0:a:0",
            "-vn",
            "-c:a",
            "pcm_f32le",
            "-f",
            "f32le",
            str(pcm),
        ],
        capture_output=True,
        check=False,
        timeout=TIMEOUT_SECONDS,
    )
    if result.returncode or not pcm.is_file():
        raise MetricsError("Audio non decodificabile per le misure.")
    raw = np.memmap(pcm, dtype="<f4", mode="r")
    frames = raw.size // channels
    if frames < rate * MIN_SECONDS:
        raise MetricsError("File troppo breve per le misure.")
    data = raw[: frames * channels].reshape(frames, channels)

    block = max(1, round(rate * BLOCK_SECONDS))
    chunk = block * round(CHUNK_SECONDS / BLOCK_SECONDS)
    total = np.zeros(channels)
    squares = np.zeros(channels)
    sample_peak = np.zeros(channels)
    true_peak = np.zeros(channels)
    over_full_scale = np.zeros(channels, dtype=np.int64)
    clipped_runs = np.zeros(channels, dtype=np.int64)
    clipped_samples = np.zeros(channels, dtype=np.int64)
    carry = [0] * channels
    events: list[float] = []
    cross = mono = 0.0
    blocks: list[float] = []
    window = np.hanning(SPECTRUM_NFFT)
    power = np.zeros(SPECTRUM_NFFT // 2 + 1)
    spectrum_frames = 0

    for start in range(0, frames, chunk):
        _check()
        end = min(start + chunk, frames)
        last = end == frames
        x = np.asarray(data[start:end], dtype=np.float64)
        total += x.sum(axis=0)
        squares += np.square(x).sum(axis=0)
        level = np.abs(x)
        sample_peak = np.maximum(sample_peak, level.max(axis=0))
        over_full_scale += (level > 1.0).sum(axis=0)
        if channels == 2:
            cross += float(np.dot(x[:, 0], x[:, 1]))
            mono += float(np.square(x[:, 0] + x[:, 1]).sum())
        # Spettro della somma mono, finestre affiancate dentro il pezzo: il
        # resto sotto una finestra (meno del 2% di un pezzo) si scarta.
        mid = x.mean(axis=1)
        usable = len(mid) - len(mid) % SPECTRUM_NFFT
        if usable:
            windows = mid[:usable].reshape(-1, SPECTRUM_NFFT) * window
            power += np.square(np.abs(np.fft.rfft(windows, axis=1))).sum(axis=0)
            spectrum_frames += windows.shape[0]
        for channel in range(channels):
            runs, carry[channel] = _runs(
                level[:, channel] >= CLIP_LEVEL, carry[channel], last
            )
            for offset, length in runs:
                if length >= CLIP_RUN:
                    clipped_runs[channel] += 1
                    clipped_samples[channel] += length
                    events.append(round((start + offset) / rate, 2))

        # True peak: sovracampionamento 4x del pezzo con i suoi vicini, poi si
        # tiene solo la parte che corrisponde al pezzo.
        before = min(OVERLAP, start)
        after = min(OVERLAP, frames - end)
        context = np.asarray(data[start - before : end + after], dtype=np.float64)
        upsampled = resample_poly(context, OVERSAMPLE, 1, axis=0, window=FILTER_WINDOW)
        body = np.abs(
            upsampled[before * OVERSAMPLE : (before + end - start) * OVERSAMPLE]
        )
        true_peak = np.maximum(true_peak, body.max(axis=0))
        per_frame = body.max(axis=1)
        width = block * OVERSAMPLE
        for first in range(0, len(per_frame), width):
            blocks.append(_db(float(per_frame[first : first + width].max())))

    count = float(frames)
    mean = total / count
    rms = np.sqrt(squares / count)
    detail = []
    for channel in range(channels):
        peak_db = _db(float(sample_peak[channel]))
        rms_db = _db(float(rms[channel]))
        detail.append(
            {
                "sample_peak_dbfs": peak_db,
                "true_peak_dbtp": _db(float(true_peak[channel])),
                "rms_dbfs": rms_db,
                "crest_factor_db": round(peak_db - rms_db, 2)
                if rms[channel] > 0
                else None,
                "dc_offset": round(float(mean[channel]), 6),
                "dc_offset_dbfs": _db(abs(float(mean[channel]))),
                "clipped_runs": int(clipped_runs[channel]),
                "clipped_samples": int(clipped_samples[channel]),
                "over_full_scale": int(over_full_scale[channel]),
            }
        )
    overall_rms = math.sqrt(float(squares.sum()) / (count * channels))
    overall_peak = float(sample_peak.max())
    stereo = None
    if channels == 2:
        left, right = squares
        variance_l = left / count - mean[0] ** 2
        variance_r = right / count - mean[1] ** 2
        covariance = cross / count - mean[0] * mean[1]
        spread = math.sqrt(max(variance_l, 0) * max(variance_r, 0))
        stereo = {
            "correlation": round(covariance / spread, 3) if spread > 0 else None,
            # Positivo: il canale sinistro e' piu' forte.
            "balance_db": round(_db(float(rms[0])) - _db(float(rms[1])), 2)
            if rms[0] > 0 and rms[1] > 0
            else None,
            # Energia della somma mono rispetto ai due canali: 0 dB se i canali
            # sono uguali, circa -3 dB se indipendenti, molto meno se in
            # opposizione di fase. Non pesata in frequenza.
            "mono_change_db": _power_db(mono / (2 * (left + right)))
            if left + right > 0
            else None,
        }
    events.sort()
    return {
        "duration_seconds": round(frames / rate, 2),
        "sample_peak_dbfs": _db(overall_peak),
        "true_peak_dbtp": _db(float(true_peak.max())),
        "rms_dbfs": _db(overall_rms),
        "crest_factor_db": round(_db(overall_peak) - _db(overall_rms), 2)
        if overall_rms > 0
        else None,
        "channels_detail": detail,
        "clipping": {
            "runs": int(clipped_runs.sum()),
            "samples": int(clipped_samples.sum()),
            "first_seconds": events[:MAX_EVENTS],
        },
        "over_full_scale": int(over_full_scale.sum()),
        "stereo": stereo,
        "true_peak_blocks": {"seconds": BLOCK_SECONDS, "dbtp": blocks},
        "bands": _bands(power / spectrum_frames, rate) if spectrum_frames else [],
    }


def measure(path: Path | str) -> dict:
    path = str(path)
    rate, channels = _probe(path)
    with tempfile.TemporaryDirectory(dir=vault.temporary_root()) as directory:
        signal = _signal(path, rate, channels, Path(directory))
    return {
        "version": VERSION,
        "sample_rate": rate,
        "channels": channels,
        "oversampling": OVERSAMPLE,
        "loudness": _loudness(path),
        **signal,
    }


def measure_or_none(path: Path | str) -> dict | None:
    """La misura estesa non deve far fallire quella del loudness."""
    try:
        return measure(path)
    except (MetricsError, TimeoutError, ValueError, OSError) as exc:
        log.warning("master metrics skipped: %s", type(exc).__name__)
        return None


# Sotto questa differenza le due letture del true peak coincidono, entro la
# precisione con cui si lavora in un editor.
TRUE_PEAK_AGREEMENT_DB = 0.3


def payload(row: MasterTechnicalAnalysis | None, loudness: dict | None) -> dict | None:
    """Le misure per la pagina, senza le serie nel tempo."""
    if row is None:
        return None
    metrics = row.metrics
    reference = loudness.get("true_peak_dbtp") if loudness else None
    measured = metrics["true_peak_dbtp"]
    return {
        "sample_rate": metrics["sample_rate"],
        "channels": metrics["channels"],
        "duration_seconds": metrics["duration_seconds"],
        "loudness": {
            key: value
            for key, value in metrics["loudness"].items()
            if key != "short_term_series"
        },
        "sample_peak_dbfs": metrics["sample_peak_dbfs"],
        "true_peak_dbtp": measured,
        "rms_dbfs": metrics["rms_dbfs"],
        "crest_factor_db": metrics["crest_factor_db"],
        "channels_detail": metrics["channels_detail"],
        "clipping": metrics["clipping"],
        "over_full_scale": metrics["over_full_scale"],
        "stereo": metrics["stereo"],
        # Misure prese prima della fase 5 non hanno le bande.
        "bands": metrics.get("bands", []),
        # Il true peak della riga di stato viene da loudnorm: se le due letture
        # si separano, la pagina lo dice invece di mostrare due numeri muti.
        "loudnorm_true_peak_dbtp": reference,
        "true_peak_differs": reference is not None
        and abs(reference - measured) >= TRUE_PEAK_AGREEMENT_DB,
    }
