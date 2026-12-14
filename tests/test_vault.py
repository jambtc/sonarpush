"""Contratto del vault (SIP-0005).

Questi test coprono l'unica garanzia che il progetto promette all'utente: un
file caricato non sopravvive al proprio ciclo di vita.
"""

import hashlib
import io
import os
import time

import pytest

from app.config import get_settings
from app.services import vault


@pytest.fixture(autouse=True)
def isolated_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("SP_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("SP_VAULT_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_store_writes_file_and_returns_digest():
    payload = b"fake-audio-bytes" * 100
    stored = vault.store(io.BytesIO(payload), "brano.mp3")

    assert stored.path.exists()
    assert stored.size_bytes == len(payload)
    assert stored.sha256 == hashlib.sha256(payload).hexdigest()
    assert stored.path.suffix == ".mp3"


def test_store_does_not_use_the_original_filename_on_disk():
    stored = vault.store(io.BytesIO(b"x"), "../../etc/passwd.mp3")

    assert stored.path.parent == vault.vault_root()
    assert "passwd" not in stored.path.name


def test_store_rejects_oversized_upload_and_leaves_no_residue():
    oversized = io.BytesIO(b"0" * (2 * 1024 * 1024))

    with pytest.raises(vault.VaultError):
        vault.store(oversized, "grosso.wav")

    assert vault.orphan_files() == []


def test_destroy_removes_the_file():
    stored = vault.store(io.BytesIO(b"contenuto riservato"), "x.mp3")

    assert vault.destroy(stored.path) is True
    assert not stored.path.exists()


def test_destroy_is_idempotent():
    stored = vault.store(io.BytesIO(b"a"), "x.mp3")
    vault.destroy(stored.path)

    assert vault.destroy(stored.path) is True
    assert vault.destroy(None) is True


def test_vault_root_is_private():
    mode = vault.vault_root().stat().st_mode & 0o777
    assert mode == 0o700


# ── staging del parser multipart ───────────────────────────────────────────


def test_staging_root_is_private():
    mode = vault.staging_root().stat().st_mode & 0o777
    assert mode == 0o700


def test_staging_is_not_listed_as_orphan():
    staging = vault.staging_root()
    (staging / "upload-in-corso.part").write_bytes(b"meta' di un file")

    # Se lo sweep vedesse questo file, cancellerebbe la parte multipart di un
    # upload mentre e' ancora in scrittura.
    assert vault.orphan_files() == []


def test_stale_staging_files_ignores_recent_ones():
    recent = vault.staging_root() / "appena-creato.part"
    recent.write_bytes(b"x")

    assert vault.stale_staging_files(3600) == []


def test_prune_removes_old_empty_staging_dirs():
    # Il pool di multiprocessing di Celery lascia una `pymp-*` a ogni avvio.
    stale = vault.staging_root() / "pymp-vecchia"
    stale.mkdir()
    ancient = time.time() - 7200
    os.utime(stale, (ancient, ancient))

    assert vault.prune_staging_dirs(3600) == 1
    assert not stale.exists()


def test_prune_keeps_recent_and_non_empty_staging_dirs():
    recent = vault.staging_root() / "pymp-recente"
    recent.mkdir()

    occupied = vault.staging_root() / "pymp-occupata"
    occupied.mkdir()
    (occupied / "upload.part").write_bytes(b"upload in corso")
    ancient = time.time() - 7200
    os.utime(occupied, (ancient, ancient))

    # Una directory con dentro qualcosa puo' essere un upload in corso:
    # rmdir fallisce ed e' esattamente la protezione che serve.
    assert vault.prune_staging_dirs(3600) == 0
    assert recent.exists()
    assert occupied.exists()


def test_stale_staging_files_finds_old_ones():
    old = vault.staging_root() / "dimenticato.part"
    old.write_bytes(b"x")
    ancient = time.time() - 7200
    os.utime(old, (ancient, ancient))

    assert vault.stale_staging_files(3600) == [old]


def test_job_workspace_is_private_and_not_an_orphan():
    path = vault.job_directory(1, "a" * 32)
    file = path / "partial.mp4"
    file.write_bytes(b"private")
    assert path.stat().st_mode & 0o777 == 0o700
    assert file not in vault.orphan_files()
    vault.remove_job_directory(path)
    assert not path.exists()
    vault.remove_job_directory(path)


def test_job_workspace_rejects_path_traversal():
    with pytest.raises(vault.VaultError):
        vault.job_directory(1, "../outside")
    with pytest.raises(vault.VaultError):
        vault.remove_job_directory(vault.vault_root())


def test_intermediates_use_the_active_job_workspace():
    assert vault.temporary_root() == vault.staging_root()
    workspace = vault.job_directory(2, "b" * 32)
    token = vault.active_workspace.set(workspace)
    try:
        assert vault.temporary_root() == workspace
    finally:
        vault.active_workspace.reset(token)
        vault.remove_job_directory(workspace)
    assert vault.temporary_root() == vault.staging_root()
