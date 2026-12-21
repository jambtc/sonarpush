"""Pagine (SIP-0014, SIP-0023).

Homepage: elenco paginato dei brani con stato e prossima azione. Il percorso
guidato che viveva su `/lavorazione` e' uscito dal prodotto (SIP-0045): ogni
suo passo esisteva anche nella scheda a tab, e la convivenza costava.
L'archivio resta materiale di consultazione, distinto dall'elenco conclusi.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import require_csrf, require_user
from app.config import get_settings
from app.db import get_session
from app.models import Asset, AuditEvent, Campaign, GenerationJob, Track, User
from app.services import generation, track_collections, track_deletion
from app.services import tracklist as tl
from app.web import templates

router = APIRouter(tags=["ui"])


def _clean(**params: object) -> dict[str, object]:
    return {k: v for k, v in params.items() if v not in (None, "")}


@router.get("/", response_class=HTMLResponse)
def homepage(
    request: Request,
    # Resta solo per i segnalibri al percorso rimosso (SIP-0045): i suoi altri
    # parametri non avevano dove portare e non si fingono accettati.
    track: int | None = None,
    vista: str = "aperti",
    q: str = "",
    stato: str | None = None,
    ordina: str = "release_date",
    direzione: str = "desc",
    pagina: int = 1,
    per_pagina: int = 25,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> Response:
    if track:
        # Un segnalibro al percorso guidato conteneva il brano: portarci
        # sopra e' piu' utile che scaricare chi arriva sull'elenco (SIP-0045).
        return RedirectResponse(url=f"/brani/{track}", status_code=307)

    result = tl.paginate(
        session,
        view=vista,
        q=q,
        status=stato,
        sort=ordina,
        order=direzione,
        page=pagina,
        page_size=per_pagina,
    )
    catalog_empty = session.scalar(select(func.count(Track.id))) == 0

    def page_url(**overrides: object) -> str:
        base = {
            "vista": result["view"],
            "q": result["q"] or None,
            "stato": result["status"],
            "ordina": result["sort"],
            "direzione": result["order"],
            "pagina": result["page"],
            "per_pagina": result["page_size"],
        }
        base.update(overrides)
        return "/?" + urlencode(_clean(**base))

    return templates.TemplateResponse(
        request=request,
        name="homepage.html",
        context={
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "result": result,
            "catalog_empty": catalog_empty,
            "page_sizes": tl.PAGE_SIZES,
            "status_labels": tl.STATUS_LABELS,
            "page_url": page_url,
            "summary": tl.summary(session),
            # Le playlist servono al comando che aggiunge un brano (SIP-0052).
            "collections": track_collections.list_all(session),
            # Same master and preview route as the collections player (SIP-0084).
            "listen": {
                row.track.id: track_collections.track_payload(session, row.track)
                for row in result["rows"]
            },
        },
    )


class Conclude(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(default="", max_length=1000)
    expected_updated_at: datetime


class Reopen(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: datetime


class DeleteTrack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: datetime


@router.post("/api/tracks/{track_id}/conclude", dependencies=[Depends(require_csrf)])
def conclude_track(
    track_id: int,
    payload: Conclude,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> dict[str, object]:
    track = session.get(Track, track_id)
    if track is None:
        raise HTTPException(404, "Brano inesistente.")
    tl.conclude(session, track, user.id, payload.reason, payload.expected_updated_at)
    session.commit()
    return {"ok": True, "updated_at": track.updated_at.isoformat()}


@router.post("/api/tracks/{track_id}/reopen", dependencies=[Depends(require_csrf)])
def reopen_track(
    track_id: int,
    payload: Reopen,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> dict[str, object]:
    track = session.get(Track, track_id)
    if track is None:
        raise HTTPException(404, "Brano inesistente.")
    tl.reopen(session, track, user.id, payload.expected_updated_at)
    session.commit()
    return {"ok": True, "updated_at": track.updated_at.isoformat()}


@router.delete("/api/tracks/{track_id}", dependencies=[Depends(require_csrf)])
def delete_track(
    track_id: int,
    payload: DeleteTrack,
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> dict[str, object]:
    track = session.get(Track, track_id)
    if track is None:
        raise HTTPException(404, "Brano inesistente.")
    try:
        plan = track_deletion.prepare(
            session, track, user.id, payload.expected_updated_at
        )
        session.commit()
    except track_deletion.TrackDeletionError as exc:
        raise tl.TrackListError(str(exc)) from exc
    except Exception:
        session.rollback()
        if "plan" in locals():
            plan.restore()
        raise
    plan.destroy()
    return {"ok": True, "files": len(plan.files), "bytes": plan.bytes}


@router.get("/archivio", response_class=HTMLResponse)
def archive(
    request: Request,
    job_page: int = Query(default=1, ge=1),
    session: Session = Depends(get_session),
    user: User = Depends(require_user),
) -> HTMLResponse:
    job_query = (
        session.query(GenerationJob, Track)
        .join(Campaign, GenerationJob.campaign_id == Campaign.id)
        .join(Track, Campaign.track_id == Track.id)
    )
    job_total = job_query.count()
    job_pages = max(1, (job_total + 49) // 50)
    job_page = min(job_page, job_pages)
    job_rows = (
        job_query.order_by(GenerationJob.id.desc())
        .offset((job_page - 1) * 50)
        .limit(50)
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="archive.html",
        context={
            "settings": get_settings(),
            "user": user,
            "csrf_token": request.session.get("csrf", ""),
            "tracks": session.query(Track).order_by(Track.created_at.desc()).all(),
            "track_cover": generation.track_cover,
            "campaigns": session.query(Campaign)
            .options(selectinload(Campaign.drafts), selectinload(Campaign.track))
            .order_by(Campaign.created_at.desc())
            .limit(25)
            .all(),
            "assets": session.query(Asset)
            .order_by(Asset.created_at.desc())
            .limit(50)
            .all(),
            "generation_jobs": job_rows,
            "job_page": job_page,
            "job_pages": job_pages,
            "job_total": job_total,
            "events": session.query(AuditEvent)
            .order_by(AuditEvent.created_at.desc())
            .limit(60)
            .all(),
        },
    )
