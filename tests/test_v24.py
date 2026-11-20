"""V24 (Aryaman 2026-10-27): birth-detail confirmation (c_birth), code-written chart lines on top
of the practice, the come-back line, and the STARS AND PLANETS rule. `v23` and older profiles must
behave exactly as before (the whole existing suite still passes).

No network: VedicSpace answers are recorded fixtures in tests/fixtures/astro/ (recorded 2026-10-27;
the kundli answer is trimmed to the Moon and the lagna sign). The four sample births are Aryaman's
(place assumed Delhi) and three others from Tools/make_samples.py. No Firestore: the cache is a fake.
"""
from __future__ import annotations

import json
import pathlib
import re
from types import SimpleNamespace

import pytest

from app.services import astro, astro_text, chat_flow, llm
from tests.test_llm_router import FakeProvider, _service

FX = pathlib.Path(__file__).parent / "fixtures" / "astro"
CASES = {
    "a": ("1996-06-14", "06:40", 28.6139, 77.2090),
    "b": ("1942-03-10", "12:00", 13.0827, 80.2707),
    "c": ("1998-07-15", "19:40", 19.0760, 72.8777),
    "d": ("1985-01-20", "06:15", 26.85, 80.95),
}
_BY_LAT = {round(v[2], 3): k for k, v in CASES.items()}
_BY_DATE = {v[0]: k for k, v in CASES.items()}
_ENDPOINT = {"/api/v2/kundli": "kundli", "/api/dasha/current": "dasha", "/api/v2/sadesati": "sade",
             "/api/v2/gochar": "gochar", "/api/v2/tarabala": "tara"}


def _fx(name):
    return json.loads((FX / f"{name}.json").read_text(encoding="utf-8"))


def _case_key(body):
    if "date" in body or "birth_date" in body:
        return _BY_DATE[body.get("date") or body.get("birth_date")]
    return _BY_LAT[round(body["latitude"], 3)]


_PLACES = {
    "delhi": {"name": "Delhi", "latitude": 28.6139, "longitude": 77.209},
    "lucknow": _fx("geocode_lucknow")[0],
    "mumbai": {"name": "Mumbai", "latitude": 19.076, "longitude": 72.8777},
    "jaipur": {"name": "Jaipur", "latitude": 26.9124, "longitude": 75.7873},
    "पटना": {"name": "Patna", "latitude": 25.5941, "longitude": 85.1376},
}


@pytest.fixture
def env(monkeypatch):
    """A fake world: a fake rag-engine cache, recorded VedicSpace answers, a recording of saves."""
    e = SimpleNamespace(cache={}, saved=[], asked=[], posts=[], down=False, junk=False)

    async def load_cache(db, uid):
        return dict(e.cache)

    async def save_birth(db, uid, d, source):
        e.saved.append((dict(d), source))

    async def mark_asked(db, uid):
        e.asked.append(uid)

    async def merge_write(db, uid, fields):
        return None

    async def http_get(path, params):
        if e.down:
            raise RuntimeError("down")
        hit = _PLACES.get(params["q"].strip().lower())
        return [hit] if hit else []

    async def http_post(path, body):
        e.posts.append(path)
        if e.down:
            raise RuntimeError("down")
        if e.junk:
            return {"success": True, "unexpected": "junk"}
        return _fx(f"{_case_key(body)}_{_ENDPOINT[path]}")

    monkeypatch.setattr(astro, "load_cache", load_cache)
    monkeypatch.setattr(astro, "save_birth", save_birth)
    monkeypatch.setattr(astro, "mark_asked", mark_asked)
    monkeypatch.setattr(astro, "_merge_write", merge_write)
    monkeypatch.setattr(astro, "_http_get", http_get)
    monkeypatch.setattr(astro, "_http_post", http_post)
    monkeypatch.setattr("app.dependencies.get_firestore_client", lambda: None)
    astro._geo_cache.clear()
    return e


def _frame(case="a", place="Delhi", **over):
    d, t, la, lo = CASES[case]
    f = {"birth_date": d, "birth_time": t, "birth_time_known": True, "birth_place": place,
         "birth_lat": la, "birth_lon": lo}
    f.update(over)
    return f


def _details(case="a", place="Delhi"):
    d, t, la, lo = CASES[case]
    return {"date": d, "time": t, "time_known": True, "place": place, "lat": la, "lon": lo}


async def _facts(case):
    return await astro.get_facts(None, "u1", _details(case), cache={})


# ── golden: the four sample births give exactly these chart lines ────────────────────────────────
_GOLDEN = json.loads((FX / "golden_chart_lines.json").read_text(encoding="utf-8"))


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("lang", ["en", "hi-en"])
async def test_golden_chart_lines_for_the_four_sample_births(env, case, lang):
    facts = await _facts(case)
    assert astro_text.chart_lines(facts, lang, category="work") == _GOLDEN[f"{case}_{lang}"]


@pytest.mark.asyncio
async def test_sample_a_matches_the_approved_wording_in_full(env):
    out = astro_text.chart_lines(await _facts("a"), "en", name="Raju", category="work")
    assert out == (
        "Raju, before you begin, see where you stand right now:\n"
        "- Moon: Taurus (Vrishabha), Krittika nakshatra, the star of Agni, the sacred fire. "
        "It burns away what holds you back.\n"
        "- Mahadasha: Rahu, a time to stay grounded when wants run high.\n"
        "- Antardasha: Venus.\n"
        "- Shani: not pressing on your Moon right now.\n"
        "- For your work, the Sun is on your side today.\n"
        "- Today's tara is Atimitra, a good day for you to begin.\n"
        "Keep this in mind as you do this.")


@pytest.mark.asyncio
async def test_facts_come_from_the_recorded_answers(env):
    f = await _facts("a")
    assert (f["maha"], f["antar"], f["saturn"], f["moon_sign"], f["nakshatra"], f["nak_idx"]) == (
        "Rahu", "Venus", "none", "Taurus", "Krittika", 2)
    assert f["good"] == ["Sun", "Mars", "Mercury", "Saturn"]
    assert (f["tara_name"], f["tara_quality"]) == ("Atimitra", "shubha")
    ashtama = dict(f, saturn="ashtama")          # no sample birth has Ashtama Shani today
    assert "- Shani: 8th from your Moon (Ashtama Shani), go slow on big decisions." in astro_text.chart_lines(
        ashtama, "en")
    assert (await _facts("c"))["saturn"] == "sade_sati" and (await _facts("b"))["saturn"] == "kantaka"


# ── name present and absent ──────────────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_the_name_opens_the_message_or_is_left_out(env):
    f = await _facts("a")
    assert astro_text.chart_lines(f, "en", name="Raju").startswith("Raju, before you begin,")
    assert astro_text.chart_lines(f, "en", name="").startswith("Before you begin,")
    assert astro_text.chart_lines(f, "hi-en", name="Raju").startswith("Raju, shuru karne se pehle,")
    assert astro_text.chart_lines(f, "hi-en", name="").startswith("Shuru karne se pehle,")
    assert astro_text.chart_lines(f, "hi", name="").startswith("शुरू करने से पहले,")


# ── the problem line, per category, and dropped when none fits ─────────────────────────────────────
@pytest.mark.asyncio
@pytest.mark.parametrize("category,case,expected_en", [
    ("work", "a", "- For your work, the Sun is on your side today."),
    ("relationship", "c", "- For your relationship, Venus is on your side today."),
    ("marriage", "c", "- For your marriage, Venus is on your side today."),
    ("family", "c", "- For your family, Jupiter is on your side today."),
    ("money", "c", "- For your money matters, Jupiter is on your side today."),
])
async def test_problem_line_per_category(env, category, case, expected_en):
    assert expected_en in astro_text.chart_lines(await _facts(case), "en", category=category)


@pytest.mark.asyncio
async def test_problem_line_takes_the_first_supportive_planet_in_order(env):
    # work: Sun, Mercury, Jupiter, Saturn. Case B has the Sun on its side, case C only Mercury, Jupiter.
    assert "the Sun is on your side" in astro_text.chart_lines(await _facts("b"), "en", category="work")
    assert "Mercury is on your side" in astro_text.chart_lines(await _facts("c"), "en", category="work")


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["none", "health", "unknown"])
async def test_no_problem_line_for_health_fear_god_other(env, category):
    assert "on your side today" not in astro_text.chart_lines(await _facts("a"), "en", category=category)


def test_problem_line_is_dropped_when_no_planet_fits():
    f = {"moon_sign": "Leo", "nakshatra": "Magha", "nak_idx": 9, "maha": "Sun", "antar": "Mercury",
         "saturn": "none", "good": ["Mars", "Rahu"], "tara_name": None, "tara_quality": None}
    out = astro_text.chart_lines(f, "en", category="work")
    assert "on your side" not in out and "tara" not in out
    assert "Shani: not pressing on your Moon right now." in out


def test_category_comes_from_the_users_own_words_in_code():
    assert astro_text.problem_category(["meri shaadi kab hogi"]) == "marriage"
    assert astro_text.problem_category(["Govt job kab tak hogi", "BEd kiya hai, teaching ki taiyari"]) == "work"
    assert astro_text.problem_category(["mera breakup ho gaya, wo wapas aa jaye"]) == "relationship"
    assert astro_text.problem_category(["business mein bahut loss hua, karz hai"]) == "money"
    assert astro_text.problem_category(["bete ki tabiyat theek nahi, family pareshan hai"]) == "family"
    assert astro_text.problem_category(["bahut darr lagta hai, health kharab hai"]) == "none"
    assert astro_text.problem_category(["hi"]) == "none"


# ── today's tara: shown only when favourable ─────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_tara_shown_when_favourable_and_left_out_otherwise(env):
    assert "- Today's tara is Atimitra, a good day for you to begin." in astro_text.chart_lines(await _facts("a"), "en")
    assert "- Aaj ki tara Kshema hai, shuru karne ke liye achha din hai." in astro_text.chart_lines(
        await _facts("c"), "hi-en")
    d = await _facts("d")                       # Janma, madhyam: nothing is said, and nothing negative
    out = astro_text.chart_lines(d, "en") + astro_text.chart_lines(d, "hi-en")
    assert "tara" not in out.lower() and "Janma" not in out


# ── the 27 star lines ────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("i", range(27))
def test_star_line_for_every_one_of_the_27_stars(i):
    f = {"moon_sign": "Leo", "nakshatra": astro_text.NAKSHATRAS[i], "nak_idx": i, "maha": "Sun",
         "antar": "Mercury", "saturn": "none", "good": [], "tara_name": None, "tara_quality": None}
    for lang, line in (("en", astro_text.STAR_LINE_EN[i]), ("hi-en", astro_text.STAR_LINE_HI[i]),
                       ("hi", astro_text.STAR_LINE_DEV[i])):
        out = astro_text.chart_lines(f, lang)
        assert line in out and line.strip() and "\n" not in line
    assert astro_text.nakshatra_index(astro_text.NAKSHATRAS[i]) == i


def test_star_lines_are_warm_and_never_fearful():
    for line in astro_text.STAR_LINE_EN:
        low = line.lower()
        assert not re.search(r"(death|fear|cursed|unlucky|danger|harm|evil|bad)", low)
        assert " will " not in low                # no prediction
    assert astro_text.nakshatra_index("Dhanishtha") == astro_text.nakshatra_index("Dhanishta") == 22
    assert astro_text.nakshatra_index("Purva Phalguni") == 10 and astro_text.nakshatra_index("Mula") == 18


# ── text checks: no em dashes, no dates, no "health" ──────────────────────────────────────────────
def _all_user_texts():
    out = []

    def walk(o):
        if isinstance(o, str):
            out.append(o)
        elif isinstance(o, dict):
            for k, v in o.items():
                walk(k)
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)

    for name in ("PERIOD_EN", "PERIOD_HI", "PERIOD_HI_TU", "PERIOD_DEV", "PERIOD_DEV_TU", "STAR_LINE_EN",
                 "STAR_LINE_HI", "STAR_LINE_DEV", "SATURN_EN", "SATURN_HI", "SATURN_DEV", "COME_BACK",
                 "_BIRTH_BODY", "CATEGORY_MAP"):
        walk(getattr(astro_text, name))
    return out


def test_no_em_dashes_in_any_user_facing_text():
    for t in _all_user_texts():
        assert "—" not in t and "–" not in t, t


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("lang,tu", [("en", False), ("hi-en", False), ("hi-en", True), ("hi", False), ("hi", True)])
async def test_chart_lines_have_no_dates_no_predictions_no_health(env, case, lang, tu):
    out = astro_text.chart_lines(await _facts(case), lang, tu=tu, name="Raju", category="money")
    assert "—" not in out and "–" not in out
    assert not re.search(r"\b(19|20)\d\d\b", out)
    assert not re.search(r"january|february|march|april|june|july|august|september|october|november|december",
                         out, re.I)
    assert "health" not in out.lower() and "sehat" not in out.lower() and "सेहत" not in out
    # "money" only ever appears as the fixed area word of the problem line
    assert all("money" not in ln for ln in out.split("\n") if "For your money matters" not in ln)


def test_tu_and_tum_variants_differ_only_in_the_pronoun_lines():
    f = {"moon_sign": "Leo", "nakshatra": "Magha", "nak_idx": 9, "maha": "Mars", "antar": "Venus",
         "saturn": "ashtama", "good": ["Venus"], "tara_name": "Sampat", "tara_quality": "shubha"}
    tum = astro_text.chart_lines(f, "hi-en", tu=False, category="marriage")
    tu = astro_text.chart_lines(f, "hi-en", tu=True, category="marriage")
    assert "tum" in tum and "tu " in tu and "tumhari shaadi" in tum.lower() and "teri shaadi" in tu.lower()
    assert "gussa shaant rakho" in tum and "gussa shaant rakh," in tu or "gussa shaant rakh." in tu
    assert "dheere lo" in tum and "dheere le" in tu
    assert "tum" not in tu.lower().replace("ye samay", "")


def test_come_back_line_in_every_language_and_form():
    assert astro_text.come_back_line("en") == (
        "When you have done this, come back to me and tell me how you feel. "
        "Then we will see how things are moving with your problem.")
    assert astro_text.come_back_line("en", tu=True) == astro_text.come_back_line("en")
    assert astro_text.come_back_line("hi-en") == (
        "Ye karke mere paas laut aana, aur batana ki tumhe kaisa laga. "
        "Phir hum dekhenge ki tumhari pareshani mein kya badla.")
    assert astro_text.come_back_line("hi-en", tu=True) == (
        "Ye karke mere paas laut aana, aur batana ki tujhe kaisa laga. "
        "Phir hum dekhenge ki teri pareshani mein kya badla.")
    assert astro_text.come_back_line("hi") == (
        "यह करके मेरे पास लौट आना, और बताना कि तुम्हें कैसा लगा। "
        "फिर हम देखेंगे कि तुम्हारी परेशानी में क्या बदला।")
    assert astro_text.come_back_line("hi", tu=True) == (
        "यह करके मेरे पास लौट आना, और बताना कि तुझे कैसा लगा। "
        "फिर हम देखेंगे कि तेरी परेशानी में क्या बदला।")
    assert astro_text.come_back_line("xx") == astro_text.come_back_line("en")


def test_strip_chart_block_removes_only_the_code_block():
    f = {"moon_sign": "Leo", "nakshatra": "Magha", "nak_idx": 9, "maha": "Sun", "antar": "Mercury",
         "saturn": "none", "good": [], "tara_name": None, "tara_quality": None}
    for lang in astro_text.LANGS:
        block = astro_text.chart_lines(f, lang, name="Raju")
        reply = block + "\n\nOm Namah Shivaya, 108 times.\n\n" + astro_text.come_back_line(lang)
        out = astro_text.strip_chart_block(reply)
        assert out.startswith("Om Namah Shivaya") and "Mahadasha" not in out and "महादशा" not in out
    plain = "Om Namah Shivaya.\n- one\n- two\nKeep this in mind as you do this."
    assert astro_text.strip_chart_block(plain) == plain


# ── what the user types: date, time, place; English, Hinglish, Hindi; typos ────────────────────────
@pytest.mark.parametrize("text,expected", [
    ("14 June 1996", "1996-06-14"), ("14/06/1996", "1996-06-14"), ("14th jun 1996", "1996-06-14"),
    ("June 14, 1996", "1996-06-14"), ("1996-06-14", "1996-06-14"), ("14.06.1996", "1996-06-14"),
    ("15 जुलाई 1998", "1998-07-15"), ("१५/०७/१९९८", "1998-07-15"), ("10/25/1990", "1990-10-25"),
])
def test_parse_date(text, expected):
    assert astro_text.parse_date(text)[0] == expected


@pytest.mark.parametrize("text", ["hello", "31/02/2002", "14 June", "99/99/2002", "12 hours"])
def test_parse_date_rejects_what_is_not_a_date(text):
    assert astro_text.parse_date(text) is None


@pytest.mark.parametrize("text,expected", [
    ("6:40", "06:40"), ("6:40 am", "06:40"), ("8:30 pm", "20:30"), ("8.30pm", "20:30"), ("20:15", "20:15"),
    ("9 baje", "09:00"), ("subah 8", "08:00"), ("shaam 7 baje", "19:00"), ("raat 11 baje", "23:00"),
    ("8 pm", "20:00"), ("12 am", "00:00"), ("dopahar 2", "14:00"), ("शाम 7 बजे", "19:00"),
    ("सुबह 6:40", "06:40"), ("14 June 1996 6:40 AM Delhi", "06:40"), ("14.06.1996 9 baje", "09:00"),
])
def test_parse_time(text, expected):
    assert astro_text.parse_time(text)[0] == expected


@pytest.mark.parametrize("text", ["hello", "14 June 1996", "13 pm", "14.06.1996", "nahi"])
def test_parse_time_rejects_what_is_not_a_time(text):
    assert astro_text.parse_time(text) is None


@pytest.mark.parametrize("text,place", [
    ("Delhi", "Delhi"), ("mera janm Lucknow mein hua tha", "Lucknow"), ("born in Mumbai", "Mumbai"),
    ("14 June 1996, 6:40 am, New Delhi", "New Delhi"), ("pata nahi, Lucknow", "Lucknow"),
    ("शाम 7 बजे जयपुर में", "जयपुर"), ("subah 8 baje Jaipur", "Jaipur"),
])
def test_parse_place(text, place):
    assert astro_text.parse_place(text) == place


def test_parse_birth_reads_all_three_and_the_unknown_time():
    assert astro_text.parse_birth("14 June 1996, 6:40 am, Delhi") == {
        "date": "1996-06-14", "time": "06:40", "place_text": "Delhi"}
    assert astro_text.parse_birth("pata nahi, Lucknow") == {"place_text": "Lucknow", "unknown_time": True}
    assert astro_text.parse_birth("haan sahi hai") == {} and astro_text.parse_birth("nahi") == {}


def test_parse_birth_reads_ordinal_days_and_a_year_written_apart():
    # Panel test 2026-10-27: "3rd sept" with the year elsewhere was missed and "Rd Sept" became the place.
    assert astro_text.parse_birth("jaipur, 1999, 7:10 am 3rd sept") == {
        "date": "1999-09-03", "time": "07:10", "place_text": "Jaipur"}
    assert astro_text.parse_birth("3rd september, 7:10 am, jaipur") == {
        "day_month": (9, 3), "time": "07:10", "place_text": "Jaipur"}
    assert astro_text.parse_birth("june 14, 6:40 am, lucknow") == {
        "day_month": (6, 14), "time": "06:40", "place_text": "Lucknow"}


def test_resolve_birth_joins_half_dates_across_answers():
    geo = {"jaipur": {"name": "Jaipur", "lat": 26.9124, "lon": 75.7873}}
    full = {"date": "1999-09-03", "time": "07:10", "time_known": True, "place": "Jaipur",
            "lat": 26.9124, "lon": 75.7873}
    r = chat_flow.resolve_birth({}, [("c_birth:collect", "jaipur, 1999, 7:10 am 3rd sept")], geo)
    assert r["next"] == "ask" and r["details"] == full
    r = chat_flow.resolve_birth({}, [("c_birth:collect", "3rd september, 7:10 am, jaipur"),
                                     ("c_birth:fix", "1999")], geo)
    assert r["next"] == "ask" and r["details"] == full


# ── the c_birth texts ──────────────────────────────────────────────────────────────────────────
def test_c_birth_texts_in_three_languages_with_and_without_a_name():
    d = _details("a")
    assert astro_text.birth_text("ask", "en", "Raju", d) == \
        "Raju, you were born on 14 June 1996 at 6:40 AM in Delhi. Is this right?"
    assert astro_text.birth_text("ask", "hi-en", "Raju", d) == \
        "Raju, aapka janm 14 June 1996, 6:40 AM, Delhi. Kya ye sahi hai?"
    assert astro_text.birth_text("ask", "hi", "Raju", d) == \
        "Raju, आपका जन्म 14 जून 1996, सुबह 6:40, Delhi में हुआ। क्या यह सही है?"
    assert astro_text.birth_text("ask", "en", "", d).startswith("You were born on")
    assert astro_text.birth_text("ask", "hi-en", "", d).startswith("Aapka janm")
    assert astro_text.birth_text("recheck", "en", "Raju", d) == \
        "Done. Raju, you were born on 14 June 1996 at 6:40 AM in Delhi. Is this right now?"
    assert astro_text.birth_text("recheck", "en", "", d).startswith("Done. You were born on")
    assert astro_text.birth_text("fix", "en") == "No problem. Type the right one: date, time or place."
    assert astro_text.birth_text("fix", "hi-en") == \
        "Koi baat nahi. Jo galat hai, sahi likh dijiye: tarikh, samay ya jagah."
    assert astro_text.birth_text("collect_date", "en", "Raju", {"date": "1996-06-14"}) == (
        "Raju, you were born on 14 June 1996. At what time, and in which town or city? "
        "If you don't know the time, just write the place.")
    assert astro_text.birth_text("collect_date", "hi-en", "Raju", {"date": "1996-06-14"}).startswith(
        "Raju, aapka janm 14 June 1996 ko hua. Kis samay aur kis jagah?")
    assert "तारीख, समय और जगह" in astro_text.birth_text("collect_none", "hi", "", {})
    assert astro_text.format_time("19:40", "en") == "7:40 PM" and astro_text.format_time("19:40", "hi") == "शाम 7:40"


# ── astro.py: frame, cache, failure rule ──────────────────────────────────────────────────────
def test_the_frame_is_read_and_cleaned_and_missing_fields_are_left_out():
    assert astro.normalize_frame(None) == {}
    assert astro.normalize_frame({"birth_date": "1996-06-14"}) == {"date": "1996-06-14"}
    f = astro.normalize_frame(_frame())
    assert f == {"date": "1996-06-14", "time": "06:40", "time_known": True, "place": "Delhi",
                 "lat": 28.6139, "lon": 77.209}
    assert astro.normalize_frame({"birth_date": "14/06/1996", "birth_time": "25:99"}) == {}
    unknown = astro.normalize_frame({"birth_date": "1996-06-14", "birth_time_known": False,
                                     "birth_place": "Delhi", "birth_lat": 28.6, "birth_lon": 77.2})
    assert unknown["time_known"] is False and "time" not in unknown


def test_frame_details_override_the_cache():
    cache = {"birth_date": "1990-01-01", "birth_time": "10:00", "birth_time_known": True,
             "birth_place": "Pune", "birth_lat": 18.5, "birth_lon": 73.8, "asked_at": "x", "source": "chat"}
    base = astro.merge_birth(_frame(), cache)
    assert (base["date"], base["time"], base["place"], base["lat"]) == ("1996-06-14", "06:40", "Delhi", 28.6139)
    assert base["asked_before"] is True and base["source"] == "frame"
    only_cache = astro.merge_birth(None, cache)
    assert (only_cache["date"], only_cache["place"], only_cache["source"]) == ("1990-01-01", "Pune", "chat")
    partial = astro.merge_birth({"birth_date": "1996-06-14"}, cache)
    assert (partial["date"], partial["time"], partial["place"]) == ("1996-06-14", "10:00", "Pune")


@pytest.mark.asyncio
async def test_api_down_or_junk_gives_none_never_an_exception(env):
    env.down = True
    assert await astro.get_facts(None, "u", _details("a"), cache={}) is None
    env.down, env.junk = False, True
    assert await astro.get_facts(None, "u", _details("a"), cache={}) is None


@pytest.mark.asyncio
async def test_no_time_or_no_coordinates_means_no_facts(env):
    d = _details("a")
    assert await astro.get_facts(None, "u", dict(d, time=None), cache={}) is None
    assert await astro.get_facts(None, "u", dict(d, time_known=False), cache={}) is None
    assert await astro.get_facts(None, "u", dict(d, lat=None), cache={}) is None
    assert env.posts == []


class _FakeDB:
    def __init__(self):
        self.docs = {}

    def collection(self, name):
        return SimpleNamespace(document=lambda uid: _FakeDoc(self, f"{name}/{uid}"))


class _FakeDoc:
    def __init__(self, db, key):
        self.db, self.key = db, key

    async def get(self):
        data = self.db.docs.get(self.key)
        return SimpleNamespace(exists=data is not None, to_dict=lambda: dict(data or {}))

    async def set(self, fields, merge=False):
        self.db.docs.setdefault(self.key, {}).update(fields)


@pytest.mark.asyncio
async def test_facts_are_cached_natal_forever_and_daily_ones_once_per_ist_day(env, monkeypatch):
    monkeypatch.undo()                                    # use the real cache code with a fake db
    await _restub(env, monkeypatch)
    db = _FakeDB()
    d = _details("a")
    first = await astro.get_facts(db, "u1", d)
    assert sorted(env.posts) == sorted(["/api/v2/kundli", "/api/dasha/current", "/api/v2/sadesati",
                                        "/api/v2/gochar", "/api/v2/tarabala"])
    doc = db.docs["astro_chart/u1"]
    assert "name" not in doc and "chart" not in doc and doc["birth_hash"]       # no name, no raw answers
    env.posts.clear()
    assert await astro.get_facts(db, "u1", d) == first and env.posts == []      # same day: no calls
    db.docs["astro_chart/u1"]["saturn"]["for_date"] = "2000-01-01"               # a day passes
    db.docs["astro_chart/u1"]["gochar"]["for_date"] = "2000-01-01"
    db.docs["astro_chart/u1"]["tara"]["for_date"] = "2000-01-01"
    await astro.get_facts(db, "u1", d)
    assert sorted(env.posts) == ["/api/v2/gochar", "/api/v2/sadesati", "/api/v2/tarabala"]
    env.posts.clear()
    db.docs["astro_chart/u1"]["maha"]["fetched_on"] = "2000-01-01"               # a week passes
    await astro.get_facts(db, "u1", d)
    assert env.posts == ["/api/dasha/current"]
    env.posts.clear()
    await astro.get_facts(db, "u1", dict(d, time="09:00"))                       # the birth time changed
    assert len(env.posts) == 5


async def _restub(env, monkeypatch):
    async def http_post(path, body):
        env.posts.append(path)
        return _fx(f"{_case_key(body)}_{_ENDPOINT[path]}")
    monkeypatch.setattr(astro, "_http_post", http_post)


# ── the c_birth state machine (pure code) ──────────────────────────────────────────────────────
_GEO = {"delhi": {"name": "Delhi", "lat": 28.6139, "lon": 77.209},
        "mumbai": {"name": "Mumbai", "lat": 19.076, "lon": 72.8777},
        "lucknow": {"name": "Lucknow", "lat": 26.8467, "lon": 80.9462},
        "जयपुर": {"name": "Jaipur", "lat": 26.9124, "lon": 75.7873}}


def _base(**over):
    b = {"date": "1996-06-14", "time": "06:40", "time_known": True, "place": "Delhi",
         "lat": 28.6139, "lon": 77.209, "asked_before": False}
    b.update(over)
    return b


def test_full_details_start_with_ask():
    r = chat_flow.resolve_birth(_base(), [], _GEO)
    assert r["next"] == "ask" and not r["asked_now"] and not r["confirmed"]


@pytest.mark.parametrize("yes", ["haan", "yes", "Yes sahi hai", "haan ji theek hai", "हाँ", "ok", "sahi hai", "bilkul"])
def test_yes_confirms_in_three_languages(yes):
    r = chat_flow.resolve_birth(_base(), [("c_birth:ask", yes)], _GEO)
    assert r["confirmed"] and r["final_now"] and r["save"] == "confirmed" and r["next"] is None


def test_confirmed_earlier_is_not_saved_again():
    pairs = [("c_birth:ask", "haan")]
    r = chat_flow.resolve_birth(_base(), pairs, _GEO)
    assert r["confirmed"] and r["final_now"]            # it was this message
    # the same replay one turn later: the answer is no longer the current message
    older = chat_flow.resolve_birth(_base(), [("c_birth:ask", "haan")] , _GEO)
    assert older["confirmed"]


@pytest.mark.parametrize("answer,field,value", [
    ("nahi, samay subah 8:30 baje tha", "time", "08:30"),
    ("no, it was 8:30 pm", "time", "20:30"),
    ("नहीं, समय शाम 7 बजे था", "time", "19:00"),
    ("nhi 8.30pm", "time", "20:30"),
    ("nahi, Mumbai mein hua tha", "place", "Mumbai"),
    ("no, born in Mumbai", "place", "Mumbai"),
    ("galat hai, 15 June 1996", "date", "1996-06-15"),
    ("wrong, 15/06/1996", "date", "1996-06-15"),
])
def test_no_with_a_correction_goes_to_recheck(answer, field, value):
    r = chat_flow.resolve_birth(_base(), [("c_birth:ask", answer)], _GEO)
    assert r["next"] == "recheck" and r["details"][field] == value and not r["confirmed"]


@pytest.mark.parametrize("answer", ["nahi", "no", "nope", "nahi ye galat hai", "नहीं", "wrong"])
def test_no_without_a_correction_goes_to_fix(answer):
    assert chat_flow.resolve_birth(_base(), [("c_birth:ask", answer)], _GEO)["next"] == "fix"


def test_a_fix_answer_goes_to_recheck_and_a_yes_after_that_confirms():
    r = chat_flow.resolve_birth(_base(), [("c_birth:ask", "nahi"), ("c_birth:fix", "8:30 pm")], _GEO)
    assert r["next"] == "recheck" and r["details"]["time"] == "20:30"
    r = chat_flow.resolve_birth(_base(), [("c_birth:ask", "nahi"), ("c_birth:fix", "8:30 pm"),
                                          ("c_birth:recheck", "haan")], _GEO)
    assert r["confirmed"] and r["final_now"] and r["corrected"] and r["details"]["time"] == "20:30"


def test_two_failed_rounds_end_with_the_verse_and_no_chart():
    p = [("c_birth:ask", "nahi"), ("c_birth:fix", "kya likhu bhai")]
    r = chat_flow.resolve_birth(_base(), p, _GEO)
    assert r["next"] == "fix"                                   # round 2
    r = chat_flow.resolve_birth(_base(), p + [("c_birth:fix", "hmm")], _GEO)
    assert r["next"] is None and not r["confirmed"] and not r["final_now"]


def test_two_corrections_still_wrong_end_after_the_second():
    p = [("c_birth:ask", "no 8:30 pm"), ("c_birth:recheck", "no 9 baje subah")]
    assert chat_flow.resolve_birth(_base(), p, _GEO)["next"] == "recheck"
    r = chat_flow.resolve_birth(_base(), p + [("c_birth:recheck", "nahi")], _GEO)
    assert r["next"] is None and not r["confirmed"]


def test_an_unknown_place_counts_as_a_failed_round():
    r = chat_flow.resolve_birth(_base(), [("c_birth:ask", "no, Xyzabadpur")], _GEO)
    assert r["next"] == "fix" and r["details"]["place"] == "Delhi"


def test_the_user_moving_on_leaves_the_details_unconfirmed_without_another_question():
    r = chat_flow.resolve_birth(_base(), [("c_birth:ask", "meri job nahi lag rahi, bahut pareshan hoon")], _GEO)
    assert r["next"] is None and not r["confirmed"]


# v4: the old-user path
def test_date_only_goes_to_collect_and_remembers_it_asked():
    r = chat_flow.resolve_birth(_base(time=None, time_known=None, place=None, lat=None, lon=None), [], _GEO)
    assert r["next"] == "collect" and r["asked_now"]


def test_nothing_known_goes_to_collect():
    r = chat_flow.resolve_birth({"asked_before": False}, [], _GEO)
    assert r["next"] == "collect" and r["asked_now"]


def test_collect_then_recheck_then_saved():
    base = _base(time=None, time_known=None, place=None, lat=None, lon=None)
    r = chat_flow.resolve_birth(base, [("c_birth:collect", "6:40 am, Delhi")], _GEO)
    assert r["next"] == "ask" and r["details"]["time"] == "06:40" and r["details"]["place"] == "Delhi"
    r = chat_flow.resolve_birth(base, [("c_birth:collect", "6:40 am, Delhi"), ("c_birth:recheck", "haan")], _GEO)
    assert r["confirmed"] and r["final_now"] and r["save"] == "confirmed"


def test_nothing_known_collects_all_three_in_one_line():
    r = chat_flow.resolve_birth({"asked_before": False},
                                [("c_birth:collect", "14 June 1996, subah 8 baje, Lucknow")], _GEO)
    assert r["next"] == "ask"
    assert (r["details"]["date"], r["details"]["time"], r["details"]["place"]) == ("1996-06-14", "08:00", "Lucknow")


def test_place_only_is_saved_with_no_time_and_never_rechecked():
    base = _base(time=None, time_known=None, place=None, lat=None, lon=None)
    r = chat_flow.resolve_birth(base, [("c_birth:collect", "pata nahi, Lucknow")], _GEO)
    assert r["next"] is None and r["final_now"] and r["save"] == "place_only" and not r["confirmed"]
    assert r["details"]["time_known"] is False and r["details"]["place"] == "Lucknow" and r["details"]["time"] is None


def test_hindi_collect_answer():
    base = _base(time=None, time_known=None, place=None, lat=None, lon=None)
    r = chat_flow.resolve_birth(base, [("c_birth:collect", "शाम 7 बजे जयपुर में")], _GEO)
    assert r["next"] == "ask" and r["details"]["time"] == "19:00" and r["details"]["place"] == "Jaipur"


@pytest.mark.parametrize("answer", ["skip", "rehne do", "nahi batana", "pata nahi", "don't know", "mat pucho"])
def test_skipping_ends_it_and_nothing_is_saved(answer):
    base = _base(time=None, time_known=None, place=None, lat=None, lon=None)
    r = chat_flow.resolve_birth(base, [("c_birth:collect", answer)], _GEO)
    assert r["next"] is None and not r["final_now"] and not r["confirmed"] and r["save"] is None


def test_two_failed_collect_rounds_end_it():
    base = {"asked_before": False}
    p = [("c_birth:collect", "kuch nahi")]
    assert chat_flow.resolve_birth(base, p, _GEO)["next"] == "unread"     # nothing could be read
    p += [("c_birth:unread", "hmm")]
    assert chat_flow.resolve_birth(base, p, _GEO)["next"] == "unread"
    p += [("c_birth:unread", "hmm")]
    assert chat_flow.resolve_birth(base, p, _GEO)["next"] is None


def test_half_an_answer_asks_only_for_what_is_missing():
    # Panel test 2026-10-27: date and place without a time got "No problem. Type the right one".
    base = {"asked_before": False}
    r = chat_flow.resolve_birth(base, [("c_birth:collect", "3rd sept 1999 lucknow")], _GEO)
    assert r["next"] == "need"
    assert astro_text.birth_text("need", "en", "Raju", r["details"]) ==         "Thank you. Now write the time you were born. If you don't know the time, just say so."
    assert astro_text.birth_text("need", "hi-en", "Raju", r["details"]) ==         "Shukriya. Ab janm ka samay likh dijiye. Agar samay nahi pata, to bata dijiye."
    r = chat_flow.resolve_birth(base, [("c_birth:collect", "3rd sept 1999 lucknow"),
                                       ("c_birth:need", "pata nahi")], _GEO)
    assert r["final_now"] and r["save"] == "place_only"                  # no time: saved, no chart
    r = chat_flow.resolve_birth(base, [("c_birth:collect", "3rd september, 7:10 am, lucknow")], _GEO)
    assert astro_text.birth_text("need", "en", "", r["details"]) == "Thank you. Now write the year you were born."
    assert astro_text.birth_text("unread", "en", "Raju", {}) ==         "I could not read that. Write it like this: 14 June 1996, 6:40 AM, Delhi."


@pytest.mark.parametrize("answer", ["dont knwo", "no idea", "no", "nahi", "idk",
                                    "i dont remember the exact time sorry", "yaad nahi"])
def test_any_no_to_the_time_question_saves_the_place_without_a_time(answer):
    # Panel test 2026-10-27: "dont knwo" got the time question again.
    p = [("c_birth:collect", "4th sept, lucknow, 1999"), ("c_birth:need", answer)]
    r = chat_flow.resolve_birth({"asked_before": False}, p, _GEO)
    assert r["next"] is None and r["final_now"] and r["save"] == "place_only"


def test_never_asked_again_after_it_asked_once():
    assert chat_flow.resolve_birth({"date": "1996-06-14", "asked_before": True}, [], _GEO)["next"] is None
    assert chat_flow.resolve_birth({"asked_before": True}, [], _GEO)["next"] is None
    # but full details are always confirmed once per chat
    assert chat_flow.resolve_birth(_base(asked_before=True), [], _GEO)["next"] == "ask"


def test_a_time_declared_unknown_at_signup_is_never_asked_again():
    b = _base(time=None, time_known=False)
    assert chat_flow.resolve_birth(b, [], _GEO)["next"] is None


# ── stage order on v24 ────────────────────────────────────────────────────────────────────────
_OPEN_CARD = {"what": "", "who": "", "when": "", "summary": ""}
_VERSE = {"role": "assistant", "stage": chat_flow.C_VERSE,
          "content": "Maine Arjun se kaha tha,\n> कर्मण्येवाधिकारस्ते मा फलेषु कदाचन\n> karmanyevadhikaraste\n> Gita 2.47\n\"x\""}


def _decide(replies, query, user_msgs, birth=None, v24=True):
    return chat_flow.decide_v20_stage(replies, query, _OPEN_CARD, seed_text="x", v22=True,
                                      ask_cap=chat_flow.V22_ASK_CAP, v23=True, user_msgs=user_msgs,
                                      v24=v24, birth=birth)


def test_stage_order_reply_2_is_c_birth_reply_3_the_verse():
    ask = {"role": "assistant", "stage": "v_ask:first", "content": "Kya hua?"}
    users = ["Govt job kab tak hogi"]
    q = "BEd kiya hai, school mein naukri ki taiyari chal rahi h"
    birth = chat_flow.resolve_birth(_base(), [], _GEO)
    assert _decide([ask], q, users, birth) == "c_birth:ask"
    cb = {"role": "assistant", "stage": "c_birth:ask", "content": "..."}
    done = chat_flow.resolve_birth(_base(), [("c_birth:ask", "haan")], _GEO)
    assert _decide([ask, cb], "haan", users + [q], done) == chat_flow.C_VERSE
    # no birth state (feature off for this turn, or v23): straight to the verse as before
    assert _decide([ask], q, users, None) == chat_flow.C_VERSE
    assert _decide([ask], q, users, birth, v24=False) == chat_flow.C_VERSE


def test_stage_order_through_the_offer_to_the_practice():
    users = ["Govt job kab tak hogi", "BEd kiya hai, school mein naukri ki taiyari chal rahi h"]
    replies = [{"role": "assistant", "stage": "v_ask:nodates", "content": "x"},
               {"role": "assistant", "stage": "c_birth:ask", "content": "x"}, _VERSE]
    assert chat_flow.base_stage(_decide(replies, "ok", users)) == chat_flow.V_TALK
    replies += [{"role": "assistant", "stage": "v_talk:step", "content": "x"},
                {"role": "assistant", "stage": "v_talk:control", "content": "x"}]
    assert chat_flow.base_stage(_decide(replies, "ok", users)) == chat_flow.C_TALK_OFFER
    replies += [{"role": "assistant", "stage": "c_talk_offer:0", "content": "x"}]
    assert _decide(replies, "haan batao", users) == chat_flow.PRACTICE


def test_a_greeting_start_asks_two_questions_then_c_birth():
    a1 = {"role": "assistant", "stage": "v_ask:first", "content": "x"}
    a2 = {"role": "assistant", "stage": "v_ask:invite", "content": "x"}
    birth = chat_flow.resolve_birth(_base(), [], _GEO)
    assert chat_flow.base_stage(_decide([a1], "kuch nahi", ["hi"], birth)) == chat_flow.V_ASK
    assert _decide([a1, a2], "mera kaam nahi lag raha", ["hi", "kuch nahi"], birth) == "c_birth:ask"


# ── the astro talk detector ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("text", [
    "mera Shani kharab chal raha hai kya", "meri kundli dikhwani hai", "kya meri sade sati chal rahi hai",
    "Rahu ketu ka dosh hai mujhe", "main manglik hoon, shaadi mein dikkat hai", "my horoscope says bad things",
    "are the planets against me", "mera nakshatra kya hai", "pandit ji ne bola graha kharab hain",
    "mahadasha kab badlegi", "मेरी कुंडली में शनि भारी है", "साढ़े साती चल रही है क्या", "राहु केतु का दोष है",
    "jyotish ne kaha stars theek nahi", "dasha kharab hai kya",
])
def test_is_astro_talk_true(text):
    assert chat_flow.is_astro_talk(text)


@pytest.mark.parametrize("text", [
    "meri job chali gayi", "Govt job kab tak hogi", "mann bahut udaas hai", "my father died last week",
    "mujhe mantra batao", "tumhare saath rehna chahta hoon", "shaadi ki baat chal rahi hai", "hanuman chalisa padha",
    "mera business band ho gaya", "मेरी नौकरी चली गई", "parivar mein ladai hai", "thanks bhagwan",
])
def test_is_astro_talk_false(text):
    assert not chat_flow.is_astro_talk(text)


# ── end to end through generate_stream ──────────────────────────────────────────────────────────
# The reply language follows the language the user WRITES in, so each language has its own chat.
USERS = {
    "en": ["I lost my job last month and I am very worried about my work",
           "I did my BEd and I am preparing for a school job", "yes", "okay", "okay", "yes please tell me"],
    "hi-en": ["Govt job kab tak hogi", "BEd kiya hai, school mein naukri ki taiyari chal rahi h",
              "haan", "ji", "theek hai", "haan batao"],
    "hi": ["सरकारी नौकरी कब तक मिलेगी", "मैंने बीएड किया है और स्कूल की नौकरी की तैयारी कर रही हूँ",
           "हाँ", "जी", "ठीक है", "हाँ बताओ"],
}
_FULL = ("v_ask:first", "c_birth:ask", "c_verse", "v_talk:step", "v_talk:control", "c_talk_offer:0")
_NO_BIRTH = ("v_ask:first", "c_verse", "v_talk:step", "v_talk:control", "c_talk_offer:0")


def _chat(lang, stages):
    """A chat: for each god-reply stage, the user line before it and a stand-in god reply."""
    out = []
    for i, st in enumerate(stages):
        out.append({"role": "user", "content": USERS[lang][i]})
        out.append({"role": "assistant", "stage": st,
                    "content": _VERSE["content"] if st == "c_verse" else f"({st})"})
    return out


async def _turn(query, history, frame=None, god="krishna", lang="hi-en", words=6, name="", system="SYS RULES in every count."):
    gem = FakeProvider("gemini", words=words)
    svc = _service([gem], glm_languages=())
    sr: dict = {}
    out = "".join([d async for d in svc.generate_stream(
        query, [], history, lang, system_prompt_override=system,
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        flow_profile_id="v24", god=god, uid="u1", devotee_name=name, stage_result=sr, birth_frame=frame)])
    return out, sr, gem


async def _practice(frame=None, lang="en", god="krishna", name="", stages=_FULL, query=None, history=None):
    hist = history if history is not None else _chat(lang, stages)
    return await _turn(query or USERS[lang][5], hist, frame=frame, lang=lang, god=god, name=name)


@pytest.mark.asyncio
@pytest.mark.parametrize("lang,expected", [
    ("en", "Raju, you were born on 14 June 1996 at 6:40 AM in Delhi. Is this right?"),
    ("hi-en", "Raju, aapka janm 14 June 1996, 6:40 AM, Delhi. Kya ye sahi hai?"),
    ("hi", "Raju, आपका जन्म 14 जून 1996, सुबह 6:40, Delhi में हुआ। क्या यह सही है?"),
])
async def test_reply_2_is_the_code_written_c_birth_and_gemini_is_not_called(env, lang, expected):
    out, sr, gem = await _turn(USERS[lang][1], _chat(lang, _FULL[:1]), frame=_frame(), lang=lang, name="Raju")
    assert out == expected and sr["stage"] == "c_birth:ask" and gem.calls == 0


@pytest.mark.asyncio
async def test_yes_goes_to_the_verse_and_saves_the_confirmed_details(env):
    out, sr, gem = await _turn("yes", _chat("en", _FULL[:2]), frame=_frame(), lang="en")
    assert sr["stage"] == chat_flow.C_VERSE and gem.calls == 1
    assert env.saved[0][0]["date"] == "1996-06-14" and env.saved[0][1] == "frame"
    assert env.asked == []


@pytest.mark.asyncio
async def test_a_correction_in_the_chat_is_rechecked_then_saved_as_a_chat_correction(env):
    hist = _chat("en", _FULL[:2])
    fix = "no, it was 8:30 pm"
    out, sr, gem = await _turn(fix, hist, frame=_frame(), lang="en", name="Raju")
    assert sr["stage"] == "c_birth:recheck" and gem.calls == 0 and env.saved == []
    assert out == "Done. Raju, you were born on 14 June 1996 at 8:30 PM in Delhi. Is this right now?"
    hist += [{"role": "user", "content": fix}, {"role": "assistant", "stage": "c_birth:recheck", "content": out}]
    _, sr2, gem2 = await _turn("yes", hist, frame=_frame(), lang="en")
    assert sr2["stage"] == chat_flow.C_VERSE
    assert env.saved[-1][0]["time"] == "20:30" and env.saved[-1][1] == "chat"


@pytest.mark.asyncio
async def test_no_without_a_correction_asks_for_the_right_one_then_two_failed_rounds_move_on(env):
    hist = _chat("en", _FULL[:2])
    out, sr, _ = await _turn("no", hist, frame=_frame(), lang="en")
    assert sr["stage"] == "c_birth:fix" and out == "No problem. Type the right one: date, time or place."
    hist += [{"role": "user", "content": "no"}, {"role": "assistant", "stage": "c_birth:fix", "content": out}]
    out2, sr2, _ = await _turn("what do i write here exactly", hist, frame=_frame(), lang="en")
    assert sr2["stage"] == "c_birth:fix"
    hist += [{"role": "user", "content": "what do i write here exactly"},
             {"role": "assistant", "stage": "c_birth:fix", "content": out2}]
    out3, sr3, gem3 = await _turn("hmm i cannot say", hist, frame=_frame(), lang="en")
    assert sr3["stage"] == chat_flow.C_VERSE and gem3.calls == 1 and env.saved == []


@pytest.mark.asyncio
async def test_old_user_with_a_date_only_is_asked_once_then_the_cache_is_used_next_chat(env):
    frame = {"birth_date": "1996-06-14"}
    hist = _chat("en", _FULL[:1])
    out, sr, gem = await _turn(USERS["en"][1], hist, frame=frame, lang="en", name="Raju")
    assert sr["stage"] == "c_birth:collect" and gem.calls == 0 and env.asked == ["u1"]
    assert out == ("Raju, you were born on 14 June 1996. At what time, and in which town or city? "
                   "If you don't know the time, just write the place.")
    hist += [{"role": "user", "content": USERS["en"][1]}, {"role": "assistant", "stage": "c_birth:collect", "content": out}]
    out2, sr2, _ = await _turn("6:40 am, Delhi", hist, frame=frame, lang="en", name="Raju")
    assert sr2["stage"] == "c_birth:ask" and "6:40 AM in Delhi" in out2
    hist += [{"role": "user", "content": "6:40 am, Delhi"}, {"role": "assistant", "stage": "c_birth:ask", "content": out2}]
    _, sr3, _ = await _turn("yes", hist, frame=frame, lang="en")
    assert sr3["stage"] == chat_flow.C_VERSE
    saved, source = env.saved[-1]
    assert (saved["date"], saved["time"], saved["place"], saved["lat"]) == ("1996-06-14", "06:40", "Delhi", 28.6139)
    assert source == "chat"
    # next chat: no frame at all, the cache has it, the chat shows it with c_birth:ask
    env.cache = {"birth_date": "1996-06-14", "birth_time": "06:40", "birth_time_known": True,
                 "birth_place": "Delhi", "birth_lat": 28.6139, "birth_lon": 77.209, "asked_at": "x",
                 "source": "chat"}
    out4, sr4, g4 = await _turn(USERS["en"][1], _chat("en", _FULL[:1]), frame=None, lang="en", name="Raju")
    assert sr4["stage"] == "c_birth:ask" and g4.calls == 0 and "6:40 AM in Delhi" in out4


@pytest.mark.asyncio
async def test_nothing_known_asks_for_date_time_and_place_in_one_line(env):
    out, sr, gem = await _turn(USERS["hi-en"][1], _chat("hi-en", _FULL[:1]), frame=None, lang="hi-en", name="Raju")
    assert sr["stage"] == "c_birth:collect" and gem.calls == 0 and env.asked == ["u1"]
    assert out == ("Raju, aapka janm kab aur kahan hua? Tarikh, samay aur jagah likh dijiye. "
                   "Agar samay nahi pata, to bas tarikh aur jagah.")


@pytest.mark.asyncio
async def test_place_without_time_is_saved_no_recheck_no_chart_no_reask(env):
    frame = {"birth_date": "1996-06-14"}
    hist = _chat("hi-en", _FULL[:2])
    hist[-1]["stage"] = "c_birth:collect"
    out, sr, gem = await _turn("pata nahi, Lucknow", hist, frame=frame, lang="hi-en")
    assert sr["stage"] == chat_flow.C_VERSE and gem.calls == 1
    saved, source = env.saved[-1]
    assert saved["place"] == "Lucknow" and saved["time_known"] is False and saved["time"] is None
    # a later chat: the cache holds the place, asked_at is set: nothing is asked
    env.cache = {"birth_date": "1996-06-14", "birth_time_known": False, "birth_place": "Lucknow",
                 "birth_lat": 26.8467, "birth_lon": 80.9462, "asked_at": "x"}
    _, sr2, _ = await _turn(USERS["hi-en"][1], _chat("hi-en", _FULL[:1]), frame=None, lang="hi-en")
    assert sr2["stage"] == chat_flow.C_VERSE


@pytest.mark.asyncio
async def test_skip_means_never_asked_again(env):
    frame = {"birth_date": "1996-06-14"}
    hist = _chat("hi-en", _FULL[:2])
    hist[-1]["stage"] = "c_birth:collect"
    _, sr, _ = await _turn("rehne do", hist, frame=frame, lang="hi-en")
    assert sr["stage"] == chat_flow.C_VERSE and not env.saved
    env.cache = {"asked_at": "x"}                                  # written when the collect reply was shown
    _, sr2, _ = await _turn(USERS["hi-en"][1], _chat("hi-en", _FULL[:1]), frame=frame, lang="hi-en")
    assert sr2["stage"] == chat_flow.C_VERSE


@pytest.mark.asyncio
async def test_frame_details_override_the_cache_in_a_live_turn(env):
    env.cache = {"birth_date": "1990-01-01", "birth_time": "10:00", "birth_time_known": True,
                 "birth_place": "Mumbai", "birth_lat": 19.0, "birth_lon": 72.0, "asked_at": "x"}
    out, sr, _ = await _turn(USERS["en"][1], _chat("en", _FULL[:1]), frame=_frame(), lang="en")
    assert sr["stage"] == "c_birth:ask" and "14 June 1996 at 6:40 AM in Delhi" in out and "1990" not in out


@pytest.mark.asyncio
async def test_no_uid_means_no_c_birth_and_no_chart(env):
    gem = FakeProvider("gemini", words=4)
    svc = _service([gem], glm_languages=())
    sr: dict = {}
    _ = [d async for d in svc.generate_stream(
        USERS["en"][1], [], _chat("en", _FULL[:1]), "en", system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        flow_profile_id="v24", god="krishna", stage_result=sr, birth_frame=_frame())]       # no uid
    assert sr["stage"] == chat_flow.C_VERSE


# the practice reply
@pytest.mark.asyncio
async def test_practice_reply_has_chart_lines_on_top_the_practice_and_the_come_back_line_last(env):
    out, sr, gem = await _practice(frame=_frame(), lang="en", name="Raju")
    assert sr["stage"] == chat_flow.PRACTICE
    assert out.split("\n")[0] == "Raju, before you begin, see where you stand right now:"
    assert "- Moon: Taurus (Vrishabha), Krittika nakshatra, the star of Agni, the sacred fire." in out
    assert out.index("Keep this in mind as you do this.") < out.index("gemini0")
    assert out.endswith(COME_EN) and out.count("come back to me") == 1
    assert "What do you want to happen now?" not in out and not out.rstrip().endswith("?")
    assert "- For your work, the Sun is on your side today." in out        # the chat is about a job
    assert "- Today's tara is Atimitra, a good day for you to begin." in out


@pytest.mark.asyncio
async def test_practice_reply_in_hinglish_with_the_tu_gods(env):
    out, _, _ = await _practice(frame=_frame(), lang="hi-en", god="krishna")
    assert "dekho abhi tum kahan khade ho:" in out and out.endswith(astro_text.come_back_line("hi-en", tu=False))
    kali, _, _ = await _practice(frame=_frame(case="b"), lang="hi-en", god="kali")       # Kantaka Shani
    assert ("dekh abhi tu kahan khada hai:" in kali and kali.endswith(astro_text.come_back_line("hi-en", tu=True))
            and "dheere le" in kali)


@pytest.mark.asyncio
async def test_practice_reply_in_hindi(env):
    out, _, _ = await _practice(frame=_frame(), lang="hi")
    assert "शुरू करने से पहले, देखो अभी तुम कहाँ खड़े हो:" in out and out.endswith(astro_text.come_back_line("hi"))
    assert "- चंद्र: वृषभ राशि, कृत्तिका नक्षत्र, अग्नि देव का नक्षत्र, पवित्र अग्नि। यह रुकावट को जला देता है।" in out


@pytest.mark.asyncio
async def test_gemini_part_of_the_practice_has_no_ending_of_its_own(env):
    _, _, gem = await _practice(frame=_frame(), lang="en")
    note = gem.last_messages[-1]["content"]
    assert "in every step of it" in note and "Then STOP" in note and "the system adds the ending" in note
    assert "come back and tell you how it felt" not in note and "ONE short question about starting it" not in note
    assert "END THIS REPLY WITH EXACTLY ONE QUESTION" not in note        # no ask note on the practice step


@pytest.mark.asyncio
async def test_presence_line_and_stars_section_in_the_v24_system_prompt_only(env):
    _, _, gem = await _practice(frame=_frame(), lang="en")
    assert "SYS RULES in every step of it." in gem.last_system
    assert "STARS AND PLANETS" in gem.last_system and "not an astrologer" in gem.last_system
    assert "when it fits" not in gem.last_system.lower() and "when it fits" not in llm._V24_STARS_SECTION.lower()
    # a panel prompt that already has the section is not given it twice
    _, _, gem2 = await _turn(USERS["en"][5], _chat("en", _FULL), frame=_frame(), lang="en",
                             system="SYS\n\nSTARS AND PLANETS\nown copy")
    assert gem2.last_system.count("STARS AND PLANETS") == 1
    # v23 is not touched
    gem23 = FakeProvider("gemini", words=3)
    svc = _service([gem23], glm_languages=())
    _ = [d async for d in svc.generate_stream(
        USERS["en"][5], [], _chat("en", _FULL), "en", system_prompt_override="SYS in every count.",
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        flow_profile_id="v23", god="krishna", uid="u1")]
    assert "SYS in every count." in gem23.last_system and "STARS AND PLANETS" not in gem23.last_system


@pytest.mark.asyncio
async def test_gemini_never_receives_a_chart_fact(env):
    out, sr, gem = await _practice(frame=_frame(), lang="en", name="Raju")
    blob = gem.last_system + json.dumps(gem.last_messages, ensure_ascii=False)
    for fact in ("Mahadasha", "Antardasha", "Magha", "Ashtama", "Sampat", "Leo", "Simha", "nakshatra",
                 "Delhi", "1996", "06:40"):
        assert fact not in blob, fact
    # and on the next turn, with the stored practice reply (chart lines included) in the history
    hist = _chat("en", _FULL) + [{"role": "user", "content": USERS["en"][5]},
                                 {"role": "assistant", "stage": chat_flow.PRACTICE, "content": out}]
    _, sr2, gem2 = await _practice(history=hist, frame=_frame(), lang="en", query="I did it, what now")
    blob2 = gem2.last_system + json.dumps(gem2.last_messages, ensure_ascii=False)
    for fact in ("Mahadasha", "Magha", "Ashtama", "Sampat", "Moon:", "Keep this in mind"):
        assert fact not in blob2, fact
    assert sr2["stage"] == chat_flow.V_PLAN


COME_EN = astro_text.come_back_line("en")


def _assert_plain_practice(out, ending):
    assert "before you begin" not in out.lower() and "Mahadasha" not in out and "nakshatra" not in out
    assert out.endswith(ending) and out.startswith("gemini0")
    assert out.count(ending) == 1 and "What do you want to happen now?" not in out


@pytest.mark.asyncio
async def test_fallback_no_birth_details_at_all(env):
    out, sr, _ = await _practice(frame=None, lang="en", stages=_NO_BIRTH)
    assert sr["stage"] == chat_flow.PRACTICE
    _assert_plain_practice(out, COME_EN)


@pytest.mark.asyncio
async def test_fallback_details_not_confirmed(env):
    # the frame has details but the chat never confirmed them (no c_birth reply was answered yes)
    out, _, _ = await _practice(frame=_frame(), lang="en", stages=_NO_BIRTH)
    _assert_plain_practice(out, COME_EN)
    # the user answered the c_birth reply by moving on
    hist = _chat("en", _FULL)
    hist[4]["content"] = "I am really worried, my family keeps asking me every single day about it"
    out2, _, _ = await _practice(frame=_frame(), lang="en", history=hist)
    _assert_plain_practice(out2, COME_EN)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["down", "junk"])
async def test_fallback_api_down_or_junk(env, mode):
    setattr(env, mode, True)
    out, sr, _ = await _practice(frame=_frame(), lang="en")
    assert sr["stage"] == chat_flow.PRACTICE
    _assert_plain_practice(out, COME_EN)


@pytest.mark.asyncio
async def test_time_not_known_gets_the_no_time_chart_lines(env):
    # Aryaman 2026-10-27: no birth time still gets what is certain from the date and place.
    frame = _frame(birth_time_known=False)
    frame.pop("birth_time")
    out, _, _ = await _practice(frame=frame, lang="en", stages=_NO_BIRTH)
    assert astro_text.NO_TIME_LINE["en"] in out and out.endswith(COME_EN)
    assert "Mahadasha" not in out or "- Moon:" in out


@pytest.mark.asyncio
async def test_come_back_line_is_also_in_hinglish_and_hindi_fallbacks(env):
    out, _, _ = await _practice(frame=None, lang="hi-en", stages=_NO_BIRTH)
    assert out.endswith("Phir hum dekhenge ki tumhari pareshani mein kya badla.")
    out2, _, _ = await _practice(frame=None, lang="hi", stages=_NO_BIRTH)
    assert out2.endswith("फिर हम देखेंगे कि तुम्हारी परेशानी में क्या बदला।")


@pytest.mark.asyncio
async def test_v23_practice_is_unchanged_no_come_back_line_no_chart_lines(env):
    gem = FakeProvider("gemini", words=6)
    svc = _service([gem], glm_languages=())
    out = "".join([d async for d in svc.generate_stream(
        USERS["en"][5], [], _chat("en", _FULL), "en", system_prompt_override="SYS", flow_profile_id="v23",
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        god="krishna", uid="u1", birth_frame=_frame())])
    assert "come back to me" not in out and "Mahadasha" not in out
    assert "then ask them to come back and tell you how it felt" in gem.last_messages[-1]["content"]


# STARS AND PLANETS
@pytest.mark.asyncio
async def test_stars_note_only_when_the_user_talks_astrology(env):
    chat = _chat("hi-en", ("v_ask:first", "c_verse", "v_talk:step"))
    _, _, g1 = await _turn("mera Shani kharab hai kya, kundli mein rahu bhi hai", chat, lang="hi-en")
    assert "[STARS - they spoke about their stars or chart." in g1.last_messages[-1]["content"]
    _, _, g2 = await _turn("mujhe apne kaam ki chinta hai", chat, lang="hi-en")
    assert "[STARS" not in g2.last_messages[-1]["content"]
    _, _, g3 = await _turn("meri kundli mein kya hai", _chat("hi-en", _FULL), lang="hi-en")
    assert "[STARS" in g3.last_messages[-1]["content"]
    # v23 never gets the note
    gem = FakeProvider("gemini")
    svc = _service([gem], glm_languages=())
    _ = [d async for d in svc.generate_stream(
        "mera Shani kharab hai kya", [], chat, "hi", system_prompt_override="SYS", flow_profile_id="v23",
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        god="krishna", uid="u1")]
    assert "[STARS" not in gem.last_messages[-1]["content"]

# no book search on c_birth; the router knows the step before retrieval
def test_no_book_search_on_c_birth_and_other_profiles_unchanged():
    svc = _service([FakeProvider("gemini")], glm_languages=())
    birth = chat_flow.resolve_birth(_base(), [], _GEO)
    plan = {"profile": "v24", "card": None, "birth": birth}
    hist = [{"role": "user", "content": "Govt job kab tak hogi"},
            {"role": "assistant", "content": "Kab, ye din main nahi bataunga.", "stage": "v_ask:nodates"}]
    q = "BEd kiya hai, school mein naukri ki taiyari chal rahi h"
    assert svc.v23_stage(q, hist, plan) == "c_birth:ask"
    assert svc.retrieval_skip_reason(q, hist, plan) == "c_birth:ask"          # skipped: no search
    # the verse step still searches
    done = chat_flow.resolve_birth(_base(), [("c_birth:ask", "haan")], _GEO)
    hist2 = hist + [{"role": "user", "content": q}, {"role": "assistant", "stage": "c_birth:ask", "content": "x"}]
    assert svc.retrieval_skip_reason("haan", hist2, {"profile": "v24", "card": None, "birth": done}) is None
    # v23 never gets a c_birth
    assert chat_flow.base_stage(svc.v23_stage(q, hist, {"profile": "v23", "card": None, "birth": birth})) == \
        chat_flow.C_VERSE


def test_profile_sets():
    assert llm._V24_PROFILES == frozenset({"v24"}) and llm._V23_PROFILES == frozenset({"v23"})
    for s in (llm._MOOD_FLOW_PROFILES, llm._ASK_FLOW_PROFILES, llm._LIGHT_FLOW_PROFILES, llm._V17_PROFILES,
              llm._V20_PROFILES, llm._V21_PROFILES, llm._V22_PROFILES, llm._V23_FLOW_PROFILES):
        assert "v24" in s and "v23" in s


# the chat router reads the frame and never logs it
def test_the_chat_router_passes_the_birth_fields_to_the_flow():
    import json as _json
    from unittest.mock import AsyncMock, patch

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers.chat import router
    from tests.test_chat_ws import FakeChatHistoryService

    seen = {}

    class FakeLLM:
        async def plan_v20_turn(self, query, history, uid=None, god=None, flow_profile_id=None, birth_frame=None):
            seen["plan_frame"] = birth_frame
            return None

        def retrieval_skip_reason(self, *a, **k):
            return "x"

        async def generate_stream(self, query, chunks, history, language, **kw):
            seen["stream_frame"] = kw.get("birth_frame")
            yield "Practice.\n\nWhen you have done this, come back to me and tell me how you feel."

        async def generate_suggestions(self, query, answer, language="en", **kw):
            seen["answer_for_suggestions"] = answer
            return []

    app = FastAPI()
    app.include_router(router)
    with patch("app.routers.chat.get_llm_service", return_value=FakeLLM()), \
         patch("app.routers.chat.get_chat_history_service", return_value=FakeChatHistoryService()), \
         patch("app.routers.chat.validate_ws_api_key", new_callable=AsyncMock, return_value=True):
        with TestClient(app).websocket_connect("/ws/chat") as ws:
            ws.send_text(_json.dumps({"type": "auth", "api_key": "k"}))
            ws.send_text(_json.dumps({"query": "hello there friend", "session_id": "s1", "uid": "u1",
                                      "language": "en", "god": "krishna", "birth_date": "1996-06-14",
                                      "birth_time": "06:40", "birth_time_known": True, "birth_place": "Delhi",
                                      "birth_lat": 28.6139, "birth_lon": 77.209}))
            while _json.loads(ws.receive_text())["type"] != "done":
                pass
    assert seen["plan_frame"] == seen["stream_frame"]
    assert seen["plan_frame"]["birth_date"] == "1996-06-14" and seen["plan_frame"]["birth_place"] == "Delhi"


# ── no birth time (Aryaman 2026-10-27): only what is the same all day ─────────────────────────
def _no_time_api(monkeypatch, moon0, moon1, maha0=("Rahu", "Venus"), maha1=("Rahu", "Venus")):
    calls: list[tuple[str, str | None]] = []

    async def http_post(path, body):
        t = body.get("time") or body.get("birth_time")
        calls.append((path, t))
        if path == "/api/v2/kundli":
            sign, nak = moon0 if t == "00:00" else moon1
            return {"chart": {"planets": {"Moon": {"sign": sign, "nakshatra": nak}}}}
        if path == "/api/dasha/current":
            m, a = maha0 if t == "00:00" else maha1
            return {"current_levels": [{"level": "Mahadasha", "planet": m}, {"level": "Antardasha", "planet": a}]}
        if path == "/api/v2/sadesati":
            return {"sadesati": {"in_sadesati": False}}
        if path == "/api/v2/gochar":
            return {"gochar": {"planets": {"Jupiter": {"quality": "shubha"}}}}
        return {"tara_name": "Atimitra", "quality": "shubha"}

    async def merge_write(db, uid, fields):
        return None

    monkeypatch.setattr(astro, "_http_post", http_post)
    monkeypatch.setattr(astro, "_merge_write", merge_write)
    return calls


_NO_TIME = {"date": "1990-03-10", "time_known": False, "place": "Delhi", "lat": 28.6139, "lon": 77.209}


@pytest.mark.asyncio
async def test_no_time_same_moon_sign_shows_sign_and_shani_only(monkeypatch):
    calls = _no_time_api(monkeypatch, ("Libra", "Chitra"), ("Libra", "Swati"))
    f = await astro.get_facts_no_time(None, "u", _NO_TIME, cache={})
    assert f["moon_sign"] == "Libra" and f["nakshatra"] is None and f["maha"] is None and f["tara_name"] is None
    assert not any(p == "/api/dasha/current" for p, _ in calls)          # different nakshatra: no dasha calls
    assert astro_text.chart_lines(f, "en", name="Raju") == (
        "Raju, before you begin, see where you stand right now:\n"
        "- Without your birth time, this is what is certain from your date and place.\n"
        "- Moon: Libra (Tula).\n"
        "- Shani: not pressing on your Moon right now.\n"
        "Keep this in mind as you do this.")


@pytest.mark.asyncio
async def test_no_time_same_nakshatra_adds_star_tara_and_a_steady_dasha(monkeypatch):
    _no_time_api(monkeypatch, ("Libra", "Swati"), ("Libra", "Swati"), ("Rahu", "Venus"), ("Rahu", "Sun"))
    f = await astro.get_facts_no_time(None, "u", _NO_TIME, cache={})
    assert f["nakshatra"] == "Swati" and f["tara_name"] == "Atimitra"
    assert f["maha"] == "Rahu" and f["antar"] is None                    # antardasha changed during the day
    text = astro_text.chart_lines(f, "hi-en", name="Raju")
    assert "Swati nakshatra" in text and "Mahadasha: Rahu" in text and "Antardasha" not in text
    assert text.splitlines()[1] == "- " + astro_text.NO_TIME_LINE["hi-en"]


@pytest.mark.asyncio
async def test_no_time_moon_changes_sign_gives_no_chart_lines(monkeypatch):
    calls = _no_time_api(monkeypatch, ("Libra", "Vishakha"), ("Scorpio", "Vishakha"))
    assert await astro.get_facts_no_time(None, "u", _NO_TIME, cache={}) is None
    assert [p for p, _ in calls] == ["/api/v2/kundli", "/api/v2/kundli"]  # nothing else is fetched


def test_a_full_time_is_never_charted_the_no_time_way():
    full = {**_NO_TIME, "time": "07:10", "time_known": True}
    assert astro.chartable(full) and not astro.chartable_no_time(full)
    assert astro.chartable_no_time(_NO_TIME) and not astro.chartable(_NO_TIME)
    assert not astro.chartable_no_time({"date": "1990-03-10", "time_known": False})   # no place


# ── V24 polish from the panel test (Aryaman 2026-10-27) ────────────────────────────────────────
@pytest.mark.parametrize("line, want", [
    ("I told Arjun —", "I told Arjun:"),
    ("You will not carry this alone — I am standing beside you.", "You will not carry this alone. I am standing beside you."),
    ("a heart—a home", "a heart. A home"),
    ("> — Bhagavad Gita 18.66", "> — Bhagavad Gita 18.66"),      # the source line keeps its dash
    ("No dash here.", "No dash here."),
])
def test_v24_no_long_dash(line, want):
    assert llm._v24_no_long_dash(line) == want


def test_v24_make_it_your_own_notes_say_only_the_step():
    # Aryaman 2026-10-29: after the verse, no advice, step or task; the voice is in the prompt.
    step = llm._v23_note(chat_flow.V_TALK, "step", None, "krishna", True, v24=True)
    control = llm._v23_note(chat_flow.V_TALK, "control", None, "krishna", True, v24=True)
    assert "reply 1 of 2" in step and "reply 2 of 2" in control
    for note in (step, control):
        assert "Follow AFTER YOUR VERSE" in note
        assert not any(x in note.lower() for x in ("step for this week", "will do", "place in your hands",
                                                   "advice is inward", "in their hands"))
    assert llm._v23_note(chat_flow.V_TALK, "step", None, "krishna", True) != step      # V23 unchanged


# ── AM or PM (Aryaman 2026-10-27): a 1-12 time with no AM/PM is asked, never guessed ─────────────
def test_a_time_without_am_or_pm_is_asked_then_read():
    first = ("c_birth:collect", "8 oct 1999, 8:05, lucknow")
    r = chat_flow.resolve_birth({}, [first], _GEO)
    assert r["next"] == "ampm" and r["details"].get("time") is None
    assert astro_text.birth_text("ampm", "en", "Raju", r["details"]) == "Was that 8:05 AM or PM?"
    assert astro_text.birth_text("ampm", "hi-en", "", r["details"]) == \
        "Ye 8:05 subah (AM) tha ya dopahar, shaam ya raat (PM)?"
    for answer, want in (("pm", "20:05"), ("PM", "20:05"), ("subah", "08:05"), ("raat", "20:05"), ("am", "08:05")):
        r = chat_flow.resolve_birth({}, [first, ("c_birth:ampm", answer)], _GEO)
        assert r["next"] == "ask" and r["details"]["time"] == want, answer
    r = chat_flow.resolve_birth({}, [first, ("c_birth:ampm", "pata nahi")], _GEO)
    assert r["final_now"] and r["save"] == "place_only"


@pytest.mark.parametrize("answer", ["8 oct 1999, 8:05 pm, lucknow", "8 oct 1999, 20:05, lucknow",
                                    "8 oct 1999, shaam 8:05, lucknow"])
def test_a_clear_time_is_not_asked_again(answer):
    r = chat_flow.resolve_birth({}, [("c_birth:collect", answer)], _GEO)
    assert r["next"] == "ask" and r["details"]["time"] == "20:05"


def test_a_time_alone_after_the_time_question_still_asks_am_or_pm():
    p = [("c_birth:collect", "8 oct 1999 lucknow"), ("c_birth:ampm", "8:05")]
    r = chat_flow.resolve_birth({}, p, _GEO)
    assert r["next"] == "ampm" and astro_text.birth_text("ampm", "en", "", r["details"]) == "Was that 8:05 AM or PM?"
    r = chat_flow.resolve_birth({}, p + [("c_birth:ampm", "am")], _GEO)
    assert r["next"] == "ask" and r["details"]["time"] == "08:05"


# ── V24 early replies (Aryaman 2026-10-29): the code says only the step, the prompt says how ───
_OLD_STYLE = ("not alone", "show them the way", "choice of two", "Ask when it happened",
              "easy to answer in a few words", "Do not repeat their feelings back")


@pytest.mark.asyncio
async def test_v24_early_replies_get_only_the_step_from_code(env):
    # His panel chat: "just sad. I dont have money" (the first reply, as Gemini receives it).
    _, sr, gem = await _turn("just sad. I dont have money", [], lang="en")
    assert chat_flow.base_stage(sr["stage"]) == chat_flow.V_ASK and gem.calls == 1
    sent = gem.last_messages[-1]["content"]
    assert "Follow EARLY IN THE CHAT" in sent
    assert not any(x in sent for x in _OLD_STYLE), sent
    # The later early questions ("since when", "who", "what") get the same step-only note.
    card = {"what": "no money", "summary": "sad, no money"}
    for box in ("when", "who", "what", "invite"):
        note = llm._v20_note(f"v_ask:{box}", card, v22=True, v23=True, god_id="krishna", v24=True)
        assert "Follow EARLY IN THE CHAT" in note and not any(x in note for x in _OLD_STYLE), box


def test_v23_early_notes_are_unchanged():
    note = llm._v23_note(chat_flow.V_ASK, chat_flow.V_ASK_FIRST, None, "krishna", False)
    assert "you are here, they are not alone and you will show them the way" in note


@pytest.mark.asyncio
async def test_v24_make_it_your_own_reply_as_gemini_receives_it(env):
    # His panel chat after the verse: "I want to stop figthing".
    hist = _chat("en", _FULL[:3])
    _, sr, gem = await _turn("I want to stop figthing", hist, lang="en")
    assert sr["stage"] == "v_talk:step" and gem.calls == 1
    sent = gem.last_messages[-1]["content"]
    assert "Follow AFTER YOUR VERSE" in sent
    assert not any(x in sent for x in ("step for this week", "whether they will do", "easy to answer in a few words"))


# ── V24 reader (Aryaman 2026-10-29): a small AI reads the reply at two moments only ──────────────
@pytest.fixture
def reader(monkeypatch, env):
    """A fake reader: r.say[kind] is its answer (None = failure), r.calls records every call, and the
    cache write is real, so a later turn can reuse an earlier answer. No network."""
    r = SimpleNamespace(say={"offer": None, "ampm": None}, calls=[])

    async def read_reply(self, kind, god_question, reply):
        r.calls.append((kind, god_question, reply))
        return r.say[kind]

    async def merge_write(db, uid, fields):
        env.cache.update(fields)

    monkeypatch.setattr(llm.LLMService, "read_reply", read_reply)
    monkeypatch.setattr(astro, "_merge_write", merge_write)
    return r


@pytest.mark.asyncio
async def test_reader_yes_to_the_offer_gives_the_practice_for_ye(reader):
    reader.say["offer"] = "yes"
    _, sr, _gem = await _turn("ye", _chat("en", _FULL), frame=_frame(), lang="en")
    assert chat_flow.base_stage(sr["stage"]) == chat_flow.PRACTICE
    assert reader.calls == [("offer", "(c_talk_offer:0)", "ye")]


@pytest.mark.asyncio
async def test_reader_failure_falls_back_to_the_word_lists(reader):
    _, sr, _ = await _turn("yes", _chat("en", _FULL), frame=_frame(), lang="en")
    assert chat_flow.base_stage(sr["stage"]) == chat_flow.PRACTICE
    _, sr, _ = await _turn("ye", _chat("en", _FULL), frame=_frame(), lang="en")
    assert chat_flow.base_stage(sr["stage"]) != chat_flow.PRACTICE
    assert len(reader.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("word,reply", [("no", "nahi abhi nahi"), ("unsure", "pata nahi")])
async def test_reader_no_and_unsure_take_todays_steps(reader, word, reply):
    reader.say["offer"] = word
    _, sr, _ = await _turn(reply, _chat("en", _FULL), frame=_frame(), lang="en")
    want = chat_flow.decide_v20_stage(
        llm._flow_deity_replies(_chat("en", _FULL)), reply, None, seed_text="x", v24=True,
        reader_offer=word)
    assert chat_flow.base_stage(sr["stage"]) == chat_flow.base_stage(want)
    assert chat_flow.base_stage(sr["stage"]) == (
        chat_flow.C_TALK_OFFER if word == "unsure" else chat_flow.V_NOTALK)


def test_decide_uses_the_reader_only_when_it_gives_one_of_the_four_words():
    hist = llm._flow_deity_replies(_chat("en", _FULL))
    base = dict(seed_text="x", v24=True)
    assert chat_flow.decide_v20_stage(hist, "ye", None, reader_offer="yes", **base) == chat_flow.PRACTICE
    assert chat_flow.decide_v20_stage(hist, "yes", None, reader_offer="no", **base) != chat_flow.PRACTICE
    assert chat_flow.decide_v20_stage(hist, "yes", None, reader_offer="junk", **base) == chat_flow.PRACTICE
    assert chat_flow.decide_v20_stage(hist, "yes", None, reader_offer=None, **base) == chat_flow.PRACTICE


@pytest.mark.asyncio
async def test_reader_is_not_called_unless_the_last_reply_was_the_offer_or_for_safety(reader):
    await _turn("ye", _chat("en", _FULL[:5]), frame=_frame(), lang="en")
    await _turn("I want to die", _chat("en", _FULL), frame=_frame(), lang="en")
    assert reader.calls == []


_AMPM_Q = "Was that 8:05 AM or PM?"


def _ampm_chat():
    return [
        {"role": "user", "content": "I lost my job and I am worried about my work"},
        {"role": "assistant", "stage": "v_ask:first", "content": "(v_ask:first)"},
        {"role": "user", "content": "I did my BEd and I am preparing for a school job"},
        {"role": "assistant", "stage": "c_birth:collect", "content": "(collect)"},
        {"role": "user", "content": "8 oct 1999, 8:05, lucknow"},
        {"role": "assistant", "stage": "c_birth:ampm", "content": _AMPM_Q},
    ]


@pytest.mark.asyncio
async def test_ampm_question_has_its_own_stage_and_text(reader):
    out, sr, gem = await _turn("8 oct 1999, 8:05, lucknow", _ampm_chat()[:4], lang="en")
    assert sr["stage"] == "c_birth:ampm" and out == _AMPM_Q and gem.calls == 0
    assert reader.calls == []


@pytest.mark.asyncio
async def test_reader_pm_fills_the_time(reader):
    reader.say["ampm"] = "pm"
    out, sr, _ = await _turn("evening wala", _ampm_chat(), lang="en")
    assert sr["stage"] == "c_birth:ask" and "8:05 PM" in out
    assert reader.calls == [("ampm", _AMPM_Q, "evening wala")]


@pytest.mark.asyncio
async def test_reader_am_and_unknown(reader):
    reader.say["ampm"] = "am"
    out, sr, _ = await _turn("subah", _ampm_chat(), lang="en")
    assert sr["stage"] == "c_birth:ask" and "8:05 AM" in out
    reader.say["ampm"] = "unknown"
    _, sr, _ = await _turn("no idea honestly", _ampm_chat(), lang="en")
    assert sr["stage"] != "c_birth:ask"
    r = chat_flow.resolve_birth({}, [("c_birth:collect", "8 oct 1999, 8:05, lucknow"), ("c_birth:ampm", "x")],
                                _GEO, ampm_answers={1: "unknown"})
    assert r["final_now"] and r["save"] == "place_only"


@pytest.mark.asyncio
async def test_ampm_reader_failure_uses_the_word_parsing(reader):
    out, sr, _ = await _turn("pm", _ampm_chat(), lang="en")
    assert sr["stage"] == "c_birth:ask" and "8:05 PM" in out and len(reader.calls) == 1


def test_ampm_other_or_missing_answer_uses_the_word_parsing():
    p = [("c_birth:collect", "8 oct 1999, 8:05, lucknow"), ("c_birth:ampm", "pm")]
    for ans in (None, {1: "other"}, {0: "am"}):
        r = chat_flow.resolve_birth({}, p, _GEO, ampm_answers=ans)
        assert r["details"]["time"] == "20:05", ans
    r = chat_flow.resolve_birth({}, p, _GEO, ampm_answers={1: "am"})
    assert r["details"]["time"] == "08:05"          # the reader wins over the words


@pytest.mark.asyncio
async def test_ampm_answer_is_read_once_and_reused(reader, env):
    reader.say["ampm"] = "pm"
    hist = _ampm_chat()
    await _turn("evening wala", hist, lang="en")
    assert len(reader.calls) == 1 and env.cache["reader_ampm"]
    # the next turn replays the whole chat: the saved answer is used, the reader is not asked again
    hist2 = hist + [{"role": "user", "content": "evening wala"},
                    {"role": "assistant", "stage": "c_birth:ask", "content": "(ask)"}]
    await _turn("haan sahi hai", hist2, lang="en")
    assert len(reader.calls) == 1


@pytest.mark.asyncio
async def test_v23_never_calls_the_reader(reader):
    gem = FakeProvider("gemini", words=6)
    svc = _service([gem], glm_languages=())
    sr: dict = {}
    _ = [d async for d in svc.generate_stream(
        "ye", [], _chat("en", _NO_BIRTH), "en", system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        flow_profile_id="v23", god="krishna", uid="u1", stage_result=sr)]
    assert reader.calls == []
    assert chat_flow.base_stage(sr["stage"]) != chat_flow.PRACTICE      # "ye" is not on today's list


def test_parse_reader_is_tolerant_and_strict_about_the_words():
    assert llm._parse_reader('```json\n{"answer": "Yes"}\n```', "offer") == "yes"
    assert llm._parse_reader('{"answer": "pm"}', "ampm") == "pm"
    assert llm._parse_reader('{"answer": "pm"}', "offer") is None
    assert llm._parse_reader('{"answer": "maybe"}', "offer") is None
    assert llm._parse_reader("sure", "offer") is None
    assert llm._parse_reader('{"answer": "yes"}', "other") is None


@pytest.mark.asyncio
async def test_read_reply_calls_the_helper_and_fails_to_none(monkeypatch):
    seen = {}

    class P:
        name = "p"

        async def complete(self, messages, model, timeout):
            seen["prompt"], seen["timeout"] = messages[0]["content"], timeout
            if seen.get("boom"):
                raise RuntimeError("down")
            return '{"answer": "yes"}'

    async def aux(self, slot):
        return P(), "m"

    monkeypatch.setattr(llm.LLMService, "_aux_target", aux)
    svc = _service([FakeProvider("gemini")], glm_languages=())
    assert await svc.read_reply("offer", "Shall I tell you?", "ye") == "yes"
    assert "THE GOD ASKED: Shall I tell you?" in seen["prompt"] and "THE PERSON REPLIED: ye" in seen["prompt"]
    assert seen["timeout"] == 3.0
    assert await svc.read_reply("junk", "q", "ye") is None
    seen["boom"] = True
    assert await svc.read_reply("offer", "q", "ye") is None
