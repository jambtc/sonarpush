# Adapted from DrumScript 0.2.1; Apache-2.0; see NOTICE.md.
import librosa
import numpy as np

from .constants import HOP_LENGTH


def detect_onsets(audio_data: np.ndarray, sr: int) -> list[float]:
    if audio_data.size == 0:
        return []
    y_percussive = librosa.effects.percussive(y=audio_data)
    lockout_time_secs = 0.05
    wait_frames = int(lockout_time_secs * (sr / HOP_LENGTH))
    onset_frames = librosa.onset.onset_detect(
        y=y_percussive,
        sr=sr,
        hop_length=HOP_LENGTH,
        units="frames",
        wait=wait_frames,
        delta=0.05,
    )
    onset_times = librosa.frames_to_time(
        onset_frames, sr=sr, hop_length=HOP_LENGTH
    ).tolist()
    duration = len(audio_data) / sr
    if duration < 2.0 and len(onset_times) > 1:
        refined_onsets = [onset_times[0]]
        for i in range(1, len(onset_times)):
            if onset_times[i] - refined_onsets[-1] > 0.15:
                refined_onsets.append(onset_times[i])
        onset_times = refined_onsets
    return onset_times
