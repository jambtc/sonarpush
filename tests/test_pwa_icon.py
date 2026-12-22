"""SIP-0093: the home screen icon is found from any page, the login too."""

from __future__ import annotations

from pathlib import Path

import pytest

ICON = Path("app/static/icons/apple-touch-icon.png").read_bytes()


def _head(page: str) -> str:
    return page.split("</head>", 1)[0]


def test_the_login_page_declares_icon_and_manifest(client):
    head = _head(client.get("/login").text)
    assert (
        '<link rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png">' in head
    )
    assert '<link rel="manifest" href="/manifest.webmanifest">' in head
    assert 'name="apple-mobile-web-app-title" content="sonarpush"' in head


def test_app_pages_still_declare_them_once(logged_client):
    head = _head(logged_client.get("/").text)
    assert head.count('rel="apple-touch-icon"') == 1
    assert head.count('rel="manifest"') == 1


@pytest.mark.parametrize(
    "path", ["/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"]
)
def test_ios_finds_the_icon_at_the_root_without_logging_in(client, path):
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == ICON
