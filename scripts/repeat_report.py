#!/usr/bin/env python3
"""[R-M12] Real-user repeat report: how often each god repeats verses, practices and lines.

Why: Phase 17 targets (docs/features/20-reply-quality-and-retrieval.md §6) are read
against the CEO report's hand counts: Krishna's top 5 verses = 44% of his verse replies,
Shiva's Pradosh Vrat = 50% of his practices, ~13% of Krishna chats repeat a sentence.
This makes that count repeatable and free (Firestore reads only, no model call).

Reads god replies only, never user text. A chat's god comes from the RAG chat doc
(harehare-ai chat_sessions/{sid}), else from the server's users/*/chat_sessions/{sid}.
A chat with neither is a panel preview or QA test and is left out, and so is any chat
from runtime_config/test_accounts (the owner's and team's test phones, eval17-; R-H72).

Usage:
    venv/bin/python -m scripts.repeat_report --since 2026-10-01 --until 2026-11-18
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import re
import sys
from datetime import date, datetime, timedelta, timezone

from app.services import testers
from scripts.replay_switches import _NOT_WORD, repeat_rate

PROJECT = "harehare-d441a"
RAG_DB = "harehare-ai"
VERSE_STAGE = "c_verse"
PRACTICE_STAGE = "practice"
VERSE_KEY_WORDS = 2   # the model drifts later in a line it quotes from memory
TOP_N = 5

# Practice per god, first match wins (so a chant listed first is not read as a puja that
# its why-line mentions). Latin + Devanagari (+ Tamil for Radha).
# ponytail: Krishna and Shiva only (the gods with Phase 17 practice targets); add rows
# for another god when it gets a target, or read row ids once R-M24 makes the map data.
PRACTICES: dict[str, list[tuple[str, re.Pattern]]] = {
    god: [(key, re.compile(rx, re.I)) for key, rx in rows]
    for god, rows in {
        "krishna": [
            ("satyanarayan_puja", r"satyanarayan|सत्यनारायण"),
            ("janmashtami_vrat", r"janmashtami|जन्माष्टमी"),
            ("tulsi_puja", r"tulsi|tulasi|तुलसी"),
            ("mangala_arati", r"mangala?\s*aa?rati|मंगला?\s*आरती"),
            ("krishna_gayatri", r"damodaraya|दामोदराय"),
            ("vasudevaya", r"vasudevaya|वासुदेवाय"),
            ("krishnaya_namah", r"krishnaya\s*nam|कृष्णाय\s*नमः"),
            ("kleem", r"kleem|क्लीं"),
            ("govindaya", r"govindaya|गोविंदाय|गोविन्दाय"),
            ("radhe_krishna", r"radhe|राधे"),
            ("radha_krishna_puja", r"radha|राधा|ராதா|ராதை"),
            ("mahamantra", r"hare\s*krishna\s*hare|हरे\s*कृष्ण\s*हरे"),
        ],
        "shiva": [
            ("pradosh_vrat", r"pradosh|प्रदोष"),
            ("mahashivratri_vrat", r"shivratri|शिवरात्रि"),
            ("rudrabhishek", r"rudrabhishek|rudra\s*abhishek|रुद्राभिषेक"),
            ("bilva_patra", r"bilva|bel\s*patra|bael|belpatra|बिल्व|बेलपत्र|बेल\s*पत्र"),
            ("mahamrityunjaya", r"mrityunjay|tryambakam|त्र्यम्बकं|मृत्युंजय"),
            ("jalabhishek", r"jalabhishek|जलाभिषेक|water on my shivling|shivling par jal|शिवलिंग पर जल|jal chadh|जल चढ़"),
            ("om_namah_shivaya", r"namah\s*shivaya|नमः\s*शिवाय"),
        ],
    }.items()
}


# ── counting ──────────────────────────────────────────────────────────────────

def verse_key(reply: str) -> str | None:
    """The verse a reply quotes: first words of its first blockquote line that is not
    the attribution ("> — Bhagavad Gita 2.47")."""
    for line in (reply or "").split("\n"):
        s = line.lstrip()
        if not s.startswith(">"):
            continue
        body = s.lstrip("> ")
        if body.startswith(("—", "–", "-")):
            continue
        words = _NOT_WORD.sub(" ", body.lower()).split()
        if words:
            return " ".join(words[:VERSE_KEY_WORDS])
    return None


def practice_key(god: str, reply: str) -> str | None:
    for key, rx in PRACTICES.get(god, []):
        if rx.search(reply or ""):
            return key
    return None


def top_share(keys: list, n: int) -> float:
    known = [k for k in keys if k]
    if not known:
        return 0.0
    return sum(c for _, c in collections.Counter(known).most_common(n)) / len(known)


def god_report(chats: list[dict]) -> dict[str, dict]:
    """chats: [{"god", "replies": [{"stage", "content"}]}] → per-god numbers."""
    by_god: dict[str, list[dict]] = collections.defaultdict(list)
    for chat in chats:
        if chat.get("god"):
            by_god[chat["god"]].append(chat)
    out = {}
    for god, gchats in by_god.items():
        replies = [r for c in gchats for r in c["replies"]]
        verses = [verse_key(r["content"]) for r in replies if r.get("stage") == VERSE_STAGE]
        practices = [practice_key(god, r["content"]) for r in replies if r.get("stage") == PRACTICE_STAGE]
        top_p = collections.Counter(p for p in practices if p).most_common(1)
        out[god] = {
            "chats": len(gchats),
            "repeat_rate": repeat_rate([[{"role": "assistant", "content": r["content"]} for r in c["replies"]]
                                        for c in gchats]),
            "verse_replies": len(verses),
            "top5_verse_share": top_share(verses, TOP_N),
            "top_verses": collections.Counter(v for v in verses if v).most_common(TOP_N),
            "practice_replies": len(practices),
            "top_practice": top_p[0][0] if top_p else None,
            "top_practice_share": top_share(practices, 1),
        }
    return out


# ── Firestore ─────────────────────────────────────────────────────────────────

def real_chats(chats: list[dict], accounts: testers.Accounts) -> list[dict]:
    """Chats with a god (none = panel preview or QA test) from people who are not test accounts."""
    return [c for c in chats if c["god"] and not testers.is_test(c["uid"], accounts)]


async def load(since: datetime, until: datetime) -> tuple[list[dict], testers.Accounts]:
    """God replies in [since, until), grouped per chat, oldest first, and the test accounts.
    Never user text."""
    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    rag = AsyncClient(project=PROJECT, database=RAG_DB)
    server = AsyncClient(project=PROJECT)

    replies: dict[str, list[dict]] = collections.defaultdict(list)
    async for m in rag.collection_group("messages").stream():
        session = m.reference.parent.parent
        if session is None or session.parent.id != "chat_sessions":
            continue
        d = m.to_dict() or {}
        ts = d.get("timestamp")
        if d.get("role") != "assistant" or not ts:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if since <= ts < until:
            replies[session.id].append({"ts": ts, "stage": d.get("stage"), "content": d.get("content") or ""})

    meta = {}
    refs = [rag.collection("chat_sessions").document(sid) for sid in replies]
    async for snap in rag.get_all(refs):
        meta[snap.id] = snap.to_dict() or {}
    missing = {sid for sid in replies if not (meta.get(sid) or {}).get("god")}
    if missing:
        async for s in server.collection_group("chat_sessions").stream():
            user = s.reference.parent.parent
            if s.id in missing and user is not None and user.parent.id == "users":
                meta[s.id] = {"uid": user.id, "god": (s.to_dict() or {}).get("god_id")}

    return [
        {"sid": sid, "uid": (meta.get(sid) or {}).get("uid"), "god": (meta.get(sid) or {}).get("god"),
         "replies": sorted(rs, key=lambda r: r["ts"])}
        for sid, rs in replies.items()
    ], await testers.load(rag)


# ── entry point ───────────────────────────────────────────────────────────────

def _day(s: str) -> datetime:
    return datetime.combine(date.fromisoformat(s), datetime.min.time(), tzinfo=timezone.utc)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", default="2026-10-01", help="first day, UTC (inclusive)")
    ap.add_argument("--until", default=(date.today() + timedelta(days=1)).isoformat(),
                    help="last day + 1, UTC (exclusive)")
    args = ap.parse_args(argv)

    chats, accounts = asyncio.run(load(_day(args.since), _day(args.until)))
    real = real_chats(chats, accounts)
    print(f"God replies {args.since} to {args.until} (exclusive): {len(real)} chats, "
          f"{len({c['uid'] for c in real if c['uid']})} people; "
          f"{len(chats) - len(real)} chats left out (no god = panel/QA tests, or a test account)")
    print(f"{'god':<12}{'chats':>6}{'repeat':>8}{'verse':>7}{'top5':>7}{'practice':>10}  most given")
    rep = god_report(real)
    for god, r in sorted(rep.items(), key=lambda kv: -kv[1]["chats"]):
        most = f"{r['top_practice']} {r['top_practice_share']:.0%}" if r["top_practice"] else "-"
        print(f"{god:<12}{r['chats']:>6}{r['repeat_rate']:>8.1%}{r['verse_replies']:>7}"
              f"{r['top5_verse_share']:>7.1%}{r['practice_replies']:>10}  {most}")
    print("\nTop verses (first words of the quote, count):")
    for god, r in rep.items():
        if r["top_verses"]:
            print(f"  {god}: " + "; ".join(f"{k} ×{n}" for k, n in r["top_verses"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
