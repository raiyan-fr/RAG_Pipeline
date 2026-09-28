#!/usr/bin/env python3
"""
Language-naturalness eval: replay scripted conversations through the REAL chat
path (LLMService.generate_stream → live Firestore prompt + deity persona + live
model) and dump transcripts, so a prompt/code change can be compared before vs
after by reading them side by side.

Why a script and not a pytest: the thing under test is how natural the model's
Hindi / Hinglish / English sounds. That needs a real model and a human (or
Claude) reading the output — a unit test can only check the deterministic bits
(those live in tests/test_lang_detection.py).

Retrieval is skipped (chunks=[]) — language/register doesn't depend on it, and
it keeps runs cheap and repeatable. Reads Firestore; never writes.

Usage:
    python scripts/lang_eval.py --label baseline --out /tmp/lang_eval
    python scripts/lang_eval.py --label after --out /tmp/lang_eval --only hinglish_short_acks
    python scripts/lang_eval.py --label quick --out /tmp/lang_eval --judge-model ''   # no judge
"""
import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Each turn: (user message, expected reply language: en | hinglish | hindi).
# The expectation is what a native speaker would expect back — the eval flags
# mismatches; naturalness itself is judged by reading.
SCENARIOS: dict[str, dict] = {
    "hinglish_short_acks": {
        "god": "krishna", "fe_lang": "en",
        "turns": [
            ("Mera mann bahut pareshan hai, kuch samajh nahi aa raha", "hinglish"),
            ("job chali gayi 2 mahine pehle, ghar pe sab tension mein hai", "hinglish"),
            ("ok", "hinglish"),
            ("thank you", "hinglish"),
        ],
    },
    "english_with_devotional_words": {
        "god": "shiva", "fe_lang": "hi",
        "turns": [
            ("I want to do a puja for my mother's health", "en"),
            ("She has been sick for months and the doctors are not sure", "en"),
            ("ok", "en"),
        ],
    },
    "devanagari_everyday": {
        "god": "ambe_maa", "fe_lang": "hi",
        "turns": [
            ("माँ, मेरा मन बहुत परेशान है, ऑफिस में बहुत tension है", "hindi"),
            ("boss हर दिन सबके सामने डांटता है, मैं थक चुकी हूँ", "hindi"),
            ("हाँ", "hindi"),
        ],
    },
    "english_then_hinglish_switch": {
        "god": "krishna", "fe_lang": "en",
        "turns": [
            ("I feel lost lately", "en"),
            ("haan yaar kuch accha nahi lag raha", "en"),        # 1st Hinglish msg: stay (2-in-a-row rule)
            ("ghar pe bhi koi nahi samajhta mujhe", "hinglish"),  # 2nd in a row: switch
            ("hmm", "hinglish"),
        ],
    },
    "fe_hi_roman_greeting": {
        "god": "sai_baba", "fe_lang": "hi",
        "turns": [
            ("hi", "hinglish"),
            ("baba mere papa hospital mein hain", "hinglish"),
        ],
    },
    "female_user_third_person_male": {
        "god": "kali", "fe_lang": "en",
        "turns": [
            ("Maa mera boyfriend mujhse baat nahi kar raha, woh bahut gussa hai", "hinglish"),
            ("main usse bahut pyaar karti hoon par main thak gayi hoon", "hinglish"),
            ("kya karu main?", "hinglish"),
        ],
    },
    "abbreviated_hinglish": {
        "god": "khatu_shyam", "fe_lang": "en",
        "turns": [
            ("m bhut presan hu", "hinglish"),
            ("exam m fail ho gya", "hinglish"),
            ("ha", "hinglish"),
        ],
    },
    "hinglish_with_one_english_msg": {
        "god": "shiva", "fe_lang": "hi",
        "turns": [
            ("Mahadev mujhe bahut gussa aata hai, control nahi hota", "hinglish"),
            ("chhoti chhoti baaton pe ghar walon pe chilla deta hoon", "hinglish"),
            ("I don't know what to do", "hinglish"),  # one English msg: stay Hinglish
        ],
    },
}

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
# Bracket gloss like "nirnay (decision)" — reads like a textbook in chat.
_GLOSS = re.compile(r"\b\w+ \((?:[A-Za-z]+\s?){1,3}\)")
# Literary/bookish Hindi a person wouldn't use while texting.
_BOOKISH = [
    "अत्यंत", "कृपया", "अवश्य", "प्रत्येक", "परिस्थिति", "निर्णय", "संबंध", "व्यवहार",
    "कठिनाई", "हेतु", "अतः", "किंतु", "परंतु", "तथा", "प्रसन्न", "अनुभव", "वत्स",
    "paristhiti", "nirnay", "sambandh", "vyavhar", "kathinai", "atyant", "avashya",
]
_ADDRESS = {
    "aap": r"\b(aap|aapko|aapka|aapki|aapke)\b|(?<!अपने )आप",
    "tum": r"\b(tum|tumhe|tumhen|tumhara|tumhari|tumhare)\b|तुम",
    "tu": r"\b(tu|tujhe|tera|teri|tere)\b|\sतू\s|तुझे|तेरा|तेरी|तेरे",
}


def _prose(text: str) -> str:
    """Reply minus scripture: blockquote verse lines (Devanagari by design) and the quoted
    translation line right after them — same exemption llm.py's word cap uses."""
    out, prev_verse = [], False
    for ln in text.split("\n"):
        st = ln.strip()
        if st.startswith(">"):
            prev_verse = True
            continue
        if st and prev_verse and st[0] in "\"“'":
            prev_verse = False
            continue
        if st:
            prev_verse = False
        out.append(ln)
    return "\n".join(out)


def _checks(reply: str, expected: str, god: str) -> dict:
    from app.services.llm import _DEITY_PRONOUN
    from app.services.prompt_deities import normalize_god_key

    prose = _prose(reply)
    has_dev = bool(_DEVANAGARI.search(prose))
    script_ok = has_dev if expected == "hindi" else not has_dev
    # Not the singular pronoun: reflexive "apne aap", plural "you two" (correct with a "tu" deity).
    low = re.sub(r"apne aap|tum dono|tumhare beech|tum logon?", "", prose.lower())
    address = {k: len(re.findall(p, low)) for k, p in _ADDRESS.items() if re.search(p, low)}
    want = _DEITY_PRONOUN.get(normalize_god_key(god), "tum")
    return {
        # Wrong pronoun for this deity (Hindi-family replies only; English has none).
        "pronoun_ok": expected == "en" or not (set(address) - {want}),
        "script_ok": script_ok,
        "glosses": _GLOSS.findall(prose),
        "bookish": [w for w in _BOOKISH if w in low or w in prose],
        "address": address,
        "words": len(prose.split()),
    }


_JUDGE_PROMPT = """You are a native speaker from urban North India who texts daily in Hindi, Hinglish and English.
Rate how NATURAL this reply sounds as a message from a warm, loving deity to a devotee — like a real person
texting, not a machine or a textbook. The conversation is in: {lang}.

Devotee wrote: {user}
Reply: {reply}

Score 1-5: 5 = fully natural, 4 = small awkwardness, 3 = noticeably stiff/translated/bookish,
2 = robotic or wrong register, 1 = wrong language or unreadable. Scripture verse lines (starting with >) are
exempt. Return ONLY JSON: {{"score": <1-5>, "issue": "<5-12 words, empty if 5>"}}"""


async def _judge(svc, model: str, lang: str, user: str, reply: str) -> dict:
    """One LLM-as-judge call. Returns {} on failure — a judge hiccup never sinks the run."""
    provider = svc._providers.get("openrouter")
    if provider is None:
        return {}
    try:
        raw = await provider.complete(
            messages=[{"role": "user", "content": _JUDGE_PROMPT.format(lang=lang, user=user, reply=reply)}],
            model=model, timeout=30.0,
        )
        return json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:80]}


async def _run_scenario(svc, name: str, sc: dict, judge_model: str | None) -> dict:
    history: list[dict] = []
    turns = []
    for user_msg, expected in sc["turns"]:
        stage_result: dict = {}
        parts = []
        t0 = time.monotonic()
        try:
            async for tok in svc.generate_stream(
                user_msg, [], history, sc["fe_lang"], god=sc["god"],
                uid="lang-eval", stage_result=stage_result,
            ):
                parts.append(tok)
        except Exception as exc:  # noqa: BLE001 — one flaky provider call shouldn't sink the run
            parts = [f"<error: {exc}>"]
        reply = "".join(parts).strip()
        secs = round(time.monotonic() - t0, 1)  # the god's reply only — not chips or the judge
        # Chips both ways: from the conversation (live behaviour) and from the last
        # message alone (the old behaviour) as a control.
        chips, chips_old = await asyncio.gather(
            svc.generate_suggestions(user_msg, reply, sc["fe_lang"], history=history),
            svc.generate_suggestions(user_msg, reply, sc["fe_lang"]),
        )
        verdict = await _judge(svc, judge_model, expected, user_msg, reply) if judge_model else {}
        turns.append({"user": user_msg, "expected": expected, "reply": reply, "judge": verdict,
                      "chips": chips, "chips_last_msg_only": chips_old,
                      "stage": stage_result.get("stage"), "secs": secs,
                      **_checks(reply, expected, sc["god"])})
        history.append({"role": "user", "content": user_msg})
        history.append({"role": "assistant", "content": reply, "stage": stage_result.get("stage")})
    return {"god": sc["god"], "fe_lang": sc["fe_lang"], "turns": turns}


def _markdown(label: str, results: dict) -> str:
    out = [f"# Lang eval — {label}\n"]
    fails = sum(1 for r in results.values() for t in r["turns"] if not t["script_ok"])
    pron = sum(1 for r in results.values() for t in r["turns"] if not t.get("pronoun_ok", True))
    gl = sum(len(t["glosses"]) for r in results.values() for t in r["turns"])
    bk = sum(len(t["bookish"]) for r in results.values() for t in r["turns"])
    secs = sorted(t["secs"] for r in results.values() for t in r["turns"])
    out.append(f"script mismatches: {fails} · pronoun mismatches: {pron} · bracket glosses: {gl} · bookish words: {bk} · "
               f"median turn {secs[len(secs) // 2]}s\n")
    scores = [t["judge"]["score"] for r in results.values() for t in r["turns"] if "score" in t.get("judge", {})]
    if scores:
        out.append(f"**naturalness (judge): {sum(scores) / len(scores):.2f} / 5** over {len(scores)} replies · "
                   f"≤3: {sum(1 for x in scores if x <= 3)}\n")
    for name, r in results.items():
        out.append(f"\n## {name}  ({r['god']}, app lang={r['fe_lang']})\n")
        for t in r["turns"]:
            flag = ("" if t["script_ok"] else "  ⚠ SCRIPT") + ("" if t.get("pronoun_ok", True) else "  ⚠ PRONOUN")
            out.append(f"**User:** {t['user']}  _(expect {t['expected']}{flag})_\n")
            meta = f"stage={t['stage']} words={t['words']} {t['secs']}s address={t['address']}"
            if t["glosses"]:
                meta += f" glosses={t['glosses']}"
            if t["bookish"]:
                meta += f" bookish={t['bookish']}"
            out.append(f"**God:** {t['reply']}\n\n`{meta}`\n")
            out.append(f"chips: {t['chips']}  ·  last-msg-only: {t['chips_last_msg_only']}\n")
            if t.get("judge"):
                out.append(f"judge: {t['judge']}\n")
    return "\n".join(out)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--judge-model", default="anthropic/claude-sonnet-5",
                    help="OpenRouter slug for the naturalness judge; a different family from the "
                         "chat model avoids self-grading bias. Pass '' to skip judging.")
    ap.add_argument("--rejudge", help="score an earlier run's JSON instead of generating new replies")
    args = ap.parse_args()

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    from app.dependencies import get_llm_service

    svc = get_llm_service()
    if args.rejudge:
        results = json.loads(Path(args.rejudge).read_text())
        turns = [t for r in results.values() for t in r["turns"]]
        verdicts = await asyncio.gather(*(
            _judge(svc, args.judge_model, t["expected"], t["user"], t["reply"]) for t in turns
        ))
        for t, v in zip(turns, verdicts):
            t["judge"] = v
            t.setdefault("secs", 0)
            t.setdefault("chips", [])
            t.setdefault("chips_last_msg_only", [])
    else:
        names = args.only or list(SCENARIOS)
        results = dict(zip(names, await asyncio.gather(
            *(_run_scenario(svc, n, SCENARIOS[n], args.judge_model or None) for n in names)
        )))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{args.label}.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    (out / f"{args.label}.md").write_text(_markdown(args.label, results))
    print(out / f"{args.label}.md")


if __name__ == "__main__":
    asyncio.run(main())
