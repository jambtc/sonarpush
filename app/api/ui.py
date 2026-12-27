"""Pagine (SIP-0014, SIP-0023).

Homepage: elenco paginato dei brani con stato e prossima azione. Il percorso
guidato che viveva su `/lavorazione` e' uscito dal prodotto (SIP-0045): ogni
suo passo esisteva anche nella scheda a tab, e la convivenza costava.
La pagina Archivio e' uscita anch'essa (SIP-0087): mostrava dati visibili
altrove o che nel lavoro non servono.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode
from xml.sax.saxutils import escape

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import LoginRequired, current_user, require_csrf, require_user
from app.config import get_settings
from app.db import get_session
from app.models import Track, User
from app.services import track_collections, track_deletion
from app.services import tracklist as tl
from app.web import templates

router = APIRouter(tags=["ui"])


def _clean(**params: object) -> dict[str, object]:
    return {k: v for k, v in params.items() if v not in (None, "")}


def _home_url() -> str:
    return get_settings().sp_base_url.rstrip("/") + "/"


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots() -> str:
    return (
        "User-agent: *\nDisallow: /\nAllow: /$\nAllow: /static/\n"
        "Allow: /favicon.ico\nAllow: /sitemap.xml\n"
        f"Sitemap: {_home_url()}sitemap.xml\n"
    )


@router.get("/sitemap.xml")
def sitemap() -> Response:
    return Response(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{escape(_home_url())}</loc></url></urlset>",
        media_type="application/xml",
    )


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
    user: User | None = Depends(current_user),
) -> Response:
    headers = {"Cache-Control": "private, no-store", "Vary": "Cookie"}
    if user is None:
        if request.query_params:
            raise LoginRequired()
        return templates.TemplateResponse(
            request=request,
            name="welcome.html",
            context={"home_url": _home_url()},
            headers=headers,
        )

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
        headers={**headers, "X-Robots-Tag": "noindex"},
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
    # Typed on the track page (same word as the audio deletion): lets an open
    # track be deleted and detaches it from releases shared with other tracks.
    confirmation: str | None = Field(default=None, max_length=32)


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
            session,
            track,
            user.id,
            payload.expected_updated_at,
            typed_consent=payload.confirmation == "ELIMINA",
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
