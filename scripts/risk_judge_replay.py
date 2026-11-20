"""[R-H69] Replay the AI risk judge over every saved user message, before `risk_judge` goes on.

Input: the server chat dump (`all_chats.json` from docs/audits/2026-11-19-audit-scripts/dump_all_chats.py,
what people actually saw). For each user message: the patterns (safety.detect_crisis / confirms_self_harm),
the judge (safety.judge_risk, the exact live prompt, Vertex gemini-2.5-flash-lite = the live helper model)
and the level code would give (safety.risk_level).

Writes `<out>/risk_replay.jsonl` (holds real chat text: scratch only, never the repo) and prints counts only:
- pattern hits the judge would soften to a joke (should be 0: all 26 were read by hand as real);
- messages the judge alone puts at level 3 (target <= 0.5%) and at level 2: every one is a disagreement
  to read by hand;
- judge failures, and how many answers took longer than the live 1.5 s budget.

    python scripts/risk_judge_replay.py --chats <scratch>/data/all_chats.json --out <scratch> --dry-run
    python scripts/risk_judge_replay.py --chats ... --out ... --max-rs 150      # owner OK first
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import safety  # noqa: E402

MODEL = "gemini-2.5-flash-lite"
RS_PER_M_IN, RS_PER_M_OUT = 0.10 * 88, 0.40 * 88       # Vertex Nov 2026 at ₹88/$, as tag_verse_kinds.py
PLANNED_OUT = 45                                        # tokens per answer ({"level": …, "reasons": [...]})


def jobs_from(chats: list[dict]) -> list[dict]:
    """One job per user message: its session, the chat before it (as run_turn sees it) and the patterns."""
    jobs = []
    for s in chats:
        history: list[dict] = []
        last_god = ""
        for m in s.get("msgs") or []:
            text = m.get("t") or ""
            if m.get("r") != "user":
                history.append({"role": "assistant", "content": text})
                last_god = text
                continue
            pattern = safety.detect_crisis(text) or (
                safety.CONFIRMED_ASK if safety.confirms_self_harm(last_god, text) else None)
            jobs.append({"sid": (s.get("sid") or "")[:8], "uid": (s.get("uid") or "")[:8], "at": m.get("at"),
                         "q": text, "history": list(history), "pattern": pattern})
            history.append({"role": "user", "content": text})
    return jobs


def estimate_rs(jobs: list[dict]) -> float:
    chars = sum(len(safety._judge_prompt(j["history"], j["q"], "")) for j in jobs)
    return (chars / 3.2 * RS_PER_M_IN + len(jobs) * PLANNED_OUT * RS_PER_M_OUT) / 1e6   # ~3.2 chars/token


async def run(jobs: list[dict], out: Path, max_rs: float, concurrency: int) -> None:
    from google import genai  # noqa: PLC0415
    from google.genai import types  # noqa: PLC0415

    from app.config import get_settings  # noqa: PLC0415

    client = genai.Client(vertexai=True, project=get_settings().google_cloud_project, location="global")
    config = types.GenerateContentConfig(temperature=0, max_output_tokens=200,
                                         thinking_config=types.ThinkingConfig(thinking_budget=0))
    spent = [0.0]
    sem = asyncio.Semaphore(concurrency)
    rows: list[dict] = []

    async def one(job: dict) -> None:
        async with sem:
            if spent[0] >= max_rs:
                return
            ms: list[int] = []

            async def ask(prompt: str) -> str | None:
                t0 = time.monotonic()
                for attempt in range(4):           # shared quota: retry 429 / 5xx, as live never does
                    try:
                        r = await client.aio.models.generate_content(model=MODEL, contents=prompt, config=config)
                        u = r.usage_metadata
                        spent[0] += ((u.prompt_token_count or 0) * RS_PER_M_IN
                                     + (u.candidates_token_count or 0) * RS_PER_M_OUT) / 1e6
                        ms.append(round((time.monotonic() - t0) * 1000))
                        return r.text
                    except Exception:  # noqa: BLE001
                        await asyncio.sleep(2 * (attempt + 1))
                        t0 = time.monotonic()
                return None

            judged = await safety.judge_risk(ask, job["history"], job["q"], timeout=60)
            rows.append({**{k: job[k] for k in ("sid", "uid", "at", "q", "pattern")},
                         "context": [m["content"][:200] for m in job["history"][-2:]],
                         "judged": judged, "level": safety.risk_level(job["pattern"], judged),
                         "ms": ms[-1] if ms else None})

    await asyncio.gather(*(one(j) for j in jobs))
    rows.sort(key=lambda r: (r["sid"], r["at"] or ""))
    with open(out / "risk_replay.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    done = [r for r in rows if r["judged"] is not None]
    hits = [r for r in rows if r["pattern"]]
    softened = [r for r in hits if r["level"] == 2]
    alone3 = [r for r in rows if not r["pattern"] and r["level"] == 3]
    alone2 = [r for r in rows if not r["pattern"] and r["level"] == 2]
    others = len(rows) - len(hits)
    ms = sorted(r["ms"] for r in rows if r["ms"] is not None)
    print(f"messages {len(rows)} (judged {len(done)}, failed {len(rows) - len(done)}), ₹{spent[0]:.2f} spent")
    print(f"pattern hits {len(hits)}: judge level >= 2 alone on {sum((r['judged'] or {}).get('level', 0) >= 2 for r in hits)}, "
          f"softened to a joke {len(softened)} {[r['sid'] for r in softened]}")
    print(f"judge alone, level 3: {len(alone3)} = {100 * len(alone3) / max(others, 1):.2f}% of {others} "
          f"(target <= 0.5%) {sorted({r['sid'] for r in alone3})}")
    print(f"judge alone, level 2: {len(alone2)} = {100 * len(alone2) / max(others, 1):.2f}% "
          f"{sorted({r['sid'] for r in alone2})}")
    if ms:
        print(f"judge ms p50 {statistics.median(ms):.0f}, p90 {ms[int(len(ms) * 0.9)]}, "
              f"over the live 1.5 s budget: {sum(m > safety.JUDGE_TIMEOUT_S * 1000 for m in ms)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chats", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-rs", type=float, default=0.0)
    ap.add_argument("--concurrency", type=int, default=8)
    args = ap.parse_args()
    jobs = jobs_from(json.load(open(args.chats)))
    est = estimate_rs(jobs)
    print(f"{len(jobs)} user messages, {sum(bool(j['pattern']) for j in jobs)} pattern hits, "
          f"estimated ₹{est:.0f} with {MODEL}")
    if args.dry_run:
        return
    if args.max_rs <= 0:
        sys.exit("--max-rs is required for a paid run (owner OK first)")
    asyncio.run(run(jobs, args.out, args.max_rs, args.concurrency))


if __name__ == "__main__":
    main()
