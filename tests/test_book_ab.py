"""[R-H48] Old Devi Gita passages vs the new one-meaning-per-verse book, through the real search.

Why: before any switch points Ambe Maa at "devi gita v2", we need to know its search finds
better-fitting verses and fewer hubs than today's "devi gita". Both books are searched with
the chat's own retrieve(book=...) for the same 80 problems (R-M38's), so nothing live changes.

Fair fit grade: the judge sees every verse through ONE text, our new English meaning, whichever
book found it. So it grades which verses each search picked, not which book reads more easily.

Contract (scripts/book_ab.py):
- verse_ref(chunk_id, metadata): "chapter.verse" for an old passage (from its metadata) and
  for a new one (its id is "devi gita v2:<chapter>:<verse>"); None when it has neither.
- judge_texts(refs, meaning, fallback): the new English meaning for each ref; a passage
  with no ref or no meaning shows its own text (fallback), so nothing is hidden.
- ab_sets(god, i, old, new): the two arms as X/Y in a per-problem order, stable across runs.
- main(["--dry-run"]): no network; prints the ₹ cost (at most ₹5).
"""
from __future__ import annotations

import socket

import pytest


@pytest.fixture
def ab():
    from scripts import book_ab
    return book_ab


def test_verse_ref_for_old_and_new_passages(ab):
    assert ab.verse_ref("2904a0c0-uuid", {"chapter": 1, "verse": 58}) == "1.58"
    assert ab.verse_ref("devi gita v2:6:17", {"chapter": "6", "verse": "17"}) == "6.17"
    assert ab.verse_ref("devi gita v2:6:17", {}) == "6.17"
    assert ab.verse_ref("random-uuid", {}) is None


def test_judge_texts_use_one_meaning_per_verse(ab):
    meaning = {"1.58": "The gods spoke of their sorrow.", "6.17": "I am he and he is I."}
    got = ab.judge_texts(["6.17", None, "9.99"], meaning, ["old 6.17 text", "no ref text", "old 9.99 text"])
    assert got == ["I am he and he is I.", "no ref text", "old 9.99 text"]


def test_ab_sets_are_blind_and_stable(ab):
    old, new = ["o1", "o2", "o3"], ["n1", "n2", "n3"]
    first = ab.ab_sets("ambe_maa", 4, old, new)
    assert first == ab.ab_sets("ambe_maa", 4, old, new)
    assert sorted(arm for arm, _ in first) == ["new", "old"]
    assert dict(first) == {"old": old, "new": new}
    orders = {tuple(arm for arm, _ in ab.ab_sets("ambe_maa", i, old, new)) for i in range(80)}
    assert len(orders) == 2


def test_dry_run_makes_no_network_call(ab, monkeypatch, capsys):
    def _no_network(*a, **k):
        raise AssertionError("dry run must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    assert ab.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "80 problems" in out and "₹" in out
    assert 0 < float(out.split("₹")[1].split()[0]) <= 5


# [R-H51] Kali: old "devi mahatmya" vs her own words (arm A), alone or with the gods' hymns
# (arm B), and with caution-tagged verses ranked last (owner 21 Nov) to see what safety costs in fit.
def _c(cid, kind, cautions=None):
    from app.models.document import DocumentChunk
    return DocumentChunk(chunk_id=cid, doc_id="d", text=cid, language="mul", chunk_index=0, char_start=0,
                         char_end=1, metadata={"kind": kind, **({"cautions": cautions} if cautions else {})})


def test_kali_books(ab):
    assert ab.BOOKS["devi mahatmya v2"][:2] == ("devi mahatmya", "kali")
    assert ab.BOOKS["devi mahatmya hymns"][:2] == ("devi mahatmya", "kali")
    assert ab.NAMES["kali"] == "Kali"


def test_merge_books_like_the_chats_multi_book_search(ab):
    # the chat merges per-book candidates by distance, then puts teachings first
    a = [(0.30, _c("a1", "teaching", ["wealth"])), (0.50, _c("a2", "narrative"))]
    b = [(0.20, _c("b1", "hymn")), (0.40, _c("b2", "teaching"))]
    chunks, dist = ab.merge_books([a, b], demote_cautions=False)
    assert [c.chunk_id for c in chunks] == ["a1", "b2", "b1", "a2"] and dist == [0.30, 0.40, 0.20, 0.50]
    chunks, _ = ab.merge_books([a, b], demote_cautions=True)
    assert [c.chunk_id for c in chunks] == ["b2", "b1", "a2", "a1"]


def test_summary_counts_cautioned_verses_in_top3(ab):
    row = {"ids": ["x", "y", "z"], "distances": [0.2, 0.3, 0.4], "refs": ["1.1", "1.2", "1.3"],
           "tokens_top3": 10, "fit": 4, "cautions_top3": 2}
    out = ab.summarize({"old": [row], "new": [{**row, "cautions_top3": 0}]})
    assert out[0].split()[-2:] == ["caution", "top3"]
    assert out[1].split()[-1] == "2" and out[2].split()[-1] == "0"


def test_dry_run_kali_both_books_demoted(ab, monkeypatch, capsys):
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    assert ab.main(["--dry-run", "--book", "devi mahatmya v2", "--also", "devi mahatmya hymns", "--demote-cautions"]) == 0
    out = capsys.readouterr().out
    assert "'devi mahatmya' vs 'devi mahatmya v2 + devi mahatmya hymns'" in out and "kali" in out
    assert "cautions last" in out and 0 < float(out.split("₹")[1].split()[0]) <= 5


# [R-M65] Khatu Shyam and Sai Baba: old one-language blocks vs one passage per teaching.
# These books have no verse units, so the judge reads each passage's own text.
def test_khatu_and_sai_teaching_books(ab):
    assert ab.BOOKS["khatu teachings v2"][:2] == ("skanda puran", "khatu_shyam")
    assert ab.BOOKS["sai teachings v2"][:2] == ("shri sai satcharitra", "sai_baba")
    assert ab.NAMES["khatu_shyam"] == "Khatu Shyam" and ab.NAMES["sai_baba"] == "Sai Baba"


def test_meanings_skip_a_book_without_units(ab):
    assert ab.load_meanings([None]) == {}


def test_dry_run_khatu(ab, monkeypatch, capsys):
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    assert ab.main(["--book", "khatu teachings v2", "--dry-run"]) == 0
    assert "khatu_shyam" in capsys.readouterr().out


# [R-H77] Verse hubs: the same book with HyDE on vs off (--old = --book, --old-hyde/--new-hyde),
# and a hub list applied to the new arm (--hubs), before anything is written to deity_mappings.
def test_apply_hubs_swaps_a_hub_inside_the_band_and_keeps_distances_in_step(ab):
    chunks = [_c(x, "teaching") for x in "abcdefg"]
    dist = [0.00, 0.01, 0.015, 0.02, 0.025, 0.028, 0.30]
    out, d = ab.apply_hubs(chunks, dist, ["a"])
    assert [c.chunk_id for c in out] == list("bcdefag")
    assert d == [0.01, 0.015, 0.02, 0.025, 0.028, 0.00, 0.30]
    assert ab.apply_hubs(chunks, dist, []) == (chunks, dist)


def test_dry_run_same_book_hyde_on_vs_off_with_hubs(ab, monkeypatch, capsys):
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    assert ab.main(["--dry-run", "--book", "shiva gita", "--old", "shiva gita", "--old-hyde", "on",
                    "--new-hyde", "off", "--hubs", "shiva gita:6:48,shiva gita:6:46"]) == 0
    out = capsys.readouterr().out
    assert "'shiva gita, HyDE on' vs 'shiva gita, HyDE off, 2 hubs'" in out


def test_run_passes_hyde_per_arm_and_swaps_hubs_in_the_new_arm(ab, monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    calls = []
    dist = [0.00, 0.01, 0.015, 0.02, 0.025, 0.028, 0.30]

    class _Svc:
        async def retrieve(self, msg, **kw):
            calls.append((kw["book"], kw["verse_hyde"]))
            kw["stats"]["distances"] = list(dist)
            return [_c(f"shiva gita:6:{i}", "teaching") for i in range(7)]

    monkeypatch.setattr(ab, "_env", lambda: None)
    monkeypatch.setattr(ab, "load_meanings", lambda units: {})     # units live on the data branch, not in CI
    monkeypatch.setattr("app.dependencies.get_retrieval_service", lambda: _Svc())
    monkeypatch.setattr(ab, "judge_all", AsyncMock(side_effect=lambda jobs, labels, cap: ([{"X": 4, "Y": 4}] * len(jobs), 0.0)))
    out = tmp_path / "ab.json"
    assert ab.main(["--book", "shiva gita", "--old", "shiva gita", "--old-hyde", "on", "--new-hyde", "off",
                    "--hubs", "shiva gita:6:0", "--out", str(out)]) == 0
    assert set(calls) == {("shiva gita", True), ("shiva gita", False)}
    import json
    res = json.loads(out.read_text())
    assert res["rows"]["old"][0]["ids"][0] == "shiva gita:6:0"
    assert res["rows"]["new"][0]["ids"][:5] == [f"shiva gita:6:{i}" for i in (1, 2, 3, 4, 5)]
    assert res["hyde"] == {"old": True, "new": False} and res["hubs"] == ["shiva gita:6:0"]
