"""SIP-0104 fase 1: misure tecniche del master su segnali di riferimento.

Ogni segnale ha un valore atteso calcolabile a mano; le tolleranze sono
dichiarate nel test.
"""

import io
import math
import subprocess
import wave

import numpy as np
import pytest
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.db import Base
from app.models import GenerationJob, Track, TrackMedia, User
from app.services import loudness, master_metrics
from app.services import track_archive as archive
from app.services.generation_runner import execute


@pytest.fixture(autouse=True)
def scratch_vault(tmp_path, monkeypatch):
    """measure() decodes into the vault's scratch folder: keep it in tmp_path.

    CI has no writable /vault, unlike the local container.
    """
    monkeypatch.setattr(get_settings(), "sp_vault_path", str(tmp_path / "vault"))


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    return tmp_path


def render(directory, name, left, right=None, seconds=6, codec="pcm_s24le"):
    """Un WAV a 48 kHz da due espressioni aevalsrc, una per canale."""
    path = directory / f"{name}.wav"
    expression = left if right is None else f"{left}|{right}"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc={expression}:s=48000:d={seconds}",
            "-c:a",
            codec,
            str(path),
        ],
        check=True,
    )
    return path


SINE = "0.5*sin(2*PI*997*t)"


def test_sine_levels_match_theory(tmp_path):
    # Sinusoide a 0,5 su due canali uguali: picco -6,02 dBFS, RMS -9,03 dBFS,
    # crest factor 3,01 dB, nessun picco tra i campioni a 997 Hz.
    metrics = master_metrics.measure(render(tmp_path, "sine", SINE, SINE))
    assert metrics["sample_rate"] == 48000 and metrics["channels"] == 2
    assert metrics["sample_peak_dbfs"] == pytest.approx(-6.02, abs=0.02)
    assert metrics["true_peak_dbtp"] == pytest.approx(-6.02, abs=0.05)
    assert metrics["rms_dbfs"] == pytest.approx(-9.03, abs=0.02)
    assert metrics["crest_factor_db"] == pytest.approx(3.01, abs=0.03)
    assert metrics["clipping"]["runs"] == 0
    assert metrics["over_full_scale"] == 0
    stereo = metrics["stereo"]
    assert stereo["correlation"] == pytest.approx(1.0, abs=0.001)
    assert stereo["balance_db"] == pytest.approx(0.0, abs=0.01)
    assert stereo["mono_change_db"] == pytest.approx(0.0, abs=0.01)
    channel = metrics["channels_detail"][0]
    assert abs(channel["dc_offset"]) < 1e-4
    # Un 1 kHz a fondo scala su un canale vale -3,01 LUFS; su due canali
    # uguali si somma l'energia: a 0,5 di ampiezza circa -6 LUFS.
    level = metrics["loudness"]
    assert level["integrated_lufs"] == pytest.approx(-6.0, abs=0.3)
    assert level["momentary_max_lufs"] == pytest.approx(-6.0, abs=0.3)
    assert level["short_term_max_lufs"] == pytest.approx(-6.0, abs=0.3)
    # Una lettura al secondo da quando la finestra di 3 s e' piena: 3, 4, 5.
    assert len(level["short_term_series"]) == 3


def test_intersample_peak_is_measured_not_the_sample(tmp_path):
    # 12 kHz a 45 gradi, ampiezza 0,9: i campioni cadono a 0,636 (-3,93 dBFS),
    # il segnale ricostruito arriva a 0,9 (-0,92 dBTP). Rampa di un secondo
    # all'inizio e alla fine: un attacco netto avrebbe un picco suo.
    envelope = "min(1\\,min(t\\,4-t))"
    tone = f"0.9*{envelope}*sin(2*PI*12000*t+PI/4)"
    metrics = master_metrics.measure(render(tmp_path, "isp", tone, tone, seconds=4))
    assert metrics["sample_peak_dbfs"] == pytest.approx(-3.93, abs=0.05)
    assert metrics["true_peak_dbtp"] == pytest.approx(-0.92, abs=0.1)


def test_dc_offset_and_balance(tmp_path):
    # Canale sinistro con 0,1 di DC; destro a meta' ampiezza: +6,02 dB a sinistra
    # al netto del DC, che qui si misura a parte.
    path = render(tmp_path, "dc", f"{SINE}+0.1", "0.25*sin(2*PI*997*t)")
    metrics = master_metrics.measure(path)
    left, right = metrics["channels_detail"]
    assert left["dc_offset"] == pytest.approx(0.1, abs=0.001)
    assert left["dc_offset_dbfs"] == pytest.approx(-20.0, abs=0.1)
    assert abs(right["dc_offset"]) < 1e-4
    assert metrics["stereo"]["balance_db"] > 6.0


def test_opposite_phase_vanishes_in_mono(tmp_path):
    metrics = master_metrics.measure(render(tmp_path, "phase", SINE, f"-{SINE}"))
    stereo = metrics["stereo"]
    assert stereo["correlation"] == pytest.approx(-1.0, abs=0.001)
    assert stereo["mono_change_db"] < -60


def test_independent_noise_loses_three_db_in_mono(tmp_path):
    # Due rumori indipendenti: in aevalsrc i canali condividerebbero il
    # generatore, quindi il file si scrive da qui.
    rng = np.random.default_rng(104)
    noise = (rng.uniform(-0.2, 0.2, size=(48000 * 6, 2)) * 32767).astype("<i2")
    path = tmp_path / "noise.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(48000)
        stream.writeframes(noise.tobytes())
    stereo = master_metrics.measure(path)["stereo"]
    assert abs(stereo["correlation"]) < 0.05
    assert stereo["mono_change_db"] == pytest.approx(-3.01, abs=0.2)


def test_clipped_wave_is_counted_and_located(tmp_path):
    # Ampiezza 2 su un PCM a 24 bit: ogni semionda resta tagliata a fondo scala.
    metrics = master_metrics.measure(render(tmp_path, "clip", "2*sin(2*PI*997*t)"))
    clipping = metrics["clipping"]
    # Due semionde per periodo, circa 997 periodi al secondo, per 6 secondi.
    assert clipping["runs"] == pytest.approx(2 * 997 * 6, rel=0.02)
    assert len(clipping["first_seconds"]) == master_metrics.MAX_EVENTS
    assert clipping["first_seconds"][0] < 0.01
    assert metrics["stereo"] is None


def test_float_file_over_full_scale_is_reported(tmp_path):
    path = render(tmp_path, "float", "1.5*sin(2*PI*997*t)", codec="pcm_f32le")
    metrics = master_metrics.measure(path)
    assert metrics["over_full_scale"] > 0
    assert metrics["sample_peak_dbfs"] == pytest.approx(3.52, abs=0.05)


def test_true_peak_blocks_point_at_the_burst(tmp_path):
    # Quieto, tranne un colpo tra 2,0 e 2,1 secondi: il blocco 20 e' il piu' alto.
    burst = "if(between(t\\,2.0\\,2.1)\\,0.8\\,0.1)*sin(2*PI*997*t)"
    metrics = master_metrics.measure(render(tmp_path, "burst", burst, burst))
    blocks = metrics["true_peak_blocks"]
    assert blocks["seconds"] == 0.1
    assert len(blocks["dbtp"]) == 60
    assert int(np.argmax(blocks["dbtp"])) in (20, 21)
    assert max(blocks["dbtp"]) == pytest.approx(metrics["true_peak_dbtp"], abs=0.01)


def test_clip_runs_across_chunk_boundaries():
    first = np.array([0, 0, 1, 1], dtype=bool)
    runs, carry = master_metrics._runs(first, 0, last=False)
    assert runs == [] and carry == 2
    second = np.array([1, 0, 1, 0], dtype=bool)
    runs, carry = master_metrics._runs(second, carry, last=False)
    # La fila iniziata due campioni prima si chiude qui: tre campioni.
    assert runs == [(-2, 3), (2, 1)] and carry == 0
    third = np.array([0, 1, 1], dtype=bool)
    runs, carry = master_metrics._runs(third, 0, last=True)
    assert runs == [(1, 2)] and carry == 0


def test_short_or_unreadable_files_are_errors_not_crashes(tmp_path):
    short = render(tmp_path, "short", SINE, SINE, seconds=0.5)
    with pytest.raises(master_metrics.MetricsError):
        master_metrics.measure(short)
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"RIFF....WAVEnot audio")
    assert master_metrics.measure_or_none(broken) is None


def test_payload_flags_a_loudnorm_true_peak_that_disagrees(tmp_path):
    row = master_metrics.MasterTechnicalAnalysis(
        key="k",
        media_id=1,
        version=master_metrics.VERSION,
        metrics=master_metrics.measure(render(tmp_path, "p", SINE, SINE)),
    )
    agreeing = master_metrics.payload(row, {"true_peak_dbtp": -6.0})
    assert agreeing["true_peak_differs"] is False
    assert "short_term_series" not in agreeing["loudness"]
    assert "true_peak_blocks" not in agreeing
    differing = master_metrics.payload(row, {"true_peak_dbtp": -5.2})
    assert differing["true_peak_differs"] is True
    assert differing["loudnorm_true_peak_dbtp"] == -5.2
    assert master_metrics.payload(None, None) is None


def _page_master(session, user, archive_env, monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_artwork_path", str(archive_env / "artwork"))
    track = Track(title="Misure", catalog={"artist": "Duo"})
    session.add(track)
    session.flush()
    wav = render(archive_env, "page", SINE, SINE, seconds=2).read_bytes()
    master = archive.store(
        session, track.id, user.id, "master", io.BytesIO(wav), "liberta-master.wav"
    )
    measured = {
        "integrated_lufs": -15.05,
        "true_peak_dbtp": 0.71,
        "lra_lu": 4.9,
        "threshold_lufs": -25.0,
        "target_offset_db": 0.0,
        "loudness_status": "in_linea",
        "peak_status": "oltre_soglia",
        "raw": {},
    }
    session.add(loudness.analysis_row(master, loudness.profile(), measured))
    session.commit()
    return track, master


METRICS = {
    "version": master_metrics.VERSION,
    "sample_rate": 48000,
    "channels": 2,
    "oversampling": 4,
    "duration_seconds": 293.0,
    "loudness": {
        "integrated_lufs": -15.1,
        "lra_lu": 4.9,
        "momentary_max_lufs": -9.8,
        "short_term_max_lufs": -11.6,
        "short_term_p10_lufs": -18.0,
        "short_term_p50_lufs": -15.0,
        "short_term_p95_lufs": -12.5,
        "short_term_series": [-15.0],
    },
    "sample_peak_dbfs": -0.1,
    "true_peak_dbtp": 0.25,
    "rms_dbfs": -16.2,
    "crest_factor_db": 16.1,
    "channels_detail": [
        {"dc_offset_dbfs": -120.0},
        {"dc_offset_dbfs": -95.0},
    ],
    "clipping": {"runs": 3, "samples": 11, "first_seconds": [69.4, 70.0, 200.1]},
    "over_full_scale": 0,
    "stereo": {"correlation": 0.81, "balance_db": 0.42, "mono_change_db": -1.4},
    "true_peak_blocks": {"seconds": 0.1, "dbtp": [0.25]},
}


def _metrics_block(page: str) -> str:
    return page.split("data-metrics=", 1)[1].split("</section>", 1)[0]


def test_page_shows_the_measurements_and_explains_a_differing_true_peak(
    logged_client, db_session, user, archive_env, monkeypatch
):
    track, master = _page_master(db_session, user, archive_env, monkeypatch)
    db_session.add(master_metrics.analysis_row(master, METRICS))
    db_session.commit()
    block = _metrics_block(logged_client.get(f"/brani/{track.id}").text)
    assert "Misure dettagliate" in block
    assert "Misurate su tutto il file · 48.0 kHz · stereo" in block
    assert "0.25 dBTP" in block and "-0.10 dBFS" in block
    assert "-11.6 LUFS" in block and "-9.8 LUFS" in block
    assert "Sinistra +0.4 dB" in block
    assert "0.81" in block and "-1.4 dB" in block
    # Il DC del canale peggiore e' sotto -90 dBFS: assente.
    assert "Assente" in block
    # Il clipping e' l'unico valore in evidenza, con il primo punto.
    assert 'class="metric-alert"' in block
    assert "3 punti, il primo a 1:09" in block
    assert "Oltre il fondo scala" not in block
    # loudnorm legge +0,71, il 4x +0,25: la pagina dice quale vale.
    assert "(0.71 dBTP)" in block and "sovracampionamento 4x: 0.25 dBTP" in block


def test_page_offers_to_measure_a_version_measured_before(
    logged_client, db_session, user, archive_env, monkeypatch
):
    track, master = _page_master(db_session, user, archive_env, monkeypatch)
    page = logged_client.get(f"/brani/{track.id}").text
    assert "data-metrics=" not in page
    assert "Misure dettagliate non ancora prese per questa versione." in page
    assert f'data-loudness="{master.id}"' in page


def test_analysis_job_stores_metrics_and_backfills_old_versions(db_engine, archive_env):
    factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    source_bytes = render(archive_env, "master", SINE, SINE, seconds=8).read_bytes()
    try:
        with factory() as session:
            account = User(email="metrics-worker@example.test", password_hash="unused")
            track = Track(title="Metrics worker")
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
            job = loudness.enqueue_analysis(session, source, account.id)
            session.commit()
            job_id, source_id, user_id = job.id, source.id, account.id

        execute(factory, job_id)
        with factory() as session:
            source = session.get(TrackMedia, source_id)
            assert session.get(GenerationJob, job_id).state == "succeeded"
            row = master_metrics.analysis_for(session, source)
            assert row is not None and row.version == master_metrics.VERSION
            assert math.isfinite(row.metrics["true_peak_dbtp"])
            # Misura completa: un secondo invio riusa il job.
            assert loudness.enqueue_analysis(session, source, user_id).id == job_id
            # Una versione misurata prima di SIP-0104: solo il loudness.
            session.delete(row)
            session.commit()

        with factory() as session:
            source = session.get(TrackMedia, source_id)
            backfill = loudness.enqueue_analysis(session, source, user_id)
            assert backfill.id != job_id and backfill.state == "queued"
            session.commit()
            backfill_id = backfill.id

        execute(factory, backfill_id)
        with factory() as session:
            source = session.get(TrackMedia, source_id)
            assert session.get(GenerationJob, backfill_id).state == "succeeded"
            assert master_metrics.analysis_for(session, source) is not None
            assert (
                len(
                    session.query(loudness.MasterLoudnessAnalysis)
                    .filter_by(media_id=source_id)
                    .all()
                )
                == 1
            )
    finally:
        with factory() as session:
            for table in reversed(Base.metadata.sorted_tables):
                session.execute(table.delete())
            session.commit()
