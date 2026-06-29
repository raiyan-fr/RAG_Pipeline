"""Tests for the deterministic production-prompt pointer.

Guards the fix for prompt "jumping": the live prompt is a single explicit
pointer (runtime_config/active_profile) → that profile → v4 fallback. Festival/
base `active` flags must NEVER override it, and a dangling/empty pointer must
always resolve to v4.
"""
from __future__ import annotations

import asyncio

import pytest

from app.services import config_profile_service as cps


# ── tiny fake Firestore (async) ───────────────────────────────────────────────

class _FakeDoc:
    def __init__(self, doc_id, data, reference=None):
        self.id = doc_id
        self._data = data
        self.reference = reference

    @property
    def exists(self):
        return self._data is not None

    def to_dict(self):
        return dict(self._data) if self._data else {}


class _FakeDocRef:
    def __init__(self, store, coll, doc_id):
        self._store, self._coll, self._id = store, coll, doc_id

    async def get(self):
        return _FakeDoc(self._id, self._store.get(self._coll, {}).get(self._id))

    async def set(self, data, merge=False):
        cur = self._store.setdefault(self._coll, {}).get(self._id) or {}
        self._store[self._coll][self._id] = ({**cur, **data} if merge else dict(data))

    async def update(self, data):
        cur = self._store.setdefault(self._coll, {}).get(self._id) or {}
        self._store[self._coll][self._id] = {**cur, **data}


class _FakeColl:
    def __init__(self, store, coll):
        self._store, self._coll = store, coll

    def document(self, doc_id):
        return _FakeDocRef(self._store, self._coll, doc_id)

    async def get(self):
        # Whole-collection scan (no .where()) — matches the service's
        # read-modify-in-Python approach.
        return [
            _FakeDoc(doc_id, data, reference=_FakeDocRef(self._store, self._coll, doc_id))
            for doc_id, data in self._store.get(self._coll, {}).items()
        ]


class _FakeDB:
    def __init__(self, store):
        self._store = store

    def collection(self, name):
        return _FakeColl(self._store, name)


def _db(profiles=None, pointer=None):
    store = {cps.COLLECTION: dict(profiles or {})}
    if pointer is not None:
        store[cps.RUNTIME_COLLECTION] = {cps.ACTIVE_PROFILE_DOC: pointer}
    return _FakeDB(store)


def _prof(pid, **extra):
    return {"name": pid.title(), "type": extra.get("type", "base"),
            "active": extra.get("active", False), "system_prompt": f"SP-{pid}"}


@pytest.fixture(autouse=True)
def _clear_cache():
    cps._invalidate_prod_cache()
    yield
    cps._invalidate_prod_cache()


def _run(coro):
    return asyncio.run(coro)


# ── resolution ────────────────────────────────────────────────────────────────

def test_pointer_resolves_to_its_profile():
    db = _db(profiles={"v4": _prof("v4"), "default": _prof("default")},
             pointer={"profile_id": "v4"})
    prof = _run(cps.resolve_production_profile(db))
    assert prof["id"] == "v4"


def test_missing_pointer_defaults_to_v4():
    """No pointer doc at all → must resolve to v4, never to an arbitrary base."""
    db = _db(profiles={"v4": _prof("v4"), "default": _prof("default")}, pointer=None)
    prof = _run(cps.resolve_production_profile(db))
    assert prof["id"] == "v4"


def test_active_festival_does_not_override_pointer():
    """An active festival profile must NOT hijack the live prompt — only the
    pointer decides. This is the core 'no jumping' guarantee."""
    db = _db(
        profiles={
            "v4": _prof("v4"),
            "diwali": _prof("diwali", type="festival", active=True),
            "default": _prof("default", active=True),
        },
        pointer={"profile_id": "v4"},
    )
    prof = _run(cps.resolve_production_profile(db))
    assert prof["id"] == "v4"


def test_dangling_pointer_falls_back_to_v4():
    db = _db(profiles={"v4": _prof("v4")}, pointer={"profile_id": "ghost"})
    prof = _run(cps.resolve_production_profile(db))
    assert prof["id"] == "v4"


def test_unresolvable_returns_none_when_even_v4_missing():
    db = _db(profiles={"default": _prof("default")}, pointer={"profile_id": "ghost"})
    assert _run(cps.resolve_production_profile(db)) is None


def test_pointer_honors_explicit_non_v4_choice():
    """Settings can point production at any existing profile."""
    db = _db(profiles={"v4": _prof("v4"), "default": _prof("default")},
             pointer={"profile_id": "default"})
    prof = _run(cps.resolve_production_profile(db))
    assert prof["id"] == "default"


# ── selection get/set ─────────────────────────────────────────────────────────

def test_get_selection_defaults_to_v4_when_unset():
    db = _db(profiles={"v4": _prof("v4")}, pointer=None)
    assert _run(cps.get_production_selection(db))["profile_id"] == "v4"


def test_set_production_profile_persists_pointer():
    db = _db(profiles={"v4": _prof("v4"), "default": _prof("default")}, pointer={"profile_id": "v4"})
    _run(cps.set_production_profile(db, "default", by="tester"))
    cps._invalidate_prod_cache()
    assert _run(cps.get_production_selection(db))["profile_id"] == "default"
    assert _run(cps.resolve_production_profile(db))["id"] == "default"


def test_set_production_profile_rejects_missing_profile():
    db = _db(profiles={"v4": _prof("v4")}, pointer={"profile_id": "v4"})
    with pytest.raises(ValueError):
        _run(cps.set_production_profile(db, "ghost"))


# ── editor `active` toggle = single-select admin-panel test state ─────────────

def _active(db, pid):
    return bool(_run(cps.get_profile(db, pid)).get("active"))


def test_activating_a_profile_deactivates_all_others():
    """The `active` flag is the editor's single test selection — exactly one on."""
    db = _db(profiles={
        "v4": _prof("v4", active=True),
        "v5": _prof("v5"),
        "diwali": _prof("diwali", type="festival", active=True),
    })
    _run(cps.upsert_profile(db, "v5", {**_prof("v5"), "active": True}))
    assert _active(db, "v5") is True
    assert _active(db, "v4") is False
    assert _active(db, "diwali") is False      # even a festival is turned off


def test_active_toggle_does_not_affect_live_prompt():
    """Toggling a festival ON in the editor must NOT reach users — only the
    Settings festival pointer does. This is the whole point of the split."""
    db = _db(
        profiles={
            "v4": _prof("v4"),
            "diwali": _prof("diwali", type="festival", active=True),
        },
        pointer={"profile_id": "v4"},
    )  # no festival pointer set
    live = _run(cps.resolve_live_prompt(db))
    assert live["id"] == "v4"                   # festival NOT layered despite active=True
    assert live["system_prompt"] == "SP-v4"


# ── festival overlay pointer (Settings control) ───────────────────────────────

def _db_fest(profiles=None, pointer=None, festival=None):
    store = {cps.COLLECTION: dict(profiles or {})}
    runtime = {}
    if pointer is not None:
        runtime[cps.ACTIVE_PROFILE_DOC] = pointer
    if festival is not None:
        runtime[cps.FESTIVAL_PROFILE_DOC] = festival
    if runtime:
        store[cps.RUNTIME_COLLECTION] = runtime
    return _FakeDB(store)


def test_festival_selection_defaults_to_none():
    db = _db_fest(profiles={"v4": _prof("v4")})
    assert _run(cps.get_festival_selection(db))["profile_id"] is None


def test_set_festival_profile_requires_festival_type():
    db = _db_fest(profiles={"v4": _prof("v4"), "default": _prof("default")})
    with pytest.raises(ValueError):
        _run(cps.set_festival_profile(db, "default"))   # base, not festival


def test_set_festival_profile_rejects_missing():
    db = _db_fest(profiles={"v4": _prof("v4")})
    with pytest.raises(ValueError):
        _run(cps.set_festival_profile(db, "ghost"))


def test_set_and_clear_festival_pointer():
    db = _db_fest(profiles={"v4": _prof("v4"), "diwali": _prof("diwali", type="festival")})
    _run(cps.set_festival_profile(db, "diwali", by="tester"))
    cps._invalidate_prod_cache()
    assert _run(cps.get_festival_selection(db))["profile_id"] == "diwali"
    _run(cps.set_festival_profile(db, "", by="tester"))   # clear
    cps._invalidate_prod_cache()
    assert _run(cps.get_festival_selection(db))["profile_id"] is None


# ── live prompt = base pointer + festival pointer ─────────────────────────────

def test_live_prompt_is_base_alone_without_festival_pointer():
    db = _db_fest(profiles={"v4": _prof("v4")}, pointer={"profile_id": "v4"})
    live = _run(cps.resolve_live_prompt(db))
    assert live["id"] == "v4"
    assert live["system_prompt"] == "SP-v4"


def test_live_prompt_appends_festival_pointer_onto_base():
    db = _db_fest(
        profiles={"v4": _prof("v4"), "diwali": _prof("diwali", type="festival")},
        pointer={"profile_id": "v4"},
        festival={"profile_id": "diwali"},
    )
    live = _run(cps.resolve_live_prompt(db))
    assert live["id"] == "v4+diwali"
    assert live["system_prompt"] == "SP-v4\n\nSP-diwali"   # base first, festival appended


def test_live_prompt_dangling_festival_pointer_is_ignored():
    db = _db_fest(profiles={"v4": _prof("v4")},
                  pointer={"profile_id": "v4"}, festival={"profile_id": "ghost"})
    live = _run(cps.resolve_live_prompt(db))
    assert live["id"] == "v4"                   # deleted festival → no overlay, base stays


def test_live_prompt_festival_template_overrides_base_when_set():
    db = _db_fest(
        profiles={
            "v4": {"name": "V4", "type": "base", "active": False,
                   "system_prompt": "SP-v4", "greeting_template": "GREET-base"},
            "diwali": {"name": "Diwali", "type": "festival", "active": False,
                       "system_prompt": "SP-diwali", "greeting_template": "GREET-diwali"},
        },
        pointer={"profile_id": "v4"},
        festival={"profile_id": "diwali"},
    )
    live = _run(cps.resolve_live_prompt(db))
    assert live["greeting_template"] == "GREET-diwali"   # festival's non-empty template wins


def test_live_prompt_keeps_base_template_when_festival_blank():
    db = _db_fest(
        profiles={
            "v4": {"name": "V4", "type": "base", "active": False,
                   "system_prompt": "SP-v4", "greeting_template": "GREET-base"},
            "diwali": {"name": "Diwali", "type": "festival", "active": False,
                       "system_prompt": "SP-diwali", "greeting_template": ""},
        },
        pointer={"profile_id": "v4"},
        festival={"profile_id": "diwali"},
    )
    live = _run(cps.resolve_live_prompt(db))
    assert live["greeting_template"] == "GREET-base"     # blank festival template → base wins


# ── editor working selection ──────────────────────────────────────────────────

def test_resolve_active_profile_returns_the_single_on_profile():
    db = _db(profiles={
        "v4": _prof("v4"),
        "diwali": _prof("diwali", type="festival", active=True),
    })
    assert _run(cps.resolve_active_profile(db))["id"] == "diwali"
