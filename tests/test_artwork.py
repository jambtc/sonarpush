"""Copertine: storage persistente e uso come sfondo (SIP-0008)."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest

from app.config import get_settings
from app.services import artwork, vault


@pytest.fixture(autouse=True)
def isolated_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("SP_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("SP_ARTWORK_PATH", str(tmp_path / "artwork"))
    monkeypatch.setenv("SP_ARTWORK_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def cover(tmp_path) -> Path:
    path = tmp_path / "cover.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=1400x1400",
            "-frames:v",
            "1",
            str(path),
        ],
        capture_output=True,
        check=True,
    )
    return path


@pytest.fixture
def tone(tmp_path) -> Path:
    path = tmp_path / "tone.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-nostdin",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100",
            "-t",
            "10",
            str(path),
        ],
        capture_output=True,
        check=True,
    )
    return path


# ── storage ────────────────────────────────────────────────────────────────


def test_store_keeps_the_extension_of_the_declared_type():
    stored = artwork.store(io.BytesIO(b"finta immagine"), "image/png")

    assert stored.path.suffix == ".png"
    assert stored.path.exists()


def test_store_rejects_unsupported_types():
    with pytest.raises(artwork.ArtworkError):
        artwork.store(io.BytesIO(b"x"), "image/gif")


def test_store_rejects_oversized_images_without_residue():
    with pytest.raises(artwork.ArtworkError):
        artwork.store(io.BytesIO(b"0" * (2 * 1024 * 1024)), "image/jpeg")

    assert list(artwork.artwork_root().iterdir()) == []


def test_artwork_lives_outside_the_vault():
    stored = artwork.store(io.BytesIO(b"immagine"), "image/jpeg")

    # Se finisse nel vault, lo sweep la cancellerebbe come orfana e la
    # copertina andrebbe ricaricata a ogni campagna.
    assert stored.path.parent == artwork.artwork_root()
    assert vault.orphan_files() == []


def test_artwork_root_is_private():
    assert artwork.artwork_root().stat().st_mode & 0o777 == 0o700


def test_remove_is_idempotent():
    stored = artwork.store(io.BytesIO(b"x"), "image/jpeg")

    assert artwork.remove(stored.path) is True
    assert artwork.remove(stored.path) is True
    assert artwork.remove(None) is True
