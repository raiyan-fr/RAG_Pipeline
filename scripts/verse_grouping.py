#!/usr/bin/env python3
"""[R-M38] One verse per passage (A) vs 2 (B2) or 3 (B3) short verses grouped.

Why: before every god's verse book is rebuilt (R-H22), the owner wants to know whether
grouping 2-3 short verses (same chapter, speaker and kind; at most 120 words of meaning)
gives better-fitting, more varied verses than one verse per passage. Run on Ambe Maa
(Devi Gita) and Ganesh (Ganesh Gita), the two verse-level books.

Everything runs on the laptop: the books are read from Firestore once, every arm is
embedded with the book's own ingest recipe (A too, so all arms match), and the chat's
search (cosine top 20 -> teaching first -> identical text collapsed) is done in memory.
Nothing is written to Firestore, so the live chat cannot see B. Two checks keep that
honest: A's rebuilt vectors against the stored ones, and the live search's top 5 against
the in-memory top 5 for a few problems.

Measures per god and arm: spread (distinct, hub, reused from R-H13), distinct verses,
prompt size of the top 3, and fit: flash-lite grades the three arms' top 3 per problem,
shown as X/Y/Z in a per-problem random order. --spot writes 20 blind sets for a
by-hand check; the key is in --out.

Usage:
    venv/bin/python -m scripts.verse_grouping --dry-run
    venv/bin/python -m scripts.verse_grouping --out grouping.json --spot spot.md
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import re
import statistics
import sys
from pathlib import Path
from types import SimpleNamespace

from scripts.retrieval_spread import PROBLEMS as R_H13_PROBLEMS
from scripts.retrieval_spread import god_summary

NEW_PROBLEMS = [  # 40 more, different from R-H13's: EN / Hinglish / Hindi
    ("caregiving", "I look after my bedridden mother alone and I'm exhausted"),
    ("affair", "mere pati ka kisi aur se chakkar hai, maine phone mein dekha"),
    ("miscarriage", "I lost my baby in the third month and I blame myself"),
    ("fear of death", "मुझे मरने से बहुत डर लगता है, रात को नींद नहीं आती"),
    ("fraud", "Online fraud mein mere saare paise chale gaye"),
    ("result anxiety", "Board result kal aayega, dil bahut ghabra raha hai"),
    ("divorce", "My divorce is final and I feel like a failure"),
    ("inter-caste love", "ghar wale dusri jaati ki ladki se shaadi nahi karne de rahe"),
    ("son abroad", "बेटा विदेश में है, महीनों से फोन नहीं किया"),
    ("wedding costs", "behen ki shaadi ka kharcha kaise uthaunga, papa nahi rahe"),
    ("promotion missed", "I was passed over for promotion again for someone junior"),
    ("bullying", "School mein bachhe mera mazaak udaate hain, jaana nahi chahta"),
    ("pregnancy fear", "I'm pregnant and scared something will go wrong"),
    ("lost faith", "I prayed so much and nothing changed, why should I believe"),
    ("discipline", "मैं रोज़ सुबह उठकर पूजा करना चाहता हूँ पर आलस आ जाता है"),
    ("procrastination", "I keep postponing everything and hate myself for it"),
    ("sibling comparison", "mummy hamesha bhaiya se compare karti hai"),
    ("pride", "Log kehte hain mujhme ghamand hai, par mujhe samajh nahi aata"),
    ("forgiveness", "I can't forgive my father for what he did to my mother"),
    ("revenge", "jisne mujhe dhokha diya uska bura ho, yahi chahta hoon"),
    ("husband illness", "पति का एक्सीडेंट हो गया है, आईसीयू में हैं"),
    ("accident trauma", "Since the car accident I can't sit in a vehicle without shaking"),
    ("chronic pain", "kamar dard saalon se hai, ab sehen nahi hota"),
    ("depression", "Nothing makes me happy anymore, I just lie in bed"),
    ("negative energy", "ghar mein ajeeb sa bhaari mahaul rehta hai, sab bimaar rehte hain"),
    ("startup failing", "My startup is running out of money and my team depends on me"),
    ("homesick", "Hostel mein ghar ki bahut yaad aati hai, rona aata hai"),
    ("retirement", "रिटायर होने के बाद दिन काटे नहीं कटते"),
    ("widowhood", "Pati ke jaane ke baad sab log alag nazar se dekhte hain"),
    ("discrimination", "At work they treat me differently because of where I come from"),
    ("daughter's safety", "बेटी कॉलेज देर से आती है, उसकी सुरक्षा की चिंता रहती है"),
    ("anger at parents", "I yell at my old parents and then feel terrible"),
    ("drinking", "dosto ke saath peena shuru kiya, ab chhoot nahi raha"),
    ("new beginning", "Kal se naya kaam shuru kar raha hoon, aashirwad chahiye"),
    ("obstacles", "हर काम में कोई न कोई रुकावट आ जाती है"),
    ("courage", "I need courage to speak up against wrong at my office"),
    ("memory", "padhai yaad nahi rehti, sab bhool jaata hoon exam mein"),
    ("selfless work", "I help everyone but nobody helps me back"),
    ("meditation", "मन ध्यान में नहीं लगता, विचार बहुत आते हैं"),
    ("thanks", "Maa, aapki kripa se beta theek ho gaya, dhanyavaad"),
]
PROBLEMS = R_H13_PROBLEMS + NEW_PROBLEMS
GODS = {"ambe_maa": "Ambe Maa", "ganesh": "Ganesh"}   # deity_mappings key -> name
ARMS = ("A", "B2", "B3")
SIZES = {"A": 1, "B2": 2, "B3": 3}
CAP_WORDS = 120          # words of meaning per group (plan §5: ~60-120)
POOL = 20                # the chat's KNN pool (settings.max_retrieval_docs)
JUDGE_MODEL = "gemini-2.5-flash-lite"
LIVE_CHECK = 5           # problems per god compared with the live search

# Prices (Vertex, Nov 2026) at ₹88/$.
RS_PER_1K_EMBED_CHARS = 0.000025 * 88
RS_PER_M_IN, RS_PER_M_OUT = 0.10 * 88, 0.40 * 88
PLANNED_TEXTS, PLANNED_CHARS = 1500, 500         # dry run: ~752 verses x ~2 arms' worth
PLANNED_JUDGE_IN, PLANNED_JUDGE_OUT = 1500, 40   # tokens per judge call


# ── grouping ──────────────────────────────────────────────────────────────────

def _words(u: dict) -> int:
    return len(u["meaning"].split())


def group_units(units: list[dict], size: int, cap_words: int = CAP_WORDS) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for u in sorted(units, key=lambda u: (u["chapter"], u["verse"])):
        g = groups[-1] if groups else None
        if (g and len(g) < size
                and (u["chapter"], u["speaker"], u["kind"]) == (g[-1]["chapter"], g[-1]["speaker"], g[-1]["kind"])
                and u["verse"] == g[-1]["verse"] + 1
                and sum(map(_words, g)) + _words(u) <= cap_words):
            g.append(u)
        else:
            groups.append([u])
    return groups


def merge(group: list[dict]) -> dict:
    p = {k: v for k, v in group[0].items() if k != "vec"}
    return {**p, "id": "+".join(u["id"] for u in group), "verses": [u["id"] for u in group],
            "text": "\n\n".join(u["text"] for u in group),
            "embed": "\n".join(u["embed"] for u in group),
            "meaning": " / ".join(u["meaning"] for u in group)}


# ── the chat's search, in memory ──────────────────────────────────────────────

def _distance(q: list[float], v: list[float]) -> float:
    return 1 - sum(a * b for a, b in zip(q, v)) / (math.hypot(*q) * math.hypot(*v))


def local_search(qvec: list[float], passages: list[dict], pool: int = POOL,
                 top_k: int = POOL) -> list[tuple[dict, float]]:
    from app.services.retrieval import _dedup_by_text, _prefer_teaching  # noqa: PLC0415

    dist = {p["id"]: _distance(qvec, p["vec"]) for p in passages}
    ranked = sorted(passages, key=lambda p: dist[p["id"]])[:pool]
    by_id = {p["id"]: p for p in ranked}
    # The chat's own re-order and dedup; they read only .text and .metadata["kind"].
    chunks = [SimpleNamespace(chunk_id=p["id"], text=p["text"], metadata={"kind": p.get("kind")}) for p in ranked]
    return [(by_id[c.chunk_id], round(dist[c.chunk_id], 4)) for c in _dedup_by_text(_prefer_teaching(chunks), top_k)]


def distinct_verses(rows: list[dict], k: int) -> int:
    return len({v for r in rows for vs in r["verses"][:k] for v in vs})


# Control: grouped top 3s carry 2-3x the verses, so a better fit could just be "more
# verses shown". A=B2 / A=B3 give A as many single verses as that grouped top 3 holds.
CONTROL_ARMS = ("A=B2", "B2", "A=B3", "B3")


def matched_count(row: dict, k: int = 3) -> int:
    return sum(len(v) for v in row["verses"][:k])


def control_sets(god: str, i: int, a: dict, b2: dict, b3: dict, meaning: dict) -> list[tuple[str, list[str]]]:
    sets = {"A=B2": [meaning[x] for x in a["ids"][:matched_count(b2)]], "B2": b2["top3"],
            "A=B3": [meaning[x] for x in a["ids"][:matched_count(b3)]], "B3": b3["top3"]}
    return [(arm, sets[arm]) for arm in random.Random(f"ctl:{god}:{i}").sample(CONTROL_ARMS, len(CONTROL_ARMS))]


# ── the blind judge ───────────────────────────────────────────────────────────

def blind_order(god: str, i: int) -> list[str]:
    return random.Random(f"{god}:{i}").sample(ARMS, len(ARMS))


def judge_prompt(god_name: str, msg: str, sets: list[tuple[str, list[str]]]) -> str:
    labels = [label for label, _ in sets]
    body = "\n\n".join(f"Set {label}:\n" + "\n".join(f"{n}. {t}" for n, t in enumerate(texts, 1))
                       for label, texts in sets)
    answer = ", ".join(f'"{label}": <1-5>' for label in labels)
    return (f'A devotee says to {god_name}: "{msg}"\n\n'
            f"{god_name} will answer with one verse from scripture. Below are {len(sets)} sets of candidate "
            'passages. A passage can hold more than one verse; " / " separates verses. For each set, find the '
            "single verse that best fits what this devotee needs to hear, and score the set by that verse:\n"
            "5 = speaks directly to this person's problem\n4 = clearly helps with it\n"
            "3 = general wisdom that fits only loosely\n2 = barely related\n"
            "1 = does not fit (or is narration, battle or praise with no message for them)\n"
            "Judge only the best verse. Do not score a set higher because it has more verses.\n\n"
            f"{body}\n\nReply with JSON only: {{{answer}}}")


def parse_scores(text: str, labels: list[str]) -> dict[str, int] | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    if not isinstance(d, dict) or not all(type(d.get(lb)) is int and 1 <= d[lb] <= 5 for lb in labels):
        return None
    return {lb: d[lb] for lb in labels}


# ── reading the books ─────────────────────────────────────────────────────────

def unit_from_doc(d: dict) -> dict:
    """One verse, with the text the chat shows, the text its ingest embedded, and its meaning."""
    meta, text = d["metadata"], d["text"]
    if text.startswith("VERSE "):     # Devi Gita KB block (scripts/ingest_ambe_devi_gita.py)
        fields = dict(re.findall(r"^([A-Z][A-Z-]+): (.*)$", text, re.M))
        dev = [s.strip()[2:].strip() for s in text.splitlines() if s.strip().startswith("> ")]
        meaning = fields.get("MEANING", "").strip()
        embed = "\n".join(([meaning] if meaning else []) + dev)
        meaning = meaning or fields.get("IAST", "")   # no gloss: the transliteration
    else:                             # ingest_units: original / hi / en
        lines = text.split("\n")
        hi, meaning = lines[-2], lines[-1]
        embed = f"{meta['title']} {meta['chapter']}.{meta['verse']}: {hi}\n{meaning}"
    return {"id": d["chunk_id"], "chapter": int(meta["chapter"]), "verse": int(meta["verse"]),
            "speaker": meta.get("speaker"), "kind": d.get("kind"), "text": text, "embed": embed,
            "meaning": meaning, "vec": list(d["embedding"])}


async def load_book(db, god: str) -> list[dict]:
    from google.cloud.firestore_v1.base_query import FieldFilter  # noqa: PLC0415

    m = (await db.collection("deity_mappings").document(god).get()).to_dict()
    q = (db.collection("chunks").where(filter=FieldFilter("metadata.god", "==", m["corpus_god"]))
         .where(filter=FieldFilter("metadata.book", "==", m["allowed_books"][0])))
    return [unit_from_doc(d.to_dict()) async for d in q.stream()]


# ── the run ───────────────────────────────────────────────────────────────────

async def _judge(client, prompt: str, labels: list[str], usage: dict) -> dict | None:
    from google.genai import types  # noqa: PLC0415

    for attempt in range(3):
        try:
            resp = await client.aio.models.generate_content(
                model=JUDGE_MODEL, contents=prompt,
                config=types.GenerateContentConfig(temperature=0, max_output_tokens=60,
                                                   response_mime_type="application/json"))
            u = resp.usage_metadata
            usage["in"] += u.prompt_token_count or 0
            usage["out"] += u.candidates_token_count or 0
            scores = parse_scores(resp.text, labels)
            if scores:
                return scores
        except Exception as exc:  # noqa: BLE001 — 429 under shared quota
            print(f"  judge retry: {str(exc)[:80]}", file=sys.stderr)
        await asyncio.sleep(2 * (attempt + 1))
    return None


async def judge_all(jobs: list[tuple], labels: list[str], budget_rs: float) -> tuple[list, float]:
    """jobs: (god, i, arm order, prompt). Stops before any call if the estimate is over budget."""
    from google import genai  # noqa: PLC0415

    from app.config import get_settings  # noqa: PLC0415
    from app.services.embedding import _estimate_tokens  # noqa: PLC0415

    est = sum(_estimate_tokens(p) * RS_PER_M_IN + PLANNED_JUDGE_OUT * RS_PER_M_OUT for *_, p in jobs) / 1e6
    print(f"{len(jobs)} judge calls, up to ₹{est:.2f} (token estimate is high for Hindi script)")
    if est > budget_rs:
        raise SystemExit(f"over budget: ₹{est:.2f} > ₹{budget_rs:.2f}")
    client = genai.Client(vertexai=True, project=get_settings().google_cloud_project, location="global")
    usage, gate = {"in": 0, "out": 0}, asyncio.Semaphore(4)

    async def one(job):
        async with gate:
            return await _judge(client, job[3], labels, usage)

    verdicts = await asyncio.gather(*(one(j) for j in jobs))
    paid = (usage["in"] * RS_PER_M_IN + usage["out"] * RS_PER_M_OUT) / 1e6
    print(f"judge: {sum(v is None for v in verdicts)} unparsed; ₹{paid:.2f}")
    return verdicts, paid


def _env() -> None:
    from dotenv import load_dotenv  # noqa: PLC0415
    load_dotenv(Path.cwd() / ".env", override=False)


async def run(args) -> dict:
    _env()
    from app.dependencies import get_embedding_service, get_firestore_client, get_retrieval_service  # noqa: PLC0415
    from app.services.embedding import _estimate_tokens  # noqa: PLC0415

    db, emb = get_firestore_client(), get_embedding_service()
    books = {god: await load_book(db, god) for god in GODS}
    arms = {god: {arm: [merge(g) for g in group_units(units, SIZES[arm])] for arm in ARMS}
            for god, units in books.items()}
    passages = [p for g in arms.values() for ps in g.values() for p in ps]
    queries = [msg for _, msg in PROBLEMS]

    embed_rs = sum(len(t) for t in [p["embed"] for p in passages] + queries) / 1000 * RS_PER_1K_EMBED_CHARS
    print(f"{len(passages)} passages to embed ({', '.join(f'{g} ' + '/'.join(str(len(a[x])) for x in ARMS) for g, a in arms.items())}); ₹{embed_rs:.2f}")
    if embed_rs > args.max_rs:
        raise SystemExit("embedding alone is over budget")
    for p, vec in zip(passages, await emb.embed_batch([p["embed"] for p in passages])):
        p["vec"] = vec
    qvecs = await emb.embed_batch(queries)

    # Check 1: A's rebuilt vectors against the stored ones (same recipe, same model).
    fidelity = {god: statistics.mean(1 - _distance(u["vec"], p["vec"]) for u, p in zip(
        sorted(books[god], key=lambda u: (u["chapter"], u["verse"])), arms[god]["A"])) for god in GODS}
    # Check 2: the in-memory search on stored vectors against the live search.
    svc, live = get_retrieval_service(), {}
    for god in GODS:
        same = 0
        for msg, q in zip(queries[:LIVE_CHECK], qvecs):
            got = [c.chunk_id for c in await svc.retrieve(msg, top_k=5, god=god)]
            same += got == [p["id"] for p, _ in local_search(q, books[god], top_k=5)]
        live[god] = f"{same}/{LIVE_CHECK}"
    print(f"checks: rebuilt-vs-stored cosine {fidelity}; in-memory top 5 == live top 5: {live}")

    rows = {god: {arm: [] for arm in ARMS} for god in GODS}
    for god in GODS:
        for arm in ARMS:
            for q in qvecs:
                hits = local_search(q, arms[god][arm])
                rows[god][arm].append({
                    "ids": [p["id"] for p, _ in hits], "distances": [d for _, d in hits],
                    "verses": [p["verses"] for p, _ in hits],
                    "top3": [p["meaning"] for p, _ in hits[:3]],
                    "tokens_top3": sum(_estimate_tokens(p["text"]) for p, _ in hits[:3]),
                })

    jobs = []   # (god, i, order, prompt)
    for god, name in GODS.items():
        for i, (_, msg) in enumerate(PROBLEMS):
            order = blind_order(god, i)
            sets = [(label, rows[god][arm][i]["top3"]) for label, arm in zip("XYZ", order)]
            jobs.append((god, i, order, judge_prompt(name, msg, sets)))
    verdicts, judge_paid = await judge_all(jobs, list("XYZ"), args.max_rs - embed_rs)
    for (god, i, order, _), v in zip(jobs, verdicts):
        for label, arm in zip("XYZ", order):
            rows[god][arm][i]["fit"] = v[label] if v else None
            rows[god][arm][i]["label"] = label
    paid = embed_rs + judge_paid
    print(f"spent about ₹{paid:.2f}")

    if args.spot:
        pick = random.Random("r-m38-spot").sample(jobs, 20)
        args.spot.write_text("\n\n---\n\n".join(f"## {n}. {GODS[g]} · problem {i}\n\n{p}"
                                                 for n, (g, i, _, p) in enumerate(pick, 1)))
    return {"checks": {"fidelity": fidelity, "live_top5": live}, "spent_rs": round(paid, 2), "rows": rows,
            "problems": PROBLEMS}


async def run_control(args) -> dict:
    """Judge A=B2, B2, A=B3, B3 on the saved results of a full run; no new embeddings."""
    _env()
    from app.dependencies import get_firestore_client  # noqa: PLC0415

    raw = json.loads(args.control.read_text())
    db = get_firestore_client()
    meaning = {u["id"]: u["meaning"] for god in GODS for u in await load_book(db, god)}
    jobs = []
    for god, name in GODS.items():
        r = raw["rows"][god]
        for i, (_, msg) in enumerate(PROBLEMS):
            sets = control_sets(god, i, r["A"][i], r["B2"][i], r["B3"][i], meaning)
            jobs.append((god, i, [arm for arm, _ in sets],
                         judge_prompt(name, msg, [(lb, t) for lb, (_, t) in zip("WXYZ", sets)])))
    verdicts, paid = await judge_all(jobs, list("WXYZ"), args.max_rs)
    fits = {god: {arm: [None] * len(PROBLEMS) for arm in CONTROL_ARMS} for god in GODS}
    for (god, i, order, _), v in zip(jobs, verdicts):
        for label, arm in zip("WXYZ", order):
            fits[god][arm][i] = v[label] if v else None
    raw["control"] = {"fits": fits, "spent_rs": round(paid, 2)}
    return raw


def summarize_control(fits: dict) -> list[str]:
    out = ["god       arm    fit mean  fit>=4   vs its pair: A wins / ties / grouped wins"]
    for god, by_arm in fits.items():
        for a, b in (("A=B2", "B2"), ("A=B3", "B3")):
            pairs = [(x, y) for x, y in zip(by_arm[a], by_arm[b]) if x and y]
            for arm in (a, b):
                f = [x for x in by_arm[arm] if x]
                out.append(f"{god:<9} {arm:<5} {statistics.mean(f):>9.2f}  {sum(x >= 4 for x in f):>6}"
                           + (f"   {sum(x > y for x, y in pairs)} / {sum(x == y for x, y in pairs)} / "
                              f"{sum(x < y for x, y in pairs)}" if arm == a else ""))
    return out


def summarize(rows: dict) -> list[str]:
    out = ["god       arm  verses/p top3  distinct p3  verses top3  hub top5  best p50  tokens top3 p50  "
           "fit mean  fit>=4  sole best"]
    for god, by_arm in rows.items():
        wins = dict.fromkeys(by_arm, 0)
        for i in range(len(by_arm["A"])):
            fits = {arm: by_arm[arm][i].get("fit") for arm in by_arm}
            if None not in fits.values() and list(fits.values()).count(max(fits.values())) == 1:
                wins[max(fits, key=fits.get)] += 1
        for arm, rs in by_arm.items():
            s, fit = god_summary(rs), [r["fit"] for r in rs if r.get("fit")]
            vpp = statistics.mean(len(v) for r in rs for v in r["verses"][:3])
            out.append(f"{god:<9} {arm:<4} {vpp:>13.2f}  "
                       f"{s['distinct_top3']:>11}  {distinct_verses(rs, 3):>11}  {s['hub_top5'][1]:>8}  "
                       f"{s['best_p50']:>8.3f}  {statistics.median(r['tokens_top3'] for r in rs):>15}  "
                       f"{statistics.mean(fit) if fit else 0:>8.2f}  {sum(f >= 4 for f in fit):>6}  {wins[arm]:>9}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=Path("verse_grouping.json"), help="raw results + blind key")
    ap.add_argument("--spot", type=Path, help="write 20 blind sets for a by-hand check")
    ap.add_argument("--max-rs", type=float, default=10.0, help="stop before paid calls above this")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and cost; no network")
    ap.add_argument("--control", type=Path, help="a full run's --out: judge the same-verse-count control on it")
    args = ap.parse_args(argv)
    if args.control and not args.dry_run:
        res = asyncio.run(run_control(args))
        args.out.write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print("\n".join(summarize_control(res["control"]["fits"])))
        print(f"raw results + control → {args.out}")
        return 0

    calls = len(PROBLEMS) * len(GODS)
    cost = (PLANNED_TEXTS * PLANNED_CHARS / 1000 * RS_PER_1K_EMBED_CHARS
            + calls * (PLANNED_JUDGE_IN * RS_PER_M_IN + PLANNED_JUDGE_OUT * RS_PER_M_OUT) / 1e6)
    print(f"{len(PROBLEMS)} problems x {len(GODS)} gods x {len(ARMS)} arms, in memory; "
          f"~{PLANNED_TEXTS} passages to embed, {calls} judge calls; planned cost ₹{cost:.2f} (cap ₹{args.max_rs:g})")
    if args.dry_run:
        return 0
    res = asyncio.run(run(args))
    args.out.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print("\n".join(summarize(res["rows"])))
    print(f"raw results + blind key → {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
