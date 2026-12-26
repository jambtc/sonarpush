"""SIP-0097: a failed audio or stem job says so in its own section."""

from __future__ import annotations

import io
import wave
from datetime import UTC, datetime

import pytest

from app.config import get_settings
from app.models import GenerationJob, Track, TrackMedia
from app.services import generation as g
from app.services import track_archive as archive


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "sp_artwork_path", str(tmp_path / "artwork"))
    return tmp_path


def _wav() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(44100)
        wav.writeframes(b"\x10\x00\x10\x00" * 4410)
    return out.getvalue()


def _track(session, user):
    track = Track(title="Lavorazioni", catalog={"artist": "Duo"})
    session.add(track)
    session.flush()
    archive.store(session, track.id, user.id, "master", io.BytesIO(_wav()), "m.wav")
    session.commit()
    master = session.query(TrackMedia).filter_by(track_id=track.id, role="master").one()
    return track, master


def _job(session, track, master, kind, state, error=None):
    job = GenerationJob(
        campaign_id=g.material_campaign(session, track.id).id,
        source_media_id=master.id,
        kind=kind,
        key=g.digest(["sip-0097", kind, state, error or "", track.id, id(object())]),
        payload={},
        state=state,
        error=error,
    )
    session.add(job)
    session.commit()
    return job


def _section(page: str, anchor: str) -> str:
    return page.split(f'id="{anchor}"', 1)[1].split("</section>", 1)[0]


@pytest.mark.parametrize(
    ("kind", "anchor", "label"),
    [
        ("mastering", "audio-master", "Masterizzazione non riuscita"),
        ("eq_master", "audio-master", "Master con EQ non riuscita"),
        ("normalize", "audio-master", "Normalizzazione non riuscita"),
        ("loudness", "audio-file", "Analisi del loudness non riuscita"),
        ("stems", "audio-stem", "Separazione stem non riuscita"),
    ],
)
def test_a_failed_job_shows_its_error_in_its_section(
    logged_client, db_session, user, archive_env, kind, anchor, label
):
    track, master = _track(db_session, user)
    _job(db_session, track, master, kind, "failed", "ffmpeg <exit 1>")
    section = _section(logged_client.get(f"/brani/{track.id}").text, anchor)
    assert f'data-job-failure="{kind}"' in section
    assert label in section
    # The worker's text is escaped, never rendered as markup.
    assert "ffmpeg &lt;exit 1&gt;" in section
    assert "<exit 1>" not in section


def test_a_newer_job_of_the_same_kind_hides_the_failure(
    logged_client, db_session, user, archive_env
):
    track, master = _track(db_session, user)
    _job(db_session, track, master, "mastering", "failed", "vecchio errore")
    _job(db_session, track, master, "eq_master", "succeeded")
    _job(db_session, track, master, "stems", "failed", "errore stem")
    _job(db_session, track, master, "stems", "running")
    page = logged_client.get(f"/brani/{track.id}").text
    assert "data-job-failure" not in page
    assert "non riuscita" not in page


def test_closed_track_flags_residual_problems_in_header(
    logged_client, db_session, user, archive_env
):
    track, master = _track(db_session, user)
    track.closed_at = datetime.now(UTC)
    _job(db_session, track, master, "youtube_video", "failed", "internal detail")

    def header():
        page = logged_client.get(f"/brani/{track.id}").text
        return page.split('class="track-hero"', 1)[1].split("</section>", 1)[0]

    hero = header()
    assert "Concluso" in hero
    assert 'data-goto-tab="video-youtube"' in hero
    assert "internal detail" not in hero
    assert 'data-goto-tab="depositi"' in hero
    assert 'data-goto-tab="documentazione"' in hero
    _job(db_session, track, master, "youtube_video", "succeeded")
    assert 'data-goto-tab="video-youtube"' not in header()


def test_a_cancelled_job_is_not_a_failure(logged_client, db_session, user, archive_env):
    track, master = _track(db_session, user)
    _job(db_session, track, master, "mastering", "cancelled")
    assert "data-job-failure" not in logged_client.get(f"/brani/{track.id}").text


def test_last_failure_reads_newest_first():
    jobs = [
        {"kind": "copy", "state": "failed"},
        {"kind": "stems", "state": "failed", "error": "nuovo"},
        {"kind": "stems", "state": "succeeded"},
    ]
    assert g.last_failure(jobs, ("stems",))["error"] == "nuovo"
    assert g.last_failure(jobs, ("mastering",)) is None
    assert g.last_failure(list(reversed(jobs)), ("stems",)) is None
