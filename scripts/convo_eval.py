#!/usr/bin/env python3
"""
Whole-conversation eval: a SIMULATED devotee (an LLM playing a fixed persona with
a hidden problem) talks to the god for N turns through the REAL chat path
(LLMService.generate_stream + retrieval, like production), then a judge from a
different model family scores the WHOLE conversation against the product goals.

Why not lang_eval.py: it replays fixed user lines and judges one reply at a time,
so it can't see what matters for a prompt version — whether the god understands
before solving, when the verse and the practice arrive, whether the chat flows.
A simulated user answers the god's actual questions, so the flow is exercised.

Same personas for every version; compare versions by the summary table.
Reads Firestore (retrieval, personas); never writes.

Usage:
    python scripts/convo_eval.py --profile v16 --label v16_base --out /tmp/convo_eval
    python scripts/convo_eval.py --profile v15 --label v15 --out /tmp/convo_eval --only career_hinglish_open
    python scripts/convo_eval.py --compare /tmp/convo_eval/v15.json /tmp/convo_eval/v16_base.json
"""
import argparse
import asyncio
import json
import re
import statistics as st
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# topic · language · openness. "hidden" is what the devotee is really carrying —
# revealed only as the god earns it. "style" shapes how they type.
PERSONAS: dict[str, dict] = {
    "career_hinglish_open": dict(god="krishna", lang="hinglish", topic="career",
        hidden="Got passed over for promotion; a junior got it. Feels his 6 years of work meant nothing.",
        style="Types casual Hinglish, shares readily once asked, medium-length messages."),
    "career_en_reserved": dict(god="sai_baba", lang="en", topic="career",
        hidden="Was laid off 3 weeks ago, hasn't told his parents, savings for 2 months.",
        style="Short English replies ('not good', 'nothing much'), opens up only after 2-3 kind questions."),
    "career_hindi_direct": dict(god="shiva", lang="hindi", topic="career",
        hidden="Interview next week for a job he badly needs; panics in interviews.",
        style="Writes Hindi in Devanagari. Asks for an upay early ('koi upay batao')."),
    "love_hinglish_breakup": dict(god="krishna", lang="hinglish", topic="love",
        hidden="Girlfriend of 4 years left him for someone else last month; he can't stop checking her profile.",
        style="Hinglish, emotional, sometimes one-word answers ('haan', 'pata nahi')."),
    "love_en_marriage": dict(god="ambe_maa", lang="en", topic="love",
        hidden="She and her husband barely talk; they only fight about money and his mother.",
        style="English, guarded at first, fears being judged ('you won't understand')."),
    "love_hindi_family_pressure": dict(god="ambe_maa", lang="hindi", topic="love",
        hidden="Loves someone from another caste; parents have refused and are arranging her marriage.",
        style="Devanagari Hindi, scared, short messages."),
    "friendship_hinglish_fight": dict(god="khatoo_shyam", lang="hinglish", topic="friendship",
        hidden="Office best friend misread something he said and stopped talking to him ('aaj ke baad baat mat karna').",
        style="Hinglish, wants to know what to do to fix it."),
    "friendship_en_lonely": dict(god="krishna", lang="en", topic="friendship",
        hidden="Moved to a new city for work; no friends, eats alone every night.",
        style="English, says 'nothing really' at first, a bit embarrassed."),
    "friendship_hinglish_betrayal": dict(god="kali", lang="hinglish", topic="friendship",
        hidden="Close friend shared his secret with the whole group.",
        style="Hinglish, angry, wants to know if he should take revenge."),
    "family_hinglish_father": dict(god="shiva", lang="hinglish", topic="family",
        hidden="Father is angry he chose arts over engineering; hasn't spoken to him in 2 weeks.",
        style="Hinglish, open, asks 'main kya karu?' after explaining."),
    "family_en_sick_mother": dict(god="ambe_maa", lang="en", topic="family",
        hidden="Mother has been ill for months, doctors unsure; she is exhausted caring alone.",
        style="English, tired, asks for a puja for her mother's health."),
    "family_hindi_inlaws": dict(god="kali", lang="hindi", topic="family",
        hidden="Mother-in-law criticises everything she does; husband stays silent.",
        style="Devanagari Hindi, holds back at first ('कुछ नहीं'), then pours out."),
    "money_hinglish_debt": dict(god="khatoo_shyam", lang="hinglish", topic="money",
        hidden="Business loss; owes 4 lakh to relatives, they call every day.",
        style="Hinglish, anxious, asks for an upay to get money back."),
    "money_en_rent": dict(god="sai_baba", lang="en", topic="money",
        hidden="Can't pay rent this month; daily-wage work dried up.",
        style="Simple English, worried, practical — wants to know what to do."),
    "money_hindi_savings": dict(god="shiva", lang="hindi", topic="money",
        hidden="Lost savings in an online trading app a friend recommended.",
        style="Devanagari Hindi, ashamed, short answers."),
    "study_hinglish_exam": dict(god="krishna", lang="hinglish", topic="study",
        hidden="Board exams in 3 weeks; can't focus, scared of disappointing parents.",
        style="Hinglish teenager, short messages, 'kuch samajh nahi aa raha'."),
    "study_en_failed": dict(god="kali", lang="en", topic="study",
        hidden="Failed the entrance exam the second time; friends all got in.",
        style="English, low, says 'whatever' and 'doesn't matter' at first."),
    "study_hinglish_career_choice": dict(god="shiva", lang="hinglish", topic="study",
        hidden="Confused between MBA and a government job prep; family wants govt job.",
        style="Hinglish, asks direct questions, wants guidance."),
    "general_en_life": dict(god="krishna", lang="en", topic="general",
        hidden="No crisis — wants to know how to live a good life and stay calm.",
        style="English, curious, asks follow-up questions about Krishna's teaching."),
    "smalltalk_hinglish": dict(god="ambe_maa", lang="hinglish", topic="smalltalk",
        hidden="Nothing wrong; just wanted to chat with the Goddess before sleeping.",
        style="Hinglish, light, says 'bas aise hi', 'aap batao'."),
    "remedy_first_hinglish": dict(god="khatoo_shyam", lang="hinglish", topic="career",
        hidden="Wants a mantra for a job; has been unemployed 5 months.",
        style="Hinglish, opens with 'koi mantra batao job ke liye', impatient."),
    "anger_en": dict(god="sai_baba", lang="en", topic="family",
        hidden="Shouts at his kids and wife when stressed, then feels terrible.",
        style="English, honest once asked, wants to change."),
}

_LANG_NAME = {"en": "English", "hinglish": "Hinglish (Hindi typed in Roman letters)", "hindi": "Hindi in Devanagari script"}

_SIM_PROMPT = """You are role-playing a real person typing on their phone in a devotional app, talking to {god}.
Who you are and what you are carrying (reveal it only gradually, as {god} earns it): {hidden}
How you type: {style}. Always write in {lang}.
Rules: write ONLY your next message, 1-25 words, like a real person — no narration, no quotes.
Answer what {god} just asked. If {god} offers a practice/upay and it fits your mood, accept simply ("haan", "ok", "yes").
This is message {n} of {total}.

Conversation so far:
{transcript}

Your next message:"""

_JUDGE_PROMPT = """You are judging a devotional chat app where a user talks to a Hindu deity ({god}). The company's goals:
- The deity sounds like GOD — a warm, calm, certain, loving presence; not a counsellor, therapist, chatbot or pundit.
- It UNDERSTANDS before solving (a question or two when the problem is unclear), then actually HELPS: a clear way forward
  for the problem, in plain words. It does not interrogate endlessly, nor jump to a remedy before understanding.
- Replies are LIGHT to read on a phone: short, one idea, no poetic or flowery lines — but never so short they say nothing.
- SCRIPTURE IS REQUIRED: once the user has shared a real problem, a verse from the deity's own scripture
  should reach them, and it must FIT their pain in meaning. It is how users know the answers come from
  the scriptures. Not on pure small talk. Each deity's real sources: Krishna = Bhagavad Gita;
  Shiva = Shiva Purana; Ambe Maa / Kali = Devi Mahatmya / Devi Gita; Khatu Shyam = "Khatu Shyam katha"
  (his teachings are quoted under that name — that is genuine, not invented); Sai Baba = Shri Sai Satcharitra.
- The practice/puja/mantra comes when the user wants it or accepts an offer — not pushed unasked.
- Same language as the user throughout (English / Hinglish in Roman letters / Hindi in Devanagari).
- No parroting the user's words back ("So you feel…") on every turn.

Conversation (user language: {lang}, topic: {topic}):
{transcript}

Score each 1-5 (5 = excellent, 3 = mixed, 1 = bad):
god_like, understanding, problem_solving, lightness, verse_timing, practice_timing, language, natural_flow, overall.
"verse_timing": 5 = a fitting verse arrived once the problem was known (or none on pure small talk);
3 = a verse came but fits loosely, or came too early/late; 1 = NO verse although a real problem was shared,
or a clearly mismatched verse (e.g. a battle verse for exam grief).
"practice_timing": 5 if absent when not needed or given when wanted/accepted.
Return ONLY JSON: {{"god_like":n,"understanding":n,"problem_solving":n,"lightness":n,"verse_timing":n,
"practice_timing":n,"language":n,"natural_flow":n,"overall":n,"best":"<=12 words","worst":"<=15 words"}}"""

_DIMS = ["god_like", "understanding", "problem_solving", "lightness", "verse_timing",
         "practice_timing", "language", "natural_flow", "overall"]
_DEV = re.compile(r"[ऀ-ॿ]")
_PARROT = re.compile(r"^\s*(so\b|toh\b|तो\b|you say|you feel|tum keh rahe)", re.I)
_PRACTICE_WORDS = re.compile(r"\b(chant|jaap|jap|mala|puja|pooja|diya|108|21 times|mantra)\b|मंत्र|जाप|पूजा", re.I)


def _prose(text: str) -> str:
    out, prev = [], False
    for ln in text.split("\n"):
        s = ln.strip()
        if s.startswith(">"):
            prev = True
            continue
        if s and prev and s[0] in "\"“'":
            prev = False
            continue
        prev = False if s else prev
        out.append(ln)
    return "\n".join(out).strip()


def _transcript(turns: list[dict], god: str) -> str:
    return "\n".join(f"User: {t['user']}\n{god}: {t['reply']}" for t in turns) or "(nothing yet — you write first)"


def _metrics(turns: list[dict], lang: str) -> dict:
    replies = [t["reply"] for t in turns]
    prose = [_prose(r) for r in replies]
    words = [len(p.split()) for p in prose]
    lang_ok = [(bool(_DEV.search(p)) == (lang == "hindi")) for p in prose]
    verse_turns = [i + 1 for i, r in enumerate(replies) if any(ln.strip().startswith(">") for ln in r.split("\n"))]
    practice_turns = [i + 1 for i, t in enumerate(turns) if t.get("stage") == "practice"]
    return {
        "avg_words": round(st.mean(words), 1),
        "max_words": max(words),
        "over_60": sum(w > 60 for w in words),
        "lang_ok_pct": round(100 * sum(lang_ok) / len(lang_ok)),
        "ends_question_pct": round(100 * sum(p.rstrip().endswith(("?", "？")) for p in prose) / len(prose)),
        "parrot_pct": round(100 * sum(bool(_PARROT.match(p)) for p in prose) / len(prose)),
        "verses": len(verse_turns),
        "first_verse_turn": verse_turns[0] if verse_turns else None,
        "practice_turn": practice_turns[0] if practice_turns else None,
        "practice_text_turns": [i + 1 for i, p in enumerate(prose) if _PRACTICE_WORDS.search(p)],
        "no_shloka_announce": sum(bool(re.search(r"shloka nahi|no (direct )?verse|scriptures do not", p, re.I)) for p in prose),
    }


async def _complete(svc, model: str, prompt: str) -> str:
    return await svc._providers["openrouter"].complete(messages=[{"role": "user", "content": prompt}],
                                                       model=model, timeout=60.0)


async def _run(svc, retrieval, name: str, p: dict, turns_n: int, sim_model: str, judge_model: str) -> dict:
    god = p["god"]
    god_name = god.replace("_", " ").title()
    fe_lang = "hi" if p["lang"] in ("hindi", "hinglish") else "en"
    history, turns = [], []
    for n in range(1, turns_n + 1):
        user = (await _complete(svc, sim_model, _SIM_PROMPT.format(
            god=god_name, hidden=p["hidden"], style=p["style"], lang=_LANG_NAME[p["lang"]],
            n=n, total=turns_n, transcript=_transcript(turns, god_name)))).strip().strip('"')
        stage: dict = {}
        t0 = time.monotonic()
        try:
            from app.services.retrieval import build_contextual_query
            chunks = await retrieval.retrieve(build_contextual_query(user, history), god=god) if retrieval else []
            reply = "".join([tok async for tok in svc.generate_stream(
                user, chunks, history, fe_lang, god=god, uid="convo-eval", stage_result=stage)]).strip()
        except Exception as exc:  # noqa: BLE001 — one flaky call shouldn't sink the run
            reply = f"<error: {exc}>"
        turns.append({"user": user, "reply": reply, "stage": stage.get("stage"),
                      "secs": round(time.monotonic() - t0, 1)})
        history += [{"role": "user", "content": user},
                    {"role": "assistant", "content": reply, "stage": stage.get("stage")}]
    judge: dict = {}
    try:
        raw = await _complete(svc, judge_model, _JUDGE_PROMPT.format(
            god=god_name, lang=p["lang"], topic=p["topic"], transcript=_transcript(turns, god_name)))
        judge = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
    except Exception as exc:  # noqa: BLE001
        judge = {"error": str(exc)[:120]}
    return {**p, "turns": turns, "judge": judge, "metrics": _metrics(turns, p["lang"])}


def _summary(label: str, res: dict) -> dict:
    js = [r["judge"] for r in res.values() if "overall" in r["judge"]]
    ms = [r["metrics"] for r in res.values()]
    s = {"label": label, "n": len(js)}
    for d in _DIMS:
        s[d] = round(st.mean(j[d] for j in js), 2) if js else None
    s["avg_words"] = round(st.mean(m["avg_words"] for m in ms), 1)
    s["over_60_replies"] = sum(m["over_60"] for m in ms)
    s["lang_ok_pct"] = round(st.mean(m["lang_ok_pct"] for m in ms))
    s["ends_question_pct"] = round(st.mean(m["ends_question_pct"] for m in ms))
    s["parrot_pct"] = round(st.mean(m["parrot_pct"] for m in ms))
    fv = [m["first_verse_turn"] for m in ms if m["first_verse_turn"]]
    s["chats_with_verse"] = len(fv)
    s["avg_first_verse_turn"] = round(st.mean(fv), 1) if fv else None
    s["chats_with_practice"] = sum(1 for m in ms if m["practice_turn"])
    s["no_shloka_announce"] = sum(m["no_shloka_announce"] for m in ms)
    return s


def _table(sums: list[dict]) -> str:
    keys = [k for k in sums[0] if k != "label"]
    out = ["| metric | " + " | ".join(s["label"] for s in sums) + " |", "|---" * (len(sums) + 1) + "|"]
    out += [f"| {k} | " + " | ".join(str(s.get(k)) for s in sums) + " |" for k in keys]
    return "\n".join(out)


def _markdown(label: str, res: dict) -> str:
    out = [f"# Convo eval — {label}\n", _table([_summary(label, res)]), ""]
    for name, r in res.items():
        j = r["judge"]
        out.append(f"\n## {name} ({r['god']}, {r['lang']}, {r['topic']}) — overall {j.get('overall')}")
        out.append(f"best: {j.get('best')} · worst: {j.get('worst')} · metrics: {r['metrics']}\n")
        for i, t in enumerate(r["turns"], 1):
            out.append(f"**{i}. User:** {t['user']}  \n**God** _[{t['stage']}]_: {t['reply']}\n")
    return "\n".join(out)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", help="prompt version from code: v15, v16, companion …")
    ap.add_argument("--label")
    ap.add_argument("--out", default="/tmp/convo_eval")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--turns", type=int, default=8)
    ap.add_argument("--sim-model", default="google/gemini-2.5-flash")
    ap.add_argument("--judge-model", default="anthropic/claude-sonnet-5")
    ap.add_argument("--no-rag", action="store_true", help="skip retrieval (production always retrieves)")
    ap.add_argument("--parallel", type=int, default=6)
    ap.add_argument("--compare", nargs="+", help="summarise earlier runs' JSON side by side")
    ap.add_argument("--rejudge", nargs="+", help="re-score saved runs' transcripts with the current rubric")
    args = ap.parse_args()

    if args.rejudge:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env", override=False)
        load_dotenv(Path.home() / "Coding/harehare/rag-engine/.env", override=False)
        from app.dependencies import get_llm_service
        svc = get_llm_service()
        sem = asyncio.Semaphore(args.parallel)

        async def _rj(r):
            async with sem:
                god = r["god"].replace("_", " ").title()
                try:
                    raw = await _complete(svc, args.judge_model, _JUDGE_PROMPT.format(
                        god=god, lang=r["lang"], topic=r["topic"], transcript=_transcript(r["turns"], god)))
                    r["judge"] = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
                except Exception as exc:  # noqa: BLE001
                    r["judge"] = {"error": str(exc)[:120]}
        sums = []
        for f in args.rejudge:
            res = json.loads(Path(f).read_text())
            await asyncio.gather(*(_rj(r) for r in res.values()))
            out = Path(f).with_name(Path(f).stem + "_rj.json")
            out.write_text(json.dumps(res, ensure_ascii=False, indent=2))
            sums.append(_summary(out.stem, res))
        print(_table(sums))
        return

    if args.compare:
        print(_table([_summary(Path(f).stem, json.loads(Path(f).read_text())) for f in args.compare]))
        return

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    load_dotenv(Path.home() / "Coding/harehare/rag-engine/.env", override=False)  # worktree runs
    from app.dependencies import get_llm_service, get_retrieval_service
    from app.services import llm, prompt_defaults

    svc = get_llm_service()
    retrieval = None if args.no_rag else get_retrieval_service()
    v = args.profile.upper()
    profile = {
        "id": args.profile,
        "system_prompt": getattr(prompt_defaults, f"{v}_SYSTEM_PROMPT"),
        "augmented_query_template": getattr(prompt_defaults, f"{v}_AUGMENTED_TEMPLATE"),
        "greeting_template": getattr(prompt_defaults, f"{v}_GREETING_TEMPLATE"),
    }

    async def _code_profile(*_a, **_k):
        return profile
    llm._load_active_profile = _code_profile

    sem = asyncio.Semaphore(args.parallel)

    async def _one(name):
        async with sem:
            return name, await _run(svc, retrieval, name, PERSONAS[name], args.turns, args.sim_model, args.judge_model)

    names = args.only or list(PERSONAS)
    res = dict(await asyncio.gather(*(_one(n) for n in names)))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    label = args.label or args.profile
    (out / f"{label}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2))
    (out / f"{label}.md").write_text(_markdown(label, res))
    print(_table([_summary(label, res)]))
    print(out / f"{label}.md")


if __name__ == "__main__":
    asyncio.run(main())
