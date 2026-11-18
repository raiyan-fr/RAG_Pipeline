"""[R-H13] Search spread + distances: the baseline the verse-choice switches are judged on.

Why: Kali's top 5 held the same Devi Mahatmya passage for 31 of 40 different problems
(17 Nov), and R-H19 keeps only candidates within `best distance + BAND`. Both need
numbers from the real search, and BAND needs the candidates' distances, which
retrieve() does not report today.

Contract these tests fix:
- RetrievalService.retrieve(..., stats={}) also fills stats["distances"]: the cosine
  distance (1 - cosine similarity) of each returned passage, in the returned order,
  on both the one-query and the per-book merged path. A passage with no stored
  embedding gets None. Callers that pass no stats are unchanged.
- scripts/retrieval_spread.py:
  - hub(results, k): the passage found in the most problems' top k, and in how many
    (a passage counts once per problem);
  - distinct(results, k): distinct passages over all problems' top k;
  - in_band(distances, band): candidates within best + band (None skipped);
  - god_summary(rows): per god — problems, empty searches, distinct and hub for top 3
    and top 5, best-distance p50, and p50 candidates in band for 0.02 / 0.05 / 0.08
    (distance numbers over the searches that found something);
  - main(["--dry-run"]): no network; prints the ₹ cost (HyDE runs for krishna and
    shiva only, one call per problem).
"""
from __future__ import annotations

import socket
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.test_deity_mappings import _make_chunk_doc, _make_retrieval_svc


@pytest.fixture
def rsp():
    # Imported per test, so a missing module fails these tests one by one
    # instead of stopping the whole suite at collection.
    from scripts import retrieval_spread
    return retrieval_spread


# ── retrieve() reports distances ──────────────────────────────────────────────

def _doc(i: int, vec: list[float] | None):
    d = _make_chunk_doc(i)
    d.to_dict.return_value["embedding"] = vec
    return d


def _svc(books: list[str], knn):
    svc = _make_retrieval_svc(MagicMock())
    svc._resolve_deity_mapping = AsyncMock(return_value=("kali", books))
    svc._embedding_svc.embed_text = AsyncMock(return_value=[1.0, 0.0])
    svc._knn_query = knn
    return svc


@pytest.mark.asyncio
async def test_retrieve_reports_cosine_distance_per_returned_passage():
    async def _knn(q, god, book=None):
        return [_doc(0, [1.0, 0.0]), _doc(1, [0.6, 0.8]), _doc(2, [0.0, 1.0])]

    stats: dict = {}
    chunks = await _svc([], _knn).retrieve("darr lagta hai", god="kali", stats=stats)
    assert [c.chunk_id for c in chunks] == ["chunk-0", "chunk-1", "chunk-2"]
    assert stats["distances"] == pytest.approx([0.0, 0.4, 1.0])


@pytest.mark.asyncio
async def test_distances_are_cosine_not_raw_dot_product():
    async def _knn(q, god, book=None):
        return [_doc(0, [3.0, 0.0])]          # same direction, not unit length

    stats: dict = {}
    await _svc([], _knn).retrieve("q", god="kali", stats=stats)
    assert stats["distances"] == pytest.approx([0.0])


@pytest.mark.asyncio
async def test_distances_follow_the_merged_order_across_books():
    async def _knn(q, god, book=None):
        return {"a": [_doc(1, [0.0, 1.0])], "b": [_doc(0, [1.0, 0.0])]}[book]

    stats: dict = {}
    chunks = await _svc(["a", "b"], _knn).retrieve("q", god="kali", stats=stats)
    assert [c.chunk_id for c in chunks] == ["chunk-0", "chunk-1"]
    assert stats["distances"] == pytest.approx([0.0, 1.0])


@pytest.mark.asyncio
async def test_missing_embedding_gives_none():
    async def _knn(q, god, book=None):
        return [_doc(0, [1.0, 0.0]), _doc(1, None)]

    stats: dict = {}
    await _svc([], _knn).retrieve("q", god="kali", stats=stats)
    assert stats["distances"][0] == pytest.approx(0.0)
    assert stats["distances"][1] is None


# ── spread counting ───────────────────────────────────────────────────────────

RESULTS = [
    ["hub", "a", "b", "c", "d"],
    ["x", "hub", "y", "z", "w"],
    ["p", "q", "r", "hub", "s"],
    [],                                         # an empty search
]


def test_hub_counts_problems_not_slots(rsp):
    assert rsp.hub(RESULTS, 5) == ("hub", 3)
    assert rsp.hub([["h", "h"], ["h"]], 5) == ("h", 2)


def test_hub_respects_k(rsp):
    assert rsp.hub(RESULTS, 2) == ("hub", 2)


def test_hub_of_nothing(rsp):
    assert rsp.hub([[], []], 5) == (None, 0)


def test_distinct_over_top_k(rsp):
    assert rsp.distinct(RESULTS, 3) == 8          # hub a b x y p q r
    assert rsp.distinct(RESULTS, 5) == 13


def test_in_band(rsp):
    assert rsp.in_band([0.30, 0.32, 0.34, 0.50], 0.05) == 3
    assert rsp.in_band([0.30, None, 0.31], 0.02) == 2
    assert rsp.in_band([], 0.05) == 0
    assert rsp.in_band([None], 0.05) == 0


def test_god_summary(rsp):
    rows = [
        {"ids": ["hub", "a", "b", "c", "d"], "distances": [0.30, 0.31, 0.33, 0.40, 0.41]},
        {"ids": ["x", "hub", "y", "z", "w"], "distances": [0.20, 0.21, 0.30, 0.30, 0.30]},
        {"ids": [], "distances": []},
    ]
    s = rsp.god_summary(rows)
    assert s["problems"] == 3
    assert s["empty"] == 1
    assert s["distinct_top3"] == 5
    assert s["hub_top5"] == ("hub", 2)
    assert s["hub_top3"] == ("hub", 2)
    assert s["best_p50"] == pytest.approx(0.25)
    assert s["in_band_p50"][0.02] == pytest.approx(2)
    assert s["in_band_p50"][0.05] == pytest.approx(2.5)


def test_forty_problems_and_eight_gods(rsp):
    assert len(rsp.PROBLEMS) == 40
    assert len({msg for _, msg in rsp.PROBLEMS}) == 40
    assert set(rsp.GODS) == {"krishna", "shiva", "kali", "ambe_maa", "khatoo_shyam",
                             "sai_baba", "ganesh", "hanuman"}


# ── dry run ───────────────────────────────────────────────────────────────────

def test_dry_run_makes_no_network_call_and_prints_the_cost(rsp, monkeypatch, capsys):
    def _no_network(*a, **k):
        raise AssertionError("dry run must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    assert rsp.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "₹" in out and "80 HyDE" in out          # 40 problems × krishna, shiva
