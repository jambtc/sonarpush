"""Login e logout (SIP-0006)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.api.deps import current_user, require_csrf
from app.db import get_session
from app.models import User
from app.services.auth import csrf_ok, new_csrf_token
from app.web import templates

router = APIRouter(tags=["auth"])


def _safe_next(raw: str | None) -> str:
    """Accetta solo percorsi interni.

    Senza questo controllo `?next=https://altro-sito` trasformerebbe il login
    in un redirect aperto, comodo per il phishing.
    """
    if not raw or not raw.startswith("/") or raw.startswith("//"):
        return "/"
    return raw


# response_model=None: il tipo di ritorno e' un'unione di Response, che FastAPI
# proverebbe a trattare come schema Pydantic.
@router.get("/login", response_class=HTMLResponse, response_model=None)
def login_form(
    request: Request,
    next: str | None = None,
    user: User | None = Depends(current_user),
) -> HTMLResponse | RedirectResponse:
    if user is not None:
        return RedirectResponse("/", status_code=status.HTTP_303_SEE_OTHER)

    token = new_csrf_token()
    request.session["csrf"] = token

    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"csrf_token": token, "next": _safe_next(next), "error": None},
        status_code=status.HTTP_200_OK,
    )


@router.post("/login", response_model=None)
def login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(...),
    next: str = Form(default="/"),
    session: Session = Depends(get_session),
) -> HTMLResponse | RedirectResponse:
    # Importato qui per non creare un ciclo: services/auth importa i modelli,
    # non le rotte.
    from app.services.auth import authenticate

    def rendered(message: str, code: int) -> HTMLResponse:
        token = new_csrf_token()
        request.session["csrf"] = token
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "csrf_token": token,
                "next": _safe_next(next),
                "error": message,
            },
            status_code=code,
        )

    if not csrf_ok(request.session.get("csrf"), csrf_token):
        return rendered("Sessione scaduta, riprova.", status.HTTP_403_FORBIDDEN)

    client_ip = request.client.host if request.client else "unknown"
    outcome = authenticate(session, email, password, client_ip)

    if outcome.blocked:
        minutes = max(1, outcome.retry_after // 60)
        return rendered(
            f"Troppi tentativi. Riprova fra {minutes} minuti.",
            status.HTTP_429_TOO_MANY_REQUESTS,
        )

    if not outcome.ok:
        return rendered("Credenziali non valide.", status.HTTP_401_UNAUTHORIZED)

    assert outcome.user is not None
    # Sessione rigenerata dopo il login: un id di sessione noto prima
    # dell'autenticazione non deve restare valido dopo (session fixation).
    request.session.clear()
    request.session["user_id"] = outcome.user.id
    request.session["csrf"] = new_csrf_token()

    return RedirectResponse(_safe_next(next), status_code=status.HTTP_303_SEE_OTHER)


@router.post("/logout", dependencies=[Depends(require_csrf)])
def logout(request: Request) -> RedirectResponse:
    request.session.clear()
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
