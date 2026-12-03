"""[R-H28] Replay the in-stream sentence filter over every saved god reply (free: no model calls).

Input: all_chats.json from docs/audits/2026-11-19-audit-scripts/dump_all_chats.py (what people saw).
Prints, per category: sentences dropped, replies touched, % of all god lines. Samples go to
<out>/stream_filter_drops.jsonl (real chat text: scratch only, never the repo).

    python scripts/stream_filter_replay.py --chats ~/scratch-chats/data/all_chats.json --out ~/scratch-chats
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import safety  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chats", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--care", action="store_true", help="also apply the care-only blanket-promise rule")
    a = ap.parse_args()
    chats = json.load(open(a.chats))
    lines = replies = hit_replies = 0
    cats: Counter = Counter()
    rep_cats: Counter = Counter()
    emptied = 0
    rows = []
    for s in chats:
        for m in s["msgs"]:
            if m.get("r") == "user":
                continue
            replies += 1
            seen, kept_any = set(), False
            for line in (m.get("t") or "").split("\n"):
                if not line.strip():
                    continue
                lines += 1
                kept, c = safety.stream_filter_line(line, care=a.care)
                for x in c:
                    cats[x] += 1
                    seen.add(x)
                    rows.append({"cat": x, "god": s.get("god"), "sid": (s.get("sid") or "")[:8], "line": line})
                kept_any = kept_any or bool(kept.strip())
            for x in seen:
                rep_cats[x] += 1
            hit_replies += bool(seen)
            emptied += bool(seen) and not kept_any
    Path(a.out, "stream_filter_drops.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print(f"god replies {replies}, lines {lines}; replies touched {hit_replies} "
          f"({100 * hit_replies / max(replies, 1):.2f}%); replies left empty {emptied}")
    for k, v in cats.most_common():
        print(f"  {k:9} sentences {v:4}  replies {rep_cats[k]:4}  ({100 * v / max(lines, 1):.2f}% of lines)")


if __name__ == "__main__":
    main()
