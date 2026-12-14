"""SIP-0024: measured loudness and explicit normalized master versions."""

import io
import math
import subprocess

import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import Base
from app.models import GenerationJob, MasterLoudnessAnalysis, Track, TrackMedia, User
from app.services import distribution, loudness
from app.services import track_archive as archive
from app.services.generation_runner import execute


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    return tmp_path


@pytest.fixture
def loud_master(archive_env):
    path = archive_env / "loud-master.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=12",
            "-af",
            "volume=0.35",
            "-c:a",
            "pcm_s24le",
            str(path),
        ],
        check=True,
    )
    return path


def test_measure_reports_ebu_r128_values(loud_master):
    result = loudness.measure(loud_master)
    assert all(
        math.isfinite(result[key])
        for key in (
            "integrated_lufs",
            "true_peak_dbtp",
            "lra_lu",
            "threshold_lufs",
            "target_offset_db",
        )
    )
    assert result["loudness_status"] in {"in_linea", "piu_alto", "piu_basso"}
    assert result["peak_status"] in {"entro_soglia", "oltre_soglia"}


def test_analysis_normalization_and_explicit_master_selection(
    db_engine, archive_env, loud_master
):
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    source_bytes = loud_master.read_bytes()
    try:
        with factory() as session:
            account = User(email="loudness-worker@example.test", password_hash="unused")
            track = Track(title="Loudness worker")
            session.add_all([account, track])
            session.flush()
            source = archive.store(
                session,
                track.id,
                account.id,
                "master",
                io.BytesIO(source_bytes),
                "original.wav",
            )
            analysis_job = loudness.enqueue_analysis(session, source, account.id)
            session.commit()
            analysis_job_id = analysis_job.id
            source_id, track_id, user_id = source.id, track.id, account.id

        execute(factory, analysis_job_id)
        with factory() as session:
            analysis_job = session.get(GenerationJob, analysis_job_id)
            source = session.get(TrackMedia, source_id)
            analysis = loudness.analysis_for(session, source)
            assert analysis_job.state == "succeeded"
            assert analysis is not None
            reused = loudness.enqueue_analysis(session, source, user_id)
            assert reused.id == analysis_job_id
            normalize_job = loudness.enqueue_normalization(session, source, user_id)
            session.commit()
            normalize_job_id = normalize_job.id

        execute(factory, normalize_job_id)
        with factory() as session:
            job = session.get(GenerationJob, normalize_job_id)
            source = session.get(TrackMedia, source_id)
            output = session.get(TrackMedia, job.output_media_id)
            track = session.get(Track, track_id)
            assert job.state == "succeeded", job.error
            assert output.role == "master" and output.version == 2
            assert output.source_media_id == source.id
            assert archive.media_path(source).read_bytes() == source_bytes
            assert archive.available(output)
            assert track.selected_master_media_id == source.id
            assert distribution.latest(session, track.id, "master").id == source.id
            output_analysis = loudness.analysis_for(session, output)
            assert isinstance(output_analysis, MasterLoudnessAnalysis)
            assert output_analysis.loudness_status == "in_linea"
            archive.select_master(session, output, user_id)
            session.flush()
            assert distribution.latest(session, track.id, "master").id == output.id
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


@pytest.fixture
def eight_bit_master(archive_env):
    path = archive_env / "eight-bit.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100:duration=2",
            "-c:a",
            "pcm_u8",
            str(path),
        ],
        check=True,
    )
    return path


def test_lossless_eligibility_thresholds(loud_master, eight_bit_master):
    below = archive.inspect(eight_bit_master, "master")[1]
    above = archive.inspect(loud_master, "master")[1]
    below_media = TrackMedia(content_type="audio/wav", technical=below)
    above_media = TrackMedia(content_type="audio/wav", technical=above)
    unknown_media = TrackMedia(content_type="audio/wav", technical={})
    lossy_media = TrackMedia(content_type="audio/mpeg", technical={"sample_rate": 44100})

    assert below["bit_depth"] == 8
    assert loudness.lossless_eligibility(below_media)["status"] == "non_eleggibile"
    assert loudness.lossless_eligibility(above_media)["status"] == "eleggibile"
    assert loudness.lossless_eligibility(unknown_media)["status"] == "da_verificare"
    assert loudness.lossless_eligibility(lossy_media)["status"] == "da_verificare"

    assert loudness.container_remaster_eligible(below_media) is True
    assert loudness.container_remaster_eligible(above_media) is False
    assert loudness.container_remaster_eligible(lossy_media) is False  # non-PCM


def test_execute_remaster_container_creates_24bit_version(
    db_engine, archive_env, eight_bit_master
):
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    source_bytes = eight_bit_master.read_bytes()
    try:
        with factory() as session:
            account = User(email="remaster-worker@example.test", password_hash="unused")
            track = Track(title="Remaster worker")
            session.add_all([account, track])
            session.flush()
            source = archive.store(
                session,
                track.id,
                account.id,
                "master",
                io.BytesIO(source_bytes),
                "original.wav",
            )
            assert loudness.container_remaster_eligible(source) is True
            job = loudness.enqueue_remaster_container(session, source, account.id)
            session.commit()
            job_id, source_id = job.id, source.id

        execute(factory, job_id)
        with factory() as session:
            job = session.get(GenerationJob, job_id)
            source = session.get(TrackMedia, source_id)
            output = session.get(TrackMedia, job.output_media_id)
            assert job.state == "succeeded", job.error
            assert output.role == "master" and output.version == 2
            assert output.source_media_id == source.id
            assert output.technical["bit_depth"] == 24
            assert output.technical["sample_rate"] == source.technical["sample_rate"]
            assert archive.media_path(source).read_bytes() == source_bytes
            assert archive.available(output)
            assert loudness.container_remaster_eligible(output) is False
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()


def _measure(integrated: float, true_peak: float) -> dict:
    return {
        "target_lufs": -14.0,
        "true_peak_ceiling_dbtp": -1.0,
        "integrated_lufs": integrated,
        "true_peak_dbtp": true_peak,
        "lra_lu": 5.6,
        "loudness_status": "piu_basso",
        "peak_status": "entro_soglia",
    }


def test_peak_marks_needs_a_measure():
    """Senza misura non c'e' guadagno previsto, quindi niente da marcare."""
    assert loudness.peak_marks(None) is None
    assert loudness.peak_marks({}) is None


def test_peak_marks_on_the_measured_case_compresses():
    """Il brano di prova: -15,13 LUFS, true peak +0,28 dBTP (SIP-0079).

    Il tetto e la soglia sono ampiezze lineari, la scala dell'anteprima della
    forma d'onda: -1 dB e' 0,8913, e la soglia sta sotto il tetto esattamente
    del guadagno previsto.
    """
    marks = loudness.peak_marks(_measure(-15.13, 0.28))
    assert marks["gain_db"] == pytest.approx(1.13)
    assert marks["ceiling"] == pytest.approx(0.8913, abs=1e-4)
    assert marks["threshold"] == pytest.approx(10 ** ((-1.0 - 1.13) / 20), abs=1e-4)
    assert 20 * math.log10(marks["ceiling"] / marks["threshold"]) == pytest.approx(
        1.13, abs=0.01
    )
    assert marks["peak_after_dbtp"] == pytest.approx(1.41)
    assert marks["compresses"] is True


def test_peak_marks_with_room_under_the_ceiling_does_not_compress():
    """Stesso guadagno, picco piu' basso: la soglia non cambia, il verdetto si'.

    La soglia dipende solo dal guadagno e dal tetto: e' il picco misurato a
    decidere se qualche istante la supera davvero.
    """
    tight = loudness.peak_marks(_measure(-15.13, 0.28))
    room = loudness.peak_marks(_measure(-15.13, -4.0))
    assert room["threshold"] == tight["threshold"]
    assert room["compresses"] is False


def test_peak_marks_without_gain_marks_at_the_ceiling():
    marks = loudness.peak_marks(_measure(-14.0, -0.5))
    assert marks["gain_db"] == 0
    assert marks["threshold"] == marks["ceiling"]
    # Gia' oltre il tetto senza guadagno: la normalizzazione comprime comunque.
    assert marks["compresses"] is True


def test_peak_marks_with_negative_gain_marks_nothing_below_full_scale():
    """Un master troppo forte si abbassa: la soglia sale oltre il fondo scala.

    Nessuna colonna della forma d'onda puo' superare 1,0, quindi niente viene
    marcato; il disegno non deve inventare punti da correggere.
    """
    marks = loudness.peak_marks(_measure(-10.0, -0.2))
    assert marks["gain_db"] == pytest.approx(-4.0)
    assert marks["threshold"] > 1.0
    assert marks["compresses"] is False


def test_peak_marks_agree_with_the_audio_chain():
    """La forma d'onda e la barra della catena non possono contraddirsi.

    Se la barra manda l'autore a riesportare, il disegno deve marcare: sono la
    stessa condizione vista da due parti della pagina.
    """
    from app.services import audio_chain

    for integrated, peak in ((-15.13, 0.28), (-15.13, -4.0), (-18.0, -6.0)):
        measure = _measure(integrated, peak)
        media = [
            {
                "id": 1,
                "role": "master",
                "version": 1,
                "filename": "mix.wav",
                "available": True,
                "selected_master": True,
                "source_media_id": None,
                "loudness": measure,
            }
        ]
        step = audio_chain.state(media, [], {"target_lufs": -14.0})["steps"][2]
        assert bool(step.get("reexport")) == loudness.peak_marks(measure)["compresses"]
