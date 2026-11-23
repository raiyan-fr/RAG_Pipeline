"""[R-M38] One verse per passage (A) vs 2 (B2) or 3 (B3) short verses grouped.

Why: before every god's verse book is rebuilt (R-H22), the owner wants to know whether
grouping 2-3 short verses gives better-fitting, more varied verses than one verse per
passage. The test runs on Ambe Maa (Devi Gita) and Ganesh (Ganesh Gita), the two
verse-level books, entirely on the laptop: B is never written to Firestore, so live
search cannot see it.

Contract these tests fix (scripts/verse_grouping.py):
- group_units(units, size, cap_words=120): consecutive verses (verse n, n+1, ...) of the
  same chapter, speaker and kind, at most `size` per group and at most `cap_words` words
  of meaning in total; a verse longer than the cap stays alone. Every verse lands in
  exactly one group, in book order. size=1 is today's book.
- merge(group): one passage; text and embed input are the members' joined in order, so
  the chat model sees the whole group; `verses` lists the member ids; a one-verse group
  is that verse unchanged.
- local_search(qvec, passages, pool=20, top_k=20): the chat's search, done in memory:
  cosine top `pool`, then teaching passages first (similarity order kept within a
  kind), then identical texts collapsed. Returns (passage, cosine distance) pairs.
- distinct_verses(rows, k): different verses covered by all problems' top k (a group
  counts all its verses).
- blind_order(god, i): the same arm order every run for a problem, not the same for all
  problems; judge_prompt shows sets as X/Y/Z, never the arm names; parse_scores reads
  the judge's JSON (fenced or not) and rejects anything outside 1-5.
- PROBLEMS: the 40 from R-H13 plus 40 new, 80 different messages, Hindi script included.
- main(["--dry-run"]): no network; prints the planned ₹ cost, at most the ₹10 approved.
"""
from __future__ import annotations

import socket

import pytest


@pytest.fixture
def vg():
    # Imported per test, so a missing module fails these tests one by one
    # instead of stopping the whole suite at collection.
    from scripts import verse_grouping
    return verse_grouping


def _u(ch, v, words=10, speaker="Devi", kind="teaching", text=None):
    return {"id": f"{ch}.{v}", "chapter": ch, "verse": v, "speaker": speaker, "kind": kind,
            "meaning": " ".join(["w"] * words), "text": text or f"text {ch}.{v}",
            "embed": f"embed {ch}.{v}"}


def _ids(groups):
    return [[u["id"] for u in g] for g in groups]


# ── grouping ──────────────────────────────────────────────────────────────────

def test_size_one_is_todays_book(vg):
    units = [_u(1, 1), _u(1, 2), _u(1, 3)]
    assert _ids(vg.group_units(units, 1)) == [["1.1"], ["1.2"], ["1.3"]]


def test_groups_consecutive_verses_up_to_size(vg):
    units = [_u(1, v) for v in range(1, 6)]
    assert _ids(vg.group_units(units, 2)) == [["1.1", "1.2"], ["1.3", "1.4"], ["1.5"]]
    assert _ids(vg.group_units(units, 3)) == [["1.1", "1.2", "1.3"], ["1.4", "1.5"]]


def test_never_groups_across_chapter_speaker_kind_or_a_gap(vg):
    units = [_u(1, 1), _u(2, 2),                                   # chapter changes
             _u(3, 1), _u(3, 2, speaker="Vyasa"),                  # speaker changes
             _u(4, 1), _u(4, 2, kind="hymn"),                      # kind changes
             _u(5, 1), _u(5, 3)]                                   # verse 5.2 is missing
    assert all(len(g) == 1 for g in vg.group_units(units, 3))


def test_word_cap_and_long_verses_alone(vg):
    units = [_u(1, 1, words=70), _u(1, 2, words=60), _u(1, 3, words=130), _u(1, 4, words=20)]
    # 70+60 > 120, so 1.1 stays alone; 1.3 is over the cap on its own.
    assert _ids(vg.group_units(units, 3, cap_words=120)) == [["1.1"], ["1.2"], ["1.3"], ["1.4"]]
    units = [_u(1, 1, words=50), _u(1, 2, words=50), _u(1, 3, words=50)]
    assert _ids(vg.group_units(units, 3, cap_words=120)) == [["1.1", "1.2"], ["1.3"]]


def test_every_verse_once_in_book_order(vg):
    units = [_u(2, 2), _u(1, 2), _u(1, 1), _u(2, 1)]                # input out of order
    groups = vg.group_units(units, 2)
    assert [u["id"] for g in groups for u in g] == ["1.1", "1.2", "2.1", "2.2"]


def test_merge_joins_members_in_order(vg):
    p = vg.merge([_u(1, 1, text="first"), _u(1, 2, text="second")])
    assert p["text"].index("first") < p["text"].index("second")
    assert "embed 1.1" in p["embed"] and "embed 1.2" in p["embed"]
    assert p["verses"] == ["1.1", "1.2"]
    assert p["kind"] == "teaching"


def test_merge_of_one_verse_is_unchanged(vg):
    u = _u(1, 1, text="only")
    p = vg.merge([u])
    assert (p["text"], p["embed"], p["verses"]) == ("only", "embed 1.1", ["1.1"])


# ── the search, in memory ─────────────────────────────────────────────────────

def _p(pid, vec, kind="teaching", text=None):
    return {"id": pid, "vec": vec, "kind": kind, "text": text or pid, "verses": [pid]}


def test_local_search_orders_by_cosine_and_reports_distance(vg):
    ps = [_p("far", [0.0, 1.0]), _p("near", [1.0, 0.0]), _p("mid", [0.6, 0.8])]
    out = vg.local_search([1.0, 0.0], ps)
    assert [p["id"] for p, _ in out] == ["near", "mid", "far"]
    assert [d for _, d in out] == pytest.approx([0.0, 0.4, 1.0])


def test_local_search_puts_teaching_first_inside_the_pool(vg):
    ps = [_p("hymn", [1.0, 0.0], kind="hymn"), _p("teach", [0.6, 0.8]),
          _p("teach_outside_pool", [0.0, 1.0])]
    out = vg.local_search([1.0, 0.0], ps, pool=2)
    assert [p["id"] for p, _ in out] == ["teach", "hymn"]


def test_local_search_collapses_identical_text(vg):
    ps = [_p("a", [1.0, 0.0], text="Same  text"), _p("b", [0.9, 0.1], text="same text"),
          _p("c", [0.0, 1.0])]
    assert [p["id"] for p, _ in vg.local_search([1.0, 0.0], ps)] == ["a", "c"]


def test_local_search_respects_top_k(vg):
    ps = [_p(str(i), [1.0, i / 10]) for i in range(10)]
    assert len(vg.local_search([1.0, 0.0], ps, top_k=3)) == 3


def test_distinct_verses_counts_every_verse_of_a_group(vg):
    rows = [{"ids": ["g1", "v3"], "verses": [["1.1", "1.2"], ["1.3"]]},
            {"ids": ["g1", "v4"], "verses": [["1.1", "1.2"], ["1.4"]]}]
    assert vg.distinct_verses(rows, 1) == 2          # g1 = 1.1 + 1.2
    assert vg.distinct_verses(rows, 2) == 4


# ── the blind judge ───────────────────────────────────────────────────────────

def test_blind_order_is_stable_per_problem_but_not_fixed(vg):
    assert vg.blind_order("ganesh", 7) == vg.blind_order("ganesh", 7)
    assert sorted(vg.blind_order("ganesh", 7)) == sorted(vg.ARMS)
    orders = {tuple(vg.blind_order(g, i)) for g in ("ambe_maa", "ganesh") for i in range(80)}
    assert len(orders) > 1


def test_judge_prompt_hides_the_arms(vg):
    prompt = vg.judge_prompt("Ambe Maa", "naukri chali gayi",
                             [("X", ["verse one"]), ("Y", ["verse two", "verse three"]),
                              ("Z", ["verse four"])])
    assert "naukri chali gayi" in prompt and "verse three" in prompt
    for label in ("X", "Y", "Z"):
        assert label in prompt
    for arm in vg.ARMS:
        assert f"{arm}:" not in prompt and f"arm {arm}" not in prompt.lower()
    assert "B2" not in prompt and "B3" not in prompt


@pytest.mark.parametrize("raw", ['{"X": 4, "Y": 2, "Z": 5}',
                                 '```json\n{"X": 4, "Y": 2, "Z": 5}\n```'])
def test_parse_scores(vg, raw):
    assert vg.parse_scores(raw, ["X", "Y", "Z"]) == {"X": 4, "Y": 2, "Z": 5}


@pytest.mark.parametrize("raw", ["not json", '{"X": 4, "Y": 2}', '{"X": 9, "Y": 2, "Z": 5}',
                                 '{"X": "good", "Y": 2, "Z": 5}'])
def test_parse_scores_rejects_bad_answers(vg, raw):
    assert vg.parse_scores(raw, ["X", "Y", "Z"]) is None


# ── problems and the dry run ──────────────────────────────────────────────────

def test_eighty_different_problems_with_hindi_script(vg):
    from scripts.retrieval_spread import PROBLEMS as R_H13

    assert len(vg.PROBLEMS) == 80
    assert len({msg for _, msg in vg.PROBLEMS}) == 80
    assert vg.PROBLEMS[:40] == R_H13
    assert sum(any("ऀ" <= ch <= "ॿ" for ch in msg) for _, msg in vg.PROBLEMS[40:]) >= 8


def test_dry_run_makes_no_network_call_and_stays_in_budget(vg, monkeypatch, capsys):
    def _no_network(*a, **k):
        raise AssertionError("dry run must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    assert vg.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "₹" in out and "80 problems" in out
    cost = float(out.split("₹")[1].split()[0])
    assert 0 < cost <= 10


# ── control: same number of verses ([R-M38] follow-up) ────────────────────────
# Grouped top 3s carry 2-3x the verses, so a higher fit could just be "more verses
# shown". The control gives A as many single verses as the grouped top 3 holds and
# judges all four sets blind in one call.

def test_matched_count_is_verses_in_the_grouped_top_k(vg):
    row = {"verses": [["1.1", "1.2"], ["1.3"], ["1.4", "1.5", "1.6"], ["2.1"]]}
    assert vg.matched_count(row) == 6
    assert vg.matched_count(row, k=1) == 2


def test_control_sets_match_the_verse_budget_and_hide_the_arms(vg):
    meaning = {f"a{i}": f"single {i}" for i in range(10)}
    a = {"ids": [f"a{i}" for i in range(10)]}
    b2 = {"verses": [["x", "y"], ["z"], ["w", "v"]], "top3": ["g1", "g2", "g3"]}
    b3 = {"verses": [["x", "y", "z"], ["w"], ["v", "u", "t"]], "top3": ["h1", "h2", "h3"]}
    sets = vg.control_sets("ganesh", 3, a, b2, b3, meaning)
    by_arm = dict(sets)
    assert by_arm["A=B2"] == [f"single {i}" for i in range(5)]
    assert by_arm["A=B3"] == [f"single {i}" for i in range(7)]
    assert by_arm["B2"] == ["g1", "g2", "g3"] and by_arm["B3"] == ["h1", "h2", "h3"]
    assert [arm for arm, _ in sets] == [arm for arm, _ in vg.control_sets("ganesh", 3, a, b2, b3, meaning)]
    orders = {tuple(arm for arm, _ in vg.control_sets("ganesh", i, a, b2, b3, meaning)) for i in range(40)}
    assert len(orders) > 1
