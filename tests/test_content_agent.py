"""Agente di generazione contenuti (SIP-0008)."""

from __future__ import annotations

import json

import pytest

from app.agents import content
from app.agents.llm import LlmUnavailable

# ── parsing della risposta del modello ─────────────────────────────────────


def test_parse_extracts_ideas_from_clean_json():
    raw = (
        '[{"hook": "Nuovo brano", "caption": "Fuori ora", "hashtags": "#uno #due"}]'
    )

    ideas = content.parse_response(raw, 3)

    assert len(ideas) == 1
    assert ideas[0].hook == "Nuovo brano"
    assert ideas[0].hashtags == "#uno #due"


def test_parse_survives_the_courtesy_sentence():
    # I modelli piccoli antepongono quasi sempre una frase all'array.
    raw = (
        "Certo! Ecco le proposte che mi hai chiesto:\n"
        '[{"hook": "Ciao", "caption": "Testo", "hashtags": "#tag"}]\n'
        "Spero ti siano utili."
    )

    ideas = content.parse_response(raw, 3)

    assert len(ideas) == 1


def test_parse_drops_entries_without_hook_or_caption():
    raw = (
        '[{"hook": "", "caption": "senza hook", "hashtags": ""},'
        ' {"hook": "buono", "caption": "valido", "hashtags": "#x"}]'
    )

    ideas = content.parse_response(raw, 3)

    assert len(ideas) == 1
    assert ideas[0].hook == "buono"


def test_parse_raises_without_an_array():
    with pytest.raises(ValueError):
        content.parse_response("Mi dispiace, non posso aiutarti.", 3)


def test_parse_raises_when_nothing_is_usable():
    with pytest.raises(ValueError):
        content.parse_response('[{"hook": "", "caption": ""}]', 3)


def test_parse_respects_the_requested_number_of_variants():
    raw = (
        "["
        + ",".join(
            f'{{"hook": "h{i}", "caption": "c{i}", "hashtags": "#t"}}'
            for i in range(10)
        )
        + "]"
    )

    assert len(content.parse_response(raw, 3)) == 3


def _caption_and_tags(caption: str, hashtags: str = "") -> tuple[str, str]:
    raw = json.dumps([{"hook": "h", "caption": caption, "hashtags": hashtags}])
    idea = content.parse_response(raw, 1)[0]
    return idea.caption, idea.hashtags


def test_hashtags_at_the_end_of_the_caption_move_to_their_field():
    assert _caption_and_tags("Ascolta il brano. #Uno #Due") == (
        "Ascolta il brano.",
        "#Uno #Due",
    )


def test_moved_hashtags_do_not_repeat_the_existing_ones():
    assert _caption_and_tags("Testo\n#uno #tre", "#Uno #due") == (
        "Testo",
        "#Uno #due #tre",
    )


def test_a_hashtag_inside_a_sentence_stays_in_the_caption():
    assert _caption_and_tags("Il mio #brano nuovo", "#a") == (
        "Il mio #brano nuovo",
        "#a",
    )


def test_links_written_by_the_model_are_removed():
    caption, _ = _caption_and_tags("Ascolta qui: https://open.spotify.it/track/x")

    assert caption == "Ascolta qui:"


def test_a_caption_made_only_of_hashtags_is_not_usable():
    with pytest.raises(ValueError):
        _caption_and_tags("#uno #due")


# ── limiti di piattaforma ──────────────────────────────────────────────────


def test_caption_is_clamped_to_the_platform_limit():
    long_caption = "x" * 9000
    raw = f'[{{"hook": "h", "caption": "{long_caption}", "hashtags": ""}}]'

    ideas = content.parse_response(raw, 1)

    assert len(ideas[0].caption) == content.CAPTION_LIMIT


def test_hook_is_clamped():
    raw = f'[{{"hook": "{"y" * 300}", "caption": "c", "hashtags": ""}}]'

    ideas = content.parse_response(raw, 1)

    assert len(ideas[0].hook) == content.HOOK_LIMIT


def test_hashtags_are_filtered_and_capped():
    tags = " ".join(f"#tag{i}" for i in range(40)) + " parola-senza-cancelletto"
    raw = f'[{{"hook": "h", "caption": "c", "hashtags": "{tags}"}}]'

    ideas = content.parse_response(raw, 1)
    produced = ideas[0].hashtags.split()

    assert len(produced) == content.HASHTAG_LIMIT
    assert all(tag.startswith("#") for tag in produced)


# ── template deterministici ────────────────────────────────────────────────


def test_templates_produce_the_requested_variants():
    ideas = content.template_ideas("Il Mio Brano", 3, None)

    assert len(ideas) == 3
    assert all(idea.hook and idea.caption for idea in ideas)
    assert all("tutte le piattaforme" not in idea.caption for idea in ideas)


def test_templates_include_the_smartlink():
    ideas = content.template_ideas(
        "Il Mio Brano", 1, "https://ffm.to/brano"
    )

    assert "https://ffm.to/brano" in ideas[0].caption


def test_templates_are_deterministic():
    first = content.template_ideas("Brano", 2, None)
    second = content.template_ideas("Brano", 2, None)

    assert first == second


# ── degradazione ───────────────────────────────────────────────────────────


def test_generate_falls_back_to_templates_when_llm_is_down(monkeypatch):
    def boom(prompt, analysis=False):
        raise LlmUnavailable("spento")

    monkeypatch.setattr(content, "llm_generate", boom)

    result = content.generate("Brano")

    assert result.source == "template"
    assert result.ideas


def test_generate_falls_back_when_the_model_answers_garbage(monkeypatch):
    # Il modello ha risposto, ma non in modo utilizzabile: vale come
    # indisponibilita', non deve far fallire la campagna.
    monkeypatch.setattr(
        content, "llm_generate", lambda prompt, analysis=False: "boh, non saprei"
    )

    result = content.generate("Brano")

    assert result.source == "template"
    assert result.ideas


def test_generate_uses_the_model_output_when_valid(monkeypatch):
    monkeypatch.setattr(
        content,
        "llm_generate",
        lambda prompt, analysis=False: (
            '[{"hook": "dal modello", "caption": "testo", "hashtags": "#a"}]'
        ),
    )

    result = content.generate("Brano")

    assert result.source.startswith("llm:")
    assert result.ideas[0].hook == "dal modello"


def test_generate_replaces_a_wrong_link_with_the_real_one(monkeypatch):
    raw = json.dumps(
        [{"hook": "h", "caption": "Ascolta: https://open.spotify.it/track/x #a"}]
    )
    monkeypatch.setattr(content, "llm_generate", lambda prompt, analysis=False: raw)

    idea = content.generate("Brano", smartlink="https://ffm.to/brano").ideas[0]

    assert idea.caption == "Ascolta:\nhttps://ffm.to/brano"
    assert idea.hashtags == "#a"


def test_generate_without_a_link_adds_nothing(monkeypatch):
    raw = json.dumps([{"hook": "h", "caption": "Testo", "hashtags": "#a"}])
    monkeypatch.setattr(content, "llm_generate", lambda prompt, analysis=False: raw)

    assert content.generate("Brano").ideas[0].caption == "Testo"


def test_a_long_caption_never_cuts_the_link(monkeypatch):
    raw = json.dumps([{"hook": "h", "caption": "x" * 9000, "hashtags": ""}])
    monkeypatch.setattr(content, "llm_generate", lambda prompt, analysis=False: raw)

    caption = content.generate("B", smartlink="https://ffm.to/brano").ideas[0].caption

    assert len(caption) == content.CAPTION_LIMIT
    assert caption.endswith("\nhttps://ffm.to/brano")


# ── prompt ─────────────────────────────────────────────────────────────────


def test_prompt_carries_the_brief_but_not_the_link():
    prompt = content.build_prompt(
        title="Brano",
        variants=2,
        brief="tono malinconico",
        smartlink="https://ffm.to/brano",
        language="italiano",
    )

    assert "tono malinconico" in prompt
    # The code adds the link: a small model drops it or rewrites it.
    assert "https://ffm.to/brano" not in prompt
    # Nessuna destinazione nel prompt: un testo solo (revisione 2026-09-21).
    for gone in ("instagram", "tiktok", "youtube", "facebook"):
        assert gone not in prompt.lower(), gone


def test_prompt_forbids_invented_claims():
    prompt = content.build_prompt(
        title="Brano",
        variants=1,
        brief=None,
        smartlink=None,
        language="italiano",
    )

    # Un modello lasciato libero inventa numeri di ascolti e recensioni: e'
    # esattamente il tipo di claim che rende un profilo poco credibile.
    assert "non inventare" in prompt.lower()


# ── un testo solo (SIP-0008, revisione 2026-09-21) ─────────────────────────


def test_there_is_one_limit_not_one_per_platform():
    """I quattro tagli erano varianti dello stesso annuncio."""
    assert isinstance(content.CAPTION_LIMIT, int)
    assert isinstance(content.HASHTAG_LIMIT, int)
    assert not hasattr(content, "CAPTION_LIMITS")
    assert not hasattr(content, "PLATFORM_STYLE")


def test_the_style_asks_for_a_first_person_account_not_a_press_release():
    assert "prima persona" in content.STYLE
    assert "comunicato" in content.STYLE


def test_the_caption_limit_is_editorial_not_a_platform_maximum():
    """Meta non ne dichiara uno: il vincolo e' che un testo lungo non si legge."""
    assert content.CAPTION_LIMIT == 3000


def test_templates_carry_the_link_and_some_hashtags():
    ideas = content.template_ideas(
        "Il Mio Brano", 1, "https://open.spotify.com/track/x"
    )
    assert "https://open.spotify.com/track/x" in ideas[0].caption
    assert ideas[0].hashtags.startswith("#")
