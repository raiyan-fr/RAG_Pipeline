#!/usr/bin/env python3
"""[R-H77] Find a god's verse hubs: passages in most people's top 5, whatever their problem.

Runs the chat's own search (the god's verse books, its HyDE and cautions switches, no hubs
applied) over about 300 real first messages, and prints each passage's share of the top 5.
--write puts the passages over --share (default 20%) in deity_mappings/{god}.hub_ids, after a
GCS backup of the whole doc; retrieval then swaps a hub for a fresh passage inside the 0.03
band (R-H21's swap). Rollback = delete the field (or write the backup back).

The messages are learned from, never book_ab's 80 problems, so book_ab still grades the list
on problems it never saw. They are read in memory only and never written or printed. Test
accounts (R-H72) and chats with no god (panel previews, QA) are left out.

Usage (from rag-engine, ₹ first with --dry-run):
    venv/bin/python -m scripts.book_hubs --god shiva --dry-run
    venv/bin/python -m scripts.book_hubs --god shiva [--hyde off] [--write]
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone

from app.services import testers
from scripts.book_ab import CANDIDATES, merge_books, verse_ref
from scripts.verse_grouping import _env

PROJECT, RAG_DB = "harehare-d441a", "harehare-ai"
GCS = "gs://harehare-translation-backups-asia/r-h77-{day}/deity_mappings_{god}_before_hubs.json"
TOP_N, MIN_WORDS = 5, 4
RS_PER_SEARCH, RS_PER_HYDE = 0.001, 0.004


# ── the reference set ─────────────────────────────────────────────────────────

def pick_reference(chats: list[dict], accounts: testers.Accounts, n: int) -> list[str]:
    """Each real chat's first user message of MIN_WORDS+ words, newest first, no repeats.
    chats: [{"uid", "god", "msgs": [(ts, text), ...]}]."""
    firsts = []
    for c in chats:
        if not c.get("god") or testers.is_test(c.get("uid"), accounts):
            continue
        problems = sorted((ts, t.strip()) for ts, t in c["msgs"]
                          if not t.strip().startswith("__") and len(t.split()) >= MIN_WORDS)
        if problems:
            firsts.append(problems[0])
    return list(dict.fromkeys(t for _, t in sorted(firsts, reverse=True)))[:n]


async def load_chats(db) -> list[dict]:
    """Every chat's user messages, with its uid and god from the RAG chat doc.
    ponytail: RAG chat docs only, no server fallback; a chat without a god there is left out."""
    msgs: dict[str, list] = collections.defaultdict(list)
    async for m in db.collection_group("messages").stream():
        session = m.reference.parent.parent
        d = m.to_dict() or {}
        ts = d.get("timestamp")
        if session is None or session.parent.id != "chat_sessions" or d.get("role") != "user" or not ts:
            continue
        msgs[session.id].append((ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc), d.get("content") or ""))
    meta = {}
    async for snap in db.get_all([db.collection("chat_sessions").document(sid) for sid in msgs]):
        meta[snap.id] = snap.to_dict() or {}
    return [{"uid": meta.get(sid, {}).get("uid"), "god": meta.get(sid, {}).get("god"), "msgs": m}
            for sid, m in msgs.items()]


# ── the shares ────────────────────────────────────────────────────────────────

def hub_shares(top5s: list[list[str]], share: float) -> list[tuple[str, float]]:
    """Passages in MORE than `share` of the top-5 lists, biggest share first."""
    counts = collections.Counter(cid for top in top5s for cid in set(top))
    return [(cid, round(c / len(top5s), 3)) for cid, c in counts.most_common() if c / len(top5s) > share]


async def top5s(svc, god: str, books: list[str], hyde: bool | None, demote: bool,
                messages: list[str]) -> tuple[list[list[str]], dict]:
    """Each message's top 5 from the god's verse books, searched book by book (that path never
    reads hub_ids) and merged as the chat merges them."""
    out, refs = [], {}
    for msg in messages:
        found = []
        for book in books:
            for attempt in range(3):   # Vertex 429s under shared quota
                try:
                    stats: dict = {}
                    chunks = await svc.retrieve(msg, top_k=CANDIDATES, god=god, book=book, stats=stats,
                                                verse_hyde=hyde)
                    break
                except Exception as exc:  # noqa: BLE001
                    print(f"  retry: {str(exc)[:80]}", file=sys.stderr)
                    await asyncio.sleep(3 * (attempt + 1))
            else:
                raise RuntimeError("search kept failing")
            found.append(list(zip(stats.get("distances", []), chunks)))
        chunks = merge_books(found, demote)[0] if len(found) > 1 else [c for _, c in found[0]]
        out.append([c.chunk_id for c in chunks[:TOP_N]])
        refs.update({c.chunk_id: verse_ref(c.chunk_id, c.metadata) for c in chunks[:TOP_N]})
    return out, refs


# ── the write ─────────────────────────────────────────────────────────────────

def _backup(rec: dict, god: str) -> str:
    dest = GCS.format(day=date.today().strftime("%Y%m%d"), god=god)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(rec, f, ensure_ascii=False, indent=1, default=str)
    subprocess.run(["gsutil", "-q", "cp", f.name, dest], check=True)
    return dest


async def write_hubs(ref, rec: dict, hubs: list[str], hyde: bool | None, backup) -> None:
    """Backup of the whole doc first, then hub_ids (+ verse_hyde when chosen), merged."""
    backup(rec)
    data = {"hub_ids": hubs, "updated_at": datetime.now(timezone.utc).isoformat()}
    if hyde is not None:
        data["verse_hyde"] = hyde
    await ref.set(data, merge=True)


# ── entry point ───────────────────────────────────────────────────────────────

async def run(args) -> int:
    _env()
    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    from app.dependencies import get_retrieval_service  # noqa: PLC0415

    db = AsyncClient(project=PROJECT, database=RAG_DB)
    ref = db.collection("deity_mappings").document(args.god)
    rec = (await ref.get()).to_dict() or {}
    books = [b.lower().strip() for b in rec.get("verse_books") or [] if b]
    if not books:
        print(f"{args.god} has no verse_books: nothing to do", file=sys.stderr)
        return 1
    hyde = args.hyde if args.hyde is not None else rec.get("verse_hyde")
    messages = pick_reference(await load_chats(db), await testers.load(db), args.n)
    print(f"{args.god}: {len(messages)} real first messages; books {books}; "
          f"HyDE {'default (_HYDE_GODS)' if hyde is None else hyde}; cautions last {bool(rec.get('demote_cautions'))}")
    lists, refs = await top5s(get_retrieval_service(), args.god, books, hyde, bool(rec.get("demote_cautions")),
                              messages)
    for cid, s in hub_shares(lists, 0)[:15]:
        print(f"  {s:>6.1%}  {refs.get(cid) or '':<8} {cid}{'  HUB' if s > args.share else ''}")
    hubs = [cid for cid, _ in hub_shares(lists, args.share)]
    print(f"hubs over {args.share:.0%}: {len(hubs)}; now on the doc: {rec.get('hub_ids')}")
    print(f'for book_ab: --hubs "{",".join(hubs)}"')
    if not args.write:
        print("not written (--write to set hub_ids)")
        return 0
    await write_hubs(ref, rec, hubs, args.hyde, backup=lambda r: print("backup:", _backup(r, args.god)))
    print("WRITTEN", datetime.now(timezone.utc).isoformat())
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--god", required=True, help="deity_mappings doc id, e.g. shiva, krishna, ambe_maa")
    ap.add_argument("--n", type=int, default=300, help="real first messages to search with")
    ap.add_argument("--share", type=float, default=0.2, help="a hub is in more than this share of the top 5s")
    ap.add_argument("--hyde", choices=["on", "off"], help="override HyDE for the search (and write it with --write)")
    ap.add_argument("--write", action="store_true", help="GCS backup, then set hub_ids on the mapping doc")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and the ₹; no network")
    args = ap.parse_args(argv)
    args.hyde = None if args.hyde is None else args.hyde == "on"
    cost = args.n * (RS_PER_SEARCH + RS_PER_HYDE)
    print(f"{args.god}: up to {args.n} messages x each verse book; at most ₹{cost:.2f} per book "
          f"(₹{args.n * RS_PER_SEARCH:.2f} without HyDE){'; writes hub_ids' if args.write else ''}")
    if args.dry_run:
        return 0
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
