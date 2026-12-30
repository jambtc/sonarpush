"""Production metadata must never advertise a development origin."""

import json
from xml.etree import ElementTree

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings

PUBLIC_ORIGIN = "https://sonarpush.example"


@pytest.mark.parametrize("environment", ["prod", "production", " PROD "])
@pytest.mark.parametrize("origin", [PUBLIC_ORIGIN, PUBLIC_ORIGIN + "/"])
def test_production_accepts_public_https_origin(monkeypatch, environment, origin):
    monkeypatch.setenv("SP_ENV", environment)
    monkeypatch.setenv("SP_BASE_URL", origin)
    settings = Settings(_env_file=None)
    assert settings.sp_base_url == origin


@pytest.mark.parametrize("origin", [
    "", "http://sonarpush.example", "http://localhost:30210",
    "https://localhost", "https://localhost.", "https://studio.localhost",
    "https://studio.local", "https://127.0.0.1", "https://10.0.0.1",
    "https://[::1]", "https://internal", "//sonarpush.example",
    "https://user:password@sonarpush.example", "https://sonarpush.example/path",
    "https://sonarpush.example?query=1", "https://sonarpush.example#fragment",
    "https://sonarpush.example:30210", "https://sonarpush.example:bad",
    "https://sonarpush.example/\n", "https://sonarpush.example\\\\@localhost",
])
def test_production_rejects_non_public_or_malformed_origin(monkeypatch, origin):
    monkeypatch.setenv("SP_ENV", "prod")
    monkeypatch.setenv("SP_BASE_URL", origin)
    with pytest.raises(
        ValidationError, match="SP_BASE_URL must be a public HTTPS origin",
    ):
        Settings(_env_file=None)


def test_production_rejects_missing_base_url(monkeypatch):
    monkeypatch.setenv("SP_ENV", "prod")
    monkeypatch.delenv("SP_BASE_URL", raising=False)
    with pytest.raises(ValidationError, match="SP_BASE_URL"):
        Settings(_env_file=None)


def test_invalid_production_config_hides_secret_input(monkeypatch):
    monkeypatch.setenv("SP_ENV", "prod")
    monkeypatch.setenv("SP_BASE_URL", "http://localhost:30210")
    monkeypatch.setenv("DB_PASSWORD", "synthetic-private-database-value")
    monkeypatch.setenv("SP_SECRET_KEY", "synthetic-private-session-value")
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)
    assert "synthetic-private" not in str(error.value)
    assert "input_value" not in str(error.value)


def test_development_keeps_local_default(monkeypatch):
    monkeypatch.setenv("SP_ENV", "dev")
    monkeypatch.delenv("SP_BASE_URL", raising=False)
    assert Settings(_env_file=None).sp_base_url == "http://localhost:30210"


def test_index_urls_use_validated_production_origin(client, monkeypatch):
    origin = Settings(
        _env_file=None, sp_env="prod", sp_base_url=PUBLIC_ORIGIN,
    ).sp_base_url
    monkeypatch.setattr(get_settings(), "sp_base_url", origin)
    page = client.get("/", headers={"host": "untrusted.example"})
    assert page.status_code == 200
    home = origin + "/"
    assert f'rel="canonical" href="{home}"' in page.text
    assert f'property="og:url" content="{home}"' in page.text
    structured = page.text.split('type="application/ld+json">')[1].split("</script>")[0]
    assert json.loads(structured)["url"] == home
    assert "untrusted.example" not in page.text
    assert f"Sitemap: {home}sitemap.xml" in client.get("/robots.txt").text
    sitemap = ElementTree.fromstring(client.get("/sitemap.xml").content)
    assert [loc.text for loc in sitemap.findall(".//{*}loc")] == [home]
