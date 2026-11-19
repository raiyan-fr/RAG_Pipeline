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
