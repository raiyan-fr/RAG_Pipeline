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
