"""Agente di generazione contenuti (SIP-0008).

Produce hook, caption e hashtag: un testo per brano, valido ovunque. Fino al
2026-09-20 ne produceva uno per piattaforma, ma i quattro erano varianti dello
stesso annuncio e sceglierne una era lavoro in piu' senza una ragione.

Quando l'LLM non e' disponibile degrada su template deterministici: una
campagna non deve fermarsi perche' un modello locale era occupato (SIP-0007).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace

from app.agents.llm import LlmUnavailable
from app.agents.llm import generate as llm_generate
from app.config import get_settings

HOOK_LIMIT = 90
# Nessuna piattaforma dichiara un massimo che ci riguardi a queste lunghezze:
# la documentazione Meta, per dire, descrive il testo di un post senza
# indicarne uno (Graph API, page/feed, consultato il 2026-09-20). Il vincolo
# vero e' che un testo troppo lungo non viene letto. Scelta redazionale, e va
# detto ogni volta che il numero si legge.
CAPTION_LIMIT = 3000
HASHTAG_LIMIT = 10

URL = re.compile(r"\(?(?:https?://|www\.)\S+", re.IGNORECASE)
TRAILING_HASHTAGS = re.compile(r"(?:(?:^|\s+)#\w+)+\s*$")

STYLE = (
    "prima persona, spazio a un'emozione o a un ricordo legato al brano; "
    "niente tono da comunicato stampa"
)


@dataclass(frozen=True)
class ContentIdea:
    hook: str
    caption: str
    hashtags: str


@dataclass(frozen=True)
class GenerationResult:
    ideas: list[ContentIdea]
    source: str  # "llm:<modello>" oppure "template"


def build_prompt(
    title: str,
    variants: int,
    brief: str | None,
    smartlink: str | None,
    language: str,
) -> str:
    lines = [
        "Sei l'autore dei contenuti social di un artista musicale indipendente.",
        f"Brano: «{title}».",
        f"Stile: {STYLE}.",
        f"Lingua: {language}.",
    ]
    if brief:
        lines.append(f"Indicazioni dell'artista: {brief}")
    # The link is never given to the model: small models drop it or rewrite it.
    no_links = "Nella caption non scrivere indirizzi web ne' «link in bio»"
    if smartlink:
        no_links += ": il link al brano viene aggiunto da solo in fondo"

    lines += [
        "",
        f"Scrivi {variants} proposte diverse fra loro.",
        "Per ciascuna:",
        f"- hook: massimo {HOOK_LIMIT} caratteri, la frase sovraimpressa"
        " nei primi secondi;",
        "- caption: 2-4 righe, con una sola call to action, senza hashtag;",
        f"- hashtags: massimo {HASHTAG_LIMIT}, separati da spazio,"
        " ognuno con #.",
        "",
        "Non promettere numeri di ascolti, non citare classifiche, non inventare",
        "recensioni o riconoscimenti.",
        f"{no_links}.",
        "",
        "Rispondi SOLO con un array JSON, senza testo prima o dopo:",
        '[{"hook": "...", "caption": "...", "hashtags": "#uno #due"}]',
    ]
    return "\n".join(lines)


def parse_response(raw: str, variants: int) -> list[ContentIdea]:
    """Estrae le proposte dalla risposta del modello.

    I modelli piccoli antepongono spesso una frase di cortesia all'array: si
    isola il primo blocco `[...]` invece di pretendere una risposta pulita.
    """
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if match is None:
        raise ValueError("nessun array JSON nella risposta")

    payload = json.loads(match.group(0))
    if not isinstance(payload, list):
        raise ValueError("il JSON non e' un array")

    ideas: list[ContentIdea] = []
    for entry in payload[:variants]:
        if not isinstance(entry, dict):
            continue
        hook = str(entry.get("hook", "")).strip()
        caption = str(entry.get("caption", "")).strip()
        hashtags = str(entry.get("hashtags", "")).strip()
        caption, hashtags = _tidy(caption, hashtags)
        if not hook or not caption:
            continue
        ideas.append(_clamp(ContentIdea(hook, caption, hashtags)))

    if not ideas:
        raise ValueError("nessuna proposta utilizzabile")
    return ideas


def _tidy(caption: str, hashtags: str) -> tuple[str, str]:
    """Drop the links written by the model and move trailing hashtags to their field."""
    caption = URL.sub("", caption).strip()
    trailing = TRAILING_HASHTAGS.search(caption)
    if trailing is None:
        return caption, hashtags

    tags = {tag.lower(): tag for tag in trailing.group().split()}
    for tag in hashtags.split():
        tags.pop(tag.lower(), None)
    return (
        caption[: trailing.start()].rstrip(),
        " ".join([hashtags, *tags.values()]).strip(),
    )


def with_link(idea: ContentIdea, smartlink: str | None) -> ContentIdea:
    """Put the track link at the end of the caption, within the length limit."""
    if not smartlink:
        return idea
    room = CAPTION_LIMIT - len(smartlink) - 1
    return replace(idea, caption=f"{idea.caption[:room].rstrip()}\n{smartlink}")


def _clamp(idea: ContentIdea) -> ContentIdea:
    tags = [tag for tag in idea.hashtags.split() if tag.startswith("#")]
    return ContentIdea(
        hook=idea.hook[:HOOK_LIMIT],
        caption=idea.caption[:CAPTION_LIMIT],
        hashtags=" ".join(tags[:HASHTAG_LIMIT]),
    )


def template_ideas(
    title: str,
    variants: int,
    smartlink: str | None,
) -> list[ContentIdea]:
    """Proposte deterministiche, usate quando l'LLM non risponde.

    Sono volutamente sobrie: meglio una caption piatta ma pubblicabile che una
    campagna bloccata.
    """
    call_to_action = f"Ascolta «{title}»"
    if smartlink:
        call_to_action += f": {smartlink}"

    hooks = [
        f"Nuovo brano: {title}",
        f"{title} — ascolta i primi secondi",
        f"Ho scritto {title}",
        f"{title}, fuori ora",
        f"Il pezzo che avevo in testa da mesi: {title}",
    ]
    bodies = [
        f"«{title}» e' fuori su tutte le piattaforme.\n{call_to_action}",
        f"Un estratto da «{title}».\n{call_to_action}",
        f"«{title}», scritto e prodotto in autonomia.\n{call_to_action}",
        f"Questo passaggio di «{title}» e' quello a cui tengo di piu'.\n"
        f"{call_to_action}",
        f"«{title}» nasce da un'idea semplice.\n{call_to_action}",
    ]
    tags = "#musicaindipendente #nuovamusica #artistaindipendente"

    ideas = []
    for index in range(max(1, variants)):
        ideas.append(
            _clamp(
                ContentIdea(
                    hook=hooks[index % len(hooks)],
                    caption=bodies[index % len(bodies)],
                    hashtags=tags,
                ),
            )
        )
    return ideas


def generate(
    title: str,
    brief: str | None = None,
    smartlink: str | None = None,
    variants: int | None = None,
    language: str | None = None,
) -> GenerationResult:
    """Il testo del brano, con degradazione a template."""
    settings = get_settings()
    variants = max(1, settings.sp_content_variants if variants is None else variants)
    fallback = template_ideas(title, variants, smartlink)

    try:
        raw = llm_generate(
            build_prompt(
                title=title,
                variants=variants,
                brief=brief,
                smartlink=smartlink,
                language=language or settings.sp_content_language,
            )
        )
    except LlmUnavailable:
        return GenerationResult(ideas=fallback, source="template")

    try:
        ideas = [with_link(idea, smartlink) for idea in parse_response(raw, variants)]
    except (ValueError, json.JSONDecodeError):
        # Il modello ha risposto ma non in modo utilizzabile: vale come
        # indisponibilita', non come errore da propagare alla campagna.
        return GenerationResult(ideas=fallback, source="template")

    return GenerationResult(ideas=ideas, source=f"llm:{settings.sp_llm_model}")
