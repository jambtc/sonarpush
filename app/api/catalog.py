"""Track dossiers, private media and manual distribution (SIP-0022)."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from pydantic import Field, StrictBool, field_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.agents.llm import LlmUnavailable
from app.api.campaigns import kick_dispatcher
from app.api.deps import require_csrf, require_user
from app.config import get_settings
from app.db import get_session
from app.models import (
    ArtistProfile,
    Asset,
    AssetKind,
    AssetState,
    AuditEvent,
    BusinessParty,
    Campaign,
    CatalogIdentifier,
    ContentDraft,
    DistributionPackage,
    GenerationJob,
    JobState,
    Release,
    ReleaseTrack,
    RightsDocument,
    Track,
    TrackCollection,
    TrackMedia,
    User,
)
from app.services import (
    artist_profiles,
    artwork,
    audacity_steps,
    audio_chain,
    audio_preview,
    business_parties,
    canvas_adapt,
    cover_adapt,
    delivery_checks,
    derivative_origin,
    eq_mastering,
    image_channels,
    loudness,
    master_advice,
    master_explain,
    master_metrics,
    master_validation,
    mastering,
    mastering_profiles,
    mp3_export,
    music_analysis,
    promo_checks,
    promo_video,
    spectral,
    spotify,
    stem_backing_jobs,
    stem_midi,
    stems,
    store_links,
    track_collections,
    vault,
    version_compare,
    video_kinds,
    wav_container,
    waveform,
)
from app.services import distribution as d
from app.services import generation as g
from app.services import track_archive as archive
from app.services import tracklist as tl
from app.web import templates, translate, translate_format

router = APIRouter(dependencies=[Depends(require_user)], tags=["catalog"])


def get(session: Session, model, identity: int):
    row = session.get(model, identity)
    if row is None:
        raise HTTPException(404, "Elemento inesistente.")
    return row


def _canvas_eligibility(media: TrackMedia) -> dict:
    """Un video gia' caricato puo' diventare il Canvas (SIP-0056): la scheda
    deve sapere se puo', e altrimenti perche' no."""
    if media.role != "video":
        return {}
    eligible, reason = archive.can_become_canvas(media)
    return {"canvas_eligible": eligible, "canvas_reason": reason}


def media_download_name(media: TrackMedia, title: str) -> str:
    prefix = Path(mp3_export.safe_filename("", title)).stem
    role = media.role
    if role == "stem":
        role = "stem-" + stems.STEM_LABELS.get(media.stem_role or "", "Stem").lower()
    if media.technical.get("youtube_video"):
        role = "youtube"
    suffix = archive.download_suffix(media)
    return f"{prefix}-track-{media.track_id}-{role}-v{media.version}{suffix}"


def _advice(session: Session, media, track, metrics_row, measure) -> list[dict]:
    """What to do with a master version, with its steps in Audacity (SIP-0104)."""
    if metrics_row is None or track is None:
        return []
    profile = mastering_profiles.resolve(track.mastering_profile)
    items = master_advice.advise(metrics_row.metrics, measure, profile)
    if items:
        # The file the author exports becomes the next master version.
        latest = session.scalar(
            select(func.max(TrackMedia.version)).where(
                TrackMedia.track_id == media.track_id, TrackMedia.role == "master"
            )
        )
        target = round(profile["true_peak_ceiling"] - master_advice.MARGIN_DB, 2)
        for item in items:
            item["audacity"] = audacity_steps.steps(
                item, track.title, (latest or 0) + 1, target
            )
    return items


def media_dict(session: Session, media: TrackMedia) -> dict:
    track = session.get(Track, media.track_id)
    measure = (
        loudness.payload(loudness.analysis_for(session, media))
        if media.role == "master"
        else None
    )
    metrics_row = (
        master_metrics.analysis_for(session, media) if media.role == "master" else None
    )
    profile = mastering_profiles.resolve(track.mastering_profile if track else None)
    advice = _advice(session, media, track, metrics_row, measure)
    lossless = loudness.lossless_eligibility(media) if media.role == "master" else None
    result = {
        "id": media.id,
        "role": media.role,
        "version": media.version,
        "filename": media.original_filename,
        "download_filename": media_download_name(
            media, track.title if track else "brano"
        ),
        "content_type": media.content_type,
        "size_bytes": media.size_bytes,
        "sha256": media.sha256,
        "technical": media.technical,
        "available": archive.available(media),
        "created_at": media.created_at.isoformat(),
        "source_media_id": media.source_media_id,
        "selected_master": bool(track and track.selected_master_media_id == media.id),
        "selected_cover": bool(track and track.selected_cover_media_id == media.id),
        "loudness": measure,
        # Misure tecniche sul file intero (SIP-0104).
        "metrics": master_metrics.payload(metrics_row, measure),
        # Cosa fare, calcolato dalle misure e dal profilo del brano (SIP-0104).
        "advice": advice,
        # Superamenti del tetto del profilo, per il confronto tra versioni.
        "overs": master_advice.overs(metrics_row.metrics, profile["true_peak_ceiling"])
        if metrics_row is not None and track is not None
        else None,
        "metrics_revision": metrics_row.created_at.isoformat() if metrics_row else None,
        # Pronto, con osservazioni, da correggere o con un problema (fase 7).
        "validation": master_validation.assess(
            {"lossless": lossless},
            metrics_row.metrics if metrics_row is not None else None,
            measure,
            advice,
            profile["name"],
        )
        if media.role == "master"
        else None,
        # Riferimenti per la forma d'onda del master (SIP-0079): dove il
        # guadagno previsto porterebbe il segnale oltre il tetto.
        "peak_marks": loudness.peak_marks(measure),
        # Un video gia' caricato puo' diventare il Canvas senza ricaricarlo
        # (SIP-0056): la scheda deve sapere se puo', e altrimenti perche' no.
        **_canvas_eligibility(media),
        "lossless": lossless,
        "delivery_format_ok": master_validation.delivery_format_ok(lossless)
        if lossless
        else None,
        "wav_container": wav_container.status_for(media),
        "container_remaster_eligible": media.role == "master"
        and loudness.container_remaster_eligible(media),
        "cover_delivery_ok": media.role == "cover" and d.cover_delivery_ok(media),
        "cover_issues": d.cover_delivery_issues(media) if media.role == "cover" else [],
        "photo_role": media.photo_role,
        "stem_role": media.stem_role,
        "stem_label": stems.STEM_LABELS.get(media.stem_role or "")
        if media.role == "stem"
        else None,
        "caption": media.caption,
        "focal_x": media.focal_x,
        "focal_y": media.focal_y,
        "sort_order": media.sort_order,
        # Promotional, YouTube or Canvas, with format and expiry (SIP-0099).
        "video_kind": video_kinds.describe(media),
    }
    explanation = master_explain.current(
        metrics_row.explanation if metrics_row else None,
        master_explain.input_key(result, profile),
    )
    result["explanation"] = (
        _explanation_payload(explanation, [media.version], profile)
        if explanation else None
    )
    return result


# Che cos'e' un file, detto a parole invece che col nome del ruolo.
MATERIAL_LABELS = {
    "cover": "Copertina",
    "photo": "Immagine",
    "video": "Video",
    "canvas": "Canvas",
}
MATERIAL_ROLES = ("cover", "photo", "video", "canvas")


def publish_material(session: Session, track: Track) -> dict:
    """Il materiale per pubblicare a mano (SIP-0037).

    Non chiama nessuna API e non pubblica niente: mette insieme il testo gia'
    generato, il materiale gia' in archivio e il link gia' noto, che stavano in
    tre punti diversi della scheda.

    Un testo solo, valido ovunque: fino al 2026-09-20 ce n'era uno per
    destinazione, ma erano varianti dello stesso annuncio.
    """
    draft = session.scalar(
        select(ContentDraft)
        .join(Campaign)
        .where(Campaign.track_id == track.id)
        .order_by(ContentDraft.id.desc())
        .limit(1)
    )
    # Le indicazioni date l'ultima volta: chi rigenera di solito le ritocca,
    # non le riscrive da capo.
    brief = session.scalar(
        select(Campaign.brief)
        .where(Campaign.track_id == track.id, Campaign.brief.isnot(None))
        .order_by(Campaign.id.desc())
        .limit(1)
    )
    link = track.smartlink_url or spotify.public_url(
        track.spotify_ref_id, track.spotify_ref_type
    )
    if draft and draft.generated_by == "manual":
        text = (draft.caption or "").strip()
        has_text = bool(text)
    else:
        parts = [
            (draft.hook or "").strip() if draft else "",
            (draft.caption or "").strip() if draft else "",
            (draft.hashtags or "").strip() if draft else "",
            link or "",
        ]
        text = "\n\n".join(part for part in parts if part)
        has_text = draft is not None
    media = [
        {
            "id": row.id,
            "role": row.role,
            "label": MATERIAL_LABELS.get(row.role, row.role.title()),
            # Generated videos are named like in the Video tab (SIP-0099).
            "video_name": (video_kinds.describe(row) or {}).get("name"),
            "filename": row.original_filename,
            "width": row.technical.get("width"),
            "height": row.technical.get("height"),
            "duration": row.technical.get("duration"),
        }
        for row in session.scalars(
            select(TrackMedia)
            .where(
                TrackMedia.track_id == track.id,
                TrackMedia.role.in_(MATERIAL_ROLES),
                TrackMedia.deleted_at.is_(None),
            )
            .order_by(TrackMedia.id.desc())
        )
        if archive.available(row)
    ]
    return {
        "has_text": has_text,
        "text": text,
        "brief": brief or "",
        "link": link or "",
        "media": media,
    }


def _mp3_review(session: Session, selected, releases) -> dict | None:
    """La revisione non deve poter far cadere la scheda.

    Se il master selezionato e' sparito sotto i piedi, il comando semplicemente
    non compare: il resto del dossier resta leggibile.
    """
    if selected is None:
        return None
    try:
        return mp3_export.review(session, selected, releases[0] if releases else None)
    except mp3_export.Mp3ExportError:
        return None


def _deposit_check(track: Track) -> dict:
    """Segnalazioni sul deposito: si mostrano, non bloccano (SIP-0038).

    Durante la compilazione i totali sono quasi sempre parziali, e l'ente resta
    la fonte di verita': un dato strano va detto, non rifiutato.
    """
    catalog = d.Catalog(**track.catalog)
    totals = {}
    for kind in ("dem", "drm"):
        declared = [
            getattr(credit, f"{kind}_share")
            for credit in catalog.credits
            if getattr(credit, f"{kind}_share") is not None
        ]
        totals[kind] = round(sum(declared), 1) if declared else None
    return {
        "complete": catalog.deposit.complete,
        "dates_out_of_order": catalog.deposit.dates_out_of_order,
        "dem_total": totals["dem"],
        "drm_total": totals["drm"],
    }


def _latest_midi_jobs(session: Session, track_id: int) -> dict[int, GenerationJob]:
    latest: dict[int, GenerationJob] = {}
    for job in session.scalars(
        select(GenerationJob)
        .join(Campaign)
        .where(Campaign.track_id == track_id, GenerationJob.kind == "stem_midi")
        .order_by(GenerationJob.id.desc())
    ):
        if job.source_media_id is not None:
            latest.setdefault(job.source_media_id, job)
    return latest


def _stem_runs(session: Session, track_id: int, media: list[dict]) -> list[dict]:
    media_by_id = {row["id"]: row for row in media}
    stem_runs = []
    grouped_ids: set[int] = set()
    for job in session.scalars(
        select(GenerationJob)
        .join(Campaign)
        .where(
            Campaign.track_id == track_id,
            GenerationJob.kind == "stems",
            GenerationJob.state == "succeeded",
        )
        .order_by(GenerationJob.id.desc())
    ):
        outputs = [
            media_by_id[mid]
            for mid in (job.payload.get("output_media_ids") or {}).values()
            if mid in media_by_id and media_by_id[mid]["available"]
        ]
        if not outputs:
            continue
        grouped_ids.update(m["id"] for m in outputs)
        run_source = media_by_id.get(job.source_media_id)
        quality = job.payload.get("quality", "standard")
        stem_runs.append(
            {
                "id": job.id,
                "source_media_id": job.source_media_id,
                "created_at": job.created_at.isoformat() if job.created_at else None,
                "quality": quality,
                "backing_compatible": job.payload.get("amplitude_contract")
                == "source-scale-v1",
                "label": f"Separazione #{job.id} · "
                f"{'Accurata' if quality == 'accurate' else 'Standard'} · "
                f"master v{run_source['version'] if run_source else '?'} · "
                f"{job.created_at.strftime('%d/%m/%Y %H:%M')}",
                "media": outputs,
            }
        )
    # Keep unassociated legacy files without mixing repeated instruments.
    legacy: list[dict] = []
    for m in media:
        if m["role"] != "stem" or not m["available"] or m["id"] in grouped_ids:
            continue
        if legacy and (
            m["source_media_id"] != legacy[0]["source_media_id"]
            or any(row["stem_role"] == m["stem_role"] for row in legacy)
        ):
            stem_runs.append(
                {
                    "id": -legacy[0]["id"],
                    "label": "Separazione precedente",
                    "media": legacy,
                }
            )
            legacy = []
        legacy.append(m)
    if legacy:
        stem_runs.append(
            {"id": -legacy[0]["id"], "label": "Separazione precedente", "media": legacy}
        )
    return stem_runs


def detail(session: Session, track: Track, user_id: int) -> dict:
    media_rows = list(
        session.scalars(
            select(TrackMedia)
            .where(TrackMedia.track_id == track.id)
            .order_by(TrackMedia.id.desc())
        )
    )
    media = [media_dict(session, row) for row in media_rows]
    media_by_id = {row["id"]: row for row in media}
    stem_runs = _stem_runs(session, track.id, media)
    versions_by_id = {row.id: row.version for row in media_rows}
    derivation_kind = {
        j.output_media_id: j.kind
        for j in session.scalars(
            select(GenerationJob).where(
                GenerationJob.output_media_id.in_([row.id for row in media_rows]),
                GenerationJob.kind.in_(
                    ("normalize", "remaster_24bit", "mastering", "eq_master")
                ),
            )
        )
    }
    # Origine di ogni versione: chi l'ha prodotta e da quale versione nasce.
    # Senza, da v4 non si risale a "equalizzata a partire da v1" (SIP-0043).
    origin_labels = {
        "normalize": "Normalizzata",
        "remaster_24bit": "Contenitore a 24 bit",
        "mastering": "Masterizzata su riferimento",
        "eq_master": "Equalizzata e normalizzata",
    }
    for row in media:
        kind = derivation_kind.get(row["id"])
        source_id = row.get("source_media_id")
        source_version = versions_by_id.get(source_id) if source_id else None
        row["origin"] = (
            {
                "kind": kind,
                "label": origin_labels.get(kind, "Prodotta dalla piattaforma"),
                "source_version": source_version,
            }
            if kind
            else None
        )

    # Solo le versioni "foglia" (nessuna derivazione successiva ancora
    # disponibile) o quella attiva: v1->v3 (normalizzata) poi v3->v4
    # (equalizzata) mostrava due confronti pieni con v3 sia "originale" sia
    # "normalizzata" — confuso, segnalato dall'autore su un caso reale
    # (SIP-0029). Un candidato appena creato e non ancora scelto resta
    # comunque foglia finche' nulla viene derivato da lui: il confronto
    # per deciderlo prima di attivarlo (lo scopo originale di SIP-0024)
    # resta intatto.
    superseded_ids = {
        m.source_media_id
        for m in media_rows
        if m.role == "master" and m.source_media_id and archive.available(m)
    }
    comparisons = []
    for normalized in media_rows:
        if (
            normalized.id in superseded_ids
            and normalized.id != track.selected_master_media_id
        ):
            continue
        source = (
            session.get(TrackMedia, normalized.source_media_id)
            if normalized.source_media_id
            else None
        )
        if (
            normalized.role == "master"
            and archive.available(normalized)
            and source is not None
            and source.track_id == track.id
            and source.role == "master"
            and archive.available(source)
        ):
            comparisons.append(
                {
                    "source": media_by_id[source.id],
                    "normalized": media_by_id[normalized.id],
                    "kind": derivation_kind.get(normalized.id, "normalize"),
                }
            )

    available_masters = [
        row for row in media_rows if row.role == "master" and archive.available(row)
    ]
    masters_by_id = {row.id: row for row in available_masters}

    def original_of(row: TrackMedia) -> TrackMedia:
        seen = {row.id}
        while row.source_media_id in masters_by_id and row.source_media_id not in seen:
            seen.add(row.source_media_id)
            row = masters_by_id[row.source_media_id]
        return row

    selected = (
        masters_by_id.get(track.selected_master_media_id)
        if track.selected_master_media_id is not None
        else None
    )
    anchor = selected or (available_masters[0] if available_masters else None)
    original = original_of(anchor) if anchor else None
    derived = (
        [
            row
            for row in available_masters
            if original_of(row).id == original.id and row.id != original.id
        ]
        if original
        else []
    )
    mastered = None
    if original is not None:
        if selected is not None and selected.id != original.id:
            mastered = selected
        elif derived:
            mastered = derived[0]
    audio_studio = (
        {
            "original": media_by_id[original.id],
            "mastered": media_by_id[mastered.id] if mastered else None,
            "mastered_kind": derivation_kind.get(mastered.id, "mastering")
            if mastered
            else None,
        }
        if original
        else None
    )
    releases = list(
        session.scalars(
            select(Release)
            .join(ReleaseTrack)
            .where(ReleaseTrack.track_id == track.id)
            .order_by(Release.id)
        )
    )
    # The technical state of the active master joins the delivery checklist.
    active_validation = media_by_id[selected.id]["validation"] if selected else None
    release_items: list[dict[str, Any]] = [
        {
            "id": release.id,
            "title": release.title,
            "kind": release.kind,
            "state": release.state,
            "source": release.state_source,
            "data": release.data,
            "validation": validation,
            # The same missing items, grouped by where they are fixed (SIP-0102).
            "checks": delivery_checks.rows(validation, checks, active_validation),
        }
        for release in releases
        for validation, checks in (d.snapshot_with_checks(session, release),)
    ]
    catalog_state = d.Catalog(**track.catalog)
    image_rows = image_channels.rows(media, catalog_state.canvas_skip_reason)
    publish_kit = publish_material(session, track)
    brano_ready = all(
        (
            track.title,
            catalog_state.artist,
            catalog_state.language,
            catalog_state.instrumental is not None,
            catalog_state.has_featured is not None,
            catalog_state.artist_profile_existing is not None,
        )
    )
    if catalog_state.has_featured and not catalog_state.featured:
        brano_ready = False
    if catalog_state.artist_profile_existing and not (
        catalog_state.spotify_artist_url or catalog_state.apple_artist_url
    ):
        brano_ready = False
    credits_ready = (
        catalog_state.composition_type is not None
        and catalog_state.rights_confirmed
        and any(c.role in ("songwriter", "composer") for c in catalog_state.credits)
    )
    if catalog_state.composition_type == "cover":
        credits_ready = credits_ready and all(
            (
                catalog_state.cover_original_artist,
                catalog_state.cover_original_title,
                catalog_state.cover_license_confirmed,
            )
        )

    def tab_state(ready: bool, optional: bool = False) -> dict[str, str]:
        """Due soli stati, entrambi veri e mutevoli (SIP-0026).

        "Facoltativo" era un'etichetta fissa, non uno stato: non cambiava mai e
        diceva all'autore di poter saltare tab da cui nascono copertina e
        Canvas. Le tab che non concorrono alla consegna non mostrano stato.
        """
        if optional:
            return {"code": "none", "label": ""}
        return {
            "code": "ready" if ready else "todo",
            "label": "Pronto" if ready else "Da completare",
        }

    # La raccolta immagini non e' un di piu': la copertina nasce da li'. Il
    # Canvas segue il criterio gia' usato per la consegna a Spotify — o c'e',
    # o e' dichiarato il motivo per saltarlo.
    photos_ready = any(row["role"] == "photo" and row["available"] for row in media)
    canvas_ready = any(
        row["role"] == "canvas" and row["available"] for row in media
    ) or bool(catalog_state.canvas_skip_reason)

    documents = documents_for(session, track.id)
    scores = scores_for(session, track.id)
    singles = [release for release in releases if release.kind == "single"]
    codes_release = (singles or releases)[-1] if releases else None
    codes_missing = tl.missing_codes(
        session, track, codes_release.id if codes_release else None
    )
    promotion_ready = tl._promotion_ready(session, track.id)
    tab_status = {
        "dati": tab_state(brano_ready),
        "crediti": tab_state(credits_ready),
        "file": tab_state(original is not None),
        "copertina": tab_state(
            any(row["selected_cover"] and row["available"] for row in media)
        ),
        "release": tab_state(
            bool(release_items)
            and all(item["validation"]["delivery_ready"] for item in release_items)
        ),
        "foto": tab_state(photos_ready),
        "video": tab_state(canvas_ready),
        "depositi": tab_state(catalog_state.deposit.complete),
        # Il tab unito vale quanto la sua parte meno avanzata (SIP-0046): le
        # sezioni dichiarano il proprio stato per dire quale delle due manca.
        "diritti": tab_state(credits_ready and catalog_state.deposit.complete),
        "documentazione": tab_state(bool(documents and scores)),
        "identificativi": tab_state(not codes_missing),
        "promozione": tab_state(promotion_ready),
    }
    job_rows = [
        g.job_payload(j)
        for j in session.scalars(
            select(GenerationJob)
            .join(Campaign)
            .where(
                Campaign.track_id == track.id,
                GenerationJob.kind.in_(
                    (
                        "loudness",
                        "normalize",
                        "remaster_24bit",
                        "mastering",
                        "cover_adapt",
                        "canvas_adapt",
                        "stems",
                        "eq_master",
                        "mp3_export",
                        "keyboard_export",
                        "stem_midi",
                        "stem_backing",
                        "promo_video",
                        "youtube_video",
                        "music_analysis",
                        # Il testo si scrive dalla scheda (SIP-0037): senza
                        # questo la pagina non sapeva di avere una
                        # lavorazione in corso e non si aggiornava mai.
                        "copy",
                    )
                ),
            )
            .order_by(GenerationJob.id.desc())
            .limit(20)
        )
    ]
    latest_promo_job = session.scalar(
        select(GenerationJob)
        .join(Campaign)
        .where(Campaign.track_id == track.id, GenerationJob.kind == "promo_video")
        .order_by(GenerationJob.id.desc())
        .limit(1)
    )
    latest_youtube_job = session.scalar(
        select(GenerationJob)
        .join(Campaign)
        .where(Campaign.track_id == track.id, GenerationJob.kind == "youtube_video")
        .order_by(GenerationJob.id.desc())
        .limit(1)
    )
    return {
        "youtube_settings": {
            key: latest_youtube_job.payload[key]
            for key in (
                "image_id",
                "background_image_id",
                "canvas_id",
                "canvas_only",
                "sequence",
                "final_image_id",
                "color",
                "show_title",
                "title",
                "background_blur",
            )
            if key in latest_youtube_job.payload
        }
        if latest_youtube_job
        else {},
        "track": {
            "id": track.id,
            "title": track.title,
            "catalog": track.catalog,
            "catalog_revision": track.catalog_revision,
            "artist_profile_id": track.artist_profile_id,
            "selected_master_media_id": track.selected_master_media_id,
        },
        "media": media,
        "stem_runs": stem_runs,
        "midi_enabled": get_settings().sp_midi_enabled,
        # The plain-words explanation needs the LLM (SIP-0104 phase 8).
        "llm_enabled": get_settings().sp_llm_enabled,
        "midi_ttl_hours": get_settings().sp_midi_ttl_hours,
        "midi_jobs": {
            mid: stem_midi.result_payload(session, job)
            for mid, job in _latest_midi_jobs(session, track.id).items()
        },
        "promo_videos": [
            row
            for row in media
            if row["available"]
            and row["role"] == "video"
            and row["technical"].get("promo_video")
        ],
        "youtube_videos": [
            row
            for row in media
            if row["available"]
            and row["role"] == "video"
            and row["technical"].get("youtube_video")
        ],
        "promo_background_blur": (
            latest_promo_job.payload if latest_promo_job else {}
        ).get("background_blur", 28),
        "promo_title": (
            latest_promo_job.payload["overlay_title"]
            if latest_promo_job and "overlay_title" in latest_promo_job.payload
            else track.title[:100]
        ),
        "promo_cta_text": str(
            (latest_promo_job.payload if latest_promo_job else {}).get(
                "cta_text", "LISTEN TO SPOTIFY"
            )
        ),
        "photos": [
            media_dict(session, m)
            for m in archive.photos_for(session, track.id)
            if m.technical.get("ai_review_status") != "pending"
        ],
        "audio_comparisons": comparisons,
        "audio_studio": audio_studio,
        # Stato della catena carica -> analizza -> masterizza (SIP-0078): le
        # prime tre sezioni dell'audio sono una sequenza, non alternative.
        "audio_chain": audio_chain.state(media, job_rows, loudness.profile()),
        "releases": release_items,
        "tab_status": tab_status,
        "field_matrix": d.FIELD_MATRIX,
        "identifiers": [
            identifier_dict(i)
            for i in session.scalars(
                select(CatalogIdentifier).where(
                    (CatalogIdentifier.track_id == track.id)
                    | CatalogIdentifier.release_id.in_([r.id for r in releases])
                )
            )
        ],
        # I codici tutti insieme, come tabella di valori (SIP-0058).
        "codes": codes_for(session, track, release_items),
        "jobs": job_rows,
        # What a post needs before publishing it by hand (SIP-0103).
        "promo_checks": promo_checks.rows(publish_kit, media, image_rows),
        # Which master each material came from, and if it is still active
        # (SIP-0098).
        "master_origins": derivative_origin.masters(media),
        # Mastering reference chosen for the track, and the ones to pick from
        # (SIP-0104).
        "mastering_profile": mastering_profiles.resolve(track.mastering_profile),
        "mastering_profiles": mastering_profiles.choices(),
        # A failed job says so in its own section (SIP-0097).
        "failures": {
            "analysis": g.last_failure(job_rows, ("loudness",)),
            "master": g.last_failure(job_rows, audio_chain.PRODUCING_KINDS),
            "stems": g.last_failure(job_rows, ("stems",)),
            "youtube": g.last_failure(job_rows, ("youtube_video",)),
        },
        "capacity": archive.capacity(session),
        # La copia MP3 si genera dal master selezionato per la consegna, non da
        # una versione qualsiasi: senza selezione il comando non compare.
        "mp3_review": _mp3_review(session, selected, releases),
        "keyboard_review": {
            "media_id": selected.id,
            "version": selected.version,
            "ttl_hours": get_settings().sp_mp3_export_ttl_hours,
        }
        if selected and archive.available(selected)
        else None,
        "publish_material": publish_kit,
        "documents": documents,
        "scores": scores,
        "deposit_check": _deposit_check(track),
        "loudness_profile": loudness.profile(),
        "music_style": {
            "analysis": track.music_style_analysis,
            "prompt": track.music_style_prompt or "",
            "lyrics": track.music_style_lyrics
            or (track.music_style_analysis or {}).get("lyrics_prompt", ""),
            "generated_at": (
                track.music_style_generated_at.isoformat()
                if track.music_style_generated_at
                else None
            ),
            "modified": track.music_style_modified_by is not None,
            "enabled": music_analysis.enabled(),
        },
        "mastering_enabled": mastering.enabled(),
        "mastering_reference_max_mb": get_settings().sp_mastering_reference_max_mb,
        "stems_enabled": stems.enabled(),
        "eq_mastering_enabled": eq_mastering.enabled(),
        "eq_bands": [
            {"key": key, "label": label, "frequency": freq, "kind": kind}
            for key, label, freq, kind in eq_mastering.BANDS
        ],
        "artist_profiles": artist_profiles.list_all(session),
        # Gli elenchi dei soggetti, per i campi che li nominano (SIP-0059).
        "parties": {
            role: business_parties.names_for(session, role)
            for role in business_parties.ROLES
        },
        "eq_presets": eq_mastering.presets_for(session, user_id)
        if eq_mastering.enabled()
        else [],
        # Le playlist servono al comando che aggiunge il brano (SIP-0052).
        "collections": track_collections.list_all(session),
    }


@router.get("/brani/{track_id}", response_class=HTMLResponse)
def dossier(
    track_id: int,
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    track = get(session, Track, track_id)
    info = detail(session, track, user.id)
    # Due versioni a confronto, scelte dalla pagina (SIP-0104 fase 6).
    info["version_compare"] = version_compare.build(
        [row for row in info["media"] if row["role"] == "master"],
        info.get("audio_studio"),
        request.query_params.get("compare_a"),
        request.query_params.get("compare_b"),
    )
    if info["version_compare"] is not None:
        info["version_compare"]["explanation"] = _stored_comparison(
            track, info["version_compare"],
        )
    release_by_id = {row["id"]: row for row in info["releases"]}
    requested_release_id = request.query_params.get("release_id", "")
    try:
        requested_release = release_by_id.get(int(requested_release_id))
    except ValueError:
        requested_release = None
    # Una traccia puo' vivere sia come singolo sia dentro un album. La scheda
    # lavora su una release alla volta: mischiare le checklist faceva apparire
    # come errori del singolo i dati mancanti degli altri brani dell'album.
    active_release = requested_release
    if active_release is None:
        singles = [row for row in info["releases"] if row["kind"] == "single"]
        candidates = singles or info["releases"]
        active_release = max(candidates, key=lambda row: row["id"], default=None)
    focused_releases = [active_release] if active_release else []
    if active_release:
        info["codes"] = codes_for(session, track, focused_releases)
    legacy_artwork_info = None
    if track.artwork_path and Path(track.artwork_path).is_file():
        try:
            legacy_mime, legacy_tech = archive.inspect(Path(track.artwork_path), "cover")
            legacy_artwork_info = {
                "width": legacy_tech.get("width"),
                "height": legacy_tech.get("height"),
                "content_type": legacy_mime,
                "ok": (
                    legacy_mime in d.COVER_DELIVERY_FORMATS
                    and legacy_tech.get("width") == legacy_tech.get("height")
                    and legacy_tech.get("width", 0) >= 1000
                ),
            }
        except archive.ArchiveError:
            legacy_artwork_info = None
    packages = list(
        session.scalars(
            select(DistributionPackage)
            .where(
                DistributionPackage.release_id.in_(
                    [r["id"] for r in focused_releases] or [0]
                )
            )
            .order_by(DistributionPackage.id.desc())
        )
    )
    prepared_release_ids = {
        package.release_id
        for package in packages
        if any(
            r["id"] == package.release_id and g.digest(r["validation"]) == package.digest
            for r in focused_releases
        )
    }
    approved_release_ids = {
        package.release_id for package in packages if package.approved_at is not None
    }
    if active_release:
        ready = active_release["id"] in approved_release_ids
        info["tab_status"]["release"] = {
            "code": "ready" if ready else "todo",
            "label": "Pronto" if ready else "Da completare",
        }
    codes_missing = tl.missing_codes(
        session, track, active_release["id"] if active_release else None
    )
    info["tab_status"]["identificativi"] = {
        "code": "todo" if codes_missing else "ready",
        "label": "Da completare" if codes_missing else "Pronto",
    }
    checklist = [
        {
            "tab": tab,
            "label": label,
            "ready": info["tab_status"][tab]["code"] == "ready",
            "optional": optional,
        }
        for tab, label, optional in (
            ("dati", "Dati del brano", False),
            ("foto", "Immagini", False),
            ("copertina", "Copertina", False),
            ("file", "Audio", False),
            ("video", "Canvas o motivo per non caricarlo", False),
            ("diritti", "Crediti, diritti e deposito", False),
            ("documentazione", "Almeno un documento e una partitura", True),
            ("release", "Pacchetto approvato", False),
            ("identificativi", "Codici e link", False),
            ("promozione", "Testo o video promozionale preparato", False),
        )
    ]
    # The Audio tab shows the verdict, independently of workflow completion.
    active = next(
        (row for row in info["media"] if row["selected_master"] and row["available"]),
        None,
    )
    if active:
        verdict = active["validation"]
        info["tab_status"]["file"] = {
            "code": "ready" if verdict and verdict["validated"] else "todo",
            "label": translate(verdict["label"] if verdict else "Awaiting measurement"),
        }
    elif info["audio_studio"]:
        info["tab_status"]["file"] = {
            "code": "todo",
            "label": translate("No active master"),
        }
    checklist.append(
        {
            "tab": "release",
            "label": "Release pubblicata",
            "ready": bool(active_release and active_release["state"] == "published"),
            "optional": False,
        }
    )
    conclusion = {
        "checks": checklist,
        "codes_missing": codes_missing,
        "pending": any(not item["ready"] and not item["optional"] for item in checklist),
        "busy": any(tl.active_jobs(session, track.id).values()),
    }
    return templates.TemplateResponse(
        request=request,
        name="track.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "track": track,
            "track_row": tl.row_info(session, track),
            # The hero player streams the light copy, or the copy saved on the
            # phone; the master itself plays only in the Audio section.
            "listen": track_collections.track_payload(session, track),
            # Previous and next on the lock screen move along the list.
            "listen_queue": [
                item
                for item in (
                    track_collections.track_payload(session, row)
                    for row in tl.queue_around(session, track)
                )
                if item["audio_url"]
            ],
            "status_labels": tl.STATUS_LABELS,
            "conclusion": conclusion,
            "info": info,
            "focused_releases": focused_releases,
            "active_release_id": active_release["id"] if active_release else None,
            "approved_release_ids": approved_release_ids,
            "prepared_release_ids": prepared_release_ids,
            "catalog": d.Catalog(**track.catalog).model_dump(mode="json"),
            "packages": packages,
            "all_tracks": list(session.scalars(select(Track).order_by(Track.title))),
            "backup_notice": get_settings().sp_track_archive_backup_notice,
            "legacy_albums": legacy_album_candidates(session),
            "legacy_sources": list(
                session.scalars(
                    select(Asset).where(
                        Asset.track_id == track.id, Asset.kind == AssetKind.SOURCE
                    )
                )
            ),
            "legacy_artwork": track.artwork_path,
            "legacy_artwork_info": legacy_artwork_info,
            "spotify_url": spotify.public_url(
                track.spotify_ref_id, track.spotify_ref_type
            ),
        },
    )


def _menu_playlists(session: Session) -> list[dict]:
    """Le playlist del menu a sinistra, uguale su ogni pagina (SIP-0090)."""
    return track_collections.list_all(session)


@router.get("/artisti", response_class=HTMLResponse)
def artist_profiles_page(
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """L'elenco e' un elenco (SIP-0053): i moduli stanno nelle loro pagine."""
    return templates.TemplateResponse(
        request=request,
        name="artists.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "menu_playlists": _menu_playlists(session),
            "profiles": artist_profiles.list_all(session),
            "platforms": artist_profiles.PLATFORMS,
        },
    )


@router.get("/raccolte/nuova", response_class=HTMLResponse)
def collection_new(
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Chiede il nome e basta: una raccolta nasce vuota (SIP-0057)."""
    return templates.TemplateResponse(
        request=request,
        name="collection_form.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "menu_playlists": _menu_playlists(session),
        },
    )


@router.get("/artisti/nuovo", response_class=HTMLResponse)
def artist_profile_new(
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    return templates.TemplateResponse(
        request=request,
        name="artist_form.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "menu_playlists": _menu_playlists(session),
            "profile": None,
            "platforms": artist_profiles.PLATFORMS,
        },
    )


@router.get("/artisti/{profile_id}", response_class=HTMLResponse)
def artist_profile_page(
    profile_id: int,
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """La scheda di un profilo: si legge, e si modifica quando lo si chiede."""
    profile = session.get(ArtistProfile, profile_id)
    if profile is None:
        raise HTTPException(404, "Profilo inesistente.")
    data = artist_profiles.payload(profile)
    data["track_count"] = session.scalar(
        select(func.count(Track.id)).where(Track.artist_profile_id == profile.id)
    )
    return templates.TemplateResponse(
        request=request,
        name="artist_detail.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "menu_playlists": _menu_playlists(session),
            "profile": data,
            "platforms": artist_profiles.PLATFORMS,
        },
    )


@router.get("/raccolte", response_class=HTMLResponse)
def collections_page(
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    tracks = list(session.scalars(select(Track).order_by(Track.title, Track.id)))
    collections = [
        track_collections.payload(session, collection)
        for collection in session.scalars(
            select(TrackCollection).order_by(TrackCollection.updated_at.desc())
        )
    ]
    covers = []
    for cover in session.scalars(
        select(TrackMedia)
        .where(TrackMedia.role == "cover", TrackMedia.deleted_at.is_(None))
        .order_by(TrackMedia.track_id, TrackMedia.version.desc())
    ):
        if archive.available(cover):
            track = session.get(Track, cover.track_id)
            covers.append(
                {
                    "id": cover.id,
                    "track_id": cover.track_id,
                    "label": f"{track.title if track else 'Brano'} · v{cover.version}",
                }
            )
    return templates.TemplateResponse(
        request=request,
        name="collections.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "menu_playlists": _menu_playlists(session),
            "tracks": [
                track_collections.track_payload(session, track) for track in tracks
            ],
            "collections": collections,
            "covers": covers,
        },
    )


@router.get("/raccolte/{collection_id}/modifica", response_class=HTMLResponse)
def collection_edit_page(
    collection_id: int,
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Renaming, ordering and deleting live here, away from listening."""
    collection = session.get(TrackCollection, collection_id)
    if collection is None:
        raise HTTPException(404, "Playlist inesistente.")
    return templates.TemplateResponse(
        request=request,
        name="collection_edit.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "menu_playlists": _menu_playlists(session),
            "collection": track_collections.payload(session, collection),
        },
    )


@router.get("/api/catalog/tracks/{track_id}")
def track_detail(
    track_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    return detail(session, get(session, Track, track_id), user.id)


class CatalogIn(d.Catalog):
    # Concorrenza ottimistica (SIP-0026): il client dichiara la revisione su
    # cui ha basato le modifiche; un'altra scheda/sessione puo' averla gia'
    # avanzata nel frattempo.
    expected_revision: int = Field(ge=0)


def _check_catalog_revision(track: Track, expected_revision: int) -> None:
    if track.catalog_revision != expected_revision:
        raise HTTPException(
            409,
            "Il brano e' stato modificato altrove nel frattempo. "
            "Ricarica la pagina e riapplica le modifiche.",
        )


def _apply_catalog_update(
    session: Session,
    track_id: int,
    expected_revision: int,
    fields: dict,
    *,
    merge: bool,
    track_fields: dict | None = None,
) -> dict:
    g.vault_lock(session)
    track = get(session, Track, track_id)
    _check_catalog_revision(track, expected_revision)
    changing_profile = track_fields and "artist_profile_id" in track_fields
    if track.artist_profile_id and "artist" in fields and not changing_profile:
        profile = session.get(ArtistProfile, track.artist_profile_id)
        if profile:
            fields = {**fields, **artist_profiles.catalog_fields(profile)}
    track.catalog = {**track.catalog, **fields} if merge else fields
    for key, value in (track_fields or {}).items():
        setattr(track, key, value)
    if track_fields and "title" in track_fields:
        session.add(
            AuditEvent(
                kind="track.updated", subject=f"track:{track_id}", detail=track.title
            )
        )
    track.catalog_revision += 1
    session.add(AuditEvent(kind="catalog.updated", subject=f"track:{track_id}"))
    g.touch(session, track_id)
    session.commit()
    return {"ok": True, "revision": track.catalog_revision}


@router.put("/api/catalog/tracks/{track_id}", dependencies=[Depends(require_csrf)])
def update_catalog(
    track_id: int, payload: CatalogIn, session: Session = Depends(get_session)
):
    return _apply_catalog_update(
        session,
        track_id,
        payload.expected_revision,
        payload.model_dump(mode="json", exclude={"expected_revision"}),
        merge=False,
    )


class CompositionIn(d.Input):
    composition_type: Literal["original", "cover"] | None = None
    cover_original_artist: str = Field(default="", max_length=255)
    cover_original_title: str = Field(default="", max_length=255)
    cover_license_confirmed: bool = False


class BranoIn(CompositionIn):
    """Sottoinsieme del catalogo di competenza del tab Brano (SIP-0026):

    campi assenti da questo modello non vengono toccati, a differenza del
    PUT completo sopra che sostituisce l'intero catalogo.
    """

    title: str | None = Field(default=None, min_length=1, max_length=255)
    artist: str = Field(default="", max_length=255)
    artist_profile_id: int | None = Field(default=None, ge=1)
    featured: str = Field(default="", max_length=1000)
    version: str = Field(default="", max_length=255)
    language: str = Field(default="", max_length=100)
    explicit: bool | None = None
    instrumental: bool | None = None
    has_featured: bool | None = None
    previously_released: bool | None = None
    original_release_date: date | None = None
    artist_profile_existing: bool | None = None
    spotify_artist_url: str = Field(default="", max_length=512)
    apple_artist_url: str = Field(default="", max_length=512)
    expected_revision: int = Field(ge=0)


@router.put("/api/catalog/tracks/{track_id}/brano", dependencies=[Depends(require_csrf)])
def update_brano(
    track_id: int, payload: BranoIn, session: Session = Depends(get_session)
):
    values = payload.model_dump(mode="json", exclude={"expected_revision"})
    updates = {key: values[key] for key in payload.model_fields_set if key in values}
    track_fields: dict = {}
    if updates.pop("title", None) is not None:
        track_fields["title"] = payload.title
    if "artist_profile_id" in payload.model_fields_set:
        profile = (
            get(session, ArtistProfile, payload.artist_profile_id)
            if payload.artist_profile_id is not None
            else None
        )
        updates.pop("artist_profile_id", None)
        updates.update(artist_profiles.catalog_fields(profile))
        track_fields["artist_profile_id"] = profile.id if profile else None
    return _apply_catalog_update(
        session,
        track_id,
        payload.expected_revision,
        updates,
        merge=True,
        track_fields=track_fields,
    )


class ArtistProfileIn(d.Input):
    name: str = Field(min_length=1, max_length=255)
    existing_on_stores: bool | None = None
    links: dict[str, str] = Field(
        default_factory=dict, max_length=len(artist_profiles.PLATFORMS)
    )
    notes: str = Field(default="", max_length=1000)


class BusinessPartyIn(d.Input):
    name: str = Field(min_length=1, max_length=255)
    roles: list[Literal["label", "distributor", "collecting"]] = Field(
        default_factory=list
    )
    website: str = Field(default="", max_length=512)
    notes: str = Field(default="", max_length=1000)


ROLE_PATHS = {"etichette": "label", "distributori": "distributor", "enti": "collecting"}
ROLE_TITLES = {
    "label": ("Etichette", "Chi pubblica il brano."),
    "distributor": ("Distributori", "Chi lo porta sugli store."),
    "collecting": ("Enti di deposito", "Chi riconosce e incassa i diritti."),
}


@router.get("/anagrafiche/{kind}", response_class=HTMLResponse)
def business_parties_page(
    kind: str,
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Tre elenchi, un dato solo: un soggetto puo' avere piu' ruoli (SIP-0059)."""
    role = ROLE_PATHS.get(kind)
    if role is None:
        raise HTTPException(404, "Anagrafica inesistente.")
    title, subtitle = ROLE_TITLES[role]
    return templates.TemplateResponse(
        request=request,
        name="parties.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "menu_playlists": _menu_playlists(session),
            "kind": kind,
            "role": role,
            "title": title,
            "subtitle": subtitle,
            "parties": business_parties.list_all(session, role),
            "roles": business_parties.ROLES,
        },
    )


@router.get("/anagrafiche/{kind}/nuovo", response_class=HTMLResponse)
def business_party_new(
    kind: str,
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    role = ROLE_PATHS.get(kind)
    if role is None:
        raise HTTPException(404, "Anagrafica inesistente.")
    return templates.TemplateResponse(
        request=request,
        name="party_form.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "menu_playlists": _menu_playlists(session),
            "kind": kind,
            "role": role,
            "title": ROLE_TITLES[role][0],
            "party": None,
            "roles": business_parties.ROLES,
        },
    )


@router.get("/anagrafiche/{kind}/{party_id}", response_class=HTMLResponse)
def business_party_page(
    kind: str,
    party_id: int,
    request: Request,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    role = ROLE_PATHS.get(kind)
    if role is None:
        raise HTTPException(404, "Anagrafica inesistente.")
    party = session.get(BusinessParty, party_id)
    if party is None:
        raise HTTPException(404, "Soggetto inesistente.")
    data = business_parties.payload(party)
    data["usage"] = business_parties.usage(session, party)
    return templates.TemplateResponse(
        request=request,
        name="party_detail.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "menu_playlists": _menu_playlists(session),
            "kind": kind,
            "role": role,
            "title": ROLE_TITLES[role][0],
            "party": data,
            "roles": business_parties.ROLES,
        },
    )


@router.post("/api/catalog/parties", dependencies=[Depends(require_csrf)])
def create_business_party(
    payload: BusinessPartyIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    try:
        party = business_parties.create(session, user.id, **payload.model_dump())
    except business_parties.BusinessPartyError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return business_parties.payload(party)


@router.put("/api/catalog/parties/{party_id}", dependencies=[Depends(require_csrf)])
def update_business_party(
    party_id: int,
    payload: BusinessPartyIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    party = get(session, BusinessParty, party_id)
    try:
        business_parties.update(session, party, user.id, **payload.model_dump())
    except business_parties.BusinessPartyError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return business_parties.payload(party)


@router.delete("/api/catalog/parties/{party_id}", dependencies=[Depends(require_csrf)])
def delete_business_party(
    party_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    party = get(session, BusinessParty, party_id)
    try:
        business_parties.delete(session, party, user.id)
    except business_parties.BusinessPartyError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return {"ok": True}


@router.post("/api/catalog/artists", dependencies=[Depends(require_csrf)])
def create_artist_profile(
    payload: ArtistProfileIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    try:
        profile = artist_profiles.save(
            session, ArtistProfile(), **payload.model_dump(), user_id=user.id
        )
    except artist_profiles.ArtistProfileError as exc:
        raise HTTPException(409, str(exc)) from exc
    return artist_profiles.payload(profile)


@router.put("/api/catalog/artists/{profile_id}", dependencies=[Depends(require_csrf)])
def update_artist_profile(
    profile_id: int,
    payload: ArtistProfileIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    try:
        profile = artist_profiles.save(
            session,
            get(session, ArtistProfile, profile_id),
            **payload.model_dump(),
            user_id=user.id,
        )
    except artist_profiles.ArtistProfileError as exc:
        raise HTTPException(409, str(exc)) from exc
    return artist_profiles.payload(profile)


@router.delete("/api/catalog/artists/{profile_id}", dependencies=[Depends(require_csrf)])
def delete_artist_profile(
    profile_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    try:
        artist_profiles.delete(session, get(session, ArtistProfile, profile_id), user.id)
    except artist_profiles.ArtistProfileError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


class CreditiIn(CompositionIn):
    """Sottoinsieme del catalogo di competenza del tab Crediti e diritti."""

    deposit: d.Deposit | None = None
    credits: list[d.Credit] = Field(default_factory=list, max_length=100)
    rights_confirmed: bool = False
    recording_owner: str = Field(default="", max_length=255)
    related_rights: str = Field(default="", max_length=2000)
    publisher: str = Field(default="", max_length=255)
    label: str = Field(default="", max_length=255)
    available_versions: str = Field(default="", max_length=2000)
    master_location_notes: str = Field(default="", max_length=2000)
    canvas_skip_reason: str = Field(default="", max_length=1000)
    expected_revision: int = Field(ge=0)


@router.put(
    "/api/catalog/tracks/{track_id}/crediti", dependencies=[Depends(require_csrf)]
)
def update_crediti(
    track_id: int, payload: CreditiIn, session: Session = Depends(get_session)
):
    values = payload.model_dump(mode="json", exclude={"expected_revision"})
    updates = {key: values[key] for key in payload.model_fields_set if key in values}
    if payload.deposit is None:
        updates.pop("deposit", None)
    return _apply_catalog_update(
        session,
        track_id,
        payload.expected_revision,
        updates,
        merge=True,
    )


class DepositiIn(d.Input):
    """Sottoinsieme del catalogo di competenza del tab Depositi e documenti."""

    deposit: d.Deposit = Field(default_factory=d.Deposit)
    credits: list[d.Credit] = Field(default_factory=list, max_length=100)
    expected_revision: int = Field(ge=0)


@router.put(
    "/api/catalog/tracks/{track_id}/depositi", dependencies=[Depends(require_csrf)]
)
def update_depositi(
    track_id: int, payload: DepositiIn, session: Session = Depends(get_session)
):
    values = payload.model_dump(mode="json", exclude={"expected_revision"})
    updates = {key: values[key] for key in payload.model_fields_set if key in values}
    return _apply_catalog_update(
        session,
        track_id,
        payload.expected_revision,
        updates,
        merge=True,
    )


@router.post("/api/catalog/tracks/{track_id}/media", dependencies=[Depends(require_csrf)])
def upload(
    track_id: int,
    role: str = Form(...),
    file: UploadFile = File(...),
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    get(session, Track, track_id)
    if role == "document":
        # Un documento senza la sua scheda sarebbe un file orfano: passa solo
        # dalla rotta dedicata, che lo registra insieme ai suoi dati.
        raise HTTPException(409, "I documenti si caricano dal tab Depositi.")
    media = None
    try:
        media = archive.store(
            session, track_id, user.id, role, file.file, file.filename or "file"
        )
        session.commit()
    except Exception:
        if media:
            vault.destroy(media.storage_path)
        raise
    finally:
        file.file.close()
    _measure_on_upload(session, media, user.id)
    return media_dict(session, media)


def _measure_on_upload(session: Session, media: TrackMedia, user_id: int) -> None:
    """Misura il loudness senza aspettare che qualcuno lo chieda (SIP-0043).

    Un master caricato e non misurato lascia il confronto senza numeri e la
    scheda senza sapere se rispetta il profilo di consegna. L'accodamento pero'
    non puo' far fallire il caricamento: il file e' gia' salvato, e se la coda
    non accetta il lavoro resta il comando di rimisura.
    """
    if media.role != "master" or not loudness.profile():
        return
    try:
        loudness.enqueue_analysis(session, media, user_id)
        session.commit()
        kick_dispatcher()
    except Exception:
        session.rollback()
        session.add(
            AuditEvent(
                kind="master.loudness_autoqueue_failed",
                subject=f"media:{media.id}",
                detail="misura da richiedere a mano",
            )
        )
        session.commit()


class Confirm(d.Input):
    confirm: Literal[True]


class ArchiveDelete(Confirm):
    confirmation: Literal["ELIMINA"]


DOCUMENT_CATEGORIES = ("registrazione_opera", "contratto", "liberatoria", "altro")
DOCUMENT_STATES = ("in_attesa", "confermato", "scaduto")


def document_dict(document: RightsDocument, media: TrackMedia | None) -> dict:
    return {
        "id": document.id,
        "title": document.title,
        "category": document.category,
        "state": document.state,
        "document_date": (
            document.document_date.isoformat() if document.document_date else None
        ),
        "media_id": document.media_id if media and archive.available(media) else None,
        "filename": media.original_filename if media else None,
        "content_type": media.content_type if media else None,
        "size_bytes": media.size_bytes if media else None,
        "created_at": document.created_at.isoformat() if document.created_at else None,
    }


def documents_for(session: Session, track_id: int) -> list[dict]:
    rows = session.scalars(
        select(RightsDocument)
        .where(RightsDocument.track_id == track_id)
        .order_by(RightsDocument.id.desc())
    ).all()
    return [
        document_dict(
            row, session.get(TrackMedia, row.media_id) if row.media_id else None
        )
        for row in rows
    ]


SCORE_LABELS = {
    "pdf": "Spartito PDF",
    "midi": "MIDI",
    "musicxml": "MusicXML",
    "mxl": "MusicXML compresso",
}


def scores_for(session: Session, track_id: int) -> list[dict]:
    """Spartiti e MIDI del brano (SIP-0061)."""
    return [
        {
            "id": row.id,
            "filename": row.original_filename,
            "size_bytes": row.size_bytes,
            "format": row.technical.get("format", ""),
            "label": SCORE_LABELS.get(row.technical.get("format", ""), "File"),
            "created_at": row.created_at.isoformat(),
        }
        for row in session.scalars(
            select(TrackMedia)
            .where(
                TrackMedia.track_id == track_id,
                TrackMedia.role == "score",
                TrackMedia.deleted_at.is_(None),
            )
            .order_by(TrackMedia.id.desc())
        )
        if archive.available(row)
    ]


@router.post(
    "/api/catalog/tracks/{track_id}/partitura", dependencies=[Depends(require_csrf)]
)
def add_score(
    track_id: int,
    file: UploadFile = File(...),
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    """Conserva uno spartito o un MIDI (SIP-0061).

    Non viene suonato ne' convertito: e' materiale dell'autore, conservato
    perche' serve a lui.
    """
    get(session, Track, track_id)
    if not file.filename:
        raise HTTPException(422, "Nessun file.")
    media = archive.store(session, track_id, user.id, "score", file.file, file.filename)
    session.add(
        AuditEvent(
            kind="score.added",
            subject=f"media:{media.id}",
            detail=f"track={track_id} user={user.id}",
        )
    )
    session.commit()
    return {"ok": True, "media_id": media.id}


@router.post(
    "/api/catalog/tracks/{track_id}/documenti", dependencies=[Depends(require_csrf)]
)
def add_document(
    track_id: int,
    title: str = Form(...),
    category: str = Form(...),
    state: str = Form(...),
    document_date: str = Form(default=""),
    file: UploadFile | None = File(default=None),
    user: User = Depends(require_user),
    session: Session = Depends(get_session),
):
    """Registra un documento di prova, con o senza allegato (SIP-0038)."""
    get(session, Track, track_id)
    title = title.strip()
    if not title or len(title) > 255:
        raise HTTPException(422, "Il titolo è obbligatorio, massimo 255 caratteri.")
    if category not in DOCUMENT_CATEGORIES:
        raise HTTPException(422, "Categoria documento non valida.")
    if state not in DOCUMENT_STATES:
        raise HTTPException(422, "Stato documento non valido.")
    parsed_date = None
    if document_date.strip():
        try:
            parsed_date = date.fromisoformat(document_date.strip())
        except ValueError as exc:
            raise HTTPException(422, "Data del documento non valida.") from exc

    media = None
    try:
        if file is not None and file.filename:
            media = archive.store(
                session,
                track_id,
                user.id,
                "document",
                file.file,
                file.filename,
            )
        document = RightsDocument(
            track_id=track_id,
            title=title,
            category=category,
            state=state,
            document_date=parsed_date,
            media_id=media.id if media else None,
            created_by=user.id,
        )
        session.add(document)
        session.add(
            AuditEvent(
                kind="rights.document_added",
                subject=f"track:{track_id}",
                detail=f"user={user.id} category={category}",
            )
        )
        g.touch(session, track_id)
        session.commit()
    except Exception:
        if media:
            vault.destroy(media.storage_path)
        raise
    finally:
        if file is not None:
            file.file.close()
    return document_dict(document, media)


@router.delete(
    "/api/catalog/documenti/{document_id}", dependencies=[Depends(require_csrf)]
)
def delete_document(
    document_id: int,
    payload: Confirm,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    document = get(session, RightsDocument, document_id)
    track_id = document.track_id
    if document.media_id:
        media = session.get(TrackMedia, document.media_id)
        if media is not None and archive.available(media):
            archive.delete(session, media, user.id)
    session.delete(document)
    session.add(
        AuditEvent(
            kind="rights.document_removed",
            subject=f"track:{track_id}",
            detail=f"user={user.id} document={document_id}",
        )
    )
    g.touch(session, track_id)
    session.commit()
    return {"ok": True}


@router.post(
    "/api/catalog/tracks/{track_id}/transfer/{asset_id}",
    dependencies=[Depends(require_csrf)],
)
def transfer(
    track_id: int,
    asset_id: int,
    payload: Confirm,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    g.vault_lock(session)
    asset = get(session, Asset, asset_id)
    if (
        asset.track_id != track_id
        or asset.kind != AssetKind.SOURCE
        or not g.available(asset)
    ):
        raise HTTPException(409, "Sorgente legacy scaduta, assente o di altro brano.")
    media = None
    try:
        with open(asset.storage_path, "rb") as stream:
            media = archive.store(
                session, track_id, user.id, "master", stream, asset.original_filename
            )
        session.add(
            AuditEvent(
                kind="archive.transferred",
                subject=f"asset:{asset.id}",
                detail=f"media={media.id} user={user.id}",
            )
        )
        session.commit()
    except Exception:
        if media:
            vault.destroy(media.storage_path)
        raise
    return media_dict(session, media)


@router.post(
    "/api/catalog/tracks/{track_id}/transfer-artwork",
    dependencies=[Depends(require_csrf)],
)
def transfer_artwork(
    track_id: int,
    payload: Confirm,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Copertina caricata dal vecchio wizard (`Track.artwork_path`, fuori

    dall'archivio) verso l'archivio persistente, stesso schema gia' in uso
    per il master legacy sopra.
    """
    g.vault_lock(session)
    track = get(session, Track, track_id)
    if not track.artwork_path or not Path(track.artwork_path).is_file():
        raise HTTPException(409, "Copertina legacy assente.")
    media = None
    try:
        with open(track.artwork_path, "rb") as stream:
            media = archive.store(
                session,
                track_id,
                user.id,
                "cover",
                stream,
                Path(track.artwork_path).name,
            )
        session.add(
            AuditEvent(
                kind="archive.transferred",
                subject=f"track:{track_id}",
                detail=f"media={media.id} user={user.id} artwork",
            )
        )
        session.commit()
    except Exception:
        if media:
            vault.destroy(media.storage_path)
        raise
    return media_dict(session, media)


@router.get("/api/catalog/media/{media_id}/dependencies")
def media_dependencies(media_id: int, session: Session = Depends(get_session)):
    return archive.dependencies(session, get(session, TrackMedia, media_id))


@router.delete("/api/catalog/media/{media_id}", dependencies=[Depends(require_csrf)])
def delete_media(
    media_id: int,
    payload: Confirm,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    archive.delete(session, get(session, TrackMedia, media_id), user.id)
    session.commit()
    kick_dispatcher()
    return {"ok": True}


@router.delete(
    "/api/catalog/tracks/{track_id}/stem-runs/{run_id}",
    dependencies=[Depends(require_csrf)],
)
def delete_stem_run(
    track_id: int,
    run_id: int,
    payload: Confirm,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    # Confirm already requires Literal[True]; enforce explicitly before mutations.
    if payload.confirm is not True:
        raise HTTPException(400, "Conferma esplicita necessaria.")
    g.vault_lock(session)
    get(session, Track, track_id)
    rows = list(
        session.scalars(
            select(TrackMedia)
            .where(TrackMedia.track_id == track_id)
            .order_by(TrackMedia.id.desc())
        )
    )
    runs = _stem_runs(session, track_id, [media_dict(session, row) for row in rows])
    run = next((item for item in runs if item["id"] == run_id), None)
    if run is None:
        raise HTTPException(404, "Separazione non disponibile per questo brano.")
    ids = {item["id"] for item in run["media"]}
    members = [row for row in rows if row.id in ids]
    if not members or any(row.role != "stem" for row in members):
        raise HTTPException(409, "Gruppo stem non valido.")
    for job in session.scalars(
        select(GenerationJob)
        .join(Campaign)
        .where(
            Campaign.track_id == track_id,
            GenerationJob.kind == "stem_backing",
            GenerationJob.payload["run_id"].as_integer() == run_id,
        )
    ):
        if job.state in g.ACTIVE:
            g.cancel(session, job)
        asset = session.get(Asset, job.output_id) if job.output_id else None
        if asset and asset.track_id == track_id and asset.kind == AssetKind.DERIVED:
            vault.destroy(asset.storage_path)
            asset.storage_path, asset.state, asset.purged_at = (
                None,
                AssetState.PURGED,
                g.now(),
            )
    for media in members:
        archive.delete(session, media, user.id)
    session.add(
        AuditEvent(
            kind="stems.run_deleted",
            subject=f"track:{track_id}",
            detail=f"run={run_id} media={sorted(ids)} user={user.id}",
        )
    )
    session.commit()
    kick_dispatcher()
    return {"ok": True, "deleted_media_ids": sorted(ids)}


@router.get("/api/catalog/tracks/{track_id}/archive-dependencies")
def archive_dependencies(track_id: int, session: Session = Depends(get_session)):
    get(session, Track, track_id)
    return [
        {"media_id": m.id, **archive.dependencies(session, m)}
        for m in session.scalars(
            select(TrackMedia).where(
                TrackMedia.track_id == track_id,
                TrackMedia.role.in_(("master", "stem")),
                TrackMedia.deleted_at.is_(None),
            )
        )
    ]


@router.delete(
    "/api/catalog/tracks/{track_id}/archive", dependencies=[Depends(require_csrf)]
)
def delete_archive(
    track_id: int,
    payload: ArchiveDelete,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    g.vault_lock(session)
    get(session, Track, track_id)
    for media in session.scalars(
        select(TrackMedia).where(
            TrackMedia.track_id == track_id,
            TrackMedia.role.in_(("master", "stem")),
            TrackMedia.deleted_at.is_(None),
        )
    ):
        archive.delete(session, media, user.id, audio_only=True)
    session.commit()
    kick_dispatcher()
    return {"ok": True}


def stream_download(session, stream, mime, filename, media_ids, ttl_hours=24):
    bind = session.get_bind()
    deadline = g.now() + timedelta(hours=ttl_hours)

    def chunks():
        try:
            while g.now() < deadline:
                with Session(bind=bind) as check:
                    if any(
                        not archive.available(check.get(TrackMedia, i)) for i in media_ids
                    ):
                        return
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    return
                yield chunk
        finally:
            stream.close()

    return StreamingResponse(
        chunks(),
        media_type=mime,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
        background=BackgroundTask(stream.close),
    )


def requested_byte_range(value: str | None, size: int) -> tuple[int, int, int]:
    """Parse one HTTP byte range. Multiple ranges are deliberately unsupported."""
    if not value:
        return 0, size - 1, 200
    try:
        unit, spec = value.split("=", 1)
        if unit.strip().lower() != "bytes" or "," in spec:
            raise ValueError
        first, last = (part.strip() for part in spec.split("-", 1))
        if first:
            start = int(first)
            end = int(last) if last else size - 1
        else:
            suffix = int(last)
            if suffix <= 0:
                raise ValueError
            start, end = max(size - suffix, 0), size - 1
        if start < 0 or start >= size or end < start:
            raise ValueError
        return start, min(end, size - 1), 206
    except (TypeError, ValueError):
        raise HTTPException(
            416,
            "Intervallo audio non valido.",
            headers={"Content-Range": f"bytes */{size}"},
        ) from None


def stream_range(bind, media_id: int, path, start: int, length: int):
    with path.open("rb") as stream:
        yield from stream_handle_range(bind, media_id, stream, start, length)


def stream_handle_range(bind, media_id: int, stream, start: int, length: int):
    """Owned private range, closed on disconnect and revoked on archive deletion."""
    remaining = length
    try:
        stream.seek(start)
        while remaining:
            with Session(bind=bind) as check:
                if not archive.available(check.get(TrackMedia, media_id)):
                    return
            chunk = stream.read(min(1024 * 1024, remaining))
            if not chunk:
                return
            remaining -= len(chunk)
            yield chunk
    finally:
        stream.close()


@router.get("/api/catalog/media/{media_id}/waveform")
def media_waveform(
    media_id: int, stereo: bool = False, session: Session = Depends(get_session)
):
    """Small peak overview; playback still uses the private Range endpoint."""
    media = get(session, TrackMedia, media_id)
    if media.role not in {"master", "stem"} or not media.content_type.startswith(
        "audio/"
    ):
        raise HTTPException(409, "Forma d'onda disponibile solo per audio archiviato.")
    try:
        payload = waveform.overview(
            archive.media_path(media),
            media.sha256,
            float(media.technical.get("duration") or 0),
        )
    except waveform.WaveformError as exc:
        raise HTTPException(409, str(exc)) from exc
    payload = {
        "data": payload["stereo"] if stereo else payload["data"],
        "duration": payload["duration"],
    }
    return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})


@router.get("/api/catalog/media/{media_id}/spectrum")
def media_spectrum(media_id: int, session: Session = Depends(get_session)):
    """Profilo di banda del contenuto (SIP-0077), senza verdetto.

    Misura indipendente dall'indicazione di risoluzione: quella guarda il
    contenitore dichiarato, questa il segnale. Si legge confrontando file dello
    stesso brano, perche' il livello assoluto dipende dall'organico.
    """
    media = get(session, TrackMedia, media_id)
    if media.role not in {"master", "stem"} or not media.content_type.startswith(
        "audio/"
    ):
        raise HTTPException(
            409, "Profilo di banda disponibile solo per audio archiviato."
        )
    if not archive.available(media):
        raise HTTPException(409, "File non disponibile in archivio.")
    try:
        payload = spectral.band_profile(archive.media_path(media), media.sha256)
    except spectral.SpectralError as exc:
        raise HTTPException(409, str(exc)) from exc
    return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})


@router.get("/api/catalog/media/{media_id}/preview-compact")
def preview_media_compact(
    media_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    """Ascolto compresso di uno stem (SIP-0040).

    Si ascolta l'anteprima, si scarica l'originale: questa via non serve mai il
    file senza perdita e non sostituisce lo stem in nessun'altra funzione.
    """
    media = get(session, TrackMedia, media_id)
    if media.role != "stem":
        raise HTTPException(409, "Anteprima compressa disponibile solo per gli stem.")
    try:
        path = audio_preview.preview_path(media)
    except audio_preview.AudioPreviewError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _compressed_audio(
        request, session, media, path, f"stem-{media.stem_role or media.id}"
    )


@router.get("/api/catalog/media/{media_id}/listen")
def listen_media(
    media_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    """Copia d'ascolto MP3 di un master (SIP-0086), per elenco e playlist.

    Il worker la prepara in anticipo; se manca si crea qui. Download, analisi
    e consegna restano sul master senza perdita.
    """
    media = get(session, TrackMedia, media_id)
    try:
        path = audio_preview.listening_copy(media)
    except audio_preview.AudioPreviewError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _compressed_audio(request, session, media, path, "ascolto")


@router.get("/api/catalog/media/{media_id}/lossless")
def lossless_media(
    media_id: int,
    session: Session = Depends(get_session),
):
    """FLAC copy of a master to save on the phone (SIP-0094).

    Made on request and deleted once sent: nothing stays on the server.
    """
    media = get(session, TrackMedia, media_id)
    try:
        path = audio_preview.lossless_copy(media)
    except audio_preview.AudioPreviewError as exc:
        raise HTTPException(409, str(exc)) from exc
    title_prefix = Path(
        mp3_export.safe_filename("", get(session, Track, media.track_id).title)
    ).stem
    return FileResponse(
        path,
        media_type=audio_preview.LOSSLESS_CONTENT_TYPE,
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'inline; filename="{title_prefix}-lossless.flac"',
            "X-Content-Type-Options": "nosniff",
        },
        background=BackgroundTask(path.unlink, missing_ok=True),
    )


def _compressed_audio(
    request: Request, session: Session, media: TrackMedia, path: Path, label: str
) -> StreamingResponse:
    size = path.stat().st_size
    start, end, status = requested_byte_range(request.headers.get("range"), size)
    title_prefix = Path(
        mp3_export.safe_filename("", get(session, Track, media.track_id).title)
    ).stem
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-store",
        "Content-Length": str(end - start + 1),
        "Content-Disposition": f'inline; filename="{title_prefix}-{label}.mp3"',
        "X-Content-Type-Options": "nosniff",
    }
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    # Stessa via dell'anteprima senza perdita: se il file viene eliminato,
    # lo streaming della copia si ferma con lui.
    return StreamingResponse(
        stream_range(session.get_bind(), media.id, path, start, end - start + 1),
        status_code=status,
        media_type=audio_preview.CONTENT_TYPE,
        headers=headers,
    )


@router.get("/api/catalog/media/{media_id}/preview")
def preview_media(
    media_id: int,
    request: Request,
    session: Session = Depends(get_session),
):
    """Range-capable playback for audio/video: `<video>`/`<audio>` need seek to

    render a frame or scrub, which the plain attachment `/download` doesn't
    support. Images don't seek, so they keep using `/download` directly.
    """
    media = get(session, TrackMedia, media_id)
    if not media.content_type.startswith(("audio/", "video/")):
        raise HTTPException(409, "Anteprima disponibile solo per audio o video.")
    title_prefix = Path(
        mp3_export.safe_filename("", get(session, Track, media.track_id).title)
    ).stem
    stream = archive.open_download(media)
    try:
        size = os.fstat(stream.fileno()).st_size
        if size <= 0:
            raise HTTPException(409, "File vuoto.")
        start, end, status = requested_byte_range(request.headers.get("range"), size)
        headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "private, no-store",
            "Content-Length": str(end - start + 1),
            "Content-Disposition": (
                f'inline; filename="{title_prefix}-{media.role}-v{media.version}'
                f'{archive.download_suffix(media)}"'
            ),
            "X-Content-Type-Options": "nosniff",
        }
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return StreamingResponse(
            stream_handle_range(
                session.get_bind(), media.id, stream, start, end - start + 1
            ),
            status_code=status,
            media_type=media.content_type,
            headers=headers,
            background=BackgroundTask(stream.close),
        )
    except Exception:
        stream.close()
        raise


@router.get("/api/catalog/media/{media_id}/thumbnail")
def media_thumbnail(
    media_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Miniatura quadrata di un file archiviato.

    Una copertina di consegna pesa alcuni megabyte: mandarla intera dentro una
    griglia la fa disegnare a scaglioni e non aggiunge un pixel visibile. Qui
    esce la stessa immagine ridotta e messa in cache su disco.

    Non e' uno scaricamento e non viene auditata come tale: e' il modo in cui
    la pagina disegna se stessa. Il file intero resta su `/download`.
    """
    media = get(session, TrackMedia, media_id)
    # Anche i video: ffmpeg estrae il primo fotogramma con lo stesso comando
    # che riduce una copertina, quindi non serve un percorso nuovo (SIP-0037).
    if media.role not in MATERIAL_ROLES or not archive.available(media):
        raise HTTPException(404, "Anteprima non disponibile.")
    try:
        path = artwork.thumbnail(archive.media_path(media))
    except artwork.ArtworkError as exc:
        raise HTTPException(500, str(exc)) from exc
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get("/api/catalog/media/{media_id}/download")
def download_media(
    media_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    g.vault_lock(session)
    media = get(session, TrackMedia, media_id)
    stream = archive.open_download(media)
    try:
        session.add(
            AuditEvent(
                kind="archive.downloaded",
                subject=f"media:{media_id}",
                detail=f"user={user.id}",
            )
        )
        session.commit()
        filename = media_download_name(media, get(session, Track, media.track_id).title)
        return stream_download(
            session,
            stream,
            media.content_type,
            filename,
            [media.id],
        )
    except Exception:
        stream.close()
        raise


class Mp3ExportIn(d.Input):
    release_id: int | None = Field(default=None, ge=1)
    collection_id: int | None = Field(default=None, ge=1)
    track_number: int | None = Field(default=None, ge=1, le=999)
    year: int | None = Field(default=None, ge=1000, le=9999)


@router.post(
    "/api/catalog/media/{media_id}/mp3",
    dependencies=[Depends(require_csrf)],
)
def export_mp3(
    media_id: int,
    payload: Mp3ExportIn | None = None,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Accoda la copia MP3 taggata del master selezionato (SIP-0034)."""
    job = mp3_export.enqueue(
        session,
        get(session, TrackMedia, media_id),
        user.id,
        payload.release_id if payload else None,
        payload.collection_id if payload else None,
        payload.track_number if payload else None,
        payload.year if payload else None,
    )
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


@router.post(
    "/api/catalog/media/{media_id}/keyboard-wav", dependencies=[Depends(require_csrf)]
)
def export_keyboard_wav(
    media_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    job = mp3_export.enqueue_keyboard(
        session, get(session, TrackMedia, media_id), user.id
    )
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


@router.post("/api/catalog/media/{media_id}/midi", dependencies=[Depends(require_csrf)])
def export_stem_midi(
    media_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    job = stem_midi.enqueue(session, get(session, TrackMedia, media_id), user.id)
    session.commit()
    kick_dispatcher()
    return stem_midi.result_payload(session, job)


@router.get("/api/catalog/media/{media_id}/mp3-review")
def mp3_review(
    media_id: int,
    release_id: int | None = None,
    collection_id: int | None = None,
    track_number: int | None = None,
    year: int | None = None,
    session: Session = Depends(get_session),
):
    """I valori che finirebbero nel file, in sola lettura."""
    media = get(session, TrackMedia, media_id)
    release = session.get(Release, release_id) if release_id else None
    collection = get(session, TrackCollection, collection_id) if collection_id else None
    try:
        return mp3_export.review(session, media, release, collection, track_number, year)
    except mp3_export.Mp3ExportError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post(
    "/api/catalog/media/{media_id}/loudness",
    dependencies=[Depends(require_csrf)],
)
def analyze_loudness(
    media_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    media = get(session, TrackMedia, media_id)
    job = loudness.enqueue_analysis(session, media, user.id)
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


class MusicPromptIn(d.Input):
    prompt: str = Field(min_length=1, max_length=4000)
    lyrics: str = Field(min_length=1, max_length=4000)


@router.post(
    "/api/catalog/tracks/{track_id}/music-style/analyze",
    dependencies=[Depends(require_csrf)],
)
def analyze_music_style(
    track_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    track = get(session, Track, track_id)
    media = (
        session.get(TrackMedia, track.selected_master_media_id)
        if track.selected_master_media_id
        else None
    )
    if media is None:
        raise HTTPException(409, "Seleziona prima un master attivo.")
    try:
        job = music_analysis.enqueue(session, media, user.id, force=True)
    except music_analysis.MusicAnalysisError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


@router.put(
    "/api/catalog/tracks/{track_id}/music-style/prompt",
    dependencies=[Depends(require_csrf)],
)
def save_music_style_prompt(
    track_id: int,
    payload: MusicPromptIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    track = get(session, Track, track_id)
    try:
        music_analysis.save_prompt(
            session, track, payload.prompt, payload.lyrics, user.id
        )
    except music_analysis.MusicAnalysisError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return {"ok": True}


@router.post(
    "/api/catalog/tracks/{track_id}/music-style/adopt",
    dependencies=[Depends(require_csrf)],
)
def adopt_music_style_prompt(
    track_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    track = get(session, Track, track_id)
    try:
        music_analysis.adopt_suggestion(session, track, user.id)
    except music_analysis.MusicAnalysisError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return {"ok": True}


@router.get(
    "/api/catalog/tracks/{track_id}/music-style/prompt.txt",
    response_class=PlainTextResponse,
)
def download_music_style_prompt(
    track_id: int,
    session: Session = Depends(get_session),
):
    track = get(session, Track, track_id)
    if not track.music_style_prompt:
        raise HTTPException(404, "Prompt non disponibile.")
    title_prefix = Path(mp3_export.safe_filename("", track.title)).stem
    return PlainTextResponse(
        track.music_style_prompt,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{title_prefix}-track-{track.id}-style-prompt.txt"'
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/api/catalog/tracks/{track_id}/music-style/lyrics.txt",
    response_class=PlainTextResponse,
)
def download_music_style_lyrics(
    track_id: int,
    session: Session = Depends(get_session),
):
    track = get(session, Track, track_id)
    if not track.music_style_lyrics:
        raise HTTPException(404, "Struttura lyrics non disponibile.")
    title_prefix = Path(mp3_export.safe_filename("", track.title)).stem
    return PlainTextResponse(
        track.music_style_lyrics,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{title_prefix}-track-{track.id}-style-lyrics.txt"'
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post(
    "/api/catalog/media/{media_id}/normalize",
    dependencies=[Depends(require_csrf)],
)
def normalize_master(
    media_id: int,
    payload: Confirm,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    job = loudness.enqueue_normalization(
        session, get(session, TrackMedia, media_id), user.id
    )
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


@router.post(
    "/api/catalog/media/{media_id}/remaster-container",
    dependencies=[Depends(require_csrf)],
)
def remaster_container(
    media_id: int,
    payload: Confirm,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    job = loudness.enqueue_remaster_container(
        session, get(session, TrackMedia, media_id), user.id
    )
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


@router.post(
    "/api/catalog/media/{media_id}/master",
    dependencies=[Depends(require_csrf)],
)
def master_with_reference(
    media_id: int,
    reference: UploadFile = File(...),
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    try:
        job = mastering.enqueue(
            session,
            get(session, TrackMedia, media_id),
            user.id,
            reference.file,
            reference.filename or "reference",
        )
        session.commit()
    finally:
        reference.file.close()
    kick_dispatcher()
    return g.job_payload(job)


class StemsIn(d.Input):
    quality: Literal["standard", "accurate"] = "standard"
    regenerate_after: int | None = Field(default=None, gt=0)


@router.post(
    "/api/catalog/media/{media_id}/stems",
    dependencies=[Depends(require_csrf)],
)
def separate_stems(
    media_id: int,
    body: StemsIn | None = None,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    body = body or StemsIn()
    job = stems.enqueue(
        session,
        get(session, TrackMedia, media_id),
        user.id,
        quality=body.quality,
        regenerate_after=body.regenerate_after,
    )
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


class StemBackingIn(d.Input):
    bits: Literal[16, 24] = 24
    speed_percent: Literal[75, 100] = 100
    run_id: int = Field(gt=0)
    target: Literal["vocals", "drums", "bass", "guitar", "piano", "other"]


@router.post(
    "/api/catalog/tracks/{track_id}/stem-backing", dependencies=[Depends(require_csrf)]
)
def generate_stem_backing(
    track_id: int,
    body: StemBackingIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    get(session, Track, track_id)
    try:
        job = stem_backing_jobs.enqueue(
            session,
            track_id,
            body.run_id,
            body.target,
            user.id,
            body.bits,
            body.speed_percent,
        )
    except stem_backing_jobs.BackingError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


class CanvasAdaptIn(d.Input):
    start: float = Field(default=0, ge=0)
    duration: int = Field(default=6, ge=3, le=8)
    mode: Literal["crop", "contain"] = "crop"
    focal_x: float = Field(default=0.5, ge=0, le=1)
    focal_y: float = Field(default=0.5, ge=0, le=1)


@router.post(
    "/api/catalog/media/{media_id}/adapt-canvas", dependencies=[Depends(require_csrf)]
)
def adapt_video_canvas(
    media_id: int,
    payload: CanvasAdaptIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    try:
        job = canvas_adapt.enqueue(
            session, get(session, TrackMedia, media_id), user.id, **payload.model_dump()
        )
    except canvas_adapt.CanvasAdaptError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


class MediaRoleIn(d.Input):
    role: Literal["video", "canvas"]


@router.post("/api/catalog/media/{media_id}/ruolo", dependencies=[Depends(require_csrf)])
def change_media_role(
    media_id: int,
    payload: MediaRoleIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Dichiara Canvas un video gia' caricato, o il contrario (SIP-0056)."""
    media = get(session, TrackMedia, media_id)
    archive.set_role(session, media, payload.role, user.id)
    session.commit()
    return {"ok": True, "media_id": media.id, "role": media.role}


class EqMasterIn(d.Input):
    gains: dict[str, float]
    denoise: StrictBool = False


class EqPresetIn(d.Input):
    name: str = Field(min_length=1, max_length=80)
    gains: dict[str, float]


@router.get("/api/catalog/eq-presets")
def list_eq_presets(
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Le regolazioni salvate da chi chiede, nessun'altra (SIP-0050)."""
    return {"presets": eq_mastering.presets_for(session, user.id)}


@router.post("/api/catalog/eq-presets", dependencies=[Depends(require_csrf)])
def save_eq_preset(
    payload: EqPresetIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    try:
        preset = eq_mastering.save_preset(session, user.id, payload.name, payload.gains)
    except eq_mastering.EqMasteringError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return preset


@router.delete(
    "/api/catalog/eq-presets/{preset_id}", dependencies=[Depends(require_csrf)]
)
def delete_eq_preset(
    preset_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    if not eq_mastering.delete_preset(session, user.id, preset_id):
        raise HTTPException(404, "Preset inesistente.")
    session.commit()
    return {"ok": True}


@router.post(
    "/api/catalog/media/{media_id}/eq-master",
    dependencies=[Depends(require_csrf)],
)
def eq_master(
    media_id: int,
    payload: EqMasterIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    job = eq_mastering.enqueue(
        session,
        get(session, TrackMedia, media_id),
        user.id,
        payload.gains,
        payload.denoise,
    )
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


@router.post(
    "/api/catalog/media/{media_id}/select-master",
    dependencies=[Depends(require_csrf)],
)
def select_master(
    media_id: int,
    payload: Confirm,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    archive.select_master(session, get(session, TrackMedia, media_id), user.id)
    session.commit()
    return {"ok": True, "media_id": media_id}


class TextRequest(d.Input):
    # Le indicazioni dell'autore: tono, riferimenti, l'occasione da cui il
    # brano nasce. Facoltative, come nel percorso guidato di cui prende il
    # posto (SIP-0037).
    brief: str | None = Field(default=None, max_length=2000)


class MasteringProfileIn(d.Input):
    id: str = Field(max_length=32)
    loudness_min: float | None = None
    loudness_max: float | None = None
    true_peak_ceiling: float | None = None


@router.put(
    "/api/catalog/tracks/{track_id}/mastering-profile",
    dependencies=[Depends(require_csrf)],
)
def save_mastering_profile(
    track_id: int,
    payload: MasteringProfileIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    track = get(session, Track, track_id)
    try:
        choice = mastering_profiles.validate(payload.model_dump(exclude_none=True))
    except mastering_profiles.ProfileError as exc:
        raise HTTPException(422, str(exc)) from exc
    track.mastering_profile = choice
    session.add(
        AuditEvent(
            kind="track.mastering_profile",
            subject=f"track:{track.id}",
            detail=f"profile={choice['id'] if choice else 'none'} user={user.id}",
        )
    )
    session.commit()
    return {"profile": mastering_profiles.resolve(track.mastering_profile)}


def _tx(text: dict) -> str:
    params = text.get("params")
    return translate_format(text["key"], params) if params else translate(text["key"])


def _explanation_payload(result: dict, versions: list[int], profile: dict) -> dict:
    key = ("Version {version} · {profile} · {when}" if len(versions) == 1
           else "Versions {version} · {profile} · {when}")
    return {
        "text": result["text"],
        "created_at": result["created_at"],
        "context_label": translate_format(key, {
            "version": " / ".join(f"v{version}" for version in versions),
            "profile": translate(profile["name"]),
            "when": derivative_origin.local_time(result["created_at"]),
        }),
    }


def _comparison_slot(a: int, b: int, profile: dict) -> str:
    return f"{a}:{b}:{profile['id']}"


def _stored_comparison(track: Track, cmp: dict) -> dict | None:
    profile = mastering_profiles.resolve(track.mastering_profile)
    stored = (track.comparison_explanations or {}).get(
        _comparison_slot(cmp["a"]["id"], cmp["b"]["id"], profile)
    )
    result = master_explain.current(stored, master_explain.comparison_key(cmp, profile))
    return _explanation_payload(
        result, [cmp["a"]["version"], cmp["b"]["version"]], profile,
    ) if result else None


@router.post(
    "/api/catalog/media/{media_id}/explanation",
    dependencies=[Depends(require_csrf)],
)
def explain_master(
    media_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Plain words on the measured master (SIP-0104 phase 8), on request."""
    media = get(session, TrackMedia, media_id)
    if media.role != "master":
        raise HTTPException(404, "Versione master inesistente.")
    if not get_settings().sp_llm_enabled:
        raise HTTPException(409, "Spiegazione non disponibile: l'IA e' spenta.")
    row = master_metrics.analysis_for(session, media)
    if row is None:
        raise HTTPException(409, "Prima servono le misure dettagliate.")
    track = get(session, Track, media.track_id)
    profile = mastering_profiles.resolve(track.mastering_profile)
    try:
        result = master_explain.explain(media_dict(session, media), profile, _tx)
    except LlmUnavailable as exc:
        raise HTTPException(503, "L'IA non risponde: riprova piu' tardi.") from exc
    except master_explain.ExplainError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.expire_all()
    session.refresh(row)
    session.refresh(track)
    session.refresh(media)
    if result["input_key"] != master_explain.input_key(
        media_dict(session, media), mastering_profiles.resolve(track.mastering_profile),
    ):
        raise HTTPException(
            409, translate("The analysis changed. Generate the explanation again.")
        )
    row.explanation = result
    session.add(
        AuditEvent(
            kind="master.explanation",
            subject=f"media:{media.id}",
            detail=f"profile={profile['id']} user={user.id}",
        )
    )
    session.commit()
    return _explanation_payload(result, [media.version], profile)


class ComparisonExplainIn(d.Input):
    a: int = Field(gt=0)
    b: int = Field(gt=0)


@router.post(
    "/api/catalog/tracks/{track_id}/comparison-explanation",
    dependencies=[Depends(require_csrf)],
)
def explain_comparison(
    track_id: int,
    payload: ComparisonExplainIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Persist measured differences for this ordered pair and effective profile."""
    track = get(session, Track, track_id)
    if not get_settings().sp_llm_enabled:
        raise HTTPException(409, "Spiegazione non disponibile: l'IA e' spenta.")
    if payload.a == payload.b:
        raise HTTPException(422, "Scegli due versioni diverse.")
    masters = {
        row.id: row
        for row in session.scalars(
            select(TrackMedia).where(
                TrackMedia.track_id == track.id,
                TrackMedia.role == "master",
                TrackMedia.id.in_([payload.a, payload.b]),
            )
        )
    }
    if len(masters) != 2:
        raise HTTPException(404, "Versione master inesistente per questo brano.")
    cmp = version_compare.compare(
        media_dict(session, masters[payload.a]), media_dict(session, masters[payload.b])
    )
    profile = mastering_profiles.resolve(track.mastering_profile)
    input_key = master_explain.comparison_key(cmp, profile)
    try:
        result = master_explain.explain_comparison(cmp, _tx)
    except LlmUnavailable as exc:
        raise HTTPException(503, "L'IA non risponde: riprova piu' tardi.") from exc
    except master_explain.ExplainError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.expire_all()
    track = session.scalars(select(Track).where(Track.id == track.id)
                            .with_for_update().execution_options(populate_existing=True)).one()
    for media in masters.values():
        session.refresh(media)
    profile = mastering_profiles.resolve(track.mastering_profile)
    fresh = version_compare.compare(
        media_dict(session, masters[payload.a]), media_dict(session, masters[payload.b])
    )
    if input_key != master_explain.comparison_key(fresh, profile):
        raise HTTPException(
            409, translate("The analysis changed. Generate the explanation again.")
        )
    result["input_key"] = input_key
    track.comparison_explanations = {
        **(track.comparison_explanations or {}),
        _comparison_slot(payload.a, payload.b, profile): result,
    }
    session.add(
        AuditEvent(
            kind="master.comparison_explanation",
            subject=f"track:{track.id}",
            detail=f"a={payload.a} b={payload.b} user={user.id}",
        )
    )
    session.commit()
    return _explanation_payload(
        result, [masters[payload.a].version, masters[payload.b].version], profile,
    )


class PromotionCopyIn(d.Input):
    text: str | None = Field(default=None, max_length=10000)
    brief: str | None = Field(default=None, max_length=2000)


@router.put(
    "/api/catalog/tracks/{track_id}/promotion-copy",
    dependencies=[Depends(require_csrf)],
)
def save_promotion_copy(
    track_id: int,
    payload: PromotionCopyIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Salva insieme brief e testo rifinito mostrati nel kit promozionale."""
    track = get(session, Track, track_id)
    text = payload.text.strip() if payload.text is not None else None
    brief = (payload.brief or "").strip()
    latest = session.scalar(
        select(ContentDraft)
        .join(Campaign)
        .where(Campaign.track_id == track.id)
        .order_by(ContentDraft.id.desc())
        .limit(1)
    )
    if latest is not None and latest.generated_by == "manual" and text is not None:
        latest.campaign.brief = brief
        g.edit(session, latest, {"hook": None, "caption": text, "hashtags": None})
    else:
        campaign = Campaign(
            track_id=track.id, name="Testo manuale", brief=brief, state=JobState.DONE
        )
        session.add(campaign)
        session.flush()
        if text is not None:
            latest = ContentDraft(
                campaign_id=campaign.id,
                platform=None,
                hook=None,
                caption=text,
                hashtags=None,
                generated_by="manual",
            )
            session.add(latest)
            g.revision_for(session, latest)
    session.add(
        AuditEvent(
            kind="promotion.copy_saved",
            subject=f"track:{track.id}",
            detail=f"user={user.id}",
        )
    )
    g.touch(session, track.id)
    session.commit()
    return {"ok": True}


@router.post("/api/catalog/tracks/{track_id}/testo", dependencies=[Depends(require_csrf)])
def generate_text(
    payload: TextRequest,
    track_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Accoda la scrittura del testo del brano (SIP-0037).

    Stava nel percorso guidato, che e' in via di rimozione: il comando vive
    dove il testo si usa. Ogni richiesta esplicita apre una campagna sua,
    perche' la chiave di una lavorazione dipende dal contenuto e a parita' di
    dati restituirebbe il testo di prima invece di scriverne un altro.
    """
    track = get(session, Track, track_id)
    brief = (payload.brief or "").strip() or None
    campaign = Campaign(
        track_id=track.id, name="Testo", brief=brief, state=JobState.PENDING
    )
    session.add(campaign)
    session.flush()
    job = g.enqueue(session, campaign)
    session.add(
        AuditEvent(
            kind="content.requested",
            subject=f"job:{job.id}",
            detail=f"user={user.id}",
        )
    )
    session.commit()
    return {"ok": True, "job_id": job.id}


class CoverAdaptIn(d.Input):
    confirm: bool = False
    mode: Literal["crop", "contain"] = "crop"
    focal_x: float = Field(default=0.5, ge=0, le=1)
    focal_y: float = Field(default=0.5, ge=0, le=1)
    zoom: float = Field(default=1, ge=1, le=4)
    background: str = Field(default="#181b24", pattern=r"^#[0-9a-fA-F]{6}$")


class YouTubeVideoIn(d.Input):
    background_blur: int = Field(default=28, ge=0, le=60)
    title: str | None = Field(default=None, max_length=255)
    image_id: int | None = Field(default=None, ge=1)
    sequence: (
        Literal["single", "image_canvas", "canvas_image", "image_canvas_image"] | None
    ) = None
    background_image_id: int | None = Field(default=None, ge=1)
    canvas_id: int | None = Field(default=None, ge=1)
    final_image_id: int | None = Field(default=None, ge=1)
    show_title: bool = True
    color: str = Field(default="#FFFFFF", pattern=r"^#[0-9a-fA-F]{6}$")


@router.post(
    "/api/catalog/tracks/{track_id}/youtube-video", dependencies=[Depends(require_csrf)]
)
def create_youtube_video(
    track_id: int,
    payload: YouTubeVideoIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    track = get(session, Track, track_id)
    audio = (
        session.get(TrackMedia, track.selected_master_media_id)
        if track.selected_master_media_id
        else None
    )
    if audio is None:
        raise HTTPException(409, "Seleziona prima un master del brano.")
    try:
        job = promo_video.enqueue(
            session,
            track,
            audio,
            get(session, TrackMedia, payload.image_id) if payload.image_id else None,
            get(session, TrackMedia, payload.background_image_id)
            if payload.background_image_id
            else None,
            0,
            6,
            "spotify",
            "",
            user.id,
            youtube=True,
            show_title=payload.show_title,
            overlay_title=payload.title,
            background_blur=payload.background_blur,
            color=payload.color,
            sequence=payload.sequence,
            canvas=get(session, TrackMedia, payload.canvas_id)
            if payload.canvas_id
            else None,
            final_image=get(session, TrackMedia, payload.final_image_id)
            if payload.final_image_id
            else None,
        )
    except promo_video.PromoVideoError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


class PromoVideoIn(d.Input):
    overlay_title: str | None = Field(default=None, max_length=100)
    background_blur: int = Field(default=28, ge=0, le=60)
    image_id: int = Field(ge=1)
    background_image_id: int | None = Field(default=None, ge=1)
    start: float = Field(default=0, ge=0)
    duration: int = Field(default=15, ge=6, le=15)
    gradient: Literal["spotify", "sunset", "violet", "ocean"] = "spotify"
    cta_text: str = Field(default="LISTEN TO SPOTIFY", min_length=1, max_length=40)


@router.post(
    "/api/catalog/tracks/{track_id}/promo-video",
    dependencies=[Depends(require_csrf)],
)
def create_promo_video(
    track_id: int,
    payload: PromoVideoIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    track = get(session, Track, track_id)
    audio = (
        session.get(TrackMedia, track.selected_master_media_id)
        if track.selected_master_media_id
        else None
    )
    if audio is None:
        raise HTTPException(409, "Seleziona prima un master del brano.")
    try:
        job = promo_video.enqueue(
            session,
            track,
            audio,
            get(session, TrackMedia, payload.image_id),
            (
                get(session, TrackMedia, payload.background_image_id)
                if payload.background_image_id
                else None
            ),
            payload.start,
            payload.duration,
            payload.gradient,
            payload.cta_text,
            user.id,
            overlay_title=payload.overlay_title,
            background_blur=payload.background_blur,
        )
    except promo_video.PromoVideoError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


@router.post(
    "/api/catalog/media/{media_id}/use-as-cover",
    dependencies=[Depends(require_csrf)],
)
def use_photo_as_cover(
    media_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    photo = get(session, TrackMedia, media_id)
    if photo.role != "photo" or not archive.available(photo):
        raise HTTPException(409, "Selezionare una immagine disponibile.")
    cover = session.scalar(
        select(TrackMedia)
        .where(
            TrackMedia.track_id == photo.track_id,
            TrackMedia.role == "cover",
            TrackMedia.source_media_id == photo.id,
            TrackMedia.deleted_at.is_(None),
        )
        .order_by(TrackMedia.id.desc())
        .limit(1)
    )
    if cover is None:
        with archive.media_path(photo).open("rb") as stream:
            cover = archive.store(
                session,
                photo.track_id,
                user.id,
                "cover",
                stream,
                photo.original_filename,
                source_media_id=photo.id,
            )
    if d.cover_delivery_ok(cover):
        archive.select_cover(session, cover, user.id)
        session.commit()
        return {"ok": True, "action": "selected", "media_id": cover.id}
    # Non idonea: l'adattamento non parte da solo. Si dice perche', e si
    # aspetta che sia l'autore a chiederlo (SIP-0042).
    session.commit()
    return {
        "ok": True,
        "action": "not_ready",
        "media_id": cover.id,
        "issues": d.cover_delivery_issues(cover),
    }


@router.post(
    "/api/catalog/media/{media_id}/adapt-cover",
    dependencies=[Depends(require_csrf)],
)
def adapt_cover(
    media_id: int,
    payload: CoverAdaptIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    job = cover_adapt.enqueue(
        session,
        get(session, TrackMedia, media_id),
        user.id,
        payload.model_dump(mode="json", exclude={"confirm"}),
        confirm=payload.confirm,
    )
    session.commit()
    kick_dispatcher()
    return g.job_payload(job)


class CoverReviewIn(d.Input):
    decision: Literal["keep", "delete"]


@router.post(
    "/api/catalog/media/{media_id}/cover-review",
    dependencies=[Depends(require_csrf)],
)
def review_adapted_cover(
    media_id: int,
    payload: CoverReviewIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Tieni o elimina la proposta appena adattata (SIP-0042).

    Tenere non seleziona: aggiunge una versione scegliibile, come per i master.
    """
    media = get(session, TrackMedia, media_id)
    jobs = list(
        session.scalars(
            select(GenerationJob).where(
                GenerationJob.output_media_id == media.id,
                GenerationJob.kind == "cover_adapt",
            )
        )
    )
    if media.role != "cover" or not jobs:
        raise HTTPException(409, "Questa copertina non è in attesa di revisione.")
    if payload.decision == "delete":
        # Una proposta "già conforme" non crea un file nuovo: si stacca
        # soltanto dalla revisione, non si cancella l'originale dell'autore.
        if media.source_media_id is not None:
            archive.delete(session, media, user.id)
    else:
        session.add(
            AuditEvent(
                kind="cover.adapt_accepted",
                subject=f"media:{media.id}",
                detail=f"user={user.id}",
            )
        )
        g.touch(session, media.track_id)
    for job in jobs:
        job.output_media_id = None
        job.phase = (
            "Copertina conservata"
            if payload.decision == "keep"
            else "Copertina eliminata"
        )
    session.commit()
    return {"ok": True}


@router.post(
    "/api/catalog/media/{media_id}/select-cover",
    dependencies=[Depends(require_csrf)],
)
def select_cover(
    media_id: int,
    payload: Confirm,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    archive.select_cover(session, get(session, TrackMedia, media_id), user.id)
    session.commit()
    return {"ok": True, "media_id": media_id}


PhotoRole = Literal["cover", "ritratto", "backstage", "live", "dettaglio"]


class PhotoMeta(d.Input):
    photo_role: PhotoRole | None = None
    caption: str | None = Field(default=None, max_length=500)
    focal_x: float | None = Field(default=None, ge=0, le=1)
    focal_y: float | None = Field(default=None, ge=0, le=1)


@router.put(
    "/api/catalog/media/{media_id}/photo",
    dependencies=[Depends(require_csrf)],
)
def update_photo(
    media_id: int,
    payload: PhotoMeta,
    session: Session = Depends(get_session),
):
    media = get(session, TrackMedia, media_id)
    archive.update_photo(session, media, **payload.model_dump())
    session.commit()
    return {"ok": True}


class PhotoOrder(d.Input):
    media_ids: list[int] = Field(min_length=1, max_length=200)


@router.post(
    "/api/catalog/tracks/{track_id}/photos/reorder",
    dependencies=[Depends(require_csrf)],
)
def reorder_photos(
    track_id: int,
    payload: PhotoOrder,
    session: Session = Depends(get_session),
):
    get(session, Track, track_id)
    archive.reorder_photos(session, track_id, payload.media_ids)
    session.commit()
    return {"ok": True}


class Member(d.Input):
    track_id: int = Field(ge=1)
    disc: int = Field(default=1, ge=1, le=99)
    position: int = Field(ge=1, le=999)


class TrackDeclarations(d.Input):
    track_id: int = Field(ge=1)
    expected_revision: int = Field(ge=0)
    explicit: bool | None
    previously_released: bool | None
    original_release_date: date | None


class ReleaseIn(d.Input):
    declarations: TrackDeclarations | None = None
    title: str = Field(min_length=1, max_length=255)
    kind: Literal["single", "ep", "album"] = "single"
    data: d.ReleaseData = Field(default_factory=d.ReleaseData)
    tracks: list[Member] = Field(min_length=1, max_length=100)


def save_release(session, release, payload):
    g.vault_lock(session)
    positions, tracks = set(), set()
    for member in payload.tracks:
        get(session, Track, member.track_id)
        if (member.disc, member.position) in positions or member.track_id in tracks:
            raise HTTPException(409, "Brano o posizione duplicati.")
        positions.add((member.disc, member.position))
        tracks.add(member.track_id)
    declarations = payload.declarations
    if declarations is not None:
        if declarations.track_id not in tracks:
            raise HTTPException(422, "Il brano dichiarato non fa parte della release.")
        track = get(session, Track, declarations.track_id)
        _check_catalog_revision(track, declarations.expected_revision)
        fields = declarations.model_dump(
            mode="json", exclude={"track_id", "expected_revision"}
        )
        if any(track.catalog.get(k) != v for k, v in fields.items()):
            track.catalog = {**track.catalog, **fields}
            track.catalog_revision += 1
            session.add(AuditEvent(kind="catalog.updated", subject=f"track:{track.id}"))
    release.title, release.kind, release.data = (
        payload.title,
        payload.kind,
        payload.data.model_dump(mode="json"),
    )
    session.add(release)
    session.flush()
    session.query(ReleaseTrack).filter_by(release_id=release.id).delete()
    session.flush()
    for member in payload.tracks:
        session.add(ReleaseTrack(release_id=release.id, **member.model_dump()))
    session.flush()
    if release.state == "ready":
        release.state = "draft"
    session.add(AuditEvent(kind="release.updated", subject=f"release:{release.id}"))
    g.touch(session, *tracks)
    session.commit()
    return {"id": release.id}


@router.post("/api/catalog/releases", dependencies=[Depends(require_csrf)])
def create_release(payload: ReleaseIn, session: Session = Depends(get_session)):
    return save_release(session, Release(), payload)


@router.put("/api/catalog/releases/{release_id}", dependencies=[Depends(require_csrf)])
def update_release(
    release_id: int, payload: ReleaseIn, session: Session = Depends(get_session)
):
    return save_release(session, get(session, Release, release_id), payload)


@router.get("/api/catalog/releases/{release_id}")
def release_detail(release_id: int, session: Session = Depends(get_session)):
    return d.snapshot(session, get(session, Release, release_id))


class CollectionIn(d.Input):
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    cover_media_id: int | None = Field(default=None, ge=1)
    track_ids: list[int] = Field(
        default_factory=list, max_length=track_collections.MAX_TRACKS
    )
    expected_revision: int | None = Field(default=None, ge=0)


def _save_collection(
    session: Session,
    collection: TrackCollection,
    payload: CollectionIn,
    user: User,
):
    try:
        saved = track_collections.save(
            session,
            collection,
            title=payload.title,
            description=payload.description,
            cover_media_id=payload.cover_media_id,
            track_ids=payload.track_ids,
            expected_revision=payload.expected_revision,
            user_id=user.id,
        )
    except track_collections.CollectionError as exc:
        raise HTTPException(409, str(exc)) from exc
    return track_collections.payload(session, saved)


class TrackRef(d.Input):
    track_id: int


@router.get("/api/catalog/collections")
def list_collections(
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Le playlist con i brani da ascoltare, per il pannello mobile (SIP-0088)."""
    rows = session.scalars(select(TrackCollection).order_by(TrackCollection.title))
    return JSONResponse(
        [track_collections.payload(session, row) for row in rows],
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/api/catalog/collections", dependencies=[Depends(require_csrf)])
def create_collection(
    payload: CollectionIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    return _save_collection(session, TrackCollection(), payload, user)


@router.put(
    "/api/catalog/collections/{collection_id}", dependencies=[Depends(require_csrf)]
)
def update_collection(
    collection_id: int,
    payload: CollectionIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    return _save_collection(
        session, get(session, TrackCollection, collection_id), payload, user
    )


@router.post(
    "/api/catalog/collections/{collection_id}/tracks",
    dependencies=[Depends(require_csrf)],
)
def add_track_to_collection(
    collection_id: int,
    payload: TrackRef,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Aggiunge un brano in fondo a una playlist (SIP-0052)."""
    collection = get(session, TrackCollection, collection_id)
    track = get(session, Track, payload.track_id)
    added = track_collections.add_track(session, collection, track, user.id)
    session.commit()
    return {"ok": True, "added": added, "collection_id": collection.id}


@router.delete(
    "/api/catalog/collections/{collection_id}/tracks/{track_id}",
    dependencies=[Depends(require_csrf)],
)
def remove_track_from_collection(
    collection_id: int,
    track_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    collection = get(session, TrackCollection, collection_id)
    track = get(session, Track, track_id)
    removed = track_collections.remove_track(session, collection, track, user.id)
    session.commit()
    return {"ok": True, "removed": removed, "collection_id": collection.id}


@router.delete(
    "/api/catalog/collections/{collection_id}", dependencies=[Depends(require_csrf)]
)
def delete_collection(
    collection_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    track_collections.remove(
        session, get(session, TrackCollection, collection_id), user.id
    )
    return {"ok": True}


class CollectionReleaseIn(d.Input):
    kind: Literal["ep", "album"] = "album"
    title: str | None = Field(default=None, min_length=1, max_length=255)


@router.post(
    "/api/catalog/collections/{collection_id}/release",
    dependencies=[Depends(require_csrf)],
)
def collection_to_release(
    collection_id: int,
    payload: CollectionReleaseIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    collection = get(session, TrackCollection, collection_id)
    ordered = track_collections.items(session, collection.id)
    if not ordered:
        raise HTTPException(409, "Aggiungi almeno un brano prima di creare la release.")
    created = save_release(
        session,
        Release(),
        ReleaseIn(
            title=payload.title or collection.title,
            kind=payload.kind,
            tracks=[
                Member(track_id=item.track_id, disc=1, position=item.position)
                for item in ordered
            ],
        ),
    )
    session.add(
        AuditEvent(
            kind="collection.release_created",
            subject=f"collection:{collection.id}",
            detail=f"user={user.id} release={created['id']}",
        )
    )
    session.commit()
    return created


@router.post(
    "/api/catalog/releases/{release_id}/preview", dependencies=[Depends(require_csrf)]
)
def preview(release_id: int, session: Session = Depends(get_session)):
    package = d.preview(session, get(session, Release, release_id))
    session.commit()
    return {"id": package.id, "digest": package.digest, "manifest": package.manifest}


class Approval(d.Input):
    digest: str = Field(min_length=64, max_length=64)


@router.post(
    "/api/catalog/packages/{package_id}/approve", dependencies=[Depends(require_csrf)]
)
def approve(
    package_id: int,
    payload: Approval,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    d.approve(
        session, get(session, DistributionPackage, package_id), payload.digest, user.id
    )
    session.commit()
    return {"ok": True}


@router.delete("/api/catalog/packages/{package_id}", dependencies=[Depends(require_csrf)])
def discard_package(
    package_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    d.discard(session, get(session, DistributionPackage, package_id), user.id)
    session.commit()
    return {"ok": True}


@router.get("/api/catalog/packages/{package_id}/download")
def download_package(
    package_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    package = get(session, DistributionPackage, package_id)
    release_snapshot = package.manifest["release"]
    package_title = release_snapshot["title"]
    if release_snapshot["kind"] == "single" and package.manifest["tracks"]:
        package_title = package.manifest["tracks"][0]["title"]
    title_prefix = Path(mp3_export.safe_filename("", package_title)).stem
    stream = d.export_zip(session, package)
    try:
        session.add(
            AuditEvent(
                kind="distribution.downloaded",
                subject=f"package:{package.id}",
                detail=f"user={user.id}",
            )
        )
        session.commit()
        return stream_download(
            session,
            stream,
            "application/zip",
            f"{title_prefix}-release-{package.release_id}-v{package.version}.zip",
            [e["media_id"] for e in package.manifest["files"]],
            get_settings().sp_distribution_package_ttl_hours,
        )
    except Exception:
        stream.close()
        raise


class Receipt(d.Input):
    reference: str = Field(min_length=1, max_length=1000)
    submitted_at: datetime

    @field_validator("submitted_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError(translate("Enter a delivery time with a time zone."))
        if value > g.now():
            raise PydanticCustomError(
                "future_delivery",
                translate(
                    "Delivery cannot be in the future. "
                    "Enter the actual date and time of submission."
                ),
            )
        return value


@router.post(
    "/api/catalog/packages/{package_id}/submit", dependencies=[Depends(require_csrf)]
)
def submit(
    package_id: int,
    payload: Receipt,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    g.vault_lock(session)
    package = get(session, DistributionPackage, package_id)
    if not package.approved_at:
        raise HTTPException(409, "Pacchetto non approvato.")
    receipt = {
        **payload.model_dump(mode="json"),
        "user_id": user.id,
        "distributor": package.manifest["release"]["data"]["distributor"],
    }
    if package.receipt and package.receipt != receipt:
        raise HTTPException(409, "Consegna gia' registrata: storico immutabile.")
    if not package.receipt:
        package.receipt = receipt
        release = get(session, Release, package.release_id)
        release.state, release.state_source = "submitted", "manual"
        session.add(
            AuditEvent(
                kind="distribution.submitted",
                subject=f"package:{package.id}",
                detail=f"user={user.id}",
            )
        )
        g.touch(session, *[m.track_id for m in d.members(session, release)])
    session.commit()
    return {"ok": True}


class StateIn(d.Input):
    state: Literal["processing", "published", "needs_correction"]
    note: str = Field(min_length=1, max_length=2000)
    actual_date: date | None = None


@router.post(
    "/api/catalog/releases/{release_id}/state", dependencies=[Depends(require_csrf)]
)
def set_state(
    release_id: int,
    payload: StateIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    g.vault_lock(session)
    release = get(session, Release, release_id)
    receipt = session.scalar(
        select(DistributionPackage.id).where(
            DistributionPackage.release_id == release_id,
            DistributionPackage.receipt.is_not(None),
        )
    )
    if receipt is None:
        raise HTTPException(409, "Registrare prima una consegna.")
    if payload.actual_date and payload.actual_date > date.today():
        raise HTTPException(409, "La data effettiva non puo essere futura.")
    if payload.state == "published" and not payload.actual_date:
        raise HTTPException(409, "Indicare la data di pubblicazione effettiva.")
    release.state, release.state_source = payload.state, "manual"
    if payload.actual_date:
        release.data = {**release.data, "actual_date": payload.actual_date.isoformat()}
    session.add(
        AuditEvent(
            kind="release.state",
            subject=f"release:{release_id}",
            detail=f"user={user.id} {payload.state}: {payload.note}",
        )
    )
    g.touch(session, *[m.track_id for m in d.members(session, release)])
    session.commit()
    return {"ok": True}


class IdentifierIn(d.Input):
    track_id: int | None = Field(default=None, ge=1)
    release_id: int | None = Field(default=None, ge=1)
    kind: str = Field(max_length=32)
    value: str = Field(min_length=1, max_length=1024)
    source: str = Field(default="manuale", min_length=1, max_length=255)


def identifier_dict(row):
    return {
        "id": row.id,
        "track_id": row.track_id,
        "release_id": row.release_id,
        "kind": row.kind,
        "value": row.value,
        "source": row.source,
        "status": row.status,
    }


TRACK_CODE_KINDS = (
    ("isrc", "ISRC", "Identifica la registrazione. Es. ITB252400001"),
    ("spotify_track", "Link Spotify della traccia", "https://open.spotify.com/track/…"),
    (
        "distributor_track",
        "Riferimento del distributore",
        "Codice interno del distributore",
    ),
    ("youtube_video", "YouTube · video", "https://youtu.be/…"),
    ("youtube_music", "YouTube Music", "https://music.youtube.com/watch?v=…"),
    ("apple_music", "Apple Music", "https://music.apple.com/it/…"),
    ("itunes", "iTunes Store", "https://itunes.apple.com/it/…"),
    ("deezer", "Deezer", "https://www.deezer.com/track/…"),
    ("store_url", "Altro collegamento", "https://…"),
)
RELEASE_CODE_KINDS = (
    ("upc", "UPC/EAN", "12 o 13 cifre"),
    ("spotify_album", "Link Spotify dell'album", "https://open.spotify.com/album/…"),
    ("distributor_release", "Riferimento release", "Codice interno del distributore"),
)
# La fonte non si chiede piu' (SIP-0058): era ricopiata a mano ogni volta ed
# e' sempre il distributore in uso.
CODE_SOURCE = "distributore"


def codes_for(session: Session, track: Track, releases: list) -> dict:
    """I codici del brano e della sua release, tutti insieme (SIP-0058)."""
    rows = list(
        session.scalars(
            select(CatalogIdentifier).where(
                (CatalogIdentifier.track_id == track.id)
                | CatalogIdentifier.release_id.in_([r["id"] for r in releases] or [0])
            )
        )
    )
    by_kind = {row.kind: row for row in rows if row.status == "accepted"}
    by_kind.update({row.kind: row for row in rows if row.status != "accepted"} | by_kind)

    def block(kinds, subject_id, subject):
        def displayed_value(kind: str) -> str:
            if kind not in by_kind:
                return ""
            value = by_kind[kind].value
            if kind.startswith("spotify_"):
                ref = spotify.extract_ref(value)
                if ref:
                    return spotify.public_url(ref.ref_id, ref.ref_type) or value
            return value

        return [
            {
                "kind": kind,
                "label": label,
                "hint": hint,
                "value": displayed_value(kind),
                "status": by_kind[kind].status if kind in by_kind else "",
                "subject": subject,
                "subject_id": subject_id,
            }
            for kind, label, hint in kinds
        ]

    release_id = releases[0]["id"] if releases else None
    return {
        "track": block(TRACK_CODE_KINDS, track.id, "track"),
        # Senza release non c'e' niente a cui i suoi codici appartengano.
        "release": block(RELEASE_CODE_KINDS, release_id, "release") if release_id else [],
        "release_title": releases[0]["title"] if releases else "",
        # Cio' che c'e' ma non ha piu' una riga: si vede e si cancella.
        "other": [
            {"kind": row.kind, "value": row.value, "id": row.id}
            for row in rows
            if row.kind not in {k for k, _, _ in TRACK_CODE_KINDS + RELEASE_CODE_KINDS}
        ],
    }


class LinkLookup(d.Input):
    isrc: str = Field(min_length=12, max_length=15)


@router.post(
    "/api/catalog/tracks/{track_id}/store-links", dependencies=[Depends(require_csrf)]
)
def lookup_store_links(
    track_id: int,
    payload: LinkLookup,
    session: Session = Depends(get_session),
):
    get(session, Track, track_id)
    try:
        return store_links.lookup(payload.isrc, get_settings().sp_musicfetch_token)
    except archive.ArchiveError as exc:
        raise HTTPException(400, str(exc)) from exc


class CodeIn(d.Input):
    kind: str = Field(max_length=32)
    value: str = Field(default="", max_length=1024)


class CodesIn(d.Input):
    codes: list[CodeIn] = Field(default_factory=list, max_length=40)
    release_id: int | None = Field(default=None, ge=1)
    # Chi porta il brano sugli store: sta accanto al riferimento che assegna
    # (SIP-0059), e si guardano insieme.
    distributor: str | None = Field(default=None, max_length=255)
    spotify_url: str | None = Field(default=None, max_length=512)
    smartlink_url: str | None = Field(default=None, max_length=512)


@router.put("/api/catalog/tracks/{track_id}/codici", dependencies=[Depends(require_csrf)])
def save_codes(
    track_id: int,
    payload: CodesIn,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    """Salva la tabella dei codici in un gesto (SIP-0058).

    Proporre e confermare avvenivano in due passi per via delle verifiche sui
    duplicati: quelle restano, ma non c'e' motivo di chiedere due gesti.
    """
    track = get(session, Track, track_id)
    if payload.spotify_url is not None:
        ref = spotify.extract_ref(payload.spotify_url)
        if payload.spotify_url and ref is None:
            raise HTTPException(
                400,
                "Link Spotify non riconosciuto: serve un link a un brano o "
                "a un album/singolo.",
            )
        track.spotify_ref_id = ref.ref_id if ref else None
        track.spotify_ref_type = ref.ref_type if ref else None
    if payload.smartlink_url is not None:
        track.smartlink_url = payload.smartlink_url or None
    if payload.distributor is not None:
        catalog = dict(track.catalog or {})
        catalog["distributor"] = payload.distributor.strip()
        track.catalog = catalog
    releases = [
        r
        for r in session.scalars(
            select(Release).join(ReleaseTrack).where(ReleaseTrack.track_id == track.id)
        )
    ]
    release_ids = {release.id for release in releases}
    if payload.release_id is not None and payload.release_id not in release_ids:
        raise HTTPException(409, "La release scelta non contiene questo brano.")
    release_id = payload.release_id or (releases[0].id if releases else None)
    track_kinds = {k for k, _, _ in TRACK_CODE_KINDS}

    existing = {
        row.kind: row
        for row in session.scalars(
            select(CatalogIdentifier).where(
                (CatalogIdentifier.track_id == track.id)
                | (
                    CatalogIdentifier.release_id == release_id
                    if release_id
                    else CatalogIdentifier.id.is_(None)
                )
            )
        )
    }

    for code in payload.codes:
        value = code.value.strip()
        current = existing.get(code.kind)
        if not value:
            # Cancellare il valore rimuove il codice; una riga vuota che era
            # vuota non scrive niente.
            if current is not None:
                session.delete(current)
            continue
        if current is not None and current.value == value:
            continue
        if current is not None:
            session.delete(current)
            session.flush()
        on_track = code.kind in track_kinds
        if not on_track and release_id is None:
            raise HTTPException(409, "Questo codice richiede una release.")
        row = d.propose_id(
            session,
            track_id=track.id if on_track else None,
            release_id=None if on_track else release_id,
            kind=code.kind,
            value=value,
            source=CODE_SOURCE,
        )
        d.confirm_id(session, row, user.id, replace=True)

    session.commit()
    return {"ok": True}


@router.post("/api/catalog/identifiers/propose", dependencies=[Depends(require_csrf)])
def propose(payload: list[IdentifierIn], session: Session = Depends(get_session)):
    if len(payload) > 500:
        raise HTTPException(413, "Massimo 500 righe per import.")
    rows = [d.propose_id(session, **i.model_dump()) for i in payload]
    session.commit()
    return [identifier_dict(row) for row in rows]


class ConfirmId(d.Input):
    replace_conflict: bool = False


@router.post(
    "/api/catalog/identifiers/{identifier_id}/confirm",
    dependencies=[Depends(require_csrf)],
)
def confirm_identifier(
    identifier_id: int,
    payload: ConfirmId,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    row = get(session, CatalogIdentifier, identifier_id)
    d.confirm_id(session, row, user.id, payload.replace_conflict)
    session.commit()
    return identifier_dict(row)


def legacy_album_candidates(session: Session) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for track in session.scalars(select(Track).where(Track.spotify_ref_type == "album")):
        if track.spotify_ref_id:
            groups.setdefault(track.spotify_ref_id, []).append(
                {"id": track.id, "title": track.title}
            )
    return [{"spotify_album": key, "tracks": tracks} for key, tracks in groups.items()]


@router.get("/api/catalog/tracks/{track_id}/midi-complete")
def download_complete_midi(
    track_id: int,
    run_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
):
    # SIP-0006: single-user catalog, authenticated access; no Track ownership model.
    # Resolve the separation within this track, never accept arbitrary asset IDs.
    g.vault_lock(session)
    track = get(session, Track, track_id)
    media = [
        media_dict(session, row)
        for row in session.scalars(
            select(TrackMedia)
            .where(TrackMedia.track_id == track.id)
            .order_by(TrackMedia.id.desc())
        )
    ]
    run = next(
        (r for r in _stem_runs(session, track.id, media) if r["id"] == run_id), None
    )
    if run is None:
        raise HTTPException(404, "Separazione non disponibile per questo brano.")
    sources = [get(session, TrackMedia, row["id"]) for row in run["media"]]
    data = stem_midi.complete(session, track, sources)
    filename = f"{Path(mp3_export.safe_filename('', track.title)).stem}-midi-completo.mid"
    return Response(
        content=data,
        media_type="audio/midi",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
