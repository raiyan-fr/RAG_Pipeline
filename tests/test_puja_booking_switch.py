"""
Pandit-puja rows ("Have a Rudrabhishek done for you.") are a puja HareHare would sell
through Tirth. Owner 23 Nov: the god gives them only while the server's RC switch
puja_booking_in_chat is on (booking works); off, the rows and their PUJA DETAILS go,
so the god picks another row or his fallback. The server sends the switch with each
message; chat_flow.PUJA_BOOKING carries it to the prompt. Missing = off.
"""

import re

import pytest

from app.services import chat_flow
from app.services.prompt_deities import DEITY_PERSONAS, drop_pandit_rows, render_identity_block

PANDIT = re.compile(r"^\|[^|]*\|\s*Have (?:a|an|the) [^|]*\bdone\b", re.M)


def _rows(text):
    return [ln for ln in text.splitlines() if ln.startswith("| ") and not ln.startswith("| Problem")]


@pytest.mark.parametrize("god,pandit", [("shiva", 14), ("krishna", 9), ("khatoo_shyam", 0)])
def test_off_drops_each_pandit_row_and_its_details(god, pandit):
    src = DEITY_PERSONAS[god].practice_source
    assert len(PANDIT.findall(src)) == pandit
    out = drop_pandit_rows(src)
    assert not PANDIT.search(out)
    assert len(_rows(src)) - len(_rows(out)) == 2 * pandit  # the row + its PUJA DETAILS row
    assert "Rudrabhishek done" not in out and "Satyanarayan Katha done" not in out
    # chant rows, home pujas, the rules and the fallback all stay
    for keep in ("CHANT PROBLEMS", "PUJA PROBLEMS", "FALLBACK", "SELECTION RULE"):
        assert keep in out
    assert sum(1 for ln in _rows(out) if "Have " not in ln) >= len(_rows(src)) - 2 * pandit


def test_prompt_follows_the_switch_and_defaults_to_off():
    shiva = DEITY_PERSONAS["shiva"]
    assert "Have a Rudrabhishek done" not in render_identity_block(shiva)  # nothing set = off
    token = chat_flow.PUJA_BOOKING.set(True)
    try:
        assert "Have a Rudrabhishek done" in render_identity_block(shiva)
    finally:
        chat_flow.PUJA_BOOKING.reset(token)
    assert "Have a Rudrabhishek done" not in render_identity_block(shiva)
