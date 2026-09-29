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
    assert not devotee_memory.should_update(_convo(3), "mood")
    assert devotee_memory.should_update(_convo(4), "mood")
    assert not devotee_memory.should_update(_convo(5), "mood")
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


def test_memory_runs_with_v14_and_companion_never_v13():
    assert {"v14", "companion"} <= llm._MEMORY_PROFILES
    assert "v13" not in llm._MEMORY_PROFILES


def test_date_line_is_india_time():
    now = dt.datetime(2026, 9, 29, 9, 40, tzinfo=dt.timezone.utc)  # 15:10 IST
    assert llm._date_line(now) == "TODAY: Tuesday, 29 September 2026, 03:10 PM (India time)."


def test_memory_block_last_spoke():
    now = dt.datetime(2026, 9, 29, 9, 0, tzinfo=dt.timezone.utc)
    four_days = now - dt.timedelta(days=4)
    b = llm._memory_block("ONGOING: job loss", four_days, now)
    assert "4 days ago" in b and "ONGOING: job loss" in b
    assert "yesterday" in llm._memory_block("x", now - dt.timedelta(days=1), now)
    assert "last spoke" not in llm._memory_block("x", None, now)
