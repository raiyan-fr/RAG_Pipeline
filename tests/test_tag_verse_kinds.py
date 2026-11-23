"""[R-H48] Tag each verse-level passage with its kind, so verses that should never answer a
personal problem rank after the teachings.

Why: on 80 problems the new Devi Gita book ("devi gita v2") gave far more strong matches than
the old one (11 vs 2) but also more misses (13 vs 5): for money and practical problems the
search picked ritual steps, "keep this teaching secret" rules and verses about hells by
literal word match. The chat already moves non-teaching kinds behind teachings among the 20
candidates (retrieval._KIND_RANK; untagged = today's place), so a better kind is enough.

Contract (scripts/tag_verse_kinds.py):
- KINDS: teaching plus the kinds that never answer a problem; every non-teaching kind ranks
  after teaching in retrieval._KIND_RANK (an unknown kind ranks like a hymn).
- kind_prompt(batch): every verse's reference and English meaning, and every kind.
- parse_kinds(text, refs): {ref: kind} only when every ref comes back once with a known kind.
- apply_kinds(units, kinds): sets "kind" on the units it has a kind for; others unchanged;
  the input is not modified.
- main(["--dry-run"]): no network; prints the verse count and a ₹ cost of at most ₹3.
"""
from __future__ import annotations

import json
import socket

import pytest

from app.services import retrieval


@pytest.fixture
def tk():
    from scripts import tag_verse_kinds
    return tag_verse_kinds


def _u(ch, v, en="Do not fear, I am with you.", kind="teaching"):
    return {"chapter": str(ch), "verse": str(v), "en": en, "kind": kind}


def test_every_other_kind_ranks_after_teaching(tk):
    assert "teaching" in tk.KINDS
    for kind in tk.KINDS:
        if kind != "teaching":
            assert retrieval._KIND_RANK.get(kind, 1) > retrieval._KIND_RANK["teaching"], kind


def test_kind_prompt_has_every_verse_and_kind(tk):
    batch = [_u(1, 56), _u(10, 34, en="Never tell this Gita to one who is not a disciple.")]
    p = tk.kind_prompt(batch)
    assert "1.56" in p and "10.34" in p and "Never tell this Gita" in p
    for kind in tk.KINDS:
        assert kind in p


@pytest.mark.parametrize("book", ["devi mahatmya v2", "devi mahatmya hymns"])
def test_devi_mahatmya_gets_its_own_kinds(tk, book):
    # [R-H51] Kali's book is the Devi Mahatmya, not the Devi Gita: her battle taunts
    # ("roar, fool, while I drink", 3.38) are story, and the merit of hearing the book
    # (ch. 12: "no poverty", "wealth and grain") must not rank as a teaching for a money problem.
    about, kinds = tk.ABOUT[book]
    assert set(kinds) == set(tk.KINDS)
    assert "taunt" in kinds["narrative"] and "hearing or reciting" in kinds["transmission"]
    p = tk.kind_prompt([{**_u(3, 38, en="Roar, roar for a moment, you fool."), "book": book}])
    assert "Devi Mahatmya" in p and "Devi Gita" not in p


def test_parse_kinds(tk):
    raw = json.dumps({"verses": [{"ref": "1.56", "kind": "teaching"}, {"ref": "10.34", "kind": "transmission"}]})
    assert tk.parse_kinds(raw, ["1.56", "10.34"]) == {"1.56": "teaching", "10.34": "transmission"}
    assert tk.parse_kinds(f"```json\n{raw}\n```", ["1.56", "10.34"]) == {"1.56": "teaching",
                                                                         "10.34": "transmission"}


@pytest.mark.parametrize("raw", [
    "not json",
    json.dumps({"verses": [{"ref": "1.56", "kind": "teaching"}]}),                          # one missing
    json.dumps({"verses": [{"ref": "1.56", "kind": "teaching"}, {"ref": "10.34", "kind": "secret"}]}),  # unknown
])
def test_parse_kinds_rejects_bad_answers(tk, raw):
    assert tk.parse_kinds(raw, ["1.56", "10.34"]) is None


def test_apply_kinds(tk):
    units = [_u(1, 56), _u(10, 34)]
    out = tk.apply_kinds(units, {"10.34": "transmission"})
    assert [u["kind"] for u in out] == ["teaching", "transmission"]
    assert units[1]["kind"] == "teaching"            # input left as it was


def test_dry_run_makes_no_network_call(tk, monkeypatch, capsys, tmp_path):
    # The real units file is translation data kept out of git (CI has no data/ file), so the
    # dry run reads a same-sized file built from the committed Devi Gita KB.
    from scripts.translate_verses import DEFAULT_KB, devi_gita_units

    units = tmp_path / "units.jsonl"
    units.write_text("".join(json.dumps({**u, "en": "Do not fear, I am with you."}) + "\n"
                             for u in devi_gita_units(DEFAULT_KB.read_text(encoding="utf-8"))), encoding="utf-8")

    def _no_network(*a, **k):
        raise AssertionError("dry run must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    assert tk.main(["--dry-run", "--units", str(units)]) == 0
    out = capsys.readouterr().out
    assert "verses" in out and "₹" in out
    assert 0 < float(out.split("₹")[1].split()[0]) <= 3
