"""Client LLM provider-agnostico (SIP-0007).

Cambiare provider deve costare una variabile in .env, non una patch al codice.
Ogni agente dichiara il prompt; questo modulo si occupa solo del trasporto e
del fallback quando l'LLM e' spento o irraggiungibile.
"""

from __future__ import annotations

import httpx

from app.config import get_settings


class LlmUnavailable(RuntimeError):
    """L'LLM e' disabilitato o non ha risposto. Il chiamante usa i template."""


def _timeout() -> httpx.Timeout:
    seconds = get_settings().sp_llm_timeout_ms / 1000
    return httpx.Timeout(seconds, connect=10.0)


def generate(prompt: str, *, analysis: bool = False) -> str:
    """Ritorna il testo generato. Solleva LlmUnavailable se non e' possibile.

    `analysis=True` seleziona il modello piu' capace configurato per gli
    agenti di strategia, che tollerano latenze molto piu' alte.
    """
    settings = get_settings()

    if not settings.sp_llm_enabled:
        raise LlmUnavailable("SP_LLM_ENABLED=0")

    model = settings.analysis_model if analysis else settings.sp_llm_model
    provider = settings.sp_llm_provider.lower()

    try:
        if provider == "ollama":
            return _ollama(prompt, model)
        if provider in {"groq", "openai-compatible"}:
            return _openai_compatible(prompt, model)
        if provider == "gemini":
            return _gemini(prompt, model)
        if provider == "anthropic":
            return _anthropic(prompt, model)
    except httpx.HTTPError as exc:
        raise LlmUnavailable(f"{provider}: {exc}") from exc

    raise LlmUnavailable(f"provider sconosciuto: {provider}")


def _ollama(prompt: str, model: str) -> str:
    settings = get_settings()
    response = httpx.post(
        settings.sp_llm_endpoint,
        # Reasoning models would spend the whole timeout thinking; models
        # without reasoning accept the flag and ignore it.
        json={"model": model, "prompt": prompt, "stream": False, "think": False},
        timeout=_timeout(),
    )
    response.raise_for_status()
    return response.json().get("response", "").strip()


def _openai_compatible(prompt: str, model: str) -> str:
    settings = get_settings()
    response = httpx.post(
        settings.sp_llm_endpoint,
        headers={"Authorization": f"Bearer {settings.sp_llm_api_key}"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=_timeout(),
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"].strip()


def _gemini(prompt: str, model: str) -> str:
    settings = get_settings()
    response = httpx.post(
        f"{settings.sp_llm_endpoint.rstrip('/')}/{model}:generateContent",
        params={"key": settings.sp_llm_api_key},
        json={"contents": [{"parts": [{"text": prompt}]}]},
        timeout=_timeout(),
    )
    response.raise_for_status()
    payload = response.json()
    return payload["candidates"][0]["content"]["parts"][0]["text"].strip()


def _anthropic(prompt: str, model: str) -> str:
    settings = get_settings()
    response = httpx.post(
        settings.sp_llm_endpoint,
        headers={
            "x-api-key": settings.sp_llm_api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": model,
            "max_tokens": 2048,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=_timeout(),
    )
    response.raise_for_status()
    return response.json()["content"][0]["text"].strip()
