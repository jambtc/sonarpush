"""Entrypoint FastAPI."""

import mimetypes

from fastapi import FastAPI
from fastapi.exception_handlers import http_exception_handler
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.api import assets, auth, campaigns, catalog, health, pwa, ui
from app.api.deps import LoginRequired, login_required_handler
from app.config import get_settings
from app.web import templates

# L'immagine base non ha .woff2 nel registro mimetypes: senza, StaticFiles
# lo serve con un content-type generico e alcuni browser scartano il font.
mimetypes.add_type("font/woff2", ".woff2")

settings = get_settings()

app = FastAPI(
    title="sonarpush",
    description="Promozione musicale organica con agenti AI e asset effimeri.",
    version="0.1.0",
    debug=settings.sp_debug,
)

app.add_middleware(
    SessionMiddleware,
    secret_key=settings.sp_secret_key,
    session_cookie=settings.sp_session_cookie_name,
    max_age=settings.sp_session_max_age_seconds,
    same_site="lax",
    https_only=settings.session_https_only,
)

@app.middleware("http")
async def request_ceiling(request, call_next):
    """Tetto alle richieste (SIP-0054), piu' stretto per le lavorazioni."""
    from fastapi.responses import JSONResponse

    from app.services import rate_limit

    path = request.url.path
    if not rate_limit.counts(path):
        return await call_next(request)

    job = rate_limit.is_job_request(request.method, path)
    identity = rate_limit.identity_of(
        request.cookies.get(settings.sp_session_cookie_name),
        request.client.host if request.client else None,
    )
    allowed, retry_after, first = rate_limit.check(
        rate_limit.redis_or_none(), identity, job
    )
    if allowed:
        return await call_next(request)
    if first:
        _record_ceiling(identity, job, path)
    return JSONResponse(
        status_code=429,
        content={"detail": "Troppe richieste. Riprova fra poco."},
        headers={"Retry-After": str(retry_after)},
    )


def _record_ceiling(identity: str, job: bool, path: str) -> None:
    from app.db import SessionLocal
    from app.models import AuditEvent

    try:
        with SessionLocal() as session:
            session.add(
                AuditEvent(
                    kind="rate_limit.exceeded",
                    subject=identity,
                    detail=f"job={job} path={path}",
                )
            )
            session.commit()
    except Exception:
        # Un audit che non si scrive non deve trasformare un 429 in un 500.
        pass


app.add_exception_handler(LoginRequired, login_required_handler)


@app.exception_handler(404)
async def not_found(request, exc):
    """Render a generic page only for browser navigation."""
    if (
        request.method != "GET"
        or request.url.path.lstrip("/").partition("/")[0] in {"api", "static"}
        or "text/html" not in request.headers.get("accept", "").lower()
        or request.headers.get("sec-fetch-mode", "navigate") != "navigate"
    ):
        return await http_exception_handler(request, exc)
    return templates.TemplateResponse(
        request=request,
        name="not_found.html",
        status_code=404,
        headers={"Cache-Control": "no-store", "Vary": "Accept, Sec-Fetch-Mode"},
    )


class RevalidatedStatics(StaticFiles):
    """Statici che il browser deve rivalidare prima di riusarli.

    Senza `Cache-Control` un browser applica un'euristica sulla data di
    modifica e puo' riusare la copia vecchia senza chiedere: dopo un
    aggiornamento la pagina resta quella di prima, e il difetto non si vede
    dal server. I file del pacchetto Vite hanno l'impronta nel nome e possono
    restare in cache a lungo; questi no, perche' il nome non cambia mai.
    """

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if "/dist/assets/" in path or path.startswith("dist/assets/"):
            response.headers.setdefault(
                "Cache-Control", "public, max-age=31536000, immutable"
            )
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", RevalidatedStatics(directory="app/static"), name="static")

app.include_router(health.router)
app.include_router(pwa.router)
app.include_router(auth.router)
app.include_router(ui.router)
app.include_router(assets.router)
app.include_router(campaigns.router)

app.include_router(catalog.router)


@app.exception_handler(catalog.archive.ArchiveError)
async def archive_error(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(ui.tl.TrackListError)
async def tracklist_error(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(catalog.mp3_export.Mp3ExportError)
async def mp3_export_error(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(catalog.mastering.MasteringError)
async def mastering_error(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(catalog.cover_adapt.CoverAdaptError)
async def cover_adapt_error(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(catalog.stem_midi.MidiError)
async def midi_error(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(catalog.stems.StemsError)
async def stems_error(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(catalog.eq_mastering.EqMasteringError)
async def eq_mastering_error(request, exc):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": str(exc)})
