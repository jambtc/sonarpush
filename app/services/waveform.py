"""Compact, private waveform overviews for long audio masters."""

from __future__ import annotations

import math
import sys
import tempfile
from array import array
from functools import lru_cache
from pathlib import Path

from app.services import process, vault

SAMPLE_RATE = 44100
POINTS_PER_SECOND = 10
MIN_COLUMNS = 120
MAX_COLUMNS = 2400


class WaveformError(RuntimeError):
    pass


def overview(path: Path, sha256: str, duration: float) -> dict:
    """Return normalized min/max pairs; cache is invalidated by content hash."""
    if not math.isfinite(duration) or duration <= 0:
        raise WaveformError("Durata audio non valida.")
    return _cached_overview(str(path), sha256, round(duration, 6))


@lru_cache(maxsize=32)
def _cached_overview(path: str, sha256: str, duration: float) -> dict:
    del sha256  # part of the cache key; path alone is not enough after replacement
    # Compute peaks before visual downsampling: resampling to 1 kHz erased
    # notes above 500 Hz. Stereo also avoids cancellation of opposite channels.
    columns = min(MAX_COLUMNS, max(MIN_COLUMNS, math.ceil(duration * POINTS_PER_SECOND)))
    with tempfile.TemporaryDirectory(dir=vault.temporary_root()) as directory:
        pcm = Path(directory) / "peaks.s16"
        result = process.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-threads",
                "1",
                "-i",
                path,
                "-map",
                "0:a:0",
                "-vn",
                "-ac",
                "2",
                "-ar",
                str(SAMPLE_RATE),
                "-c:a",
                "pcm_s16le",
                "-f",
                "s16le",
                str(pcm),
            ],
            capture_output=True,
            check=False,
            timeout=120,
        )
        if result.returncode or not pcm.is_file() or not pcm.stat().st_size:
            raise WaveformError("Forma d'onda non disponibile.")
        frames = pcm.stat().st_size // 4
        bucket_frames = max(1, math.ceil(frames / columns))
        peaks: list[float] = []
        stereo: list[list[float]] = [[], []]
        with pcm.open("rb") as stream:
            while block := stream.read(bucket_frames * 4):
                samples = array("h", block)
                # FFmpeg writes little endian; do not assume host byte order.
                if sys.byteorder != "little":
                    samples.byteswap()
                peaks.extend(
                    (round(min(samples) / 32768, 4), round(max(samples) / 32768, 4))
                )
                for channel in range(2):
                    part = samples[channel::2]
                    stereo[channel].extend(
                        (round(min(part) / 32768, 4), round(max(part) / 32768, 4))
                    )
    return {"data": [peaks], "stereo": stereo, "duration": duration}
