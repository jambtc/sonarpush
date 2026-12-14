"""CPU-only DrumScript adapter; no model downloads or network at runtime."""

from __future__ import annotations

import math
from pathlib import Path

# General MIDI percussion note numbers (channel 10, not melodic programs).
PITCHES = {
    "kick": 36,
    "snare": 38,
    "low_tom": 45,
    "mid_tom": 47,
    "high_tom": 50,
    "hi_hat_closed": 42,
    "hi_hat_open": 46,
    "ride": 51,
    "crash": 49,
}


def detect(source: Path, duration: float, progress):
    import librosa
    import numpy as np
    import pretty_midi

    from app.vendor.drumscript.classify import classify_events
    from app.vendor.drumscript.constants import SAMPLE_RATE
    from app.vendor.drumscript.onsets import detect_onsets

    progress(5)
    audio, rate = librosa.load(source, sr=SAMPLE_RATE, mono=True, duration=duration)
    rate = int(rate)
    midi = pretty_midi.PrettyMIDI(initial_tempo=120)
    instrument = pretty_midi.Instrument(program=0, is_drum=True)
    midi.instruments.append(instrument)
    if not len(audio) or not np.isfinite(audio).all():
        return midi
    peak = float(np.max(np.abs(audio)))
    if peak < 1e-5:
        return midi
    progress(15)
    onsets = detect_onsets(audio, rate)
    progress(35)
    events = classify_events(
        audio,
        rate,
        onsets,
        progress=lambda done, total: progress(35 + int(55 * done / max(1, total))),
    )
    for event in events:
        start = float(event["time_sec"])
        if not math.isfinite(start) or not 0 <= start < duration:
            continue
        window = audio[int(start * rate) : min(len(audio), int((start + 0.1) * rate))]
        level = float(np.max(np.abs(window))) if len(window) else 0
        if level < peak * 0.02:
            continue
        velocity = max(1, min(127, round(110 * level / peak)))
        for label in dict.fromkeys(event["instruments"]):
            pitch = PITCHES.get(label)
            if pitch is not None:
                instrument.notes.append(
                    pretty_midi.Note(velocity, pitch, start, min(duration, start + 0.1))
                )
    progress(90)
    return midi


def render(midi, rate: int, frames: int):
    """Audition the actual MIDI with simple reproducible percussion timbres."""
    import numpy as np
    from scipy.signal import butter, sosfilt

    audio = np.zeros(frames, dtype=np.float32)
    rng = np.random.default_rng(0)
    highpass = butter(2, 5000, fs=rate, btype="highpass", output="sos")
    for instrument in midi.instruments:
        if not instrument.is_drum:
            continue
        for note in instrument.notes:
            offset = round(note.start * rate)
            length = min(round(0.6 * rate), frames - offset)
            if offset < 0 or length <= 0:
                continue
            time = np.arange(length) / rate
            noise = rng.standard_normal(length)
            if note.pitch == 36:
                hit = np.sin(2 * np.pi * (55 * time + 3 * (1 - np.exp(-time * 25))))
                hit *= np.exp(-time * 16)
            elif note.pitch in (45, 47, 50):
                frequency = {45: 110, 47: 145, 50: 190}[note.pitch]
                hit = np.sin(2 * np.pi * frequency * time) * np.exp(-time * 12)
            elif note.pitch == 38:
                hit = 0.65 * noise + 0.35 * np.sin(2 * np.pi * 180 * time)
                hit *= np.exp(-time * 22)
            else:
                decay = 45 if note.pitch == 42 else 12 if note.pitch == 46 else 6
                hit = sosfilt(highpass, noise) * np.exp(-time * decay)
            audio[offset : offset + length] += hit * (note.velocity / 127)
    return audio
