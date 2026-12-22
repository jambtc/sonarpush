"""Manifesto, service worker e icona della scheda (SIP-0060).

Tre file che devono stare sulla radice: il service worker perche' altrimenti
controlla solo la cartella da cui e' servito, gli altri due perche' i browser
li cercano li'.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from app.web import templates

router = APIRouter(tags=["pwa"])

STATIC = Path("app/static")
BUILD_MARKER = "__SONARPUSH_BUILD__"


@lru_cache(maxsize=1)
def build_id() -> str:
    """L'impronta del pacchetto costruito, che cambia a ogni rilascio.

    Il service worker si aggiorna solo se il suo file cambia: con una
    costante scritta a mano resterebbe identico fra due versioni, e il
    browser non avrebbe nessun aggiornamento da annunciare (SIP-0062).
    """
    digest = hashlib.sha256()
    manifest = STATIC / "dist" / ".vite" / "manifest.json"
    if manifest.is_file():
        digest.update(manifest.read_bytes())
    for name in ("sw.js", "pwa.js", "catalog.js", "app.css"):
        path = STATIC / name
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


@router.get("/manifest.webmanifest", include_in_schema=False)
def manifest() -> FileResponse:
    return FileResponse(
        STATIC / "manifest.webmanifest",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/sw.js", include_in_schema=False)
def service_worker() -> Response:
    # Dalla radice: da `/static/` controllerebbe solo quella cartella.
    source = (STATIC / "sw.js").read_text().replace(BUILD_MARKER, build_id())
    return Response(
        source,
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@router.get("/scaricati", response_class=HTMLResponse, include_in_schema=False)
def saved_tracks(request: Request) -> HTMLResponse:
    """Tracks saved on this phone (SIP-0095).

    The page reads only the phone's own storage and asks the server for
    nothing, so it needs no login and the service worker can keep it for
    use without network.
    """
    return templates.TemplateResponse(
        request=request,
        name="saved.html",
        context={},
        headers={"Cache-Control": "no-cache"},
    )


# iOS asks for these at the root when a page does not declare its icon, and
# draws a letter when they are missing (SIP-0093).
@router.get("/apple-touch-icon.png", include_in_schema=False)
@router.get("/apple-touch-icon-precomposed.png", include_in_schema=False)
def apple_touch_icon() -> FileResponse:
    return FileResponse(
        STATIC / "icons" / "apple-touch-icon.png",
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    return FileResponse(STATIC / "favicon.ico", media_type="image/x-icon")
