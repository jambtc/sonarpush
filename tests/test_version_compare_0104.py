"""SIP-0104 fase 6: due versioni a confronto e ascolto a volume compensato."""

import io

import pytest

from app.config import get_settings
from app.services import loudness, master_advice, master_metrics, version_compare
from app.services import track_archive as archive
from tests.test_master_metrics_0104 import METRICS, SINE, _page_master, render


@pytest.fixture
def archive_env(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "sp_track_archive_path", str(tmp_path / "archive"))
    monkeypatch.setattr(settings, "sp_vault_path", str(tmp_path / "vault"))
    return tmp_path


def master(id_, version, lufs=None, tp=None, active=False, **metrics):
    return {
        "id": id_,
        "version": version,
        "filename": f"v{version}.wav",
        "available": True,
        "selected_master": active,
        "loudness": {"integrated_lufs": lufs, "true_peak_dbtp": tp, "lra_lu": 5.0}
        if lufs is not None
        else None,
        "metrics": metrics or None,
        "overs": None,
    }


def test_default_pair_is_the_original_against_the_active_master():
    rows = [master(1, 1), master(2, 2, active=True), master(3, 3)]
    a, b = version_compare.pick(rows, {"original": rows[0]}, None, None)
    assert (a["id"], b["id"]) == (1, 2)


def test_without_an_active_master_the_last_two_versions_are_compared():
    rows = [master(1, 1), master(2, 2), master(3, 3)]
    a, b = version_compare.pick(rows, None, None, None)
    assert (a["id"], b["id"]) == (2, 3)


def test_the_chosen_pair_wins_unless_it_is_not_valid():
    rows = [master(1, 1), master(2, 2, active=True), master(3, 3)]
    a, b = version_compare.pick(rows, {"original": rows[0]}, "3", "1")
    assert (a["id"], b["id"]) == (3, 1)
    for bad in (("2", "2"), ("x", "1"), ("99", "1")):
        a, b = version_compare.pick(rows, {"original": rows[0]}, *bad)
        assert (a["id"], b["id"]) == (1, 2)


def test_one_version_has_nothing_to_compare():
    assert version_compare.build([master(1, 1)], None, None, None) is None
    gone = {**master(2, 2), "available": False}
    assert version_compare.build([master(1, 1), gone], None, None, None) is None


def test_differences_use_the_whole_file_true_peak_and_stay_neutral():
    a = master(1, 1, lufs=-15.05, tp=0.71, true_peak_dbtp=0.25, sample_peak_dbfs=-0.1)
    b = master(2, 2, lufs=-16.9, tp=-1.0, true_peak_dbtp=-1.2, sample_peak_dbfs=-1.5)
    result = version_compare.compare(a, b)
    rows = {row["key"]: row for row in result["rows"]}
    assert rows["integrated"]["delta"] == pytest.approx(-1.8, abs=0.05)
    # Il true peak e' quello 4x sul file intero, non quello di loudnorm.
    assert rows["true_peak"]["a"] == 0.25 and rows["true_peak"]["delta"] == -1.45
    assert rows["crest"]["a"] is None and rows["crest"]["delta"] is None


def test_listening_turns_the_louder_version_down_and_never_up():
    louder, quieter = master(1, 1, lufs=-13.0), master(2, 2, lufs=-15.5)
    listening = version_compare.compare(louder, quieter)["listening"]
    assert listening == {"a_db": -2.5, "b_db": 0.0, "matched": True, "lowered": "a"}
    unmeasured = version_compare.compare(louder, master(2, 2))["listening"]
    assert unmeasured["matched"] is False and unmeasured["a_db"] == 0.0


def test_bands_are_compared_where_both_versions_have_them():
    bands = [
        {
            "key": "warmth",
            "name": "Warmth",
            "label": "150",
            "low_hz": 150,
            "high_hz": 250,
            "level_db": -2.0,
        },
        {
            "key": "air",
            "name": "Air",
            "label": "12k",
            "low_hz": 12000,
            "high_hz": 16000,
            "level_db": None,
        },
    ]
    a = master(1, 1, bands=bands)
    b = master(
        2, 2, bands=[{**bands[0], "level_db": -5.5}, {**bands[1], "level_db": -20}]
    )
    (band,) = version_compare.compare(a, b)["bands"]
    assert band["key"] == "warmth" and band["delta"] == -3.5


def test_overs_count_moments_over_the_ceiling():
    blocks = [-6.0] * 600
    for second in (10, 10.1, 41, 312 / 10):
        blocks[round(second * 10)] = -0.5
    overs = master_advice.overs(
        {"true_peak_blocks": {"seconds": 0.1, "dbtp": blocks}}, -1.0
    )
    assert overs == {"ceiling": -1.0, "count": 3, "first": "0:10", "last": "0:41"}
    assert master_advice.overs(None, -1.0) is None


def _two_versions(db_session, user, archive_env, monkeypatch):
    track, first = _page_master(db_session, user, archive_env, monkeypatch)
    db_session.add(master_metrics.analysis_row(first, METRICS))
    wav = render(archive_env, "second", SINE, SINE, seconds=2).read_bytes()
    second = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(wav), "liberta-master-v2.wav"
    )
    measured = {
        "integrated_lufs": -17.05,
        "true_peak_dbtp": -1.2,
        "lra_lu": 5.1,
        "threshold_lufs": -27.0,
        "target_offset_db": 0.0,
        "loudness_status": "in_linea",
        "peak_status": "in_linea",
        "raw": {},
    }
    db_session.add(loudness.analysis_row(second, loudness.profile(), measured))
    db_session.commit()
    return track, first, second


def test_page_compares_two_versions_with_matched_listening(
    logged_client, db_session, user, archive_env, monkeypatch
):
    track, first, second = _two_versions(db_session, user, archive_env, monkeypatch)
    page = logged_client.get(f"/brani/{track.id}").text
    block = page.split("data-version-compare", 1)[1].split("</section>", 1)[0]
    assert "Confronta due versioni" in block
    assert f'src="/api/catalog/media/{first.id}/preview" data-ab-track="a"' in block
    assert f'src="/api/catalog/media/{second.id}/preview" data-ab-track="b"' in block
    # -15,05 contro -17,05 LUFS: A si abbassa di 2 dB, B non si alza mai.
    assert 'data-gain-a="-2.0" data-gain-b="0.0"' in block
    assert (
        "A è abbassata di 2.0 dB" in block and "più forte non vuol dire migliore" in block
    )
    assert "<td>-2.0</td>" in block
    assert "Momenti oltre -1.0 dBTP" in block


def test_page_follows_the_pair_chosen_in_the_address(
    logged_client, db_session, user, archive_env, monkeypatch
):
    track, first, second = _two_versions(db_session, user, archive_env, monkeypatch)
    page = logged_client.get(
        f"/brani/{track.id}?compare_a={second.id}&compare_b={first.id}"
    ).text
    block = page.split("data-version-compare", 1)[1].split("</section>", 1)[0]
    assert f'src="/api/catalog/media/{second.id}/preview" data-ab-track="a"' in block
    assert 'data-gain-a="0.0" data-gain-b="-2.0"' in block


def test_page_without_a_second_version_has_no_comparison(
    logged_client, db_session, user, archive_env, monkeypatch
):
    track, _ = _page_master(db_session, user, archive_env, monkeypatch)
    assert "data-version-compare" not in logged_client.get(f"/brani/{track.id}").text
