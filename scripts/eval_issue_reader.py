#!/usr/bin/env python3
"""Score the V25 problem reader on a labelled test file (spec section 12).

Runs devotee_issues.ISSUE_READER_PROMPT over each case through the live helper model
(LLMService.read_issue_message, the same call the chat makes, so the admin panel's
"memory" model pick applies) and prints, per language:
  - new caught:   share of cases whose right answer is "a new problem" that the reader
                  called new;
  - wrongly new:  share of same-problem (or no-problem) cases the reader called new.
Pass bar, per language: new caught >= 95% and wrongly new < 5%.

Test file: a JSON list of cases
    [{"language": "en" | "hinglish" | "hindi",
      "problems": [{"id": "i1", "status": "open", "summary": "...",
                    "points": [{"id": "p1", "kind": "plan", "text": "..."}]}],
      "practice": {"issue": "i1", "text": "..."} or null,
      "god_message": "...", "person_message": "...",
      "expected": {"new": true | false}}]

Calls the live model: run it only when you mean to. It reads nothing from Firestore
and writes nothing. A reader failure counts as "no answer" (not new) and is listed.

Usage:
    python scripts/eval_issue_reader.py --cases tests/fixtures/issue_reader_sample.json
    python scripts/eval_issue_reader.py --cases cases.json --check     # validate the file only, no model call
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PASS_NEW_CAUGHT = 0.95
PASS_WRONGLY_NEW = 0.05


def _issues_of(case: dict) -> list[dict]:
    """The case's problems in the record shape the prompt formatter reads."""
    out = []
    for p in case.get("problems") or []:
        out.append({
            "issue_id": p["id"], "status": p.get("status", "open"), "summary": p.get("summary", ""),
            "points": [{"id": q["id"], "kind": q["kind"], "text": q["text"], "answered": False}
                       for q in p.get("points") or []],
            "active_practice": None, "last_activity_at": None,
        })
    prac = case.get("practice")
    if prac:
        for i in out:
            if i["issue_id"] == prac.get("issue"):
                i["active_practice"] = {"text": prac.get("text", "")}
    return out


def prompt_for(case: dict, today: date) -> str:
    from app.services import devotee_issues  # noqa: PLC0415

    return devotee_issues.build_reader_prompt(
        _issues_of(case), case.get("god_message", ""), case["person_message"], today)


def read_new(case: dict, raw: str | None) -> bool | None:
    """True/False: did the reader call it a new problem. None: no usable answer."""
    from app.services import devotee_issues  # noqa: PLC0415

    issues = _issues_of(case)
    reading = devotee_issues.parse_reader(
        raw, [i["issue_id"] for i in issues], [p["id"] for i in issues for p in i["points"]])
    if reading is None:
        return None
    return reading["clarity"] == "clear" and any(it["kind"] == "new" for it in reading["items"])


def score(results: list[tuple[str, bool, bool | None]]) -> dict[str, dict]:
    """results: (language, expected_new, called_new). Per-language rates and pass/fail."""
    by_lang: dict[str, list] = defaultdict(list)
    for lang, exp, got in results:
        by_lang[lang].append((exp, got))
    out = {}
    for lang, rows in by_lang.items():
        new_cases = [g for e, g in rows if e]
        other_cases = [g for e, g in rows if not e]
        caught = sum(1 for g in new_cases if g is True) / len(new_cases) if new_cases else None
        wrong = sum(1 for g in other_cases if g is True) / len(other_cases) if other_cases else None
        out[lang] = {
            "cases": len(rows), "new_cases": len(new_cases), "other_cases": len(other_cases),
            "new_caught": caught, "wrongly_new": wrong,
            "no_answer": sum(1 for _, g in rows if g is None),
            "pass": (caught is None or caught >= PASS_NEW_CAUGHT) and (wrong is None or wrong < PASS_WRONGLY_NEW),
        }
    return out


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--check", action="store_true", help="validate the file and build every prompt; no model call")
    args = ap.parse_args()
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    today = date.today()
    for c in cases:
        assert c.get("language") and c.get("person_message") is not None and "new" in c.get("expected", {}), c
        prompt_for(c, today)
    if args.check:
        print(f"{len(cases)} cases OK (no model call)")
        return 0

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    from app.dependencies import get_llm_service

    svc = get_llm_service()
    results: list[tuple[str, bool, bool | None]] = []
    for c in cases:
        raw = await svc.read_issue_message(prompt_for(c, today))
        results.append((c["language"], bool(c["expected"]["new"]), read_new(c, raw)))
    report = score(results)
    ok = True
    for lang, r in sorted(report.items()):
        print(f"{lang:9s} cases={r['cases']:3d}  new caught={_pct(r['new_caught'])} (bar >= 95%)  "
              f"wrongly new={_pct(r['wrongly_new'])} (bar < 5%)  no answer={r['no_answer']}  "
              f"{'PASS' if r['pass'] else 'FAIL'}")
        ok &= r["pass"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
