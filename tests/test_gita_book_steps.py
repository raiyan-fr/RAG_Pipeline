"""[R-H22] Kind tags and the old-vs-new book check for Krishna's "gita v2", as done for Ambe Maa.

Why: after translation (tests/test_translate_gita.py) the R-H48 pipeline tags each verse's kind
(scripts/tag_verse_kinds.py), so verses that should never answer a personal problem rank after
the teachings, then compares the old book with the new through the real search
(scripts/book_ab.py). Both scripts only knew the Devi Gita.

Contract:
- tag_verse_kinds.kind_prompt(batch): for "gita v2" verses it names the Bhagavad Gita and
  Krishna, never the Devi or the Goddess, and still lists every kind; the Gita's own kinds
  cover his cosmic form and glories (hymn), the posture and breath of meditation
  (yoga_technique), the demonic nature and hells (warning), and the call to fight this battle
  (narrative). Units without a book (or "devi gita v2") get today's Devi Gita prompt.
- book_ab.main(["--book", "gita v2", "--dry-run"]): no network; compares "gita" with
  "gita v2" for krishna; at most ₹5. Without --book it is today's Devi Gita run.
- book_ab.verse_ref reads "gita v2:<chapter>:<verse>" ids.
"""
from __future__ import annotations

import socket

import pytest


@pytest.fixture
def tk():
    from scripts import tag_verse_kinds
    return tag_verse_kinds


@pytest.fixture
def ab():
    from scripts import book_ab
    return book_ab


def _gita(ch, v, en="Do your duty, not for the fruit."):
    return {"book": "gita v2", "chapter": str(ch), "verse": str(v), "en": en}


# ── kinds ─────────────────────────────────────────────────────────────────────

def test_gita_kind_prompt_names_krishna_not_the_devi(tk):
    p = tk.kind_prompt([_gita(2, 47), _gita(11, 12, en="If a thousand suns rose at once in the sky...")])
    assert "Bhagavad Gita" in p and "Krishna" in p
    assert "Devi" not in p and "Goddess" not in p
    assert "2.47" in p and "11.12" in p and "thousand suns" in p
    for kind in tk.KINDS:
        assert kind in p


def test_gita_kinds_cover_the_gitas_own_non_teachings(tk):
    p = tk.kind_prompt([_gita(2, 47)]).lower()
    for words in ("cosmic form", "breath", "demonic", "fight"):
        assert words in p, words


def test_devi_gita_kind_prompt_is_unchanged(tk):
    p = tk.kind_prompt([{"chapter": "1", "verse": "56", "en": "Do not fear."}])
    assert "Devi Gita" in p and "Goddess" in p and "Krishna" not in p


# ── old vs new book ───────────────────────────────────────────────────────────

def test_verse_ref_reads_gita_v2_ids(ab):
    assert ab.verse_ref("gita v2:2:47", {}) == "2.47"


def test_gita_book_ab_dry_run(ab, monkeypatch, capsys):
    def _no_network(*a, **k):
        raise AssertionError("dry run must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    assert ab.main(["--book", "gita v2", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "'gita' vs 'gita v2'" in out and "krishna" in out
    assert 0 < float(out.split("₹")[1].split()[0]) <= 5


def test_book_ab_default_is_still_the_devi_gita(ab, monkeypatch, capsys):
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    assert ab.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "'devi gita' vs 'devi gita v2'" in out and "ambe_maa" in out
