#!/usr/bin/env python3
"""[R-H13] Search spread + distances: 40 everyday problems x 8 gods through the real search.

Why: on 17 Nov one Devi Mahatmya passage sat in Kali's top 5 for 31 of 40 different
problems. R-H19 will keep only candidates within `best distance + BAND`, then skip what
this person was already given; R-H22 re-ingests books one verse per passage. This is the
baseline both are judged on (docs/features/20-reply-quality-and-retrieval.md §6):
  - hub: the passage found in the most problems' top k, and in how many;
  - distinct: different passages over all 40 problems' top 3 / top 5;
  - distances: best-distance p50 and how many of the 20 candidates sit within
    best + 0.02 / 0.05 / 0.08 (to set BAND).

Same path as the chat: RetrievalService.retrieve with the god's books and HyDE (krishna,
shiva). No chat model, no writes. The raw results (ids, distances, passage heads) go to
--out, so a later run can be compared blind.

Usage:
    venv/bin/python -m scripts.retrieval_spread --dry-run
    venv/bin/python -m scripts.retrieval_spread --out retrieval_spread.json
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import statistics
import sys
from pathlib import Path

PROBLEMS = [  # (category, message): 40 different problems, EN / Hinglish / Hindi
    ("job loss", "I lost my job two months ago and I can't find anything"),
    ("job loss", "naukri chali gayi, ghar ka kharcha kaise chalega samajh nahi aata"),
    ("exam fear", "मेरी परीक्षा अगले हफ्ते है और बहुत डर लग रहा है"),
    ("exam fail", "I failed my exam again, everyone expected so much from me"),
    ("breakup", "mera breakup ho gaya, wo kisi aur ke saath hai ab"),
    ("breakup", "She left me after five years and I can't stop thinking about her"),
    ("marriage delay", "meri shaadi nahi ho rahi, 32 saal ki ho gayi hoon, ghar wale taane dete hain"),
    ("marriage conflict", "My husband and I fight every day about money"),
    ("in-laws", "सास मुझे हर बात पर ताने देती है, मैं थक गई हूँ"),
    ("parent illness", "Papa ko cancer hai, chemo chal rahi hai, bahut darr lagta hai"),
    ("own illness", "I have been diagnosed with diabetes and I feel my life is over"),
    ("grief", "My mother passed away last month and I can't accept it"),
    ("grief", "dadi chali gayi, unke bina ghar khaali lagta hai"),
    ("debt", "I have taken loans and can't repay them, the bank keeps calling"),
    ("business loss", "dukaan mein bahut nuksaan ho raha hai, customer nahi aate"),
    ("loneliness", "I moved to a new city and I have no friends at all"),
    ("loneliness", "koi mujhse baat nahi karta, akela feel hota hai"),
    ("anger", "I shout at my kids and regret it every night"),
    ("anger", "mujhe bahut gussa aata hai, chhoti chhoti baat pe"),
    ("addiction", "I can't stop smoking, I've tried so many times"),
    ("phone addiction", "raat bhar phone chalata hoon, padhai nahi hoti"),
    ("purpose", "I don't know what to do with my life, nothing feels meaningful"),
    ("career choice", "engineering lu ya commerce, samajh nahi aa raha"),
    ("jealousy", "My friends are all successful and I feel jealous of them"),
    ("betrayal", "My best friend cheated me of money"),
    ("family fight", "bhai ke saath property ko lekar jhagda ho gaya, baat band hai"),
    ("children", "मेरा बेटा मेरी बात नहीं सुनता, गलत संगत में है"),
    ("infertility", "We have been trying for a baby for four years"),
    ("anxiety", "I get panic attacks before every meeting at work"),
    ("sleep", "neend nahi aati, raat bhar sochta rehta hoon"),
    ("self-worth", "I feel ugly and worthless compared to others"),
    ("fear of future", "aage kya hoga, ye soch soch ke dar lagta hai"),
    ("guilt", "I hurt someone badly years ago and the guilt doesn't go"),
    ("workplace", "My boss humiliates me in front of everyone"),
    ("migration", "videsh jaane ka visa baar baar reject ho raha hai"),
    ("devotion", "I want to feel closer to God but my mind keeps wandering"),
    ("gratitude", "Aaj meri nayi naukri lagi, bahut khush hoon"),
    ("old age", "बुढ़ापे में बच्चों ने अकेला छोड़ दिया है"),
    ("legal case", "court case chal raha hai saalon se, faisla nahi aata"),
    ("health of child", "My baby has a high fever and the doctors are not sure why"),
]
# deity_mappings keys (khatu_shyam is aliased to khatoo_shyam before the search)
GODS = ["krishna", "shiva", "kali", "ambe_maa", "khatoo_shyam", "sai_baba", "ganesh", "hanuman"]
HYDE_GODS = {"krishna", "shiva"}   # mirrors retrieval._HYDE_GODS
CANDIDATES = 20                    # the KNN pool the chat's top 5 is cut from
BANDS = (0.02, 0.05, 0.08)
RS_PER_HYDE = 0.02                 # flash-lite HyDE passage (plan §4)
RS_PER_EMBED = 0.001


# ── counting ──────────────────────────────────────────────────────────────────

def hub(results: list[list[str]], k: int) -> tuple[str | None, int]:
    counts = collections.Counter(pid for ids in results for pid in set(ids[:k]))
    return counts.most_common(1)[0] if counts else (None, 0)


def distinct(results: list[list[str]], k: int) -> int:
    return len({pid for ids in results for pid in ids[:k]})


def in_band(distances: list, band: float) -> int:
    known = [d for d in distances if d is not None]
    if not known:
        return 0
    edge = min(known) + band
    return sum(d <= edge for d in known)


def god_summary(rows: list[dict]) -> dict:
    results = [r["ids"] for r in rows]
    found = [r["distances"] for r in rows if any(d is not None for d in r["distances"])]
    return {
        "problems": len(rows),
        "empty": sum(not ids for ids in results),
        "distinct_top3": distinct(results, 3),
        "distinct_top5": distinct(results, 5),
        "hub_top3": hub(results, 3),
        "hub_top5": hub(results, 5),
        "best_p50": statistics.median(min(d for d in ds if d is not None) for ds in found) if found else None,
        "in_band_p50": {b: statistics.median(in_band(ds, b) for ds in found) if found else 0 for b in BANDS},
    }


# ── the real search ───────────────────────────────────────────────────────────

async def run(gods: list[str]) -> dict[str, list[dict]]:
    from dotenv import load_dotenv  # noqa: PLC0415
    load_dotenv(Path.cwd() / ".env", override=False)
    from app.dependencies import get_retrieval_service  # noqa: PLC0415
    from app.services.retrieval import build_contextual_query  # noqa: PLC0415

    svc = get_retrieval_service()
    out: dict[str, list[dict]] = {}
    for god in gods:
        rows = []
        for cat, msg in PROBLEMS:
            stats: dict = {}
            chunks: list = []
            for attempt in range(3):   # Vertex 429s under shared quota
                try:
                    stats = {}
                    chunks = await svc.retrieve(build_contextual_query(msg, []), top_k=CANDIDATES,
                                                god=god, stats=stats)
                    break
                except Exception as exc:  # noqa: BLE001
                    print(f"  retry {god} {cat}: {str(exc)[:80]}", file=sys.stderr)
                    await asyncio.sleep(3 * (attempt + 1))
            rows.append({
                "cat": cat, "msg": msg, "hyde": stats.get("hyde"),
                "ids": [c.chunk_id for c in chunks],
                "distances": stats.get("distances", []),
                "heads": [(c.metadata.get("title", "") + " | " + c.text[:90]).replace("\n", " ") for c in chunks],
            })
        out[god] = rows
        print(_line(god, god_summary(rows)), flush=True)
    return out


def _line(god: str, s: dict) -> str:
    n3, (h5, n5) = s["hub_top3"][1], s["hub_top5"]
    best = f"{s['best_p50']:.3f}" if s["best_p50"] is not None else "-"
    bands = " ".join(f"{s['in_band_p50'][b]:g}" for b in BANDS)
    return (f"{god:<13} empty {s['empty']:>2}  distinct top3 {s['distinct_top3']:>3}/{3 * s['problems']}"
            f"  top5 {s['distinct_top5']:>3}/{5 * s['problems']}  hub top3 {n3:>2}/{s['problems']}"
            f"  hub top5 {n5:>2}/{s['problems']} ({(h5 or '-')[:28]})  best p50 {best}"
            f"  in band 0.02/0.05/0.08 p50: {bands}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gods", nargs="*", default=GODS, choices=GODS)
    ap.add_argument("--out", default="retrieval_spread.json", help="raw results (JSON)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and cost; no network")
    args = ap.parse_args(argv)

    searches = len(PROBLEMS) * len(args.gods)
    hyde = len(PROBLEMS) * len(HYDE_GODS & set(args.gods))
    cost = hyde * RS_PER_HYDE + searches * RS_PER_EMBED
    print(f"{searches} searches ({len(PROBLEMS)} problems x {len(args.gods)} gods), {hyde} HyDE calls; "
          f"planned cost ₹{cost:.2f}")
    if args.dry_run:
        return 0
    res = asyncio.run(run(args.gods))
    Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(f"raw results → {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
