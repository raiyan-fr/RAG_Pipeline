"""Devotee name + short facts (devotee_profile) and the name pacing in llm."""
from app.services import devotee_profile as dp
from app.services.llm import _facts_block, _name_note


def test_clean_name_skips_server_placeholders():
    assert dp.clean_name("Vansh Kathpalia") == "Vansh"
    assert dp.clean_name("राधा") == "राधा"
    for junk in ("User 4321", "New User", "User", "devotee", "vansh.k", "vansh_99", "", None):
        assert dp.clean_name(junk) == ""


def test_display_name_preferred_wins():
    assert dp.display_name({"registered_name": "Rajesh"}) == "Rajesh"
    assert dp.display_name({"registered_name": "Rajesh", "preferred_name": "Raju"}, "Rajesh") == "Raju"
    assert dp.display_name({}, "User 1234") == ""


def test_merge_facts_dedupes_and_replaces_single_kinds():
    f = dp.merge_facts([], [{"kind": "mother", "value": "Sunita"},
                            {"kind": "friend", "value": "Amit"}], "krishna", "2026-10-03")
    f = dp.merge_facts(f, [{"kind": "friend", "value": "amit"},          # dup
                           {"kind": "friend", "value": "Neha"},          # accumulates
                           {"kind": "mother", "value": "Sunita Devi"}],  # replaces
                       "krishna", "2026-10-04")
    assert [(x["kind"], x["value"]) for x in f] == [
        ("friend", "Amit"), ("friend", "Neha"), ("mother", "Sunita Devi")]
    other = dp.merge_facts(f, [{"kind": "mother", "value": "X"}], "shiva", "2026-10-04")
    other = dp.merge_facts(other, [{"kind": "friend", "value": "Neha"}], "shiva", "2026-10-05")
    seen = dp.facts_for_god({"facts": other}, "kali")                  # a god never told anything
    assert [(x["kind"], x["value"]) for x in seen] == [
        ("friend", "Amit"), ("mother", "X"), ("friend", "Neha")]         # all gods' facts, newest mother, no dup


def test_parse_facts_drops_bad_rows():
    name, facts = dp.parse_facts(
        '```json\n{"preferred_name": "Raju", "facts": [{"kind": "dream_job", "value": "pilot"},'
        '{"kind": "mood", "value": "sad"}, {"kind": "employer", "value": "a very long company name here"}]}\n```'
    )
    assert name == "Raju" and facts == [{"kind": "dream_job", "value": "pilot"}]
    assert dp.parse_facts("not json") == ("", [])


def r(text: str) -> dict:
    return {"role": "assistant", "content": text}


def test_name_pacing_once_in_four_replies():
    assert "Use it ONCE" in _name_note("Vansh", [], "i am sad")
    assert "Do NOT use it" in _name_note("Vansh", [r("Vansh, tell me."), r("ok"), r("ok")], "hmm")
    assert "Use it ONCE" in _name_note("Vansh", [r("Vansh, tell me."), r("a"), r("b"), r("c")], "hmm")
    assert "just told you" in _name_note("Vansh", [], "call me Raju")
    assert _name_note("", [], "i am sad") == ""
    assert "mother: Sunita" in _facts_block([{"kind": "mother", "value": "Sunita"}])
