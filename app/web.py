"""Shared Jinja environment and Vite asset manifest (SIP-0031)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.templating import Jinja2Templates

from app.services.derivative_origin import local_time

_MANIFEST = Path("app/static/dist/.vite/manifest.json")


def vite_entry(name: str) -> dict[str, object]:
    """Return same-origin assets, with legacy CSS fallback for tests."""
    try:
        manifest = json.loads(_MANIFEST.read_text(encoding="utf-8"))
        entry = manifest[name]
    except (FileNotFoundError, KeyError, json.JSONDecodeError):
        return {"available": False, "file": None, "css": ["/static/app.css"]}
    return {
        "available": True,
        "file": f"/static/dist/{entry['file']}",
        "css": [f"/static/dist/{path}" for path in entry.get("css", [])],
    }


templates = Jinja2Templates(directory="app/templates")
templates.env.globals["vite_entry"] = vite_entry


# English message keys with Italian translations for the current application UI.
_MESSAGES = json.loads(
    (Path(__file__).parent / "locales" / "it.json").read_text(encoding="utf-8")
)


def translate(message: str) -> str:
    return _MESSAGES.get(message, message)


def translate_format(message: str, params: dict | None = None) -> str:
    """Testo tradotto con i valori gia' formattati dal chiamante.

    Se la voce di catalogo ha un segnaposto che i valori non prevedono si
    ricade sulla sorgente inglese: una traduzione sbagliata deve degradare il
    testo, non far fallire la pagina con un errore 500.
    """
    values = params or {}
    for candidate in (translate(message), message):
        try:
            return candidate.format(**values)
        except (KeyError, IndexError, ValueError):
            continue
    return message


templates.env.globals["translate"] = translate
templates.env.globals["translate_format"] = translate_format
templates.env.filters["local_time"] = local_time
