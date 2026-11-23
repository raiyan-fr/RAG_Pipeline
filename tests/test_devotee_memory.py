"""Account deletion must remove every deity's note for the devotee."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import devotee_memory


class _Doc:
    def __init__(self):
        self.reference = MagicMock()
        self.reference.delete = AsyncMock()


async def _stream(docs):
    for d in docs:
        yield d


@pytest.mark.asyncio
async def test_delete_memory_all_deities_deletes_every_note_for_uid():
    docs = [_Doc(), _Doc()]
    db = MagicMock()
    query = db.collection.return_value.where.return_value
    query.stream.return_value = _stream(docs)

    await devotee_memory.delete_memory(db, "u1")

    f = db.collection.return_value.where.call_args.kwargs["filter"]
    assert (f.field_path, f.op_string, f.value) == ("uid", "==", "u1")
    for d in docs:
        d.reference.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_set_memory_stores_uid_for_deletion():
    db = MagicMock()
    ref = db.collection.return_value.document.return_value
    ref.set = AsyncMock()

    await devotee_memory.set_memory(db, "u1", "krishna", "note")

    saved = ref.set.await_args.args[0]
    assert saved["uid"] == "u1" and saved["god"] == "krishna"


# ── memory v2 ─────────────────────────────────────────────────────────────────
import datetime as dt  # noqa: E402

from app.services import llm  # noqa: E402


def _convo(n_user):
    out = []
    for i in range(n_user):
        out += [{"role": "user", "content": f"m{i}"}, {"role": "assistant", "content": f"r{i}"}]
    return out


def test_should_update_moments():
    assert not devotee_memory.should_update(_convo(1), "mood")          # a lone "hi" session
    assert devotee_memory.should_update(_convo(2), "mood")              # problem usually named
    assert not devotee_memory.should_update(_convo(3), "mood")          # every 2nd message
    assert devotee_memory.should_update(_convo(4), "mood")
    assert devotee_memory.should_update(_convo(6), "mood")
    assert devotee_memory.should_update(_convo(8), "explain")
    assert devotee_memory.should_update(_convo(3), "practice")          # the remedy turn, always


@pytest.mark.asyncio
async def test_build_note_passes_today_and_caps_length():
    seen = {}

    async def fake_summarize(system, user_text):
        seen["user_text"] = user_text
        return "PERSON: Ravi\n" + "x" * 3000

    note = await devotee_memory.build_note("", _convo(2), fake_summarize, dt.date(2026, 9, 29))
    assert "TODAY'S DATE: 2026-09-29" in seen["user_text"]
    assert len(note) <= devotee_memory.MEMORY_MAX_CHARS


def test_memory_runs_for_every_profile():
    assert not hasattr(llm, "_MEMORY_PROFILES")  # memory runs for every profile now


def test_date_line_is_india_time():
    now = dt.datetime(2026, 9, 29, 9, 40, tzinfo=dt.timezone.utc)  # 15:10 IST
    # [R-H81] plus the Hindi day names and tomorrow (format pinned in test_practice_days.py)
    assert llm._date_line(now).startswith(
        "TODAY: Tuesday (Mangalvaar, मंगलवार), 29 September 2026, 03:10 PM (India time).")


def test_memory_block_last_spoke():
    now = dt.datetime(2026, 9, 29, 9, 0, tzinfo=dt.timezone.utc)
    four_days = now - dt.timedelta(days=4)
    b = llm._memory_block("ONGOING: job loss", four_days, now)
    assert "4 days ago" in b and "ONGOING: job loss" in b
    assert "yesterday" in llm._memory_block("x", now - dt.timedelta(days=1), now)
    assert "last spoke" not in llm._memory_block("x", None, now)


# ── per-session summaries ─────────────────────────────────────────────────────
class _FakeDoc:
    def __init__(self, data):
        self._d = data

    @property
    def exists(self):
        return self._d is not None

    def to_dict(self):
        return self._d


class _FakeRef:
    """One Firestore doc (+ an optional messages subcollection)."""

    def __init__(self, data=None, messages=()):
        self.data, self.messages, self.writes = data, list(messages), []

    async def get(self):
        return _FakeDoc(self.data)

    async def set(self, d, merge=False):
        self.writes.append(d)
        self.data = {**(self.data or {}), **d}

    def collection(self, _name):
        msgs = self.messages

        class _Q:
            def order_by(self, *_a, **_k):
                return self

            async def stream(self):
                for m in msgs:
                    yield _FakeDoc(m)
        return _Q()


class _FakeDB:
    def __init__(self, refs):
        self.refs = refs

    def collection(self, name):
        refs = self.refs

        class _C:
            def document(self, doc_id):
                return refs.setdefault((name, doc_id), _FakeRef())
        return _C()


def _msgs(n, stage=None):
    ts = dt.datetime(2026, 9, 25, 10, tzinfo=dt.timezone.utc)
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}", "timestamp": ts,
             "stage": stage} for i in range(n)]


async def _summarize(_system, _text):
    return "Brought: job loss. Given: Om Krishnaya Namah 21x. Calmer by the end."


@pytest.mark.asyncio
async def test_summarize_session_writes_once():
    sess = _FakeRef(None, _msgs(6))
    db = _FakeDB({("chat_sessions", "s1"): sess})
    await devotee_memory.summarize_session(db, "s1", "u1", "krishna", _summarize)
    assert sess.data["summary"].startswith("Brought") and sess.data["message_count"] == 6
    await devotee_memory.summarize_session(db, "s1", "u1", "krishna", _summarize)
    assert len(sess.writes) == 1  # never rewritten


@pytest.mark.asyncio
async def test_summarize_session_skips_short_and_crisis():
    short, crisis = _FakeRef(None, _msgs(3)), _FakeRef(None, _msgs(6, stage="safety"))
    db = _FakeDB({("chat_sessions", "a"): short, ("chat_sessions", "b"): crisis})
    await devotee_memory.summarize_session(db, "a", "u1", "krishna", _summarize)
    await devotee_memory.summarize_session(db, "b", "u1", "krishna", _summarize)
    assert short.writes == [] and crisis.writes == []


@pytest.mark.asyncio
async def test_start_session_summarises_previous_session_only():
    mem = _FakeRef({"memory": "x", "last_session_id": "s1"})
    prev = _FakeRef(None, _msgs(6))
    db = _FakeDB({("devotee_memory", "u1__krishna"): mem, ("chat_sessions", "s1"): prev})
    await devotee_memory.start_session(db, "u1", "krishna", "s2", _summarize)
    assert mem.data["last_session_id"] == "s2" and "last_seen_at" in mem.data
    assert "summary" in prev.data
    # same session again (e.g. reopened) → nothing new summarised
    prev.writes.clear()
    await devotee_memory.start_session(db, "u1", "krishna", "s2", _summarize)
    assert prev.writes == []


@pytest.mark.asyncio
async def test_language_saved_and_loaded_with_the_note():
    ref = _FakeRef(None)
    db = _FakeDB({("devotee_memory", "u1__krishna"): ref})
    await devotee_memory.set_memory(db, "u1", "krishna", "note", "hinglish")
    note, _seen, lang = await devotee_memory.get_memory_record(db, "u1", "krishna")
    assert (note, lang) == ("note", "hinglish")
    await devotee_memory.set_memory(db, "u1", "krishna", "note2")  # unknown language keeps the old one
    assert (await devotee_memory.get_memory_record(db, "u1", "krishna"))[2] == "hinglish"


class _FakeCollection:
    """devotee_memory collection supporting document() and where(uid==).stream()."""

    def __init__(self, docs):
        self.docs = docs  # doc_id -> _FakeRef

    def document(self, doc_id):
        return self.docs.setdefault(doc_id, _FakeRef())

    def where(self, filter):
        docs = [r for r in self.docs.values() if (r.data or {}).get(filter.field_path) == filter.value]

        class _Q:
            async def stream(self):
                for r in docs:
                    yield _FakeDoc(r.data)
        return _Q()


class _FakeDB2:
    def __init__(self, coll):
        self.coll = coll

    def collection(self, _name):
        return self.coll


@pytest.mark.asyncio
async def test_language_carries_to_a_new_god_but_notes_do_not():
    old = dt.datetime(2026, 9, 1, tzinfo=dt.timezone.utc)
    new = dt.datetime(2026, 9, 28, tzinfo=dt.timezone.utc)
    coll = _FakeCollection({
        "u1__krishna": _FakeRef({"uid": "u1", "memory": "krishna's note", "last_lang": "hinglish", "last_seen_at": new}),
        "u1__shiva": _FakeRef({"uid": "u1", "memory": "shiva's note", "last_lang": "en", "last_seen_at": old}),
        "u2__kali": _FakeRef({"uid": "u2", "last_lang": "hindi", "last_seen_at": new}),
    })
    note, _seen, lang = await devotee_memory.get_memory_record(_FakeDB2(coll), "u1", "sai_baba")
    assert note == "" and lang == "hinglish"      # most recent god's language, no other god's note
    note, _seen, lang = await devotee_memory.get_memory_record(_FakeDB2(coll), "u1", "shiva")
    assert note == "shiva's note" and lang == "en"  # a god's own remembered language wins
    assert (await devotee_memory.get_memory_record(_FakeDB2(coll), "u3", "krishna"))[2] is None
