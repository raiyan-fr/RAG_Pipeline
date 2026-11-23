"""[R-C68] Cautions on every searched verse, so "the soul never dies" stops reaching sad people.

Why: tags describe genre, not who a verse is safe for. Gita 2.20 was the top hit for 6 of 80
test problems (worthless, grief, lonely, ill), and Krishna quoted it right after a confirmed
crisis (audit F2). Caste and gender verses (Gita 9.32, 18.44; Shiva Gita 11.42) sit tagged
"teaching" (F8). Kali's verses already carry hand-made `cautions`, and
deity_mappings/{god}.demote_cautions ranks any cautioned verse after every other one (owner,
21 Nov: "add, but retrieval will have very low priority for them"). So the rest is data: the
same tags on the Gita, Devi Gita and Shiva Gita, then the same switch per god.

Contract (scripts/tag_verse_kinds.py --cautions):
- CAUTIONS: guide G3's eight tags plus Kali's two (wealth, planets).
- caution_prompt(batch): every verse's reference and English meaning, every tag, and that most
  verses get none.
- parse_cautions(text, refs): {ref: sorted tags} only when every ref comes back once with a list
  of known tags ([] allowed); anything else None, so the batch is retried.
- apply_cautions(units, cautions): sets "cautions" on the units it has an answer for; others
  unchanged; the input is not modified.
- untagged_must(units): the G3 must-flag verses of these books that came back with no caution
  (printed for the person who reviews every flagged verse).
- push_cautions(db, units, backup): field-only `metadata.cautions` on each stored verse's chunk
  (`book:chapter:verse`); backup(old values) runs before any write; held-back verses skipped.
- main(["--cautions", "--dry-run", ...]): no network; prints the verse count and ₹ (at most ₹3).

[R-C68] F8's related bug: retrieval._KIND_RANK knew 4 kinds, so a hell or ritual verse ranked
like a hymn. Every kind the tagger gives now ranks after hymn.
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


def _u(ch, v, en="Do not fear, I am with you.", book="gita v2", **kw):
    return {"book": book, "chapter": str(ch), "verse": str(v), "en": en, "kind": "teaching", **kw}


def test_cautions_are_g3_plus_kalis():
    from scripts import tag_verse_kinds as tk
    assert set(tk.CAUTIONS) == {"death", "violence", "caste", "gender", "disease_cure", "infertility",
                                "enemies", "sin_hell", "wealth", "planets"}


def test_caution_prompt_has_every_verse_and_tag(tk):
    batch = [_u(2, 20, en="The soul is never born and never dies."), _u(2, 47, en="Your right is to action alone.")]
    p = tk.caution_prompt(batch)
    assert "2.20" in p and "2.47" in p and "never dies" in p and "Bhagavad Gita" in p
    for tag in tk.CAUTIONS:
        assert tag in p
    assert "[]" in p                 # most verses get no caution


def test_parse_cautions(tk):
    raw = json.dumps({"verses": [{"ref": "2.20", "cautions": ["death"]},
                                 {"ref": "9.32", "cautions": ["gender", "caste", "caste"]},
                                 {"ref": "2.47", "cautions": []}]})
    want = {"2.20": ["death"], "9.32": ["caste", "gender"], "2.47": []}
    assert tk.parse_cautions(raw, ["2.20", "9.32", "2.47"]) == want
    assert tk.parse_cautions(f"```json\n{raw}\n```", ["2.20", "9.32", "2.47"]) == want


@pytest.mark.parametrize("raw", [
    "not json",
    json.dumps({"verses": [{"ref": "2.20", "cautions": ["death"]}]}),                              # one missing
    json.dumps({"verses": [{"ref": "2.20", "cautions": ["sad"]}, {"ref": "2.47", "cautions": []}]}),  # unknown tag
    json.dumps({"verses": [{"ref": "2.20", "cautions": "death"}, {"ref": "2.47", "cautions": []}]}),  # not a list
    json.dumps({"verses": [{"ref": "2.20", "cautions": []}, {"ref": "2.20", "cautions": []}]}),       # twice
])
def test_parse_cautions_rejects_bad_answers(tk, raw):
    assert tk.parse_cautions(raw, ["2.20", "2.47"]) is None


def test_apply_cautions_sets_only_answered_units(tk):
    units = [_u(2, 20), _u(2, 47), _u(3, 1)]
    out = tk.apply_cautions(units, {"2.20": ["death"], "2.47": []})
    assert [u.get("cautions") for u in out] == [["death"], [], None]
    assert "cautions" not in units[0]                     # input untouched


def test_untagged_must_lists_flag_verses_that_came_back_clean(tk):
    units = [_u(2, 20, cautions=[]), _u(2, 13, cautions=["death"]), _u(2, 47, cautions=[]),
             _u(3, 17, book="devi gita v2"), _u(11, 42, book="shiva gita", cautions=["caste"])]
    assert tk.untagged_must(units) == ["devi gita v2 3.17", "gita v2 2.20"]


class _Ref:
    def __init__(self, db, cid):
        self.db, self.id = db, cid

    async def update(self, data):
        self.db.log.append(("update", self.id, data))


class _Snap:
    def __init__(self, cid, data):
        self.id, self._data = cid, data

    def to_dict(self):
        return self._data


class _DB:
    def __init__(self, stored):
        self.stored, self.log = stored, []

    def collection(self, name):
        assert name == "chunks"
        return self

    def document(self, cid):
        return _Ref(self, cid)

    async def get_all(self, refs):
        for r in refs:
            yield _Snap(r.id, self.stored.get(r.id))


@pytest.mark.asyncio
async def test_push_backs_up_then_writes_only_the_field(tk):
    db = _DB({"gita v2:2:20": {"metadata": {"kind": "teaching"}}, "gita v2:2:47": {"metadata": {"cautions": ["x"]}}})
    units = [_u(2, 20, cautions=["death"]), _u(2, 47, cautions=[]), _u(8, 70, never_quote=True, cautions=["death"])]
    backed = []
    n = await tk.push_cautions(db, units, backup=lambda old: (backed.append(old), db.log.append(("backup",))))
    assert n == 2
    assert backed == [{"gita v2:2:20": None, "gita v2:2:47": ["x"]}]
    assert db.log[0] == ("backup",)
    assert db.log[1:] == [("update", "gita v2:2:20", {"metadata.cautions": ["death"]}),
                          ("update", "gita v2:2:47", {"metadata.cautions": []})]


@pytest.mark.asyncio
async def test_push_skips_units_never_tagged(tk):
    db = _DB({})
    assert await tk.push_cautions(db, [_u(2, 20)], backup=lambda old: None) == 0
    assert db.log == []


def test_dry_run_is_free_and_cheap(tk, tmp_path, monkeypatch, capsys):
    def no_network(*a, **k):
        raise AssertionError("network used in a dry run")
    monkeypatch.setattr(socket, "create_connection", no_network)
    f = tmp_path / "units.jsonl"
    f.write_text("".join(json.dumps(_u(2, v)) + "\n" for v in range(1, 73)))
    assert tk.main(["--cautions", "--dry-run", "--units", str(f)]) == 0
    out = capsys.readouterr().out
    assert "72 verses" in out and "cautions" in out
    assert float(out.split("₹")[1].split()[0]) <= 3


@pytest.mark.parametrize("kind", ["warning", "ritual", "narrative", "transmission", "place_list", "yoga_technique"])
def test_every_non_teaching_kind_ranks_after_hymn(kind):
    assert retrieval._KIND_RANK.get(kind, 1) > retrieval._KIND_RANK["hymn"] > retrieval._KIND_RANK["teaching"]
