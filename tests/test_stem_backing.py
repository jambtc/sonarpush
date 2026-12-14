"""Actual audio subtraction, stereo preservation and fail-safe output handling."""

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app.services.stem_backing import BLOCK_FRAMES, BackingError, subtract


def audio(path: Path, samples: np.ndarray, rate: int = 44100) -> Path:
    sf.write(path, samples, rate, subtype="DOUBLE")
    return path


def test_removes_only_selected_instrument_preserving_stereo(tmp_path):
    t = np.arange(BLOCK_FRAMES + 127) / 44100
    piano = np.column_stack(
        (0.2 * np.sin(2 * np.pi * 440 * t), 0.3 * np.sin(2 * np.pi * 880 * t))
    )
    bass = np.column_stack(
        (0.25 * np.sin(2 * np.pi * 110 * t), 0.1 * np.sin(2 * np.pi * 110 * t))
    )
    source = audio(tmp_path / "original.wav", piano + bass)
    stem = audio(tmp_path / "piano.wav", piano)
    before = [source.read_bytes(), stem.read_bytes()]
    output = tmp_path / "without-piano.wav"
    progress = []
    report = subtract(source, stem, output, progress.append)
    actual, rate = sf.read(output, always_2d=True)
    np.testing.assert_allclose(actual, bass, atol=1.2e-7)
    assert rate == 44100
    assert report["gain"] == 1
    assert report["frames"] == len(t)
    assert sf.info(output).subtype == "PCM_24"
    assert output.stat().st_mode & 0o777 == 0o600
    assert progress == sorted(progress) and progress[-1] == 100
    assert [source.read_bytes(), stem.read_bytes()] == before


def test_clipping_uses_one_global_gain_without_changing_stereo_balance(tmp_path):
    source = audio(tmp_path / "source.wav", np.tile([0.8, 0.4], (20, 1)))
    stem = audio(tmp_path / "stem.wav", np.tile([-0.7, -0.2], (20, 1)))
    output = tmp_path / "out.wav"
    result = subtract(source, stem, output)
    actual, _ = sf.read(output, always_2d=True)
    assert result["gain"] == pytest.approx(0.999 / 1.5)
    np.testing.assert_allclose(actual, np.tile([0.999, 0.3996], (20, 1)), atol=1.2e-7)


@pytest.mark.parametrize(
    "shape,rate", [((19, 2), 44100), ((20, 1), 44100), ((20, 2), 48000)]
)
def test_mismatched_audio_rejected_before_output(tmp_path, shape, rate):
    source = audio(tmp_path / "source.wav", np.zeros((20, 2)))
    stem = audio(tmp_path / "stem.wav", np.zeros(shape), rate)
    output = tmp_path / "out.wav"
    with pytest.raises(BackingError, match="durata, canali e frequenza"):
        subtract(source, stem, output)
    assert not output.exists()


@pytest.mark.parametrize("value", [np.nan, np.inf])
def test_nonfinite_samples_rejected(tmp_path, value):
    source = audio(tmp_path / "source.wav", np.full((20, 2), value))
    stem = audio(tmp_path / "stem.wav", np.zeros((20, 2)))
    output = tmp_path / "out.wav"
    with pytest.raises(BackingError, match="campioni non validi"):
        subtract(source, stem, output)
    assert not output.exists()


def test_empty_audio_rejected(tmp_path):
    source = audio(tmp_path / "source.wav", np.zeros((0, 2)))
    stem = audio(tmp_path / "stem.wav", np.zeros((0, 2)))
    with pytest.raises(BackingError, match="vuoto"):
        subtract(source, stem, tmp_path / "out.wav")


def test_never_overwrites_original_stem_or_existing_output(tmp_path):
    source = audio(tmp_path / "source.wav", np.ones((20, 2)) * 0.1)
    stem = audio(tmp_path / "stem.wav", np.zeros((20, 2)))
    original = source.read_bytes()
    for output in (source, stem):
        with pytest.raises(BackingError, match="distinto"):
            subtract(source, stem, output)
    output = tmp_path / "out.wav"
    output.write_bytes(b"previous result")
    with pytest.raises(FileExistsError):
        subtract(source, stem, output)
    assert output.read_bytes() == b"previous result"
    assert source.read_bytes() == original


def test_cancellation_cleans_partial_output(tmp_path):
    source = audio(tmp_path / "source.wav", np.ones((BLOCK_FRAMES * 2, 2)) * 0.1)
    stem = audio(tmp_path / "stem.wav", np.zeros((BLOCK_FRAMES * 2, 2)))
    output = tmp_path / "out.wav"

    def cancel(percent):
        if percent > 50:
            assert output.exists()
            raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        subtract(source, stem, output, cancel)
    assert not output.exists()


def test_identical_inputs_produce_silence_without_amplification(tmp_path):
    source = audio(tmp_path / "source.wav", np.full((20, 2), 0.1))
    output = tmp_path / "out.wav"
    report = subtract(source, source, output)
    assert report["gain"] == 1
    assert report["residual_peak_before_gain"] == 0
    assert report["source_pcm_sha256"] == report["instrument_pcm_sha256"]
    assert not sf.read(output)[0].any()
