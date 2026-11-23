"""[R-H77] scripts/book_hubs.py: each god's hub list, learned from real first messages.

Why: a hub is a passage that lands in most people's top 5 whatever their problem (Shiva Gita
6.48: 41 of 80 test problems). The list is learned from about 300 real first messages, never
from book_ab's 80 problems, so book_ab can still grade it on problems it never saw.

Contract:
- pick_reference(chats, accounts, n): each real chat's first user message of 4+ words
  (openers like "__return_open__" and "hi" skipped), newest first, no repeats, at most n.
  A chat with no god (panel preview, QA) or from a test account (R-H72) is left out.
- hub_shares(top5s, share): passages in MORE than `share` of the top-5 lists, biggest first.
- write_hubs(ref, rec, hubs, hyde, backup): backup of the whole doc first, then hub_ids (and
  verse_hyde when one was chosen) merged onto the doc; nothing else changes.
- The script never reads book_ab's problems. main(["--god", "shiva", "--dry-run"]) needs no
  network and prints the ₹.
"""
from __future__ import annotations

import inspect
import socket
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from scripts import book_hubs


def _t(day: int) -> datetime:
    return datetime(2026, 11, day, tzinfo=timezone.utc)


def _chat(uid, god, *msgs):
    return {"uid": uid, "god": god, "msgs": list(msgs)}


ACCOUNTS = ({"owner-uid"}, ("qa-", "eval17-"))


def test_pick_reference_takes_each_real_chats_first_problem_newest_first():
    chats = [
        _chat("u1", "shiva", (_t(1), "__return_open__"), (_t(1), "hi"), (_t(2), "mera mann kahin nahi lagta"),
              (_t(3), "aur ghar mein bhi jhagda hai")),
        _chat("u2", "krishna", (_t(5), "naukri chali gayi hai ab kya karun")),
        _chat("u3", "kali", (_t(4), "mujhe bahut darr lagta hai raat ko")),
    ]
    assert book_hubs.pick_reference(chats, ACCOUNTS, 10) == [
        "naukri chali gayi hai ab kya karun", "mujhe bahut darr lagta hai raat ko", "mera mann kahin nahi lagta"]
    assert book_hubs.pick_reference(chats, ACCOUNTS, 2) == [
        "naukri chali gayi hai ab kya karun", "mujhe bahut darr lagta hai raat ko"]


def test_pick_reference_leaves_out_tests_previews_and_repeats():
    msg = (_t(2), "mera mann kahin nahi lagta")
    chats = [
        _chat("owner-uid", "shiva", msg), _chat("qa-b3-1", "kali", (_t(3), "qa line with four words")),
        _chat("eval17-a", "shiva", (_t(3), "eval line with four words")), _chat("u9", None, (_t(3), "panel preview four words")),
        _chat("u1", "shiva", msg), _chat("u2", "krishna", msg),
    ]
    assert book_hubs.pick_reference(chats, ACCOUNTS, 10) == ["mera mann kahin nahi lagta"]


def test_hub_shares_keeps_only_passages_over_the_share():
    top5s = [["a", "b"]] * 3 + [["a", "c"]] * 3 + [["b", "x"]] * 2 + [["b"]] * 2
    # b 7/10, a 6/10, c 3/10, x 2/10 (= the share, not over it)
    assert book_hubs.hub_shares(top5s, 0.2) == [("b", 0.7), ("a", 0.6), ("c", 0.3)]
    assert book_hubs.hub_shares([], 0.2) == []


@pytest.mark.asyncio
async def test_write_hubs_backs_up_first_then_merges_only_its_fields():
    calls = []
    ref = MagicMock()
    ref.set = AsyncMock(side_effect=lambda data, merge: calls.append(("set", data, merge)))
    rec = {"corpus_god": "shiva", "verse_books": ["shiva gita"]}
    await book_hubs.write_hubs(ref, rec, ["shiva gita:6:48"], None, backup=lambda r: calls.append(("backup", r)))
    assert calls[0] == ("backup", rec)
    _, data, merge = calls[1]
    assert merge is True and data["hub_ids"] == ["shiva gita:6:48"]
    assert set(data) == {"hub_ids", "updated_at"}

    calls.clear()
    await book_hubs.write_hubs(ref, rec, ["x"], False, backup=lambda r: calls.append(("backup", r)))
    assert calls[1][1]["verse_hyde"] is False


def test_never_reads_book_abs_problems():
    assert "PROBLEMS" not in inspect.getsource(book_hubs)


def test_dry_run_needs_no_network(monkeypatch, capsys):
    def _no_net(*a, **k):
        raise AssertionError("network")
    monkeypatch.setattr(socket, "create_connection", _no_net)
    assert book_hubs.main(["--god", "shiva", "--dry-run"]) == 0
    assert "₹" in capsys.readouterr().out
