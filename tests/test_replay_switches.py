"""[R-H33] Replay runner: judge each Phase 17 switch on saved real chats, fairly on speed.

Why: clicking through the panel is slow and a chat test costs about Rs 1 per reply.
Most switches can be judged by replaying saved data. The owner picks each change by
quality AND reply speed (18 Nov), so the runner must never hand one arm an advantage.

Contract these tests fix, for scripts/replay_switches.py:
- alternate(questions): arms take turns going first (A B, then B A, ...).
- check_same_setup(a, b): refuses to compare arms on a different model, provider or region.
- speed_summary(rows): p50/p90 of first-text and whole-reply time per arm, plus model
  calls per reply; the first reply of each arm is a warm-up and is not counted.
- verdict(...): "keep" when quality and speed are both not worse, "drop" when both are
  worse, else "owner decides". Speed within 5% counts as not worse.
- repeat_rate(chats): share of chats where the god repeats a sentence (4+ words) across
  replies; only god replies count, verse lines ("> ") never count.
- verse_spread(picks): distinct passages per person and the share already given to them.
- main(["--switch", ..., "--dry-run"]): no network and no model call; prints the
  planned cost in Rs.
"""
from __future__ import annotations

import socket

import pytest


@pytest.fixture
def rs():
    # Imported per test, so a missing module fails these tests one by one
    # instead of stopping the whole suite at collection.
    from scripts import replay_switches
    return replay_switches


# ── fair on speed ─────────────────────────────────────────────────────────────

def test_arms_take_turns_going_first(rs):
    assert rs.alternate(["q1", "q2", "q3"]) == [
        ("A", "q1"), ("B", "q1"),
        ("B", "q2"), ("A", "q2"),
        ("A", "q3"), ("B", "q3"),
    ]


@pytest.mark.parametrize("field", ["model", "provider", "region"])
def test_arms_on_a_different_setup_are_refused(rs, field):
    a = {"model": "gemini-3-flash-preview", "provider": "vertex", "region": "global"}
    b = dict(a, **{field: "something-else"})
    with pytest.raises(ValueError):
        rs.check_same_setup(a, b)
    rs.check_same_setup(a, dict(a))      # same setup is fine


def _rows(arm, warmup_ms, values):
    rows = [{"arm": arm, "first_text_ms": warmup_ms, "whole_ms": warmup_ms, "model_calls": 9}]
    rows += [{"arm": arm, "first_text_ms": v, "whole_ms": v * 2, "model_calls": 1} for v in values]
    return rows


def test_speed_summary_drops_the_warm_up_and_reports_p50_p90(rs):
    values = list(range(100, 1101, 100))           # 11 replies after the warm-up
    out = rs.speed_summary(_rows("A", 9000, values) + _rows("B", 9000, values))
    for arm in ("A", "B"):
        assert out[arm]["first_text_p50"] == 600
        assert out[arm]["first_text_p90"] == 1000
        assert out[arm]["whole_p50"] == 1200
        assert out[arm]["model_calls"] == 1          # the warm-up's 9 calls are not counted


@pytest.mark.parametrize("q_a,q_b,t_a,t_b,expected", [
    (4.0, 4.0, 1000, 1000, "keep"),                # same on both
    (4.0, 4.2, 1000, 700, "keep"),                 # better on both
    (4.0, 4.0, 1000, 1040, "keep"),                # 4% slower: within noise
    (4.0, 3.8, 1000, 1200, "drop"),                # worse on both
    (4.0, 4.5, 1000, 1300, "owner decides"),       # better reply, slower
    (4.0, 3.9, 1000, 600, "owner decides"),        # faster, slightly worse reply
])
def test_verdict_weighs_quality_and_speed(rs, q_a, q_b, t_a, t_b, expected):
    assert rs.verdict(q_a, q_b, t_a, t_b) == expected


# ── what the switches change ──────────────────────────────────────────────────

def _god(text):
    return {"role": "assistant", "content": text}


def _user(text):
    return {"role": "user", "content": text}


def test_repeat_rate_counts_chats_where_the_god_repeats_a_sentence(rs):
    repeating = [_god("Main tumhare saath hoon har pal. Batao kya hua?"),
                 _god("Samjha. Main tumhare saath hoon har pal.")]
    fresh = [_god("Batao kya hua?"), _god("Yeh kathin samay hai, par tum akele nahi ho.")]
    assert rs.repeat_rate([repeating, fresh]) == 0.5


def test_repeat_rate_ignores_the_person_and_verse_lines(rs):
    user_repeats = [_user("meri naukri chali gayi hai yaar"), _god("Kya hua beta?"),
                    _user("meri naukri chali gayi hai yaar"), _god("Main sun raha hoon, aage batao.")]
    verse_twice = [_god("> karmanye vadhikaraste ma phaleshu kadachana\nYeh yaad rakho."),
                   _god("> karmanye vadhikaraste ma phaleshu kadachana\nAb aage badho.")]
    assert rs.repeat_rate([user_repeats, verse_twice]) == 0.0


def test_verse_spread_counts_distinct_passages_and_repeats_per_person(rs):
    picks = [("u1", "gita:2:47"), ("u1", "gita:2:47"), ("u1", "gita:6:5"),
             ("u2", "gita:2:47")]
    out = rs.verse_spread(picks)
    assert out["distinct_per_user"] == 1.5          # u1: 2 distinct, u2: 1
    assert out["already_given_share"] == 0.25       # 1 of 4 picks was given to that person before


# ── dry run ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("switch", ["repeat_filter", "verse_choice_v2", "practice_pick"])
def test_dry_run_makes_no_network_call_and_prints_the_cost(rs, switch, monkeypatch, capsys):
    def _no_network(*a, **k):
        raise AssertionError("dry run must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    assert rs.main(["--switch", switch, "--limit", "100", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "₹" in out and switch in out
