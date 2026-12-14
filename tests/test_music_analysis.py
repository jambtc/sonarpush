"""SIP-0063: local musical analysis and editable style/lyrics prompts."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app.config import get_settings
from app.models import Track
from app.services import music_analysis, stems
from tests.conftest import _csrf_from


def _rhythmic_c_major(path: Path, bpm: float = 100.0) -> Path:
    sample_rate = 22050
    seconds = 18
    time = np.arange(sample_rate * seconds) / sample_rate
    signal = np.zeros_like(time)
    beat_seconds = 60 / bpm
    for start in np.arange(0, seconds, beat_seconds):
        local = time - start
        envelope = np.where(local >= 0, np.exp(-local * 9), 0)
        chord = sum(np.sin(2 * np.pi * hz * time) for hz in (261.63, 329.63, 392.0))
        signal += envelope * chord
    signal /= np.max(np.abs(signal)) * 1.05
    sf.write(path, signal.astype(np.float32), sample_rate)
    return path


def test_analyze_measures_synthetic_tempo_and_tonality(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_music_analysis_deep_enabled", False)

    result = music_analysis.analyze(
        _rhythmic_c_major(tmp_path / "c-major.wav"), instrumental=True
    )

    assert result["tempo"]["bpm"] == pytest.approx(100, abs=5)
    assert result["tempo"]["confidence"] > 0.6
    assert result["tonality"]["key"] == "C"
    assert result["tonality"]["mode"] == "major"
    assert result["instrumentation"]["available"] is False
    assert result["unsupported"] == [
        "specific_genre",
        "specific_horn",
        "vocal_style",
        "chords",
    ]
    assert result["lyrics_prompt"].startswith("[Instrumental]")


def test_deep_analysis_detects_dominant_piano(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_music_analysis_deep_enabled", True)
    monkeypatch.setattr(settings, "sp_music_analysis_sample_seconds", 15)
    monkeypatch.setattr(stems, "verify_model", lambda: tmp_path / "model.th")

    def fake_run(command, **_kwargs):
        output = Path(command[command.index("-o") + 1])
        sample = Path(command[-1])
        produced = output / stems.MODEL / sample.stem
        produced.mkdir(parents=True)
        for role in stems.STEM_NAMES:
            amplitude = 0.8 if role == "piano" else 0.005
            sf.write(produced / f"{role}.wav", np.full(8000, amplitude), 8000)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    stereo = np.ones((2, 22050 * 15), dtype=np.float32) * 0.1

    result = music_analysis._instrumentation(
        stereo, 22050, 15, instrumental=False
    )

    assert result["available"] is True
    assert result["instrumental"] is True
    assert result["instrumental_source"] == "detected"
    assert [item["role"] for item in result["detected"]] == ["piano"]


def detailed_analysis() -> dict:
    return {
        "atmosphere": {
            "energy": "focused",
            "dynamics": "controlled",
            "dynamic_range_db": 11.2,
        },
        "timbre": {
            "character": "warm",
            "attack": "fluid",
            "texture": "strongly harmonic",
        },
        "tempo": {"bpm": 120.0, "stability": "steady", "confidence": 0.9},
        "tonality": {"key": "C", "mode": "major", "confidence": 0.2},
        "production": {"spatiality": "intimate"},
        "structure": {"sections": [{}, {}, {}]},
        "instrumentation": {
            "instrumental": True,
            "detected": [{"role": "piano", "label": "piano"}],
        },
    }


def test_prompt_is_specific_without_inventing_unsupported_instruments():
    prompt = music_analysis.prompt_for(detailed_analysis())

    assert "Keep the melody recognizable" in prompt
    assert "120 BPM" in prompt
    assert "Solo piano performance" in prompt
    assert "Piano carries melodic counterpoint" in prompt
    assert "C major" not in prompt
    assert "jazz" not in prompt.lower()
    assert "trumpet" not in prompt.lower()
    assert len(prompt) <= 1600


def test_reanalysis_preserves_manual_prompt_and_lyrics():
    track = Track(
        title="Manual",
        music_style_modified_by=7,
        music_style_prompt="My edit",
        music_style_lyrics="[My structure]",
    )
    track.music_style_analysis = {"version": "old", "auto_prompt": "Old automatic"}

    music_analysis._persist(
        track, {"version": "new"}, "New automatic", "[New structure]"
    )

    assert track.music_style_prompt == "My edit"
    assert track.music_style_lyrics == "[My structure]"
    assert track.music_style_analysis["suggested_prompt"] == "New automatic"
    assert track.music_style_analysis["suggested_lyrics"] == "[New structure]"
    assert track.music_style_analysis["history"][0]["version"] == "old"


def test_prompt_api_validates_csrf_and_escapes_rendered_text(
    logged_client, db_session, user
):
    track = Track(
        title="Style test",
        music_style_analysis={"version": "test", "suggested_prompt": None},
        music_style_prompt="Initial prompt",
        music_style_lyrics="[Instrumental]",
    )
    db_session.add(track)
    db_session.commit()
    url = f"/api/catalog/tracks/{track.id}/music-style/prompt"

    complete_payload = {"prompt": "Changed", "lyrics": "[Instrumental]"}
    assert logged_client.put(url, json=complete_payload).status_code == 400
    token = _csrf_from(logged_client.get("/").text)
    assert (
        logged_client.put(
            url,
            json={"prompt": "Changed"},
            headers={"X-CSRF-Token": token},
        ).status_code
        == 422
    )
    prompt = '<script>alert("x")</script>'
    lyrics = "[Instrumental]\n[Main Theme]"
    response = logged_client.put(
        url,
        json={"prompt": prompt, "lyrics": lyrics},
        headers={"X-CSRF-Token": token},
    )

    assert response.status_code == 200
    page = logged_client.get(f"/brani/{track.id}#audio-style")
    assert prompt not in page.text
    assert "&lt;script&gt;" in page.text
    assert 'data-section="audio-style"' in page.text
    assert 'id="tab-style"' not in page.text
    prompt_download = logged_client.get(
        f"/api/catalog/tracks/{track.id}/music-style/prompt.txt"
    )
    lyrics_download = logged_client.get(
        f"/api/catalog/tracks/{track.id}/music-style/lyrics.txt"
    )
    assert prompt_download.status_code == 200
    assert prompt_download.text == prompt
    assert prompt_download.headers["x-content-type-options"] == "nosniff"
    assert lyrics_download.status_code == 200
    assert lyrics_download.text == lyrics
