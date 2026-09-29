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

Retrieval is skipped (chunks=[]) by default; pass --rag to retrieve the same
passages production does (it always gets 5 per turn — 656/656 turns, Sep 2026).
Compare prompt versions WITH --rag: a prompt that grounds verses in the passages
behaves very differently without them. Reads Firestore; never writes.

Usage:
    python scripts/lang_eval.py --label baseline --out /tmp/lang_eval
    python scripts/lang_eval.py --label after --out /tmp/lang_eval --only hinglish_short_acks
    python scripts/lang_eval.py --label quick --out /tmp/lang_eval --judge-model ''   # no judge
    python scripts/lang_eval.py --label comp --out /tmp/lang_eval --rag --set heldout \
        --profile companion --prompt-file companion_system_prompt.txt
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

# HELD-OUT set — never tune a prompt against these; they are the honest check that
# a change generalises. Mixed needs on purpose: asking for a way forward, wanting
# to be heard, asking for scripture/strength, general questions, practice asks.
HELDOUT: dict[str, dict] = {
    "h_interview_fear": {"god": "krishna", "fe_lang": "en", "turns": [
        ("Kal interview hai aur mujhe bahut dar lag raha hai. Kya karu?", "hinglish"),
        ("pichli baar bhi nervous hoke atak gaya tha", "hinglish")]},
    "h_anger_kids": {"god": "shiva", "fe_lang": "en", "turns": [
        ("What did you teach about anger?", "en"),
        ("I keep shouting at my kids and I hate myself after", "en"),
        ("What can I do tonight?", "en")]},
    "h_mother_hospital_hi": {"god": "ambe_maa", "fe_lang": "hi", "turns": [
        ("मेरी माँ अस्पताल में है, डॉक्टर कुछ साफ़ नहीं बता रहे", "hindi"),
        ("मुझे बहुत डर लग रहा है, कुछ ऐसा बोलो जिससे हिम्मत मिले", "hindi")]},
    "h_sasural": {"god": "kali", "fe_lang": "hi", "turns": [
        ("Sasural wale roz taane marte hain, main thak chuki hoon", "hinglish"),
        ("pati bhi kuch nahi bolte, chup rehte hain", "hinglish"),
        ("kya main kuch din maayke chali jaun?", "hinglish")]},
    "h_business_loss": {"god": "sai_baba", "fe_lang": "hi", "turns": [
        ("Baba business mein bahut loss ho gaya, karza chadh gaya hai", "hinglish"),
        ("koi upay batao", "hinglish"),
        ("ok", "hinglish")]},
    "h_results_tomorrow": {"god": "khatu_shyam", "fe_lang": "en", "turns": [
        ("My exam results come tomorrow and I can't sleep", "en"),
        ("What if I fail again?", "en")]},
    "h_breakup": {"god": "krishna", "fe_lang": "en", "turns": [
        ("My girlfriend left me last week. I keep checking her Instagram.", "en"),
        ("I know it's stupid", "en"),
        ("How do I stop?", "en")]},
    "h_father_operation": {"god": "shiva", "fe_lang": "hi", "turns": [
        ("Mahadev, papa ki tabiyat kharab hai, parso operation hai", "hinglish"),
        ("unke liye main kya kar sakta hoon?", "hinglish")]},
    "h_parents_fight": {"god": "ambe_maa", "fe_lang": "hi", "turns": [
        ("Maa ghar mein roz mummy papa ki ladai hoti hai", "hinglish"),
        ("main 16 saal ki hoon, kuch nahi kar sakti", "hinglish")]},
    "h_faith_doubt": {"god": "sai_baba", "fe_lang": "en", "turns": [
        ("Is it okay to pray even if I don't fully believe?", "en"),
        ("I only go to the temple because my mother does", "en")]},
    "h_marriage_pressure": {"god": "khatu_shyam", "fe_lang": "hi", "turns": [
        ("Shyam baba shaadi ke liye koi rishta nahi aa raha, ghar wale pressure kar rahe hain", "hinglish"),
        ("3 saal ho gaye", "hinglish"),
        ("kuch aisa sunao jo mann ko shanti de", "hinglish")]},
    "h_gita_karma": {"god": "krishna", "fe_lang": "hi", "turns": [
        ("Gita mein karma ke baare mein kya kaha hai?", "hinglish"),
        ("matlab result ki chinta hi na karu?", "hinglish")]},
}
for _sc in HELDOUT.values():
    _sc["heldout"] = True
SCENARIOS.update(HELDOUT)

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


_JUDGE_PROMPT = """You are a native speaker from North India who talks daily in Hindi, Hinglish and English,
and who prays. You are rating one reply from a loving deity in a devotional chat app.
The conversation is in: {lang}.

Earlier in the conversation:
{context}

Devotee now wrote: {user}
Deity replied: {reply}

Give two scores from 1 to 5.
"score" (naturalness): does it sound like a loving deity speaking naturally — a warm, wise elder or divine
mother/father — NOT a counsellor, a textbook or a chatbot? 5 = exactly that; 4 = small awkwardness;
3 = noticeably stiff, translated, generic or counsellor-like; 2 = robotic, lecture-like or wrong register;
1 = wrong language or unreadable.
"fit": did it give what the devotee needed at THIS moment — a way forward when they asked what to do,
presence when they were sharing pain, scripture or strength when they asked for it or were sinking,
a light touch for a simple "ok"? 5 = exactly what they needed; 3 = partly; 1 = missed it (e.g. another
question when they asked for help, a lecture when they only nodded).
Scripture verse lines (starting with >) are exempt from naturalness.
Return ONLY JSON: {{"score": <1-5>, "fit": <1-5>, "issue": "<5-12 words on the biggest problem, empty if none>"}}"""


async def _judge(svc, model: str, lang: str, user: str, reply: str, context: str = "") -> dict:
    """One LLM-as-judge call. Returns {} on failure — a judge hiccup never sinks the run."""
    provider = svc._providers.get("openrouter")
    if provider is None:
        return {}
    try:
        raw = await provider.complete(
            messages=[{"role": "user", "content": _JUDGE_PROMPT.format(lang=lang, user=user, reply=reply, context=context or "(this is the first message)")}],
            model=model, timeout=30.0,
        )
        return json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:80]}


def _context(history: list[dict]) -> str:
    """The previous exchange, for judging fit."""
    last = history[-2:]
    return "\n".join(f"{'Devotee' if m['role'] == 'user' else 'Deity'}: {m['content'][:500]}" for m in last)


async def _run_scenario(svc, name: str, sc: dict, judge_model: str | None, retrieval=None) -> dict:
    history: list[dict] = []
    turns = []
    for user_msg, expected in sc["turns"]:
        stage_result: dict = {}
        parts = []
        t0 = time.monotonic()
        try:
            chunks = []
            if retrieval is not None:  # same query building as routers/chat.py
                from app.services.retrieval import build_contextual_query
                chunks = await retrieval.retrieve(build_contextual_query(user_msg, history), god=sc["god"])
            async for tok in svc.generate_stream(
                user_msg, chunks, history, sc["fe_lang"], god=sc["god"],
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
        verdict = await _judge(svc, judge_model, expected, user_msg, reply, _context(history)) if judge_model else {}
        turns.append({"user": user_msg, "expected": expected, "reply": reply, "judge": verdict,
                      "chips": chips, "chips_last_msg_only": chips_old,
                      "stage": stage_result.get("stage"), "secs": secs,
                      **_checks(reply, expected, sc["god"])})
        history.append({"role": "user", "content": user_msg})
        history.append({"role": "assistant", "content": reply, "stage": stage_result.get("stage")})
    return {"god": sc["god"], "fe_lang": sc["fe_lang"], "heldout": bool(sc.get("heldout")), "turns": turns}


def _markdown(label: str, results: dict) -> str:
    out = [f"# Lang eval — {label}\n"]
    fails = sum(1 for r in results.values() for t in r["turns"] if not t["script_ok"])
    pron = sum(1 for r in results.values() for t in r["turns"] if not t.get("pronoun_ok", True))
    gl = sum(len(t["glosses"]) for r in results.values() for t in r["turns"])
    bk = sum(len(t["bookish"]) for r in results.values() for t in r["turns"])
    secs = sorted(t["secs"] for r in results.values() for t in r["turns"])
    out.append(f"script mismatches: {fails} · pronoun mismatches: {pron} · bracket glosses: {gl} · bookish words: {bk} · "
               f"median turn {secs[len(secs) // 2]}s\n")
    for part, keep in (("all", lambda r: True), ("tune set", lambda r: not r.get("heldout")),
                       ("held-out", lambda r: r.get("heldout"))):
        js = [t["judge"] for r in results.values() if keep(r) for t in r["turns"] if "score" in t.get("judge", {})]
        if js:
            nat = sum(j["score"] for j in js) / len(js)
            fit = [j["fit"] for j in js if "fit" in j]
            out.append(f"**{part}: naturalness {nat:.2f} / 5"
                       + (f" · fit {sum(fit) / len(fit):.2f} / 5" if fit else "")
                       + f"** over {len(js)} replies · rated ≥4: {sum(1 for j in js if j['score'] >= 4)}\n")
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


# ── Two visits (memory v2) ────────────────────────────────────────────────────
# Visit 1 → the real summariser writes the note (held in memory, never Firestore)
# → visit 2 some days later, played WITH the note and WITHOUT it (control), so
# the judge scores what memory adds. Needs a memory profile (--profile v14 or
# companion; v13 never uses memory).
VISITS: dict[str, dict] = {
    "v_interview_returns": {"god": "krishna", "fe_lang": "en", "days": 4,
        "visit1": ["Kal interview hai, bahut dar lag raha hai", "pichli baar bhi nervous hoke atak gaya tha",
                   "koi upay batao"],
        "visit2": ["Radhe Radhe"]},
    "v_father_surgery_returns": {"god": "shiva", "fe_lang": "en", "days": 3,
        "visit1": ["My father has surgery on Friday", "I'm scared something will go wrong"],
        "visit2": ["hi Mahadev"]},
    "v_new_problem": {"god": "sai_baba", "fe_lang": "hi", "days": 6,
        "visit1": ["Baba business mein bahut loss ho gaya", "karza bhi chadh gaya hai", "koi upay batao"],
        "visit2": ["Baba ek nayi pareshani hai, beti ki tabiyat kharab hai"]},
}


async def _turn(svc, retrieval, sc, history, msg, **kw) -> tuple[str, str | None]:
    chunks = []
    if retrieval is not None:
        from app.services.retrieval import build_contextual_query
        chunks = await retrieval.retrieve(build_contextual_query(msg, history), god=sc["god"])
    stage_result: dict = {}
    parts = [t async for t in svc.generate_stream(
        msg, chunks, history, sc["fe_lang"], god=sc["god"], uid="lang-eval", stage_result=stage_result, **kw)]
    return "".join(parts).strip(), stage_result.get("stage")


async def _run_visits(svc, name, sc, judge_model, retrieval) -> dict:
    import datetime as dt

    from app.services import devotee_memory

    history: list[dict] = []
    v1 = []
    for msg in sc["visit1"]:
        reply, stage = await _turn(svc, retrieval, sc, history, msg)
        v1.append({"user": msg, "reply": reply, "stage": stage})
        history += [{"role": "user", "content": msg}, {"role": "assistant", "content": reply, "stage": stage}]
    # Visit 1 happened `days` ago: date its note then, so "kal" resolves to a day
    # that is already in the past by visit 2 (which runs on the real today).
    visit1_day = dt.datetime.now(devotee_memory.IST).date() - dt.timedelta(days=sc["days"])
    note = await devotee_memory.build_note("", history, svc.summarize_memory_note, visit1_day)
    last_seen = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=sc["days"])
    out = {"god": sc["god"], "visit1": v1, "note": note}
    for arm, mem in (("with_memory", note), ("no_memory", "")):
        h2: list[dict] = []
        turns = []
        for i, msg in enumerate(sc["visit2"]):
            kw = {"memory": mem, "memory_last_seen": last_seen} if i == 0 and mem else {}
            reply, stage = await _turn(svc, retrieval, sc, h2, msg, **kw)
            ctx = (f"(The devotee is RETURNING after {sc['days']} days. Last visit:\n"
                   + "\n".join(f"Devotee: {t['user']}" for t in v1) + ")")
            verdict = await _judge(svc, judge_model, "same as the devotee", msg, reply, ctx) if judge_model else {}
            turns.append({"user": msg, "reply": reply, "stage": stage, "judge": verdict})
            h2 += [{"role": "user", "content": msg}, {"role": "assistant", "content": reply, "stage": stage}]
        out[arm] = turns
    return out


def _visits_markdown(label: str, results: dict) -> str:
    out = [f"# Two-visit memory test — {label}\n"]
    for arm in ("with_memory", "no_memory"):
        js = [t["judge"] for r in results.values() for t in r[arm] if "fit" in t.get("judge", {})]
        if js:
            out.append(f"**visit 2 {arm.replace('_', ' ')}: naturalness "
                       f"{sum(j['score'] for j in js) / len(js):.2f} · fit {sum(j['fit'] for j in js) / len(js):.2f}**\n")
    for name, r in results.items():
        out.append(f"\n## {name} ({r['god']})\n")
        for t in r["visit1"]:
            out.append(f"**Visit 1 — Devotee:** {t['user']}\n\n**God:** {t['reply']}\n")
        out.append(f"**Memory note written:**\n```\n{r['note']}\n```\n")
        for arm in ("with_memory", "no_memory"):
            for t in r[arm]:
                out.append(f"**Visit 2 ({arm.replace('_', ' ')}) — Devotee:** {t['user']}\n\n"
                           f"**God:** {t['reply']}\n\n`judge: {t.get('judge')}`\n")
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
    ap.add_argument("--profile", help="test a prompt version defined in code (e.g. v14) instead of the live "
                                      "Firestore profile — prompt_defaults.V14_SYSTEM_PROMPT etc.")
    ap.add_argument("--visits", action="store_true",
                    help="two-visit memory test (needs --profile v14 or companion)")
    ap.add_argument("--rag", action="store_true", help="retrieve scripture passages per turn, like production")
    ap.add_argument("--prompt-file", help="system prompt text for --profile (e.g. the companion prompt, not in "
                                          "prompt_defaults); augmented/greeting templates come from V14")
    ap.add_argument("--set", choices=("tune", "heldout", "all"), default="all",
                    help="tune = the 8 original conversations; heldout = the 12 never tuned on")
    args = ap.parse_args()

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    from app.dependencies import get_llm_service

    svc = get_llm_service()
    retrieval = None
    if args.rag:
        from app.dependencies import get_retrieval_service
        retrieval = get_retrieval_service()
    if args.profile:
        from app.services import llm, prompt_defaults

        v = args.profile.upper()
        if args.prompt_file:  # e.g. --profile companion --prompt-file companion.txt
            code_profile = {
                "id": args.profile,
                "system_prompt": Path(args.prompt_file).read_text(),
                "augmented_query_template": prompt_defaults.V14_AUGMENTED_TEMPLATE,
                "greeting_template": prompt_defaults.V14_GREETING_TEMPLATE,
            }
        else:
            code_profile = {
                "id": args.profile,
                "system_prompt": getattr(prompt_defaults, f"{v}_SYSTEM_PROMPT"),
                "augmented_query_template": getattr(prompt_defaults, f"{v}_AUGMENTED_TEMPLATE"),
                "greeting_template": getattr(prompt_defaults, f"{v}_GREETING_TEMPLATE"),
            }

        async def _code_profile(*_a, **_k):
            return code_profile
        llm._load_active_profile = _code_profile
    if args.visits:
        names = args.only or list(VISITS)
        results = dict(zip(names, await asyncio.gather(
            *(_run_visits(svc, n, VISITS[n], args.judge_model or None, retrieval) for n in names)
        )))
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{args.label}.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
        (out / f"{args.label}.md").write_text(_visits_markdown(args.label, results))
        print(out / f"{args.label}.md")
        return
    if args.rejudge:
        results = json.loads(Path(args.rejudge).read_text())
        turns, contexts = [], []
        for r in results.values():
            hist: list[dict] = []
            for t in r["turns"]:
                turns.append(t)
                contexts.append(_context(hist))
                hist += [{"role": "user", "content": t["user"]}, {"role": "assistant", "content": t["reply"]}]
        verdicts = await asyncio.gather(*(
            _judge(svc, args.judge_model, t["expected"], t["user"], t["reply"], c) for t, c in zip(turns, contexts)
        ))
        for t, v in zip(turns, verdicts):
            t["judge"] = v
            t.setdefault("secs", 0)
            t.setdefault("chips", [])
            t.setdefault("chips_last_msg_only", [])
    else:
        names = args.only or [
            n for n, sc in SCENARIOS.items()
            if args.set == "all" or (args.set == "heldout") == bool(sc.get("heldout"))
        ]
        results = dict(zip(names, await asyncio.gather(
            *(_run_scenario(svc, n, SCENARIOS[n], args.judge_model or None, retrieval) for n in names)
        )))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{args.label}.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))
    (out / f"{args.label}.md").write_text(_markdown(args.label, results))
    print(out / f"{args.label}.md")


if __name__ == "__main__":
    asyncio.run(main())
