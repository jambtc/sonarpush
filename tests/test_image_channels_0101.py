"""SIP-0101: what each channel needs from the images, side by side."""

from __future__ import annotations

from app.models import Track
from app.services import image_channels


def _media(id_, role, **extra):
    row = {
        "id": id_,
        "role": role,
        "available": True,
        "selected_cover": False,
        "content_type": "image/jpeg",
        "technical": {},
        "cover_delivery_ok": False,
        "cover_issues": [],
        "video_kind": None,
    }
    row.update(extra)
    return row


def _by_key(rows):
    return {row["key"]: row for row in rows}


def test_nothing_yet_means_everything_is_missing():
    rows = _by_key(image_channels.rows([]))
    assert [rows[k]["state"] for k in ("cover", "canvas", "visuals")] == ["missing"] * 3


def test_a_good_cover_is_ready_and_a_small_one_says_so():
    big = _media(
        1,
        "cover",
        selected_cover=True,
        cover_delivery_ok=True,
        technical={"width": 3000, "height": 3000},
    )
    small = {**big, "technical": {"width": 1400, "height": 1400}}
    assert _by_key(image_channels.rows([big]))["cover"]["state"] == "ready"
    assert (
        _by_key(image_channels.rows([big]))["cover"]["detail"] == "JPG · 3000 × 3000 px"
    )
    assert _by_key(image_channels.rows([small]))["cover"]["note"] == "below_recommended"


def test_an_unfit_cover_says_why():
    cover = _media(
        1,
        "cover",
        selected_cover=True,
        cover_issues=["Non è quadrata: 1200×900 px."],
        technical={"width": 1200, "height": 900},
    )
    row = _by_key(image_channels.rows([cover]))["cover"]
    assert row["state"] == "unfit"
    assert "quadrata" in row["note"]


def test_canvas_states():
    canvas = _media(3, "canvas", video_kind={"size": "720 × 1280", "duration": "6 s"})
    assert (
        _by_key(image_channels.rows([canvas]))["canvas"]["detail"]
        == "MP4 · 720 × 1280 · 6 s"
    )
    warned = {**canvas, "technical": {"canvas_warning": "Troppo lungo"}}
    assert _by_key(image_channels.rows([warned]))["canvas"]["state"] == "check"
    skipped = _by_key(image_channels.rows([], "Nessun Canvas"))["canvas"]
    assert skipped["state"] == "skipped" and skipped["note"] == "Nessun Canvas"


def test_generated_videos_and_pending_photos_do_not_count_as_pictures():
    rows = image_channels.rows(
        [
            _media(4, "video", technical={"promo_video": {"duration": 15}}),
            _media(5, "photo", technical={"ai_review_status": "pending"}),
        ]
    )
    assert _by_key(rows)["visuals"]["state"] == "missing"
    assert _by_key(image_channels.rows([_media(6, "photo")]))["visuals"]["count"] == 1


def test_the_images_tab_shows_the_channels_with_a_way_to_fix_them(
    logged_client, db_session
):
    track = Track(title="Canali", catalog={"canvas_skip_reason": "Uscita senza Canvas"})
    db_session.add(track)
    db_session.commit()
    page = logged_client.get(f"/brani/{track.id}").text
    panel = page.split('class="image-channels"', 1)[1].split("</ol>", 1)[0]
    assert "Cosa serve a ogni canale" in page
    cover = panel.split('data-channel="cover"', 1)[1].split("</li>", 1)[0]
    assert "Manca" in cover and 'data-goto-tab="copertina"' in cover
    canvas = panel.split('data-channel="canvas"', 1)[1].split("</li>", 1)[0]
    assert "Saltato" in canvas
    assert "Consegna senza Canvas: Uscita senza Canvas" in canvas
    visuals = panel.split('data-channel="visuals"', 1)[1].split("</li>", 1)[0]
    assert 'data-goto-tab="photo-upload-form"' in visuals
