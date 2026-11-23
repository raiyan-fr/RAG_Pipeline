"""[R-H43 B] One home for every god's persona: Firestore, with history and a code copy.

Why (owner, 18 Nov 2026): persona text was split field by field between code
(prompt_deities.py) and Firestore (deity_mappings), so no one could see a god's whole
persona in one place, and a code edit to a field the panel had touched did nothing.
The owner chose Firestore as the one home for all 8 gods (the team tunes in the
panel), with two guards: every save keeps the previous version, and code keeps a
copy that is used if Firestore cannot answer.

Contract these tests fix:
- prompt_snapshot.load_personas(): {god: persona fields} from
  app/services/prompt_snapshot/personas.json; all 8 gods with their whole persona.
- prompt_snapshot.persona_drift(live, snap): {god: [fields that differ]}, only gods
  that differ.
- deity_profile_service.overlay_persona(..., fallback=record): when the Firestore
  read fails, the fallback record is laid on instead (no fallback = as before).
- llm._load_deity_persona(): when Firestore is unreachable, the code copy is used.
- prompt_snapshot.record_history(db, kind, key, record): one prompt_history doc per
  save, holding the record as it was before the save.
- config_profile_service.upsert_profile and the panel's persona save and revert
  record the previous version first. A brand-new profile has no history.
- scripts.snapshot_prompts.build_persona_snapshot(): persona fields only (no
  retrieval mapping, no timestamps).
- scripts.personas_to_firestore.fields_to_copy(code, record): the code persona's
  non-empty text fields that Firestore does not have yet; never one it has.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from tests.test_deity_persona_overlay import _make_app
from tests.test_production_profile import _FakeDB

GODS = {"krishna", "shiva", "kali", "ambe_maa", "khatoo_shyam", "sai_baba", "ganesh", "hanuman"}


@pytest.fixture
def snap_mod():
    # Imported per test, so a missing function fails these tests one by one.
    from app.services import prompt_snapshot
    return prompt_snapshot


def _history(store):
    return list(store.get("prompt_history", {}).values())


# ── the code copy ─────────────────────────────────────────────────────────────

def test_code_copy_holds_every_gods_whole_persona(snap_mod):
    personas = snap_mod.load_personas()
    assert GODS <= set(personas)
    for god in GODS:
        for field in ("display_name", "identity", "personality", "practice_source"):
            assert (personas[god].get(field) or "").strip(), (god, field)


def test_persona_drift(snap_mod):
    snap = {"shiva": {"identity": "I", "personality": "P"}, "kali": {"identity": "K"}}
    assert snap_mod.persona_drift({"shiva": {"identity": "I", "personality": "P"}, "kali": {"identity": "K"}}, snap) == {}
    assert snap_mod.persona_drift({"shiva": {"identity": "I", "personality": "P2"}, "kali": {"identity": "K"}}, snap) == {"shiva": ["personality"]}
    assert snap_mod.persona_drift({"shiva": {"identity": "I", "personality": "P"}}, snap) == {"kali": ["identity"]}


@pytest.mark.asyncio
async def test_overlay_uses_the_fallback_record_when_firestore_fails():
    from app.services import deity_profile_service as dps
    from app.services.prompt_deities import resolve_persona
    dps.invalidate_cache()
    code, _ = resolve_persona("shiva")
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(side_effect=RuntimeError("down"))
    merged, overridden = await dps.overlay_persona(db, "shiva", code, fallback={"personality": "FROM THE COPY"})
    assert overridden and merged.personality == "FROM THE COPY"


@pytest.mark.asyncio
async def test_chat_uses_the_code_copy_when_firestore_is_unreachable(snap_mod):
    from app.services import llm
    copy = snap_mod.load_personas()["shiva"]
    with patch("app.dependencies.get_firestore_client", side_effect=RuntimeError("no db")):
        persona, known = await llm._load_deity_persona("shiva")
    assert known is True
    assert persona.personality == copy["personality"]


# ── history on every save ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_record_history_keeps_the_previous_record(snap_mod):
    store: dict = {}
    await snap_mod.record_history(_FakeDB(store), "persona", "shiva", {"personality": "OLD"})
    (row,) = _history(store)
    assert (row["kind"], row["key"], row["record"]) == ("persona", "shiva", {"personality": "OLD"})
    assert row["saved_at"]


@pytest.mark.asyncio
async def test_profile_save_keeps_the_previous_version():
    from app.services import config_profile_service as cps
    store = {cps.COLLECTION: {"v26": {"name": "V26", "type": "base", "system_prompt": "OLD PROMPT",
                                      "greeting_template": "OLD GREETING"}}}
    await cps.upsert_profile(_FakeDB(store), "v26", {"system_prompt": "NEW PROMPT"}, updated_by="t")
    (row,) = _history(store)
    assert (row["kind"], row["key"]) == ("profile", "v26")
    assert row["record"]["system_prompt"] == "OLD PROMPT"
    assert store[cps.COLLECTION]["v26"]["system_prompt"] == "NEW PROMPT"


@pytest.mark.asyncio
async def test_new_profile_has_no_history():
    from app.services import config_profile_service as cps
    store: dict = {cps.COLLECTION: {}}
    await cps.upsert_profile(_FakeDB(store), "v27", {"system_prompt": "FIRST"}, updated_by="t")
    assert _history(store) == []


def test_panel_persona_save_keeps_the_previous_version():
    app = _make_app()
    store = {"deity_mappings": {"shiva": {"corpus_god": "shiva", "personality": "OLD SHIVA"}}}
    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=_FakeDB(store)):
        with TestClient(app) as client:
            r = client.put("/admin/api/deity-personas/shiva", json={"personality": "NEW SHIVA"})
    assert r.status_code == 200
    (row,) = _history(store)
    assert (row["kind"], row["key"]) == ("persona", "shiva")
    assert row["record"] == {"personality": "OLD SHIVA"}          # persona fields only
    assert store["deity_mappings"]["shiva"]["personality"] == "NEW SHIVA"


def test_panel_persona_revert_keeps_the_previous_version():
    app = _make_app()
    store = {"deity_mappings": {"kali": {"corpus_god": "kali", "identity": "OLD KALI"}}}
    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=_FakeDB(store)):
        with TestClient(app) as client:
            client.delete("/admin/api/deity-personas/kali")
    (row,) = _history(store)
    assert row["record"] == {"identity": "OLD KALI"}


# ── scripts ───────────────────────────────────────────────────────────────────

def test_build_persona_snapshot_keeps_persona_fields_only():
    from scripts import snapshot_prompts
    docs = {"shiva": {"corpus_god": "shiva", "allowed_books": ["shiv purana"], "updated_at": "x",
                      "identity": "I", "personality": "P"},
            "nobody": {"corpus_god": "x", "allowed_books": []}}
    assert snapshot_prompts.build_persona_snapshot(docs) == {"shiva": {"identity": "I", "personality": "P"}}


def test_fields_to_copy_never_overwrites_firestore():
    from scripts import personas_to_firestore
    from app.services.prompt_deities import resolve_persona
    code, _ = resolve_persona("krishna")
    record = {"corpus_god": "krishna", "personality": "PANEL TEXT", "display_name": "Krishna"}
    out = personas_to_firestore.fields_to_copy(code, record)
    assert "personality" not in out and "display_name" not in out
    assert out["identity"] == code.identity and out["practice_source"] == code.practice_source
    assert all(isinstance(v, str) and v.strip() for v in out.values())
