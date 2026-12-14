"""SIP-0017: real PostgreSQL commits, competing requests and crash recovery."""

from __future__ import annotations

import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import Base
from app.models import (
    Asset,
    AssetKind,
    AssetState,
    Campaign,
    ContentDraft,
    DraftRevision,
    GenerationDelivery,
    GenerationJob,
    HookPosition,
    JobState,
    Platform,
    Track,
)
from app.services import generation as g
from app.services import generation_runner as runner
from app.services import process, vault
from app.workers import tasks
from tests.conftest import _csrf_from


@pytest.fixture
def committed(db_engine, tmp_path, monkeypatch):
    """Independent sessions require committed fixtures in the dedicated test DB."""
    assert db_engine.url.database == get_settings().db_name_test
    monkeypatch.setenv("SP_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("SP_ARTWORK_PATH", str(tmp_path / "artwork"))
    monkeypatch.setenv("SP_LLM_ENABLED", "0")
    get_settings.cache_clear()
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with factory() as session:
        track = Track(title="Test", artwork_path=None)
        session.add(track)
        session.flush()
        campaign = Campaign(track_id=track.id, name="Launch", state=JobState.DONE)
        session.add(campaign)
        session.flush()
        draft = ContentDraft(
            campaign_id=campaign.id,
            platform=Platform.TIKTOK,
            hook="Test",
            caption="Caption",
            hashtags="#music",
            hook_position=HookPosition.TOP,
            approved=True,
        )
        session.add(draft)
        path = vault.vault_root() / "source.wav"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=2",
                str(path),
            ],
            check=True,
        )
        source = Asset(
            track_id=track.id,
            original_filename="source.wav",
            content_type="audio/wav",
            size_bytes=path.stat().st_size,
            sha256="a" * 64,
            storage_path=str(path),
            kind=AssetKind.SOURCE,
            state=AssetState.UPLOADED,
            expires_at=g.now() + timedelta(hours=1),
        )
        session.add(source)
        session.commit()
        ids = (campaign.id, draft.id, source.id)
    yield factory, ids
    with db_engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    get_settings.cache_clear()


def request(factory, ids):
    with factory() as session:
        job = g.enqueue(session, session.get(Campaign, ids[0]))
        session.commit()
        return job.id


def test_concurrent_enqueue_and_claim_are_idempotent(committed):
    factory, ids = committed
    with ThreadPoolExecutor(max_workers=2) as pool:
        job_ids = list(pool.map(lambda _: request(factory, ids), range(2)))
    assert job_ids[0] == job_ids[1]

    def claim(_):
        with factory() as session:
            return runner.claim(session, job_ids[0])

    with ThreadPoolExecutor(max_workers=2) as pool:
        tokens = list(pool.map(claim, range(2)))
    assert sum(token is not None for token in tokens) == 1
    with factory() as session:
        assert session.query(GenerationDelivery).count() == 1


def test_broker_failure_leaves_outbox_and_redelivery_is_safe(committed, monkeypatch):
    factory, ids = committed
    job_id = request(factory, ids)
    monkeypatch.setattr(tasks, "SessionLocal", factory)

    def fail(*args, **kwargs):
        raise ConnectionError("offline")

    monkeypatch.setattr(tasks.execute_generation, "apply_async", fail)
    with pytest.raises(ConnectionError):
        tasks.dispatch_generation()
    with factory() as session:
        assert session.scalar(select(GenerationDelivery)).delivered_at is None
    sent = []
    monkeypatch.setattr(
        tasks.execute_generation,
        "apply_async",
        lambda **kwargs: sent.append(kwargs["args"]),
    )
    assert tasks.dispatch_generation() == 1
    with factory() as session:
        delivery = session.scalar(select(GenerationDelivery))
        delivery.delivered_at = g.now() - timedelta(minutes=2)
        session.commit()
    assert tasks.dispatch_generation() == 1
    assert sent == [[job_id], [job_id]]
    runner.execute(factory, job_id)
    runner.execute(factory, job_id)
    with factory() as session:
        # Una seconda esecuzione della stessa consegna non duplica le bozze.
        assert session.get(GenerationJob, job_id).state == "succeeded"
        assert session.query(GenerationDelivery).count() == 1


def test_lost_lease_recovers_and_retry_retains_old_attempt(committed):
    factory, ids = committed
    job_id = request(factory, ids)
    with factory() as session:
        token = runner.claim(session, job_id)
        directory = vault.job_directory(job_id, token)
        (directory / "partial").write_bytes(b"partial")
        job = session.get(GenerationJob, job_id)
        job.lease_until = g.now() - timedelta(seconds=1)
        session.commit()
        assert runner.recover(session) == 1
        runner.sweep_job_directories(session)
        assert not directory.exists()
    new_id = request(factory, ids)
    assert new_id != job_id
    runner.execute(factory, new_id)
    assert request(factory, ids) == new_id
    with factory() as session:
        assert session.get(GenerationJob, job_id).state == "failed"
        assert session.get(GenerationJob, new_id).attempt == 2


def test_active_workspace_survives_sweep_and_cancelled_workspace_is_removed(committed):
    factory, ids = committed
    job_id = request(factory, ids)
    with factory() as session:
        token = runner.claim(session, job_id)
        directory = vault.job_directory(job_id, token)
        (directory / "partial").write_bytes(b"partial")
        runner.sweep_job_directories(session)
        assert (directory / "partial").exists()
        g.cancel(session, session.get(GenerationJob, job_id))
        session.commit()
        runner.recover(session)
        runner.sweep_job_directories(session)
        assert not directory.exists()


def test_copy_job_is_idempotent_and_uses_queued_snapshot(committed):
    factory, ids = committed
    with factory() as session:
        campaign = session.get(Campaign, ids[0])
        job = g.enqueue(session, campaign)
        job_id = job.id
        campaign.track.title = "Changed after enqueue"
        session.commit()
    runner.execute(factory, job_id)
    with factory() as session:
        assert session.get(GenerationJob, job_id).state == "succeeded"
        drafts = session.query(ContentDraft).all()
        count = len(drafts)
        assert all("Changed after enqueue" not in (d.caption or "") for d in drafts)
        assert session.query(DraftRevision).count() == count
    runner.execute(factory, job_id)
    with factory() as session:
        assert session.query(ContentDraft).count() == count


def test_process_cancellation_kills_child(committed):
    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if calls > 2:
            raise runner.Interrupted()

    token = process.checkpoint.set(check)
    start = time.monotonic()
    try:
        with pytest.raises(runner.Interrupted):
            process.run(["sleep", "30"], capture_output=True, text=True, check=False)
    finally:
        process.checkpoint.reset(token)
    assert time.monotonic() - start < 5


def csrf(client):
    return {
        "x-csrf-token": _csrf_from(
            client.get("/").text.replace("csrf-token", "csrf_token")
        )
    }


def test_export_checks_expiry_and_preview_never_exposes_master(
    logged_client, db_session, tmp_path
):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"test")
    asset = Asset(
        original_filename="clip.mp4",
        content_type="video/mp4",
        size_bytes=4,
        sha256="d" * 64,
        kind=AssetKind.DERIVED,
        state=AssetState.UPLOADED,
        storage_path=str(path),
        expires_at=g.now() - timedelta(seconds=1),
    )
    db_session.add(asset)
    db_session.commit()
    assert logged_client.get(f"/api/assets/{asset.id}/export").status_code == 410
    asset.kind, asset.expires_at = AssetKind.SOURCE, g.now() + timedelta(hours=1)
    db_session.commit()
    assert logged_client.get(f"/api/assets/{asset.id}/preview").status_code == 403


def test_job_actions_require_auth_and_csrf(client, logged_client):
    assert logged_client.post("/api/generation-jobs/1/cancel").status_code == 400
    assert logged_client.post("/api/generation-jobs/1/retry").status_code == 400


def test_retired_job_kind_fails_cleanly(committed):
    """Un lavoro storico di un tipo rimosso si chiude, non fa cadere il worker."""
    factory, ids = committed
    with factory() as session:
        job = GenerationJob(
            campaign_id=ids[0],
            kind="storyboard",
            payload={},
            key="retired-kind",
            attempt=1,
            state="queued",
        )
        session.add(job)
        session.commit()
        job_id = job.id
    runner.execute(factory, job_id)
    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job.state == "failed"
        assert job.error


def test_retired_routes_are_gone():
    """Le rotte ritirate non sono registrate (SIP-0042, SIP-0045, SIP-0047).

    La prima stesura chiedeva un 404 chiamandole con un id inesistente: il 404
    arrivava dall'oggetto mancante, non dalla rotta, e due rotte gia' morte
    hanno continuato a passare il test finche' non le si e' cercate a mano.
    Qui si guarda l'elenco delle rotte registrate, che non puo' mentire.
    """
    from app.main import app

    registered = {getattr(route, "path", "") for route in app.routes}
    for path in (
        "/api/drafts/{draft_id}/clip",
        "/api/drafts/{draft_id}/approve-final",
        "/api/drafts/{draft_id}",
        "/api/drafts/{draft_id}/approve",
        "/api/campaigns",
        "/api/campaigns/{campaign_id}/generate",
        "/api/campaigns/{campaign_id}/drafts",
        "/api/campaigns/{campaign_id}/status",
        "/api/catalog/media/{media_id}/edit-photo",
        "/api/catalog/media/{media_id}/animate",
        "/api/catalog/media/{media_id}/canvas",
        "/api/catalog/tracks/{track_id}/recipes",
        "/lavorazione",
    ):
        assert path not in registered, path


def test_the_routes_the_dossier_uses_are_still_registered():
    """Il guardiano sopra non deve poter passare cancellando tutto."""
    from app.main import app

    registered = {getattr(route, "path", "") for route in app.routes}
    for path in (
        "/api/tracks",
        "/api/generation-jobs/{job_id}/cancel",
        "/api/generation-jobs/{job_id}/retry",
        "/api/catalog/tracks/{track_id}/testo",
    ):
        assert path in registered, path


def test_job_routes_reject_unauthenticated_requests(client):
    assert client.post("/api/generation-jobs/1/cancel").status_code == 401
    assert client.post("/api/generation-jobs/1/retry").status_code == 401


def test_media_child_dies_with_its_parent(committed, tmp_path):
    import os
    import signal
    import sys

    code = (
        "from app.services import process; "
        "process.checkpoint.set(lambda: None); "
        "process.run(['sleep', '30'], capture_output=True, text=True, check=False)"
    )
    parent = subprocess.Popen([sys.executable, "-c", code])
    child = None
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            children = (
                Path(f"/proc/{parent.pid}/task/{parent.pid}/children").read_text().split()
            )
            if children:
                candidate = int(children[0])
                command = Path(f"/proc/{candidate}/comm").read_text().strip()
                if command == "sleep":
                    child = candidate
                    break
            time.sleep(0.05)
        assert child is not None
        os.kill(parent.pid, signal.SIGKILL)
        parent.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = Path(f"/proc/{child}/stat")
            if not status.exists() or status.read_text().split()[2] == "Z":
                break
            time.sleep(0.05)
        else:
            pytest.fail("media subprocess survived parent death")
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait()
