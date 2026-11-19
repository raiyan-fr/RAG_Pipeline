"""Every question the deity asks is MACRO, never micro.

Macro = points outward at the situation, or forward to the way through.
Micro = makes the person dissect their own feeling.

Product rule (2026-07-17): macro questions ONLY, on every surface. The rules alone
are not enough — the worked examples in prompt_deities.py teach the model by
demonstration and beat the rules when they disagree, so both are scanned here.
"""
import re

import pytest

from app.services.llm import _STAGE_DIRECTIVES, _wisdom_question_fallback
from app.services.prompt_deities import DEITY_PERSONAS

# Phrasings that ask the person to analyse their own feeling. Matched
# case-insensitively as substrings, so fragments are intentional.
MICRO_PATTERNS = (
    "how does that make you feel",
    "how does this make you feel",
    "how do you feel about",
    "what exactly are you feeling",
    "why does this hurt",
    "why does that hurt",
    "when does it hurt",
    "how long have you been carrying",
    "who is involved",
    "makes you feel most",
    "kaisa lag raha",
)


def _questions(text: str) -> list[str]:
    """Every question sentence in a block of prompt text."""
    return [m.group(0).strip() for m in re.finditer(r"[^.!?\n]{5,140}\?", text or "")]


@pytest.mark.parametrize("god", sorted(DEITY_PERSONAS))
def test_persona_worked_examples_model_only_macro_questions(god: str):
    persona = DEITY_PERSONAS[god]
    blob = " ".join(
        str(getattr(persona, field, "") or "")
        for field in ("examples", "format_example", "identity", "personality")
    ).lower()
    for pattern in MICRO_PATTERNS:
        for line in blob.splitlines():
            # [R-H47] the copy is the live text now: a micro question quoted as a WRONG
            # example ("NOT mine: ...", Sai Baba) teaches the rule, as in the directives below.
            if pattern in line and not any(w in line for w in ("not mine", "wrong", "never ask")):
                raise AssertionError(
                    f"{god}'s persona models a micro question ({pattern!r}). The worked "
                    f"examples teach by demonstration — a micro question here outweighs the "
                    f"macro rule in the prompt."
                )


def test_stage_directives_never_model_a_micro_question():
    for stage, directive in _STAGE_DIRECTIVES.items():
        low = directive.lower()
        for pattern in MICRO_PATTERNS:
            # The UNDERSTAND/LISTEN directives quote micro phrasings as explicit
            # WRONG examples — that is teaching the rule, not modelling it.
            if pattern in low:
                assert (
                    "wrong" in low or "never ask" in low
                ), f"{stage} directive uses {pattern!r} outside a WRONG example"


def test_question_asking_stages_demand_macro_explicitly():
    # PRACTICE deliberately asks nothing — it closes on a statement of presence.
    for stage in ("understand", "wisdom", "listen"):
        assert "macro" in _STAGE_DIRECTIVES[stage].lower(), stage


def test_the_fallback_question_is_macro():
    for language in ("en", "hi", "hi-en"):
        low = _wisdom_question_fallback(language).lower()
        for pattern in MICRO_PATTERNS:
            assert pattern not in low
