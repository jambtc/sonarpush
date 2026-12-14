"""Profilo di banda del contenuto audio (SIP-0077), di sola lettura.

L'indicazione di risoluzione guarda il contenitore dichiarato e lo dice nel
proprio codice. Questa misura guarda il segnale: quanta energia il file porta
davvero in alta frequenza. Le due cose sono indipendenti, e un master con il
badge lossless puo' avere banda utile fino a 8 kHz.

Il profilo non emette verdetti. Un livello assoluto non e' confrontabile fra
brani di organico diverso - un pianoforte solo ha per natura molta meno energia
sopra gli 8 kHz di un mix con piatti - quindi si legge solo confrontando file
dello stesso brano, dove l'organico non cambia.
"""

from __future__ import annotations

import math
import subprocess
import sys
import tempfile
from array import array
from functools import lru_cache
from pathlib import Path

import numpy as np

from app.services import process, vault

# Risoluzione in frequenza: a 48 kHz sono circa 5,9 Hz per bin, abbastanza fini
# da vedere dove la banda finisce senza mediare via un taglio ripido.
NFFT = 8192

# Una finestra limitata, come fa gia' l'analisi audio esistente: un brano lungo
# non deve far decodificare minuti di audio per una misura di banda. Il salto
# iniziale evita le introduzioni in dissolvenza, che non rappresentano il brano.
WINDOW_SECONDS = 45
SKIP_SECONDS = 15

# Meno di questo non e' una media, e' un singolo colpo di finestra.
MIN_FRAMES = 4

# Le bande del profilo. L'ultima arriva a Nyquist, che dipende dal file.
BAND_EDGES = (0, 8000, 12000, 16000, 20000)

# Curva compatta per il grafico: ricampionamento logaritmico dello stesso
# spettro gia' calcolato per le bande, quindi a costo zero.
CURVE_POINTS = 64
CURVE_MIN_HZ = 20.0

# Sotto questo livello non c'e' informazione utile, solo il fondo numerico della
# FFT: tenerlo fisso evita assi che ballano da un file all'altro.
FLOOR_DBFS = -120.0

TIMEOUT_SECONDS = 180


class SpectralError(RuntimeError):
    pass


def native_sample_rate(path: Path | str) -> int:
    """Frequenza nativa del file.

    Lo spettro va calcolato a questa frequenza: analizzare un 44,1 kHz a 48 kHz
    mostrerebbe il vuoto sopra 22,05 kHz e sarebbe letto come un taglio che non
    esiste.
    """
    result = process.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=sample_rate",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=TIMEOUT_SECONDS,
    )
    value = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
    if result.returncode or not value.isdigit() or int(value) < 8000:
        raise SpectralError("Frequenza di campionamento non leggibile.")
    return int(value)


def _decode(path: str, rate: int, skip: float, seconds: float) -> np.ndarray:
    """Mono a `rate`, finestra limitata, su file temporaneo.

    La durata decodificata la impone `-t`, non l'intestazione del file: una
    durata dichiarata enorme non deve poter far decodificare piu' del previsto.
    """
    with tempfile.TemporaryDirectory(dir=vault.temporary_root()) as directory:
        pcm = Path(directory) / "window.s16"
        command = ["ffmpeg", "-v", "error", "-nostdin", "-threads", "1"]
        command += ["-protocol_whitelist", "file,pipe"]
        if skip:
            command += ["-ss", str(skip)]
        command += ["-t", str(seconds), "-i", path]
        command += ["-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(rate)]
        command += ["-c:a", "pcm_s16le", "-f", "s16le", str(pcm)]
        result = process.run(
            command, capture_output=True, check=False, timeout=TIMEOUT_SECONDS
        )
        if result.returncode or not pcm.is_file():
            raise SpectralError("Audio non decodificabile per la misura di banda.")
        samples = array("h")
        with pcm.open("rb") as stream:
            samples.frombytes(stream.read())
    # FFmpeg scrive little endian: non assumere l'ordine dei byte della macchina.
    if sys.byteorder != "little":
        samples.byteswap()
    return np.frombuffer(memoryview(samples), dtype=np.int16).astype(np.float64) / 32768.0


def _power(signal: np.ndarray) -> np.ndarray:
    """Spettro di potenza medio in scala assoluta: 1.0 e' il fondo scala.

    Scala assoluta e non normalizzata al totale del file, altrimenti uno stem e
    il suo mix non sarebbero confrontabili: uno stem di piatti ha piu' alte in
    proporzione pur avendo meno energia in assoluto.
    """
    usable = len(signal) - len(signal) % NFFT
    if usable < NFFT * MIN_FRAMES:
        raise SpectralError("Finestra troppo corta per una misura di banda.")
    window = np.hanning(NFFT)
    frames = signal[:usable].reshape(-1, NFFT) * window
    spectrum = (np.abs(np.fft.rfft(frames, axis=1)) ** 2).mean(axis=0)
    # Compensazione della finestra piu' fattore dello spettro a una banda: con
    # questa normalizzazione la somma dei bin e' la potenza media del segnale,
    # quindi un seno a fondo scala misura -3,01 dBFS e un rumore con sigma 0,1
    # misura -20 dBFS. Senza il fattore NFFT/2 i livelli uscirebbero traslati di
    # +36 dB e la scala non sarebbe piu' leggibile come dBFS.
    return spectrum / ((window**2).sum() * NFFT / 2)


def _dbfs(energy: float) -> float:
    return round(10 * math.log10(energy), 1) if energy > 0 else FLOOR_DBFS


def _bands(spectrum: np.ndarray, hz_per_bin: float, nyquist: float) -> list[dict]:
    edges = list(BAND_EDGES) + [nyquist]
    bands = []
    for low, high in zip(edges, edges[1:], strict=False):
        start = int(low / hz_per_bin)
        end = min(int(high / hz_per_bin), len(spectrum))
        # Oltre Nyquist la banda non esiste: va mostrata come non applicabile,
        # non come vuota, altrimenti un 44,1 kHz sembra tagliato a 20 kHz.
        applicable = low < nyquist and end > start
        bands.append(
            {
                "from_hz": int(low),
                "to_hz": int(min(high, nyquist)),
                "dbfs": _dbfs(float(spectrum[start:end].sum())) if applicable else None,
            }
        )
    return bands


def _curve(spectrum: np.ndarray, hz_per_bin: float, nyquist: float) -> list[list[float]]:
    """Coppie (hz, dbfs) a spaziatura logaritmica, per il grafico."""
    edges = np.geomspace(CURVE_MIN_HZ, nyquist, CURVE_POINTS + 1)
    points = []
    for low, high in zip(edges, edges[1:], strict=False):
        start = int(low / hz_per_bin)
        end = max(start + 1, min(int(high / hz_per_bin), len(spectrum)))
        if start >= len(spectrum):
            break
        energy = float(spectrum[start:end].mean())
        points.append([round(math.sqrt(low * high), 1), _dbfs(energy)])
    return points


def band_profile(path: Path, sha256: str) -> dict:
    """Profilo di banda; la cache si invalida sull'impronta del contenuto.

    Un file illeggibile, troppo corto o silenzioso non e' un errore del
    chiamante: esce sempre come `SpectralError`, mai come un guasto di ffmpeg
    che risalga al livello HTTP.
    """
    try:
        return _cached_profile(str(path), sha256)
    except SpectralError:
        raise
    except (OSError, ValueError, TimeoutError, subprocess.SubprocessError) as exc:
        raise SpectralError("Profilo di banda non misurabile per questo file.") from exc


@lru_cache(maxsize=32)
def _cached_profile(path: str, sha256: str) -> dict:
    del sha256  # parte della chiave: il percorso da solo si riusa dopo sostituzione
    rate = native_sample_rate(path)
    try:
        signal = _decode(path, rate, SKIP_SECONDS, WINDOW_SECONDS)
        spectrum = _power(signal)
        window = {"skip_seconds": SKIP_SECONDS, "seconds": WINDOW_SECONDS}
    except SpectralError:
        # Finestra muta, brano piu' corto del salto iniziale, o file breve: si
        # ritenta sull'inizio, e se ancora non basta la misura non c'e'.
        signal = _decode(path, rate, 0, WINDOW_SECONDS)
        spectrum = _power(signal)
        window = {"skip_seconds": 0, "seconds": WINDOW_SECONDS}
    if not np.isfinite(spectrum).all() or spectrum.sum() <= 0:
        raise SpectralError("Finestra silenziosa: nessuna banda da misurare.")
    nyquist = rate / 2
    hz_per_bin = rate / NFFT
    return {
        "status": "misurato",
        "sample_rate": rate,
        "nyquist_hz": nyquist,
        "window": window,
        "bands": _bands(spectrum, hz_per_bin, nyquist),
        "curve": _curve(spectrum, hz_per_bin, nyquist),
        "floor_dbfs": FLOOR_DBFS,
    }
