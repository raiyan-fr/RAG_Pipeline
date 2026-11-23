#!/usr/bin/env python3
"""[R-H33] Judge a Phase 17 switch off vs on over saved real chats, fairly on speed.

Why: clicking through the panel is slow and a chat test costs about Rs 1 per reply.
Most switches can be judged by replaying saved data through the new code
(docs/features/20-reply-quality-and-retrieval.md §7). The owner picks each change by
quality AND speed, so neither arm may get an advantage:
  - same model, provider and region for both arms (check_same_setup),
  - arms take turns going first (alternate), the first reply of each arm is a warm-up,
  - keep a switch only when quality and speed are both not worse (verdict).

verse_retry and early_search change no text: judge them on the R-H11 live logs, not here.

Usage:
    venv/bin/python -m scripts.replay_switches --switch repeat_filter --limit 100 --dry-run
"""
from __future__ import annotations

import argparse
import re
import statistics
import sys

# Rs per replayed item, from the plan (§7, R-H15): repeat_filter replays saved text
# (free); verse_choice_v2 re-runs HyDE + an embedding per saved verse turn;
# practice_pick runs one flash-lite row helper per saved chat.
COST_PER_ITEM = {"repeat_filter": 0.0, "verse_choice_v2": 0.02, "practice_pick": 0.01}
# The task that builds each switch also wires its live replay into main().
BUILT_BY = {"repeat_filter": "R-H28", "verse_choice_v2": "R-H19", "practice_pick": "R-H25"}

SPEED_SLACK = 0.05          # within 5% slower counts as not worse (noise)
MIN_REPEAT_WORDS = 4        # a repeated sentence needs at least this many words
_SETUP_FIELDS = ("model", "provider", "region")


# ── fair on speed ─────────────────────────────────────────────────────────────

def alternate(questions: list) -> list[tuple[str, object]]:
    """A then B on even questions, B then A on odd ones, so time of day and the
    provider's prompt cache favour neither arm."""
    out = []
    for i, q in enumerate(questions):
        out += [("A", q), ("B", q)] if i % 2 == 0 else [("B", q), ("A", q)]
    return out


def check_same_setup(a: dict, b: dict) -> None:
    """Refuse to compare arms that ran on a different model, provider or region."""
    diff = [f for f in _SETUP_FIELDS if a.get(f) != b.get(f)]
    if diff:
        raise ValueError(f"arms differ on {', '.join(diff)}: {a} vs {b}")


def _pct(values: list[float], p: int) -> float:
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[p - 1]


def speed_summary(rows: list[dict]) -> dict[str, dict]:
    """p50/p90 first-text and whole-reply ms plus model calls per reply, per arm.
    Each arm's first row (in run order) is its warm-up and is not counted."""
    by_arm: dict[str, list[dict]] = {}
    for r in rows:
        by_arm.setdefault(r["arm"], []).append(r)
    out = {}
    for arm, rs in by_arm.items():
        rs = rs[1:]
        if not rs:
            continue
        first = [r["first_text_ms"] for r in rs]
        whole = [r["whole_ms"] for r in rs]
        out[arm] = {
            "n": len(rs),
            "first_text_p50": _pct(first, 50), "first_text_p90": _pct(first, 90),
            "whole_p50": _pct(whole, 50), "whole_p90": _pct(whole, 90),
            "model_calls": statistics.mean(r["model_calls"] for r in rs),
        }
    return out


def verdict(quality_a: float, quality_b: float, ms_a: float, ms_b: float) -> str:
    """B is the switch on. Keep when neither quality nor speed is worse, drop when
    both are, otherwise the owner decides with both numbers in front of them."""
    quality_ok = quality_b >= quality_a
    speed_ok = ms_b <= ms_a * (1 + SPEED_SLACK)
    if quality_ok and speed_ok:
        return "keep"
    if not quality_ok and not speed_ok:
        return "drop"
    return "owner decides"


# ── what the switches change ──────────────────────────────────────────────────

_SENTENCE_END = re.compile(r"(?<=[.!?।])\s+")
_NOT_WORD = re.compile(r"[^\w\sऀ-ॿ]")


def _sentences(reply: str) -> set[str]:
    """Normalised sentences of 4+ words in one god reply; verse lines ("> ") skipped."""
    out = set()
    for line in (reply or "").split("\n"):
        if line.lstrip().startswith(">"):
            continue
        for s in _SENTENCE_END.split(line):
            words = _NOT_WORD.sub("", s.lower()).split()
            if len(words) >= MIN_REPEAT_WORDS:
                out.add(" ".join(words))
    return out


def repeat_rate(chats: list[list[dict]]) -> float:
    """Share of chats where a god reply repeats a sentence from an earlier god reply."""
    if not chats:
        return 0.0
    repeating = 0
    for chat in chats:
        said: set[str] = set()
        for m in chat:
            if m.get("role") != "assistant":
                continue
            s = _sentences(m.get("content", ""))
            if s & said:
                repeating += 1
                break
            said |= s
    return repeating / len(chats)


def verse_spread(picks: list[tuple[str, str]]) -> dict[str, float]:
    """picks: (uid, passage id) in the order given. Distinct passages per person, and
    the share of picks that person had already been given."""
    if not picks:
        return {"distinct_per_user": 0.0, "already_given_share": 0.0}
    given: dict[str, set[str]] = {}
    repeats = 0
    for uid, pid in picks:
        seen = given.setdefault(uid, set())
        repeats += pid in seen
        seen.add(pid)
    return {
        "distinct_per_user": statistics.mean(len(s) for s in given.values()),
        "already_given_share": repeats / len(picks),
    }


# ── entry point ───────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--switch", required=True, choices=sorted(COST_PER_ITEM))
    ap.add_argument("--limit", type=int, default=100, help="saved chats / verse turns to replay")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and cost; no network")
    args = ap.parse_args(argv)

    cost = COST_PER_ITEM[args.switch] * args.limit
    print(f"{args.switch}: replay {args.limit} saved items, off vs on; planned cost ₹{cost:.2f}")
    if args.dry_run:
        return 0
    # ponytail: the live replay needs the switch's own code; each switch task adds its
    # loader + replay here (repeat_filter R-H28, verse_choice_v2 R-H19, practice_pick R-H25).
    print(f"live replay for {args.switch} is wired by [{BUILT_BY[args.switch]}]; not built yet",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
