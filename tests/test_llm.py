"""Ollama transport of the LLM client (SIP-0007, SIP-0082)."""

from __future__ import annotations

import httpx
import pytest

from app.agents import llm
from app.config import get_settings

ENDPOINT = "http://ollama.test:11434/api/generate"


@pytest.fixture(autouse=True)
def ollama_settings(monkeypatch):
    monkeypatch.setenv("SP_LLM_ENABLED", "1")
    monkeypatch.setenv("SP_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("SP_LLM_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("SP_LLM_MODEL", "test-model")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _reply(status: int, payload: dict) -> httpx.Response:
    return httpx.Response(
        status, json=payload, request=httpx.Request("POST", ENDPOINT)
    )


def test_ollama_is_called_at_the_configured_endpoint_without_reasoning(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs["json"]))
        return _reply(200, {"response": " testo "})

    monkeypatch.setattr(llm.httpx, "post", fake_post)

    assert llm.generate("scrivi") == "testo"
    assert calls == [
        (
            ENDPOINT,
            {
                "model": "test-model",
                "prompt": "scrivi",
                "stream": False,
                "think": False,
            },
        )
    ]


def test_an_unreachable_ollama_is_reported_as_unavailable(monkeypatch):
    def refuse(url, **kwargs):
        raise httpx.ConnectError("name resolution failed")

    monkeypatch.setattr(llm.httpx, "post", refuse)

    with pytest.raises(llm.LlmUnavailable):
        llm.generate("scrivi")


def test_a_missing_model_is_reported_as_unavailable(monkeypatch):
    monkeypatch.setattr(
        llm.httpx,
        "post",
        lambda url, **kwargs: _reply(404, {"error": "model not found"}),
    )

    with pytest.raises(llm.LlmUnavailable):
        llm.generate("scrivi")
