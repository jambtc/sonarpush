"""Environment parsing for the numeric MP3 export settings."""

import pytest
from pydantic import ValidationError

from app.config import Settings

ID3 = ("SP_MP3_EXPORT_ID3_VERSION", "sp_mp3_export_id3_version")
COVER = ("SP_MP3_EXPORT_COVER_MAX_PX", "sp_mp3_export_cover_max_px")


@pytest.fixture(autouse=True)
def clean_mp3_env(monkeypatch):
    monkeypatch.delenv(ID3[0], raising=False)
    monkeypatch.delenv(COVER[0], raising=False)


@pytest.mark.parametrize(
    ("names", "raw", "expected"),
    [
        (ID3, "3", 3),
        (ID3, "4", 4),
        (COVER, "256", 256),
        (COVER, "512", 512),
        (COVER, "1000", 1000),
    ],
)
def test_documented_env_values_are_accepted(monkeypatch, names, raw, expected):
    env_name, field = names
    monkeypatch.setenv(env_name, raw)

    value = getattr(Settings(_env_file=None), field)

    assert value == expected
    assert type(value) is int


@pytest.mark.parametrize(
    ("names", "raw"),
    [
        *[(ID3, raw) for raw in ("", "abc", "2", "5", "256", "03", "3.0", " 3", "+3")],
        *[
            (COVER, raw)
            for raw in ("", "large", "0", "3", "257", "0512", "512.0", "1_000")
        ],
    ],
)
def test_invalid_env_values_are_rejected(monkeypatch, names, raw):
    env_name, field = names
    monkeypatch.setenv(env_name, raw)

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)

    assert [item["loc"] for item in error.value.errors()] == [(field,)]


def test_defaults_are_preserved():
    settings = Settings(_env_file=None)

    assert settings.sp_mp3_export_id3_version == 3
    assert settings.sp_mp3_export_cover_max_px == 512


def test_integer_constructor_values_are_preserved():
    settings = Settings(
        _env_file=None,
        sp_mp3_export_id3_version=4,
        sp_mp3_export_cover_max_px=1000,
    )

    assert settings.sp_mp3_export_id3_version == 4
    assert settings.sp_mp3_export_cover_max_px == 1000
