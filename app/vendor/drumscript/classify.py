# Adapted from DrumScript 0.2.1; Apache-2.0; see NOTICE.md.
import librosa
import numpy as np

from . import constants
from .constants import (
    HAT_CLOSED_MAX_DECAY,
    HAT_OPEN_MAX_DECAY,
    HOP_LENGTH,
    IDIOPHONE_MIN_HFER_5K,
    KICK_FREQ_MAX,
    KICK_FREQ_MIN,
    KICK_LFER_MIN,
    N_FFT,
    SNARE_FREQ_MAX,
    SNARE_FREQ_MIN,
    SNARE_HFER_MIN,
    TOM_FREQ_LOW_MAX,
    TOM_FREQ_MID_MAX,
    TOM_MIN_DECAY,
)


def extract_features(
    audio_slice_short: np.ndarray, audio_slice_long: np.ndarray, sr: int
) -> dict:
    """
    Analyses the audio slice and extracts the physical DSP features.
    Uses a short 200ms slice for spectral purity, and a long 1.5s slice for decay.
    Wraps numpy outputs in float() to ensure JSON serialization.
    """
    features = {}
    stft = np.abs(librosa.stft(audio_slice_short, n_fft=N_FFT, hop_length=HOP_LENGTH))
    spectrum = np.mean(stft, axis=1)
    frequencies = librosa.fft_frequencies(sr=sr, n_fft=N_FFT)
    peak_idx = np.argmax(spectrum)
    features["peak_freq"] = float(frequencies[peak_idx])
    centroid = librosa.feature.spectral_centroid(
        S=stft, sr=sr, n_fft=N_FFT, hop_length=HOP_LENGTH
    )
    features["centroid"] = float(np.mean(centroid))
    rms = librosa.feature.rms(y=audio_slice_long)[0]
    peak_rms_idx = np.argmax(rms)
    threshold = np.max(rms) * 0.1
    decay_frames = 0
    for i in range(peak_rms_idx, len(rms)):
        if rms[i] < threshold:
            break
        decay_frames += 1
    features["decay"] = float(librosa.frames_to_time(decay_frames, sr=sr))
    total_energy = np.sum(spectrum)
    if total_energy == 0:
        features["lfer"] = 0.0
        features["hfer"] = 0.0
        features["hfer_5k"] = 0.0
        return features
    low_idx = np.where(frequencies <= 150.0)[0]
    features["lfer"] = float(np.sum(spectrum[low_idx]) / total_energy)
    high_idx = np.where(frequencies > 2000.0)[0]
    features["hfer"] = float(np.sum(spectrum[high_idx]) / total_energy)
    metal_idx = np.where(frequencies > 5000.0)[0]
    features["hfer_5k"] = float(np.sum(spectrum[metal_idx]) / total_energy)
    return features


def classify_events(
    audio_path: np.ndarray, sr: int, onsets: list[float], progress=None
) -> list[dict]:
    """
    Wrapper to route validated onsets through the Physics-First Classification Engine.
    Natively detects and filters isolated single-beat cymbals/kicks using Peak Dominance.
    All classification rules (membranophone/idiophone) are integrated natively.
    """
    classified_events: list[dict] = []
    global_max = np.max(np.abs(audio_path)) if len(audio_path) > 0 else 1.0
    duration = len(audio_path) / sr
    loud_hit_count = 0
    for t in onsets:
        s_start = int(t * sr)
        s_end = s_start + int(0.1 * sr)
        s_data = audio_path[s_start : min(s_end, len(audio_path))]
        s_vol = np.max(np.abs(s_data)) if len(s_data) > 0 else 0.0
        if s_vol > global_max * 0.5:
            loud_hit_count += 1
    is_single_beat = loud_hit_count == 1 and duration < 30.0
    for index, onset_time in enumerate(onsets):
        if progress is not None:
            progress(index, len(onsets))
        start_sample = int(onset_time * sr)
        duration_short_secs = constants.ONSET_SLICE_DURATION_MS / 1000.0
        end_sample_short = start_sample + int(duration_short_secs * sr)
        if end_sample_short > len(audio_path):
            slice_data = audio_path[start_sample:]
            pad_length = end_sample_short - len(audio_path)
            y_window_short = np.pad(slice_data, (0, pad_length), mode="constant")
        else:
            y_window_short = audio_path[start_sample:end_sample_short]
        if len(y_window_short) == 0:
            continue
        slice_max = np.max(np.abs(y_window_short)) if len(y_window_short) > 0 else 0.0
        if is_single_beat:
            if slice_max < global_max * 0.5:
                continue
            if len(classified_events) > 0:
                last_time = classified_events[-1]["time_sec"]
                if float(onset_time) - last_time < 0.35:
                    continue
        duration_long_secs = 1.5
        end_sample_long = start_sample + int(duration_long_secs * sr)
        if end_sample_long > len(audio_path):
            slice_data = audio_path[start_sample:]
            pad_length = end_sample_long - len(audio_path)
            y_window_long = np.pad(slice_data, (0, pad_length), mode="constant")
        else:
            y_window_long = audio_path[start_sample:end_sample_long]
        physics_profile = extract_features(y_window_short, y_window_long, sr)
        instruments = []
        if (
            physics_profile["lfer"] >= KICK_LFER_MIN
            and KICK_FREQ_MIN <= physics_profile["peak_freq"] <= KICK_FREQ_MAX
        ):
            instruments.append("kick")
        is_snare_freq = SNARE_FREQ_MIN <= physics_profile["peak_freq"] <= SNARE_FREQ_MAX
        has_snare_wire = SNARE_HFER_MIN <= physics_profile["hfer"] < 0.85
        if has_snare_wire and is_snare_freq:
            instruments.append("snare")
        is_pure = physics_profile["hfer"] < SNARE_HFER_MIN
        is_resonant = physics_profile["decay"] >= TOM_MIN_DECAY
        if is_pure and is_resonant:
            if physics_profile["peak_freq"] <= TOM_FREQ_LOW_MAX:
                if "kick" not in instruments:
                    instruments.append("low_tom")
            elif physics_profile["peak_freq"] <= TOM_FREQ_MID_MAX:
                instruments.append("mid_tom")
            elif physics_profile["peak_freq"] <= 400:
                instruments.append("high_tom")
        if physics_profile["hfer_5k"] >= IDIOPHONE_MIN_HFER_5K:
            if physics_profile["decay"] <= HAT_CLOSED_MAX_DECAY:
                instruments.append("hi_hat_closed")
            elif physics_profile["decay"] <= HAT_OPEN_MAX_DECAY:
                instruments.append("hi_hat_open")
            elif physics_profile["centroid"] > 2500:
                instruments.append("crash")
            else:
                instruments.append("ride")
        if not instruments:
            instruments.append("unknown")
        classified_events.append(
            {
                "time_sec": float(onset_time),
                "instruments": instruments,
                "debug_features": physics_profile,
            }
        )
    return classified_events
