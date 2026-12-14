"""Un collegamento con l'aspetto di un comando deve sembrarlo davvero."""

from __future__ import annotations

import re
from pathlib import Path

import pytest


def _rule(name: str) -> str:
    css = Path("frontend/styles/app.css").read_text()
    match = re.search(rf"\n\.{re.escape(name)} \{{(.*?)\}}", css, re.DOTALL)
    assert match, f"regola .{name} non trovata"
    return match.group(1)


def test_the_button_class_stands_on_its_own():
    """Descriveva solo altezza e raggio, contando sullo stile di <button>:

    un <a class="button"> restava un collegamento, blu e sottolineato.
    """
    rule = _rule("button")
    for prop in ("text-decoration", "background", "color", "padding", "font-weight"):
        assert prop in rule, prop
    assert "none" in rule.split("text-decoration", 1)[1].split(";", 1)[0]


@pytest.mark.parametrize(
    "template",
    sorted(str(p) for p in Path("app/templates").glob("*.html")),
)
def test_every_link_button_carries_the_class(template):
    """Il difetto si ripresenta se si scrive un comando in un altro modo."""
    markup = Path(template).read_text()
    for match in re.finditer(r'<a class="([^"]*)"', markup):
        classes = match.group(1).split()
        if "button-primary" in classes or "button-ghost" in classes:
            assert "button" in classes, (template, match.group(1))
