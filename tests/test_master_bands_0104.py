"""SIP-0104 fase 5: energia per bande musicali, e le pagine che la mostrano.

Le bande si confrontano per ottava: un rumore rosa risulta piatto, una
sinusoide sta tutta nella sua banda.
"""

import io
import subprocess

import numpy as np
import pytest

from app.config import get_settings
from app.models import Track
from app.services import master_advice, master_metrics, mastering_profiles
from app.services import track_archive as archive
from tests.test_master_metrics_0104 import (
    METRICS,
    _page_master,
    render,
)

STREAMING = mastering_profiles.resolve(None)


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


@pytest.fixture
def track(db_session):
    row = Track(title="Bande", catalog={})
    db_session.add(row)
    db_session.commit()
    return row


def pink_power(rate):
    """Densita' di potenza 1/f: la stessa energia in ogni ottava."""
    freqs = np.fft.rfftfreq(master_metrics.SPECTRUM_NFFT, 1 / rate)
    power = np.zeros_like(freqs)
    power[1:] = 1 / freqs[1:]
    return power


def test_pink_spectrum_is_flat_across_the_thirteen_bands():
    bands = master_metrics._bands(pink_power(48000), 48000)
    assert [band["key"] for band in bands] == [key for key, _, _ in master_metrics.BANDS]
    assert len(bands) == 13
    levels = [band["level_db"] for band in bands]
    # Le bande piu' basse hanno pochi bin: tolleranza di 1,5 dB.
    assert max(levels) == 0.0
    assert min(levels) > -1.5
    assert bands[0]["label"] == "20" and bands[6]["label"] == "1k"
    assert bands[-1]["name"] == "Upper extension"


def test_bands_beyond_the_file_rate_have_no_value():
    # A 32 kHz la frequenza di Nyquist e' 16 kHz: l'ultima banda non c'e',
    # non e' un vuoto da segnalare.
    bands = master_metrics._bands(pink_power(32000), 32000)
    assert bands[-1]["level_db"] is None
    assert bands[-2]["level_db"] is not None


def test_a_sine_lands_in_its_own_band(tmp_path):
    tone = "0.5*sin(2*PI*3000*t)"
    bands = master_metrics.measure(render(tmp_path, "tone", tone, tone))["bands"]
    by_key = {band["key"]: band["level_db"] for band in bands}
    assert by_key["presence"] == 0.0
    assert all(level < -30 for key, level in by_key.items() if key != "presence")


def test_a_band_above_both_neighbours_is_an_observation_to_listen_to():
    levels = [-6, -4, -3, -2, 0, -9, -10, -12, -14, -16, -20, -24, -30]
    bands = [
        {"key": key, "low_hz": low, "high_hz": high, "level_db": level}
        for (key, low, high), level in zip(master_metrics.BANDS, levels, strict=True)
    ]
    # 250-500 Hz a 0 dB, le vicine a -2 e -9: niente da segnalare (2 dB).
    assert master_advice._band_notes(bands) == []
    bands[4]["level_db"] = 6.0
    (note,) = master_advice._band_notes(bands)
    assert note["code"] == "band_peak"
    assert note["severity"] == master_advice.OBSERVATION
    assert note["title"] == {
        "key": "More energy at {span}",
        "params": {"span": "250–500 Hz"},
    }
    assert note["description"]["params"] == {"delta": "8.0"}
    assert note["causes"][0]["key"].startswith("Often the mid-low build-up")
    # Mai un'equalizzazione prescritta: solo l'invito ad ascoltare.
    assert note["parameters"] == {}
    assert note["action"]["key"].startswith("A hypothesis, not a fault")


def test_dips_are_flagged_only_below_twelve_kilohertz():
    levels = [-6, -4, -3, -2, 0, -2, -3, -4, -5, -6, -8, -20, -10]
    bands = [
        {"key": key, "low_hz": low, "high_hz": high, "level_db": level}
        for (key, low, high), level in zip(master_metrics.BANDS, levels, strict=True)
    ]
    # 12-16 kHz scende di 10 dB fra le vicine: normale per brani IA o stem.
    assert master_advice._band_notes(bands) == []
    bands[6]["level_db"] = -12.0
    (note,) = master_advice._band_notes(bands)
    assert note["code"] == "band_dip"
    assert note["title"]["params"] == {"span": "1000–2000 Hz"}


def test_advice_includes_band_notes_and_old_measures_have_none():
    old = dict(METRICS)
    assert "bands" not in old
    codes = {item["code"] for item in master_advice.advise(old, None, STREAMING)}
    assert not codes & {"band_peak", "band_dip"}
    levels = [-6, -4, -3, -2, 8, -2, -3, -4, -5, -6, -8, -10, -12]
    old["bands"] = [
        {"key": key, "low_hz": low, "high_hz": high, "level_db": level}
        for (key, low, high), level in zip(master_metrics.BANDS, levels, strict=True)
    ]
    codes = {item["code"] for item in master_advice.advise(old, None, STREAMING)}
    assert "band_peak" in codes


def _with_bands():
    levels = [-8, -4, -2, 0, -1, -3, -5, -7, -9, -11, -14, -18, -26]
    bands = [
        {
            "key": key,
            "name": master_metrics.BAND_NAMES[key],
            "label": f"{low // 1000}k" if low >= 1000 else str(low),
            "low_hz": low,
            "high_hz": high,
            "level_db": float(level),
        }
        for (key, low, high), level in zip(master_metrics.BANDS, levels, strict=True)
    ]
    return {**METRICS, "bands": bands}


def test_page_draws_one_bar_per_band_with_a_readable_value(
    logged_client,
    db_session,
    user,
    archive_env,
    monkeypatch,
):
    track, master = _page_master(db_session, user, archive_env, monkeypatch)
    db_session.add(master_metrics.analysis_row(master, _with_bands()))
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    bars = page.split('class="band-bars"', 1)[1].split("</ol>", 1)[0]
    assert "Energia per banda" in page
    assert bars.count("<li ") == 13
    assert "Accumulo, 250–500 Hz: -1.0 dB" in bars
    assert "Estensione superiore, 16000–20000 Hz: -26.0 dB" in bars
    # -40 dB o meno sta sulla base; 0 dB in cima.
    assert 'style="--level: 100.0%"' in bars
    assert "normale per molti strumenti" in page


def test_audio_has_two_tabs_only_once_a_file_is_there(
    logged_client,
    db_session,
    user,
    track,
    archive_env,
    monkeypatch,
):
    empty = logged_client.get(f"/brani/{track.id}").text
    assert 'data-section-index="audio-work"' not in empty
    assert '<section id="audio-master" aria-label="Masterizzazione">' in empty
    measured, _ = _page_master(db_session, user, archive_env, monkeypatch)
    page = logged_client.get(f"/brani/{measured.id}").text
    tabs = page.split('data-section-index="audio-work"', 1)[1].split("</div>", 1)[0]
    assert "Analisi tecnica" in tabs and "Master ed equalizzazione" in tabs
    assert 'data-section="audio-file"' in tabs and 'data-section="audio-master"' in tabs


def test_images_work_like_video_with_tools_left_and_preview_right(
    logged_client,
    db_session,
    user,
    track,
    archive_env,
    monkeypatch,
):
    monkeypatch.setattr(get_settings(), "sp_artwork_path", str(archive_env / "artwork"))
    photo = archive_env / "foto.jpg"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=800x800",
            "-frames:v",
            "1",
            "-threads",
            "1",
            str(photo),
        ],
        check=True,
    )
    archive.store(
        db_session, track.id, user.id, "photo", io.BytesIO(photo.read_bytes()), "foto.jpg"
    )
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    images = page.split('<section id="foto"', 1)[1].split('<section id="video"', 1)[0]
    assert 'data-section-index="image-sections"' not in images
    workspace = images.split('class="art-workspace"', 1)[1]
    assert workspace.index('class="art-tools"') < workspace.index('class="art-preview"')
    assert "1 · Scegli l’immagine" in workspace and "2 · Inquadratura" in workspace


def test_video_previews_share_the_header_row_of_the_tools_card(logged_client, track):
    page = logged_client.get(f"/brani/{track.id}").text
    assert (
        page.count(
            '<aside class="studio-preview"><div class="studio-row"><h3>Anteprima</h3>'
        )
        == 2
    )


@pytest.mark.parametrize("rate", [44100, 48000, 96000])
def test_band_edges_hold_bins_at_common_rates(rate):
    bands = master_metrics._bands(pink_power(rate), rate)
    assert all(band["level_db"] is not None for band in bands)
