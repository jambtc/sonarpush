"""Dipendenze condivise dalle rotte (SIP-0006)."""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import User
from app.services.auth import csrf_ok


class LoginRequired(Exception):
    """Il browser va rimandato al login; le API rispondono 401."""


def current_user(
    request: Request, session: Session = Depends(get_session)
) -> User | None:
    user_id = request.session.get("user_id")
    if user_id is None:
        return None
    return session.get(User, user_id)


def require_user(user: User | None = Depends(current_user)) -> User:
    if user is None:
        raise LoginRequired()
    return user


async def require_csrf(request: Request) -> None:
    """Valida il token CSRF, dall'header o dal campo `csrf_token` del form.

    Il cookie di sessione e' `SameSite=lax`, che gia' copre le POST
    cross-site; il token e' la seconda barriera, quella che non dipende dal
    comportamento del browser.
    """
    token = request.headers.get("x-csrf-token")
    if token is None:
        # Starlette memorizza il form parsato: rileggerlo qui non consuma il
        # body per l'endpoint.
        form = await request.form()
        value = form.get("csrf_token")
        token = value if isinstance(value, str) else None

    if token is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "token CSRF mancante")
    if not csrf_ok(request.session.get("csrf"), token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "token CSRF non valido")


async def login_required_handler(request: Request, exc: Exception) -> RedirectResponse:
    """Browser al login, API a 401."""
    if request.url.path.startswith("/api/"):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "autenticazione richiesta")
    return RedirectResponse(
        url=f"/login?next={request.url.path}", status_code=status.HTTP_303_SEE_OTHER
    )
