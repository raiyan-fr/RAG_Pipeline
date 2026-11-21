"""[R-H77] Verse hubs: one verse in most people's top 5, and HyDE per verse book.

Why: on the 80 test problems Shiva Gita 6.48 sits in the top 5 for 41 of them (Gita 6.25
went to 4 of Krishna's first 17 people). R-H21 only skips what THIS person already got, so
every new person still gets the hub. Measured on the 20 Nov searches: swapping a known hub
the way R-H21 swaps a given verse (same 0.03 band) cuts 41 -> 19, and HyDE off on the
Shiva Gita cuts it further (design: docs/audits/2026-11-20-next-chats.md, "Repeated verses
(hubs): the design").

Contract these tests fix:
- deity_mappings/{god}.hub_ids (chunk ids) is read only when the god's verse books are
  searched. Each hub joins `given` as "0000-00-00" before _skip_given, with or without the
  person's own given verses (verse_choice_v2 on or off). So a hub gives way only to a fresh
  passage inside the band, it is kept when nothing fresh fits as well, and inside the band
  it comes before a verse this person already got. A verse the person got keeps its date.
- No hub_ids field, or the old-book path -> exactly today's results and stats.
- stats["hubs_skipped"] counts hubs swapped out (only when the god has hubs);
  stats["given_skipped"] still counts only the person's own verses. The mapping's extra
  fields never stay in stats. The turn log carries hubs_skipped.
- deity_mappings/{god}.verse_hyde (bool) is read only when the verse books are searched:
  False = embed the raw message, True = HyDE, absent = today (_HYDE_GODS). The old-book
  path never reads it. retrieve(verse_hyde=True/False) overrides both, for book_ab's arms.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.retrieval import RetrievalService
from tests.test_turn_timings import _complete, _TimedLLM, _TimedRetrieval, _turn
from tests.test_verse_choice_v2 import _doc, _ids

_QUERY = "mann shant nahi rehta"
_SHIVA = {"corpus_god": "shiva", "allowed_books": ["shiv purana"], "verse_books": ["shiva gita"]}
_AMBE = {"corpus_god": "ambe", "allowed_books": ["devi gita"], "verse_books": ["devi gita v2"]}
# a..e = today's top 5; f is fresh and inside the band (best 0.00 + 0.03); g is not.
_IN_BAND = [0.00, 0.01, 0.015, 0.02, 0.025, 0.028, 0.30]


def _svc(mapping: dict, dists: list[float] = _IN_BAND):
    docs = [_doc(c, 1 - d) for c, d in zip("abcdefg", dists)]
    chunks = MagicMock()
    vq = MagicMock()
    vq.get = AsyncMock(return_value=docs)
    chunks.find_nearest = MagicMock(return_value=vq)
    chunks.where = MagicMock(return_value=chunks)
    snap = MagicMock(exists=True)
    snap.to_dict.return_value = dict(mapping)
    mappings = MagicMock()
    mappings.document.return_value.get = AsyncMock(return_value=snap)
    db = MagicMock()
    db.collection.side_effect = lambda name: mappings if name == "deity_mappings" else chunks
    emb = MagicMock()
    emb.embed_text = AsyncMock(return_value=[1.0, 0.0])
    svc = RetrievalService(db=db, embedding_svc=emb, max_retrieval_docs=20, rerank_top_k=5)
    svc._hyde = AsyncMock(return_value="a scripture-style passage")
    return svc


# ── hubs ──────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_hub_gives_way_to_a_fresh_passage_inside_the_band():
    stats: dict = {}
    out = await _svc({**_AMBE, "hub_ids": ["a"]}).retrieve(_QUERY, god="ambe_maa", verse_books=True, stats=stats)
    assert _ids(out) == list("bcdef")
    assert stats["hubs_skipped"] == 1
    assert "given_skipped" not in stats


@pytest.mark.asyncio
async def test_a_hub_is_kept_when_nothing_fresh_fits_as_well():
    stats: dict = {}
    svc = _svc({**_AMBE, "hub_ids": ["a"]}, [0.00, 0.05, 0.06, 0.07, 0.08, 0.09, 0.30])
    out = await svc.retrieve(_QUERY, god="ambe_maa", verse_books=True, stats=stats)
    assert _ids(out) == list("abcde")
    assert stats["hubs_skipped"] == 0


@pytest.mark.asyncio
async def test_inside_the_band_a_hub_comes_before_a_verse_this_person_got():
    svc = _svc({**_AMBE, "hub_ids": ["b"]}, [0.00, 0.01, 0.10, 0.11, 0.12, 0.13, 0.30])
    out = await svc.retrieve(_QUERY, god="ambe_maa", verse_books=True, given={"a": "2026-11-10"})
    assert _ids(out) == ["b", "a", "c", "d", "e"]


@pytest.mark.asyncio
async def test_hubs_and_the_persons_verses_are_counted_apart():
    stats: dict = {}
    svc = _svc({**_AMBE, "hub_ids": ["a"]})
    out = await svc.retrieve(_QUERY, god="ambe_maa", verse_books=True, given={"b": "2026-11-10"}, stats=stats)
    assert _ids(out) == ["c", "d", "e", "f", "b"]     # one fresh spare (f): the hub goes, b stays last
    assert stats["hubs_skipped"] == 1 and stats["given_skipped"] == 0


@pytest.mark.asyncio
async def test_a_hub_the_person_already_got_keeps_their_date():
    svc = _svc({**_AMBE, "hub_ids": ["a", "b"]}, [0.00, 0.01, 0.10, 0.11, 0.12, 0.13, 0.30])
    out = await svc.retrieve(_QUERY, god="ambe_maa", verse_books=True, given={"a": "2026-11-10"})
    assert _ids(out)[:2] == ["b", "a"]                # b: hub only ("0000-00-00"); a: the person's date


@pytest.mark.asyncio
async def test_no_hub_ids_field_is_exactly_today():
    stats: dict = {}
    out = await _svc(_AMBE).retrieve(_QUERY, god="ambe_maa", verse_books=True, stats=stats)
    assert _ids(out) == list("abcde")
    assert "hubs_skipped" not in stats and "given_skipped" not in stats


@pytest.mark.asyncio
async def test_the_old_book_path_ignores_hubs():
    stats: dict = {}
    out = await _svc({**_AMBE, "hub_ids": ["a"]}).retrieve(_QUERY, god="ambe_maa", stats=stats)
    assert _ids(out) == list("abcde")
    assert "hubs_skipped" not in stats


@pytest.mark.asyncio
async def test_the_mappings_fields_never_stay_in_stats():
    stats: dict = {}
    await _svc({**_SHIVA, "hub_ids": ["a"], "verse_hyde": False}).retrieve(
        _QUERY, god="shiva", verse_books=True, stats=stats)
    assert "hub_ids" not in stats and "verse_hyde" not in stats


def test_the_turn_log_carries_hubs_skipped():
    class _HubRetrieval(_TimedRetrieval):
        async def retrieve(self, query, **kwargs):
            out = await super().retrieve(query, **kwargs)
            kwargs["stats"]["hubs_skipped"] = 2
            return out

    assert _complete(_turn(_TimedLLM(), _HubRetrieval()))["hubs_skipped"] == 2


# ── HyDE per verse book ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_verse_hyde_false_embeds_the_raw_message_on_the_verse_books():
    stats: dict = {}
    svc = _svc({**_SHIVA, "verse_hyde": False})
    await svc.retrieve(_QUERY, god="shiva", verse_books=True, stats=stats)
    svc._hyde.assert_not_awaited()
    assert svc._embedding_svc.embed_text.await_args.args[0] == _QUERY
    assert stats["hyde"] == "off"


@pytest.mark.asyncio
async def test_no_verse_hyde_field_is_today():
    shiva, ambe = _svc(_SHIVA), _svc(_AMBE)
    await shiva.retrieve(_QUERY, god="shiva", verse_books=True)
    await ambe.retrieve(_QUERY, god="ambe_maa", verse_books=True)
    shiva._hyde.assert_awaited_once()
    ambe._hyde.assert_not_awaited()


@pytest.mark.asyncio
async def test_verse_hyde_true_turns_hyde_on_for_any_god():
    svc = _svc({**_AMBE, "verse_hyde": True})
    await svc.retrieve(_QUERY, god="ambe_maa", verse_books=True)
    svc._hyde.assert_awaited_once()


@pytest.mark.asyncio
async def test_the_old_book_path_ignores_verse_hyde():
    svc = _svc({**_SHIVA, "verse_hyde": False})
    await svc.retrieve(_QUERY, god="shiva")
    svc._hyde.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_explicit_verse_hyde_overrides_the_god():
    shiva, ambe = _svc(_SHIVA), _svc({**_AMBE, "verse_hyde": False})
    await shiva.retrieve(_QUERY, god="shiva", book="shiva gita", verse_hyde=False)
    await ambe.retrieve(_QUERY, god="ambe_maa", verse_books=True, verse_hyde=True)
    shiva._hyde.assert_not_awaited()
    ambe._hyde.assert_awaited_once()
