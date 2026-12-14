"""Sample-aligned original minus isolated instrument (SIP-0071).

Local benchmark core, not a public path-based API. Callers must establish source
provenance and decode both inputs to matching, unscaled audio before invoking it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import soundfile as sf

BLOCK_FRAMES = 65_536
CEILING = 0.999


class BackingError(ValueError):
    pass


def subtract(
    source: Path,
    instrument: Path,
    output: Path,
    progress: Callable[[int], None] | None = None,
) -> dict:
    """Write clean PCM24 WAV; attenuate the entire residual only if needed.

    Keep both input handles open across the two passes. Never overwrite any
    file, never amplify, and remove a partial output on cancellation/failure.
    Progress callbacks may raise to abort work (existing job guard pattern).
    """
    if output.resolve() in (source.resolve(), instrument.resolve()):
        raise BackingError("Il risultato deve essere distinto dai file sorgenti.")
    created = False
    started = time.monotonic()
    cpu_started = time.process_time()
    digests = [hashlib.sha256(), hashlib.sha256()]
    try:
        with sf.SoundFile(source) as original, sf.SoundFile(instrument) as stem:
            if original.frames <= 0:
                raise BackingError("Audio sorgente vuoto.")
            if (original.frames, original.samplerate, original.channels) != (
                stem.frames,
                stem.samplerate,
                stem.channels,
            ):
                raise BackingError(
                    "Sorgente e stem devono avere durata, canali e frequenza uguali."
                )
            peak = 0.0
            processed = 0
            for block in original.blocks(blocksize=BLOCK_FRAMES, always_2d=True):
                isolated = stem.read(len(block), always_2d=True)
                if not np.isfinite(block).all() or not np.isfinite(isolated).all():
                    raise BackingError("Audio con campioni non validi.")
                digests[0].update(block.astype("<f8", copy=False).tobytes())
                digests[1].update(isolated.astype("<f8", copy=False).tobytes())
                peak = max(peak, float(np.max(np.abs(block - isolated))))
                processed += len(block)
                if progress:
                    progress(int(processed / original.frames * 50))
            gain = min(1.0, CEILING / peak) if peak else 1.0
            original.seek(0)
            stem.seek(0)
            with open(
                output, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)
            ) as stream:
                created = True
                with sf.SoundFile(
                    stream,
                    mode="w",
                    samplerate=original.samplerate,
                    channels=original.channels,
                    format="WAV",
                    subtype="PCM_24",
                ) as result:
                    processed = 0
                    for block in original.blocks(blocksize=BLOCK_FRAMES, always_2d=True):
                        isolated = stem.read(len(block), always_2d=True)
                        residual = (block - isolated) * gain
                        if (
                            not np.isfinite(residual).all()
                            or np.max(np.abs(residual)) > 1
                        ):
                            raise BackingError("Audio modificato durante l'elaborazione.")
                        result.write(residual)
                        processed += len(block)
                        if progress:
                            progress(50 + int(processed / original.frames * 50))
            return {
                "frames": original.frames,
                "sample_rate": original.samplerate,
                "channels": original.channels,
                "duration_seconds": original.frames / original.samplerate,
                "residual_peak_before_gain": peak,
                "gain": gain,
                "source_pcm_sha256": digests[0].hexdigest(),
                "instrument_pcm_sha256": digests[1].hexdigest(),
                "elapsed_seconds": time.monotonic() - started,
                "cpu_seconds": time.process_time() - cpu_started,
            }
    except Exception:
        if created:
            output.unlink(missing_ok=True)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description="Confronto locale: originale meno stem.")
    parser.add_argument("source", type=Path)
    parser.add_argument("instrument", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(subtract(args.source, args.instrument, args.output), indent=2))


if __name__ == "__main__":
    main()
