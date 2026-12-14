"""Analisi audio con ffmpeg (SIP-0008).

Serve a una cosa sola: scegliere quale pezzo del brano finisce nella clip. La
sezione con l'energia media piu' alta coincide quasi sempre con il ritornello,
che e' il punto in cui vale la pena entrare in un video da 20 secondi.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from app.services import process

# Un valore di RMS per secondo: `asetnsamples` fissa la finestra e `aresample`
# la rende indipendente dal sample rate del file di partenza.
_RMS_FILTER = (
    "aresample=44100,asetnsamples=n=44100:p=0,"
    "astats=metadata=1:reset=1,"
    "ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-"
)
_RMS_LINE = re.compile(r"lavfi\.astats\.Overall\.RMS_level=(-?[\d.]+|-inf|nan)")

# Un brano lungo non deve far girare ffmpeg per minuti solo per scegliere un
# segmento: oltre questa soglia si analizza solo la parte iniziale.
ANALYSIS_MAX_SECONDS = 600


class AudioError(RuntimeError):
    pass


@dataclass(frozen=True)
class Segment:
    start: float
    duration: float

    @property
    def end(self) -> float:
        return self.start + self.duration


def probe_duration(path: Path | str) -> float:
    """Durata in secondi. Solleva AudioError se il file non e' leggibile."""
    result = process.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AudioError(f"ffprobe fallito: {result.stderr.strip()[:200]}")

    try:
        return float(result.stdout.strip())
    except ValueError as exc:
        raise AudioError(f"durata non interpretabile: {result.stdout!r}") from exc


def rms_profile(path: Path | str) -> list[float]:
    """RMS in dBFS, un valore per secondo.

    Il silenzio arriva come `-inf` o `nan`: viene normalizzato a -120 dB,
    cosi' il resto del calcolo lavora sempre su numeri finiti.
    """
    result = process.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-t",
            str(ANALYSIS_MAX_SECONDS),
            "-i",
            str(path),
            "-af",
            _RMS_FILTER,
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AudioError(f"ffmpeg astats fallito: {result.stderr.strip()[-300:]}")

    values: list[float] = []
    for match in _RMS_LINE.finditer(result.stdout):
        raw = match.group(1)
        if raw in {"-inf", "nan"}:
            values.append(-120.0)
        else:
            values.append(float(raw))
    return values


def _db_to_power(db: float) -> float:
    return 10 ** (db / 10)


def _power_to_db(power: float) -> float:
    if power <= 0:
        return -120.0
    return 10 * math.log10(power)


def best_segment(path: Path | str, clip_seconds: int) -> Segment:
    """Finestra di `clip_seconds` con l'energia media piu' alta.

    L'euristica sbaglia sui brani ambient e su quelli che finiscono piu'
    intensi del ritornello: il segmento resta modificabile a mano.
    """
    duration = probe_duration(path)
    if duration <= clip_seconds:
        return Segment(start=0.0, duration=duration)

    profile = rms_profile(path)
    if len(profile) < clip_seconds:
        # Traccia troppo corta per il profilo o astats muto: meglio partire da
        # zero che inventare una posizione.
        return Segment(start=0.0, duration=float(clip_seconds))

    # Media in potenza lineare, non in dB: mediare direttamente i decibel
    # sottopesa i picchi, che sono esattamente cio' che stiamo cercando.
    powers = [_db_to_power(value) for value in profile]

    window = clip_seconds
    running = sum(powers[:window])
    best_score = running
    best_start = 0

    for index in range(1, len(powers) - window + 1):
        running += powers[index + window - 1] - powers[index - 1]
        if running > best_score:
            best_score = running
            best_start = index

    # L'ultimo secondo del profilo puo' eccedere la durata reale del file.
    start = min(float(best_start), max(0.0, duration - clip_seconds))
    return Segment(start=start, duration=float(clip_seconds))


def energy_envelope(
    path: Path | str, start: float, duration: float, hz: int = 5
) -> list[float]:
    """Inviluppo di energia del segmento, normalizzato fra 0 e 1.

    Serve a far "respirare" lo sfondo sui colpi. Risoluzione piu' fine del
    profilo al secondo: a 5 valori al secondo si sente il singolo colpo di
    cassa, a 1 si sentirebbe solo l'andamento generale.
    """
    window = max(1, int(44100 / max(1, hz)))
    result = process.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{duration:.3f}",
            "-i",
            str(path),
            "-af",
            f"aresample=44100,asetnsamples=n={window}:p=0,"
            "astats=metadata=1:reset=1,"
            "ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AudioError(f"ffmpeg astats fallito: {result.stderr.strip()[-300:]}")

    levels: list[float] = []
    for match in _RMS_LINE.finditer(result.stdout):
        raw = match.group(1)
        levels.append(-120.0 if raw in {"-inf", "nan"} else float(raw))

    return _normalise(levels)


def _normalise(levels: list[float]) -> list[float]:
    """Porta i livelli in dBFS nell'intervallo 0-1.

    I riferimenti sono il 10° e il 90° percentile, non minimo e massimo: un
    singolo picco o un istante di silenzio schiaccerebbero tutto il resto al
    centro della scala, e il movimento sparirebbe.
    """
    if not levels:
        return []

    ordered = sorted(levels)
    low = ordered[int(len(ordered) * 0.10)]
    high = ordered[int(len(ordered) * 0.90)]

    if high - low < 1e-6:
        # Percentili coincidenti: l'80% centrale e' piatto. Puo' comunque
        # esserci un picco isolato fuori da quell'intervallo, e appiattire
        # tutto lo cancellerebbe. Si ripiega su minimo e massimo, che restano
        # coincidenti solo se il segnale e' davvero costante.
        low, high = ordered[0], ordered[-1]

    if high - low < 1e-6:
        return [0.5] * len(levels)

    return [min(1.0, max(0.0, (value - low) / (high - low))) for value in levels]


def mean_level_db(profile: list[float]) -> float:
    """Livello medio del profilo, in dBFS. Utile per diagnostica."""
    if not profile:
        return -120.0
    mean_power = sum(_db_to_power(value) for value in profile) / len(profile)
    return _power_to_db(mean_power)
