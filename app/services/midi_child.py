"""CPU-only melodic/percussive adapters; invoked only inside a cancellable worker job."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path

from app.services.stem_midi import MODEL_SHA256, PROGRAMS


def transcribe(source: Path, directory: Path, role: str, duration: float) -> bool:
    # Imports confined to subprocess: no ONNX/model overhead in web requests.
    progress_path = directory / "midi-progress.json"

    def progress(percent: int) -> None:
        temporary = directory / ".midi-progress.tmp"
        temporary.write_text(json.dumps({"percent": percent}))
        temporary.replace(progress_path)

    if role == "drums":
        from app.services.drum_midi import detect

        midi = detect(source, duration, progress)
        return finish(midi, directory, duration, progress)
    import onnxruntime as ort
    import pretty_midi
    from basic_pitch import FilenameSuffix, build_icassp_2022_model_path
    from basic_pitch.constants import AUDIO_N_SAMPLES, AUDIO_SAMPLE_RATE, FFT_HOP
    from basic_pitch.inference import Model, predict

    model_path = build_icassp_2022_model_path(FilenameSuffix.onnx)
    if hashlib.sha256(model_path.read_bytes()).hexdigest() != MODEL_SHA256:
        raise ValueError("Basic Pitch model integrity failure")
    # Release 0.4.0 uses 30 overlap frames internally (not exported).
    overlap = 30 * FFT_HOP
    windows = math.ceil(
        (math.ceil(duration * AUDIO_SAMPLE_RATE) + overlap / 2)
        / (AUDIO_N_SAMPLES - overlap)
    )

    class ProgressModel(Model):
        def __init__(self):
            # Explicit CPU provider and bounded threads; avoid ONNX machine-wide default.
            self.model_type = Model.MODEL_TYPES.ONNX
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            self.model = ort.InferenceSession(
                str(model_path), options, providers=["CPUExecutionProvider"]
            )
            self.completed = 0

        def predict(self, x):
            output = super().predict(x)
            self.completed += 1
            progress(min(90, 5 + int(85 * self.completed / windows)))
            return output

    progress(5)
    _, detected, _ = predict(source, ProgressModel())
    # Retain note timing/velocity, remove bends (preview synthesizer cannot render them).
    midi = pretty_midi.PrettyMIDI(initial_tempo=120)
    instrument = pretty_midi.Instrument(program=PROGRAMS[role])
    for item in detected.instruments:
        for note in item.notes:
            start, end = max(0.0, note.start), min(duration, note.end)
            if math.isfinite(start) and math.isfinite(end) and end > start:
                instrument.notes.append(
                    pretty_midi.Note(note.velocity, note.pitch, start, end)
                )
    midi.instruments.append(instrument)
    return finish(midi, directory, duration, progress)


def finish(midi, directory, duration, progress):
    import numpy as np
    import pretty_midi
    import soundfile as sf

    if not any(item.notes for item in midi.instruments):
        return False
    midi.write(str(directory / "notes.mid"))
    # Reread the actual downloadable MIDI, not the original audio.
    reread = pretty_midi.PrettyMIDI(str(directory / "notes.mid"))
    progress(92)
    rate = 22050
    if any(item.is_drum for item in reread.instruments):
        from app.services.drum_midi import render

        rendered = render(reread, rate, round(duration * rate))
    else:
        rendered = reread.synthesize(fs=rate)
    frames = round(duration * rate)
    preview = np.zeros(frames, dtype=np.float32)
    count = min(frames, len(rendered))
    preview[:count] = rendered[:count]
    peak = float(np.max(np.abs(preview)))
    if peak > 0:
        preview *= 0.85 / peak
    sf.write(str(directory / "preview.wav"), preview, rate, subtype="PCM_16")
    info = sf.info(str(directory / "preview.wav"))
    (directory / "midi-result.json").write_text(
        json.dumps(
            {
                "note_count": sum(len(item.notes) for item in reread.instruments),
                "duration": info.duration,
            }
        )
    )
    progress(99)
    return True


if __name__ == "__main__":
    source, directory = Path(sys.argv[1]), Path(sys.argv[2])
    role, duration = sys.argv[3], float(sys.argv[4])
    if role not in PROGRAMS or not math.isfinite(duration) or not 0 < duration <= 1800:
        raise ValueError("Invalid MIDI input")
    sys.exit(0 if transcribe(source, directory, role, duration) else 3)
