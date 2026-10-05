"""Gita retrieval hit-rate eval for Krishna (RG-M136 / RG-H133).

Runs the REAL RetrievalService against live Firestore for a fixed set of
EN / Hinglish / Hindi problems, each with the Gita verses a scholar would
reach for, and reports whether any of those verses lands in the chunks the
model actually sees (top 5) and in the wider candidate pool (top 20).

Why verse markers: Gita chunks carry their verse numbers inline ("Shloka 2-47",
"२-४७"), so a hit is "an expected C-V marker appears in a returned chunk".
EN/HI numbering drifts a little (issue #14), so treat absolute numbers as
approximate and compare runs against each other, not against 100%.

Run from rag-engine/ (needs gcloud ADC):
    python -m scripts.retrieval_eval            # summary + per-query table
    python -m scripts.retrieval_eval -v         # also print the top-5 snippets
    python -m scripts.retrieval_eval --blind kali   # HyDE check for one god

--blind <god>: most corpora carry no verse numbers, so this writes
blind.txt (HyDE-off vs HyDE-on top 5 for each of PROBLEMS, randomly labelled
A/B) and blind_key.json. Grade blind.txt in a Claude Code chat (no paid
judge API), then unblind with the key. Add the god to retrieval._HYDE_GODS
only if HyDE wins. Costs one flash-lite call + embeddings per problem.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys

import vertexai
from google.cloud.firestore_v1 import AsyncClient

from app.config import get_settings
from app.services.embedding import EmbeddingService
from app.services.retrieval import RetrievalService
from app.utils.logging import setup_logging

# (lang, query, expected verses). Expected = the verses a teacher would quote
# for this problem; a hit on ANY of them counts.
CASES: list[tuple[str, str, list[str]]] = [
    ("en", "I'm so anxious about my exam results, I can't stop worrying about failing",
     ["2-47", "2-48", "2-38", "18-66"]),
    ("hinglish", "meri wife ke sath banti nahi, roz jhagda hota hai ghar mein",
     ["12-13", "12-14", "2-62", "2-63", "16-1", "16-2", "16-3"]),
    ("hi", "मुझे बहुत गुस्सा आता है, खुद पर काबू नहीं रहता",
     ["2-62", "2-63", "16-21", "3-37", "5-23", "5-26"]),
    ("en", "My father passed away last month and I can't stop crying",
     ["2-11", "2-12", "2-13", "2-20", "2-22", "2-27"]),
    ("hinglish", "papa ki death ho gayi, bahut dukh hai, samajh nahi aata kaise jiyun",
     ["2-11", "2-12", "2-13", "2-20", "2-22", "2-27"]),
    ("hi", "मेरी नौकरी चली गई, आगे क्या होगा कुछ समझ नहीं आ रहा",
     ["9-22", "18-66", "2-14", "2-47", "2-38"]),
    ("en", "I feel like I'm failing at everything and have no motivation to even get up",
     ["6-5", "6-6", "2-3", "3-8"]),
    ("hinglish", "khud se nafrat hoti hai, lagta hai main kisi kaam ka nahi hoon",
     ["6-5", "6-6", "9-30", "4-36", "2-3"]),
    ("en", "I can't control my mind, it keeps wandering whenever I try to meditate",
     ["6-26", "6-34", "6-35", "6-19"]),
    ("hinglish", "mann bahut chanchal hai, dhyan bilkul nahi lagta",
     ["6-26", "6-34", "6-35", "6-19"]),
    ("hi", "हर समय डर लगता है कि सब कुछ खो दूँगा",
     ["18-66", "9-22", "4-10", "2-56", "2-14"]),
    ("en", "I did something very wrong and feel so guilty. Will God ever forgive me?",
     ["9-30", "9-31", "4-36", "18-66", "4-37"]),
    ("hinglish", "maine zindagi mein bahut galat kaam kiye hain, kya bhagwan mujhe maaf karenge",
     ["9-30", "9-31", "4-36", "18-66", "4-37"]),
    ("en", "Should I quit my job to follow my passion? I'm confused about what my duty is",
     ["3-35", "18-47", "2-31", "3-8", "2-7"]),
    ("hinglish", "dosto ne dhokha diya, ab kisi pe bharosa nahi raha",
     ["12-18", "12-19", "6-9", "2-14", "12-13"]),
    ("hi", "लोग मेरी तारीफ़ और बुराई करते हैं, उसका मुझ पर बहुत असर पड़ता है",
     ["12-18", "12-19", "14-24", "14-25", "2-38", "6-7"]),
    ("en", "I'm addicted to my phone and junk food and can't stop no matter how hard I try",
     ["2-60", "2-62", "2-63", "3-37", "3-39", "3-41", "6-16", "6-17"]),
    ("hinglish", "jab dusre log aage badh jaate hain toh bahut jealousy hoti hai",
     ["12-13", "18-54", "2-71", "16-1", "16-2", "16-3"]),
    ("en", "What happens to the soul after we die?",
     ["2-20", "2-22", "2-23", "2-13", "8-5", "8-6"]),
    ("hi", "भगवान मुझे कैसे मिलेंगे, सच्ची भक्ति कैसे करूँ",
     ["9-26", "9-22", "12-8", "18-65", "9-34", "12-6", "12-7"]),
    ("hinglish", "office mein itna pressure hai ki raat ko neend nahi aati",
     ["2-47", "2-48", "6-16", "6-17", "2-14", "3-19"]),
    ("en", "I feel so lonely, nobody understands me",
     ["9-29", "6-30", "18-61", "5-29", "13-23"]),
]

# Everyday problems any god's devotee brings — reused for every god.
PROBLEMS: list[str] = [
    "meri wife ke sath banti nahi, roz jhagda hota hai ghar mein",
    "papa ki death ho gayi, bahut dukh hai",
    "मेरी नौकरी चली गई, आगे क्या होगा कुछ समझ नहीं आ रहा",
    "I'm so anxious about my exam results",
    "mujhe bahut gussa aata hai, khud pe control nahi rehta",
    "I did something very wrong and feel guilty. Will God forgive me?",
    "मेरी माँ बहुत बीमार हैं, डर लग रहा है",
    "I feel so lonely, nobody understands me",
    "dosto ne dhokha diya, ab kisi pe bharosa nahi",
    "I can't stop scrolling my phone, no self control",
    "shaadi nahi ho rahi, ghar wale pressure dete hain",
    "How do I pray to you properly every day?",
]

_DEVA_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_VERSE_RE = re.compile(r"(?<!\d)(\d{1,2})\s*-\s*(\d{1,2})(?!\d)")


def verses_in(text: str) -> set[str]:
    return {f"{int(c)}-{int(v)}" for c, v in _VERSE_RE.findall((text or "").translate(_DEVA_DIGITS))}


def first_hit(chunks, expected: set[str]) -> int | None:
    """1-based rank of the first chunk carrying an expected verse, else None."""
    for i, c in enumerate(chunks, 1):
        if verses_in(c.text) & expected:
            return i
    return None


async def main(verbose: bool) -> None:
    setup_logging("WARNING")
    s = get_settings()
    vertexai.init(project=s.google_cloud_project, location=s.google_cloud_region)
    db = AsyncClient(project=s.google_cloud_project, database=s.firestore_ai_database)
    svc = RetrievalService(db, EmbeddingService(s.vertex_embedding_model))

    rows = []
    for lang, query, expected in CASES:
        exp = set(expected)
        pool = await svc.retrieve(query, top_k=20, god="krishna")
        rank = first_hit(pool, exp)
        langs = "".join((c.language or "?")[:2] + " " for c in pool[:5]).strip()
        rows.append((lang, rank))
        mark = "HIT " if rank and rank <= 5 else ("pool" if rank else "miss")
        print(f"{mark} r={rank or '-':>2}  [{langs}]  ({lang}) {query[:70]}")
        if verbose:
            for c in pool[:5]:
                print(f"      {c.language}: {' '.join(c.text.split())[:140]}")

    def rate(sel, k):
        return sum(1 for _, r in sel if r and r <= k), len(sel)

    print()
    for name in ("en", "hinglish", "hi", "ALL"):
        sel = rows if name == "ALL" else [r for r in rows if r[0] == name]
        h5, n = rate(sel, 5)
        h20, _ = rate(sel, 20)
        mrr = sum(1 / r for _, r in sel if r and r <= 5) / n
        print(f"{name:9} hit@5 {h5}/{n}   hit@20 {h20}/{n}   MRR@5 {mrr:.2f}")


async def blind(god: str) -> None:
    import random  # noqa: PLC0415

    s = get_settings()
    setup_logging("ERROR")
    vertexai.init(project=s.google_cloud_project, location=s.google_cloud_region)
    db = AsyncClient(project=s.google_cloud_project, database=s.firestore_ai_database)
    svc = RetrievalService(db, EmbeddingService(s.vertex_embedding_model))
    real_hyde = svc._hyde

    async def no_hyde(*_a):
        raise RuntimeError("hyde off")

    async def forced_hyde(*a):
        return await real_hyde(*a)

    # Force HyDE on for the "on" arm even if the god isn't in _HYDE_GODS yet.
    import app.services.retrieval as r  # noqa: PLC0415

    corpus_god, _ = await svc._resolve_deity_mapping(god)
    r._HYDE_GODS = r._HYDE_GODS | {corpus_god}
    out, key = [], {}
    for i, q in enumerate(PROBLEMS):
        svc._hyde = no_hyde
        off = await svc.retrieve(q, god=god)
        svc._hyde = forced_hyde
        on = await svc.retrieve(q, god=god)
        arms = [("off", off), ("on", on)]
        random.shuffle(arms)
        key[i] = {"A": arms[0][0], "B": arms[1][0]}
        out.append(f"\n##### {god} #{i}: {q}")
        for label, (_, chunks) in zip("AB", arms):
            out.append(f"--- {label}")
            out += [f"  [{j}] {' '.join(c.text.split())[:400]}" for j, c in enumerate(chunks)]
    open("blind.txt", "w").write("\n".join(out))
    json.dump(key, open("blind_key.json", "w"))
    print(f"wrote blind.txt ({len(PROBLEMS)} problems) + blind_key.json")


if __name__ == "__main__":
    if "--blind" in sys.argv:
        asyncio.run(blind(sys.argv[sys.argv.index("--blind") + 1]))
    else:
        asyncio.run(main("-v" in sys.argv))
