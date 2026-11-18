"""[R-H43 A] The live shared prompt has a copy in code, and that copy is the fallback.

Why (owner review, 18 Nov 2026): the live prompt (Firestore config_profiles/v26) was
written in the admin panel and has no copy in code at all: the seed list stops at
v20. If Firestore cannot answer, the chat falls back to the old V13 fallback text,
and an unset pointer falls back to v12. The replies the team approved would vanish
in an outage.

Contract these tests fix:
- app/services/prompt_snapshot.py loads app/services/prompt_snapshot/profile.json:
  the live profile's id, system_prompt, augmented_query_template, greeting_template
  and when it was taken.
- llm._load_active_profile(): Firestore still wins when it answers. When Firestore
  fails, the snapshot is used, under its own id ("v26"), so the v26 chat flow still
  runs. Only without a snapshot does it fall to the old fallback constants.
- config_profile_service.DEFAULT_PROFILE_ID is "v26" (an unset or dangling pointer
  resolves to the live version, not v12).
- prompt_snapshot.profile_drift(live_id, live_rec, snap): the fields where the live
  profile differs from the snapshot; None when the snapshot is of another version.
- scripts/snapshot_prompts.build_profile_snapshot(): the snapshot record from a live
  profile, with nothing else in it.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_FIELDS = ("system_prompt", "augmented_query_template", "greeting_template")


@pytest.fixture
def snap_mod():
    # Imported per test, so a missing module fails these tests one by one.
    from app.services import prompt_snapshot
    return prompt_snapshot


def _firestore(resolve):
    return (patch("app.dependencies.get_firestore_client", MagicMock(return_value=MagicMock())),
            patch("app.services.config_profile_service.resolve_live_prompt", resolve))


def test_snapshot_holds_the_live_profile(snap_mod):
    snap = snap_mod.load_profile()
    assert snap["id"] == "v26"
    for field in _FIELDS:
        assert snap[field].strip()
    assert snap["taken_at"]


@pytest.mark.asyncio
async def test_firestore_failure_falls_back_to_the_snapshot_not_v13(snap_mod):
    from app.services import llm
    snap = snap_mod.load_profile()
    client, resolve = _firestore(AsyncMock(side_effect=RuntimeError("firestore down")))
    with client, resolve:
        prof = await llm._load_active_profile()
    assert prof["id"] == "v26"                     # the v26 chat flow still runs
    for field in _FIELDS:
        assert prof[field] == snap[field]
    assert prof["system_prompt"] != llm._FALLBACK_SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_firestore_still_wins_when_it_answers(snap_mod):
    from app.services import llm
    live = {"id": "v26", "system_prompt": "LIVE", "augmented_query_template": "AQ", "greeting_template": "GR"}
    client, resolve = _firestore(AsyncMock(return_value=live))
    with client, resolve:
        prof = await llm._load_active_profile()
    assert (prof["system_prompt"], prof["augmented_query_template"], prof["greeting_template"]) == ("LIVE", "AQ", "GR")


@pytest.mark.asyncio
async def test_without_a_snapshot_the_old_fallback_still_answers(snap_mod, monkeypatch):
    from app.services import llm
    monkeypatch.setattr(snap_mod, "load_profile", lambda: None)
    client, resolve = _firestore(AsyncMock(side_effect=RuntimeError("firestore down")))
    with client, resolve:
        prof = await llm._load_active_profile()
    assert prof["system_prompt"] == llm._FALLBACK_SYSTEM_PROMPT


def test_unset_pointer_resolves_to_the_live_version():
    from app.services import config_profile_service as cps
    assert cps.DEFAULT_PROFILE_ID == "v26"


def test_profile_drift(snap_mod):
    snap = {"id": "v26", "system_prompt": "a", "augmented_query_template": "b", "greeting_template": "c"}
    same = {"system_prompt": "a", "augmented_query_template": "b", "greeting_template": "c"}
    assert snap_mod.profile_drift("v26", same, snap) == []
    assert snap_mod.profile_drift("v26", dict(same, greeting_template="C2"), snap) == ["greeting_template"]
    assert snap_mod.profile_drift("v27", same, snap) is None


def test_build_profile_snapshot_keeps_only_the_prompt_fields():
    from scripts import snapshot_prompts
    rec = {"system_prompt": "S", "augmented_query_template": "A", "greeting_template": "G",
           "name": "V26", "updated_by": "someone@example.com", "active": False}
    snap = snapshot_prompts.build_profile_snapshot("v26", rec, taken_at="2026-11-18T16:00:00Z")
    assert snap == {"id": "v26", "system_prompt": "S", "augmented_query_template": "A",
                    "greeting_template": "G", "taken_at": "2026-11-18T16:00:00Z"}
