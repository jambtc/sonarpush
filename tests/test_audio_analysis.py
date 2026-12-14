"""Analisi audio (SIP-0008).

I test generano l'audio con ffmpeg invece di portarsi dietro dei binari: cosi'
il picco atteso e' noto per costruzione e non dipende da un file registrato.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.config import get_settings
from app.services import audio


@pytest.fixture(autouse=True)
def isolated_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("SP_VAULT_PATH", str(tmp_path / "vault"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _synth(path: Path, spec: str, seconds: int) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            spec,
            "-t",
            str(seconds),
            str(path),
        ],
        capture_output=True,
        check=True,
    )
    return path


@pytest.fixture
def flat_tone(tmp_path) -> Path:
    """30 secondi di tono costante."""
    return _synth(tmp_path / "flat.wav", "sine=frequency=440:sample_rate=44100", 30)


@pytest.fixture
def loud_tail(tmp_path) -> Path:
    """30 secondi silenziosi, poi 10 secondi di tono pieno."""
    source = _synth(
        tmp_path / "tone.wav", "sine=frequency=440:sample_rate=44100", 40
    )
    shaped = tmp_path / "loud_tail.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-nostdin",
            "-i",
            str(source),
            "-af",
            "volume=enable='lt(t,30)':volume=0",
            str(shaped),
        ],
        capture_output=True,
        check=True,
    )
    return shaped


# ── analisi ────────────────────────────────────────────────────────────────


def test_probe_duration(flat_tone: Path):
    assert audio.probe_duration(flat_tone) == pytest.approx(30.0, abs=0.5)


def test_probe_duration_raises_on_garbage(tmp_path):
    broken = tmp_path / "non-audio.mp3"
    broken.write_bytes(b"questo non e' audio")

    with pytest.raises(audio.AudioError):
        audio.probe_duration(broken)


def test_rms_profile_has_one_value_per_second(flat_tone: Path):
    profile = audio.rms_profile(flat_tone)

    assert len(profile) == pytest.approx(30, abs=2)
    assert all(value > -60 for value in profile)


def test_rms_profile_marks_silence_as_finite(tmp_path):
    silence = _synth(
        tmp_path / "silence.wav", "anullsrc=r=44100:cl=mono", 5
    )

    profile = audio.rms_profile(silence)

    # Il silenzio arriva da ffmpeg come `-inf`: se passasse cosi', ogni media
    # successiva diventerebbe NaN.
    assert profile
    assert all(value == -120.0 for value in profile)


def test_best_segment_returns_whole_track_when_shorter_than_clip(tmp_path):
    short = _synth(tmp_path / "short.wav", "sine=frequency=440", 5)

    segment = audio.best_segment(short, clip_seconds=20)

    assert segment.start == 0.0
    assert segment.duration == pytest.approx(5.0, abs=0.5)


def test_best_segment_finds_the_loud_part(loud_tail: Path):
    segment = audio.best_segment(loud_tail, clip_seconds=8)

    # I primi 30 secondi sono silenzio: qualsiasi finestra li' dentro sarebbe
    # una clip muta.
    assert segment.start >= 29
    assert segment.duration == 8.0


def test_best_segment_never_runs_past_the_end(flat_tone: Path):
    segment = audio.best_segment(flat_tone, clip_seconds=10)
    duration = audio.probe_duration(flat_tone)

    assert segment.end <= duration + 0.5


def test_mean_level_of_empty_profile_is_floor():
    assert audio.mean_level_db([]) == -120.0
