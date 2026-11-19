#!/usr/bin/env python3
"""[R-H48] Old Devi Gita passages vs the new one-meaning-per-verse book, through the real search.

Both books are searched with the chat's own RetrievalService.retrieve(book=...) for R-M38's
80 problems, so nothing live changes. Measures per book: spread and hubs (R-H13's counts),
distinct verses, prompt size of the top 3, and fit. For fit the judge (flash-lite, blind,
X/Y in a per-problem order) sees every verse through ONE text, our new English meaning,
whichever book found it: it grades which verses each search picked, not which reads better.

[R-H22] --book "gita v2" does the same for Krishna: old "gita" blocks vs the new verses. The old
blocks carry no verse number, so the judge sees their own text for them.

Usage:
    venv/bin/python -m scripts.book_ab --dry-run
    venv/bin/python -m scripts.book_ab --out ab.json --spot spot.md
    venv/bin/python -m scripts.book_ab --book "gita v2" --out gita_ab.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import statistics
import sys
from pathlib import Path

from scripts.ingest_ambe_devi_gita import DEFAULT_KB
from scripts.translate_verses import GITA_SPINE, SHIVA_SPINE
from scripts.retrieval_spread import god_summary
from scripts.verse_grouping import GODS, PROBLEMS, _env, judge_all, judge_prompt

BOOKS = {  # new book -> (old book, god, the new book's units)
    "devi gita v2": ("devi gita", "ambe_maa", DEFAULT_KB.parent / "devi_gita_v2_units.jsonl"),
    "gita v2": ("gita", "krishna", GITA_SPINE.parent / "gita_v2_units.jsonl"),
    "shiva gita": ("shiv purana", "shiva", SHIVA_SPINE.parent / "shiva_gita_units.jsonl"),   # [R-H35]
}
NAMES = {**GODS, "krishna": "Krishna", "shiva": "Shiva"}
CANDIDATES = 20
RS_PER_SEARCH, RS_PER_JUDGE = 0.001, 0.01


def verse_ref(chunk_id: str, meta: dict) -> str | None:
    if meta.get("chapter") not in (None, "") and meta.get("verse") not in (None, ""):
        return f"{meta['chapter']}.{meta['verse']}"
    m = re.fullmatch(r".+:(\d+):(\d+)", chunk_id)
    return f"{m[1]}.{m[2]}" if m else None


def judge_texts(refs: list, meaning: dict, fallback: list[str]) -> list[str]:
    return [meaning.get(r) or f for r, f in zip(refs, fallback)]


def ab_sets(god: str, i: int, old: list[str], new: list[str]) -> list[tuple[str, list[str]]]:
    arms = random.Random(f"ab:{god}:{i}").sample(["old", "new"], 2)
    return [(arm, {"old": old, "new": new}[arm]) for arm in arms]


async def run(args) -> dict:
    _env()
    from app.dependencies import get_retrieval_service  # noqa: PLC0415
    from app.services.embedding import _estimate_tokens  # noqa: PLC0415

    meaning = {f"{u['chapter']}.{u['verse']}": u["en"]
               for u in map(json.loads, args.units.read_text(encoding="utf-8").splitlines()) if u.get("en")}
    svc, rows = get_retrieval_service(), {"old": [], "new": []}
    for _, msg in PROBLEMS:
        for arm, book in (("old", args.old), ("new", args.book)):
            for attempt in range(3):   # Vertex 429s under shared quota
                try:
                    stats: dict = {}
                    chunks = await svc.retrieve(msg, top_k=CANDIDATES, god=args.god, book=book, stats=stats)
                    break
                except Exception as exc:  # noqa: BLE001
                    print(f"  retry {arm}: {str(exc)[:80]}", file=sys.stderr)
                    await asyncio.sleep(3 * (attempt + 1))
            refs = [verse_ref(c.chunk_id, c.metadata) for c in chunks]
            rows[arm].append({"ids": [c.chunk_id for c in chunks], "distances": stats.get("distances", []),
                              "refs": refs, "top3": judge_texts(refs[:3], meaning, [c.text[:600] for c in chunks[:3]]),
                              "tokens_top3": sum(_estimate_tokens(c.text) for c in chunks[:3])})
    jobs = []
    for i, (_, msg) in enumerate(PROBLEMS):
        sets = ab_sets(args.god, i, rows["old"][i]["top3"], rows["new"][i]["top3"])
        jobs.append((args.god, i, [arm for arm, _ in sets],
                     judge_prompt(NAMES[args.god], msg, [(lb, t) for lb, (_, t) in zip("XY", sets)])))
    verdicts, paid = await judge_all(jobs, ["X", "Y"], args.max_rs)
    for (_, i, order, _), v in zip(jobs, verdicts):
        for label, arm in zip("XY", order):
            rows[arm][i].update(fit=v[label] if v else None, label=label)
    if args.spot:
        pick = random.Random("r-h48-spot").sample(jobs, 20)
        args.spot.write_text("\n\n---\n\n".join(f"## {n}. problem {i}\n\n{p}" for n, (_, i, _, p) in enumerate(pick, 1)))
    return {"god": args.god, "books": {"old": args.old, "new": args.book}, "spent_rs": round(paid, 2), "rows": rows,
            "problems": PROBLEMS}


def summarize(rows: dict) -> list[str]:
    pairs = [(o.get("fit"), n.get("fit")) for o, n in zip(rows["old"], rows["new"]) if o.get("fit") and n.get("fit")]
    out = ["book  distinct p3  verses top3  hub top3  hub top5  best p50  tokens top3 p50  fit mean  fit>=4"]
    for arm, rs in rows.items():
        s, fit = god_summary(rs), [r["fit"] for r in rs if r.get("fit")]
        out.append(f"{arm:<4}  {s['distinct_top3']:>11}  {len({x for r in rs for x in r['refs'][:3]}):>11}  "
                   f"{s['hub_top3'][1]:>8}  {s['hub_top5'][1]:>8}  {s['best_p50'] or 0:>8.3f}  "
                   f"{statistics.median(r['tokens_top3'] for r in rs):>15}  "
                   f"{statistics.mean(fit) if fit else 0:>8.2f}  {sum(f >= 4 for f in fit):>6}")
    out.append(f"per problem: new better {sum(n > o for o, n in pairs)} / tie {sum(n == o for o, n in pairs)} / "
               f"old better {sum(n < o for o, n in pairs)}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--book", choices=list(BOOKS), default="devi gita v2", help="the new book")
    ap.add_argument("--god", choices=list(NAMES), help="default per --book")
    ap.add_argument("--units", type=Path, help="the new book's units (for the English meanings); default per --book")
    ap.add_argument("--out", type=Path, default=Path("book_ab.json"))
    ap.add_argument("--spot", type=Path, help="write 20 blind sets for a by-hand check")
    ap.add_argument("--max-rs", type=float, default=5.0)
    ap.add_argument("--dry-run", action="store_true", help="print the plan and cost; no network")
    args = ap.parse_args(argv)
    args.old, god, units = BOOKS[args.book]
    args.god, args.units = args.god or god, args.units or units

    cost = len(PROBLEMS) * (2 * RS_PER_SEARCH + RS_PER_JUDGE)
    print(f"{len(PROBLEMS)} problems x 2 books ('{args.old}' vs '{args.book}') for {args.god}; "
          f"planned cost ₹{cost:.2f} (cap ₹{args.max_rs:g})")
    if args.dry_run:
        return 0
    res = asyncio.run(run(args))
    args.out.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print("\n".join(summarize(res["rows"])))
    print(f"spent ₹{res['spent_rs']}; raw results + blind key → {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
