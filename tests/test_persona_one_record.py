"""[R-H47] One record per god: deity_mappings holds the whole persona, code keeps only its copy.

Why (owner, 19 Nov 2026): after R-H43 a god's live persona still came from three
places: code (prompt_deities.py, which alone held every god's scripture canon),
deity_mappings, and a v23-only layer (deity_personas_v23) laid on top for 6 gods
because v26 runs the v23 flow. The 19 Nov Ambe Maa line had to be written three
times. The owner chose: deity_mappings is the one home, prompt_snapshot/personas.json
is the only code copy, and the persona text in prompt_deities.py goes.

Contract these tests fix:
- prompt_deities.persona_from_record(god, record) builds a DeityPersona from a stored
  record; DEITY_PERSONAS is built from the code copy with it. prompt_deities.py holds
  no god's persona text (only the formless default for an unknown god).
- The code copy holds every live god's scripture canon (allowed + forbidden), with
  the attribution flags (addressed_to, about_deity, spoken_in_book).
- prompt_deities.scriptures_from_list parses all three flags; scripture_to_dict keeps
  them; deity_profile_service overlays keep spoken_in_book.
- The live chat reads deity_mappings only: a deity_personas_v23 doc changes nothing.
- The panel: a scripture save keeps spoken_in_book; a ?version= save never writes a
  deity_personas_* collection.
"""
from __future__ import annotations

import pathlib
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from tests.test_deity_persona_overlay import _make_app
from tests.test_llm_router import FakeProvider, _service
from tests.test_production_profile import _FakeDB

LIVE = ("krishna", "shiva", "kali", "ambe_maa", "khatoo_shyam", "sai_baba", "ganesh", "hanuman")
TEXT_FIELDS = ("display_name", "identity", "personality", "format_example", "behavior_overrides",
               "examples", "companion_examples", "practice_source")


@pytest.fixture
def copy():
    from app.services.prompt_snapshot import load_personas
    return load_personas()


@pytest.fixture(autouse=True)
def _fresh_cache():
    from app.services import deity_profile_service
    deity_profile_service.invalidate_cache()
    yield
    deity_profile_service.invalidate_cache()


# ── code = the copy ───────────────────────────────────────────────────────────

def test_code_personas_are_built_from_the_code_copy(copy):
    from app.services import prompt_deities as pd
    for god in LIVE:
        p = pd.DEITY_PERSONAS[god]
        assert p == pd.persona_from_record(god, copy[god]), god
        for f in TEXT_FIELDS:
            assert getattr(p, f) == copy[god].get(f, ""), (god, f)


def test_prompt_deities_holds_no_god_persona_text():
    from app.services import prompt_deities as pd
    src = pathlib.Path(pd.__file__).read_text(encoding="utf-8")
    # One constructor call for the formless default, one in persona_from_record.
    assert src.count("DeityPersona(") <= 2
    assert "Playful, warm, teasing with love" not in src      # Krishna's old code personality


def test_the_copy_holds_every_live_gods_scripture_canon(copy):
    for god in LIVE:
        assert copy[god].get("allowed_scriptures"), god
        assert copy[god].get("forbidden_scriptures"), god
    by_name = {g: {s["name"]: s for s in copy[g]["allowed_scriptures"]} for g in LIVE}
    assert by_name["shiva"]["Shiva Gita"].get("spoken_in_book") is True   # [R-H35] 20 Nov
    assert "Shiv Puran" not in by_name["shiva"]
    assert by_name["ambe_maa"]["Devi Gita"].get("spoken_in_book") is True
    assert by_name["krishna"]["Bhagavad Gita"].get("addressed_to") == "Arjun"


def test_an_unknown_god_still_gets_the_formless_default():
    from app.services.prompt_deities import DEFAULT_PERSONA, resolve_persona
    assert resolve_persona("nobody") == (DEFAULT_PERSONA, False)
    assert resolve_persona("maata_rani")[0].id == "ambe_maa"          # alias, not the stray doc


# ── scripture flags survive every hop ─────────────────────────────────────────

def test_scripture_flags_round_trip():
    from app.services.prompt_deities import Scripture, scripture_to_dict, scriptures_from_list
    raw = [{"name": "Shiv Puran", "spoken_in_book": True},
           {"name": "Bhagavad Gita", "addressed_to": "Arjun"},
           {"name": "Chalisa", "about_deity": True},
           "Plain", {"name": "  "}]
    out = scriptures_from_list(raw)
    assert out == (Scripture("Shiv Puran", spoken_in_book=True), Scripture("Bhagavad Gita", addressed_to="Arjun"),
                   Scripture("Chalisa", about_deity=True), Scripture("Plain"))
    assert scriptures_from_list([scripture_to_dict(s) for s in out]) == out
    assert scriptures_from_list([]) is None and scriptures_from_list(None) is None


def test_firestore_overlay_keeps_spoken_in_book():
    from app.services import deity_profile_service as dps
    from app.services.prompt_deities import DEFAULT_PERSONA, Scripture
    p, over = dps.overlay_from_record(DEFAULT_PERSONA, {"allowed_scriptures": [{"name": "Shiv Puran", "spoken_in_book": True}]})
    assert over and p.allowed_scriptures == (Scripture("Shiv Puran", spoken_in_book=True),)


# ── the live chat reads one record ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_v26_chat_ignores_the_old_v23_layer():
    store = {"deity_mappings": {"krishna": {"personality": "PERSONALITY: ONE HOME KRISHNA"}},
             "deity_personas_v23": {"krishna": {"personality": "PERSONALITY: OLD V23 LAYER"}},
             "deity_personas_v22": {"krishna": {"personality": "PERSONALITY: OLD V22 LAYER"}}}
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    with patch("app.dependencies.get_firestore_client", return_value=_FakeDB(store)):
        _ = [d async for d in svc.generate_stream(
            "mann bahut udaas hai", [], [], "hi", system_prompt_override="SYS",
            augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
            flow_profile_id="v26", god="krishna")]
    assert "ONE HOME KRISHNA" in gemini.last_system
    assert "OLD V23 LAYER" not in gemini.last_system and "OLD V22 LAYER" not in gemini.last_system


# ── the panel ─────────────────────────────────────────────────────────────────

def test_panel_scripture_save_keeps_spoken_in_book():
    store = {"deity_mappings": {"shiva": {"corpus_god": "shiva"}}}
    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=_FakeDB(store)):
        with TestClient(_make_app()) as client:
            r = client.put("/admin/api/deity-personas/shiva",
                           json={"allowed_scriptures": [{"name": "Shiv Puran", "spoken_in_book": True}]})
    assert r.status_code == 200
    assert store["deity_mappings"]["shiva"]["allowed_scriptures"][0].get("spoken_in_book") is True
    assert r.json()["effective"]["allowed_scriptures"][0].get("spoken_in_book") is True


def test_panel_never_writes_a_versioned_god_file():
    store = {"deity_mappings": {"krishna": {"corpus_god": "krishna"}}}
    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=_FakeDB(store)):
        with TestClient(_make_app()) as client:
            client.put("/admin/api/deity-personas/krishna?version=v23", json={"personality": "P"})
    assert not [c for c in store if c.startswith("deity_personas_")]
