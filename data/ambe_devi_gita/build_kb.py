#!/usr/bin/env python3
"""Build the clean, verse-aligned Ambe Ma Devi Gita KB from verified sources.

SOURCES (both public / scholarly, neither is OCR of the corrupt scan):
  Sanskrit : GRETIL "Devigita (=Devibhagavata-Purana 7,31-40)", input by Ursula
             Honegger. IAST -> Devanagari via indic-transliteration (lossless
             round-trip verified).
  Gloss    : Swami Vijnanananda's 1921 English translation (public domain),
             Book 7 ch 31-40. It is RANGE-numbered, not per-verse, so each verse
             carries the gloss of the range CONTAINING it, and the range is
             recorded so coarse glosses are visible rather than silent.

Emits one block per verse. Nothing here is generated or guessed.
"""
import json, re, sys
from pathlib import Path

VERSES = json.loads(Path("devi_gita_verses.json").read_text(encoding="utf-8"))
EN_RAW = Path("dg_en_raw.txt").read_text(encoding="utf-8")

# ── parse the Vijnanananda ranges, per chapter ──────────────────────────────
CH_HDR = re.compile(r"^\s*Chapter\s+([IVXL]+)\s*$")
RANGE = re.compile(r"^\s*(\d+)(?:-(\d+))?\.\s*(.*)$")
ROMAN = {"XXXI":1,"XXXII":2,"XXXIII":3,"XXXIV":4,"XXXV":5,
         "XXXVI":6,"XXXVII":7,"XXXVIII":8,"XXXIX":9,"XL":10}
NOISE = re.compile(r"^\s*(Devi Bhagavatam.*|Chapter\s+[IVXL]+\s*|\d+\s*)$")

glosses = {}   # (chapter, start, end) -> text
cur_ch, cur_key, buf = None, None, []

def flush():
    if cur_key and buf:
        t = " ".join(x.strip() for x in buf if x.strip())
        t = re.sub(r"\s+", " ", t).strip()
        if t:
            glosses[cur_key] = t

for line in EN_RAW.splitlines():
    h = CH_HDR.match(line)
    if h:
        flush(); buf = []; cur_key = None
        cur_ch = ROMAN.get(h.group(1).strip())
        continue
    if cur_ch is None:
        continue
    if NOISE.match(line):
        continue
    m = RANGE.match(line)
    if m:
        a = int(m.group(1)); b = int(m.group(2)) if m.group(2) else a
        if 1 <= a <= 80 and a <= b <= 80:
            flush()
            cur_key = (cur_ch, a, b)
            buf = [m.group(3)]
            continue
    if cur_key:
        buf.append(line)
flush()

def find_gloss(ch, v):
    best = None
    for (c, a, b), t in glosses.items():
        if c == ch and a <= v <= b:
            span = b - a + 1
            if best is None or span < best[0]:
                best = (span, a, b, t)
    return best

DEVI = {"śrīdevyuvāca", "devyuvāca", "śrī devyuvāca"}
SPEAKER_LABEL = {
    "śrīdevyuvāca": "Ambe Ma (śrī devī uvāca)",
    "devyuvāca": "Ambe Ma (devī uvāca)",
    "śrī devyuvāca": "Ambe Ma (śrī devī uvāca)",
    "vyāsa uvāca": "Vyasa, narrating (vyāsa uvāca)",
    "himālaya uvāca": "Himavan, asking (himālaya uvāca)",
    "janamejaya uvāca": "Janamejaya, asking (janamejaya uvāca)",
}

out, stats = [], {"devi": 0, "narr": 0, "gloss": 0, "nogloss": 0, "coarse": 0}
# NOTE: keep the "=" * 72 as its OWN list item. Putting it directly after the
# adjacent string literals above would bind as ("...header..." + "=") * 72 —
# implicit literal concatenation happens before the multiply — and repeat the
# whole header 72 times.
out.append(
    "Devi Gita — Ambe Ma Wisdom KB (clean, verse-aligned)\n"
    "Scripture: Devi Gita = Devi Bhagavata Purana, Skandha 7, Adhyayas 31-40 (10 chapters, 510 verses).\n"
    "Speaker: the Goddess (Bhagavati / Ambika / Jagadamba). Ch 1 is spoken to the GODS; ch 2-10 teach HIMAVAN.\n"
    "Sanskrit source: GRETIL (Devigita, input Ursula Honegger), IAST -> Devanagari, lossless.\n"
    "English gloss: Swami Vijnanananda 1921 (public domain), range-numbered — GLOSS-RANGE names the span it covers.\n"
    "Citation scheme: 'Devi Gita <adhyaya>.<verse>'.\n"
    "QUOTABLE-AS-MINE = yes only where Ambe Ma herself speaks; narration is marked and must NOT be quoted as 'I said'."
)

for v in VERSES:
    ch, n = v["chapter"], v["verse"]
    is_devi = v["speaker"] in DEVI
    stats["devi" if is_devi else "narr"] += 1
    addressee = "the gods" if ch == 1 else "Himavan (king of the mountains)"
    g = find_gloss(ch, n)
    block = [
        "=" * 72,
        f"VERSE {ch}.{n}",
        f"CITATION: Devi Gita {ch}.{n}",
        f"SOURCE-REF: Devi Bhagavata Purana {v['dbhp']}",
        f"SPEAKER: {SPEAKER_LABEL.get(v['speaker'], v['speaker'] or 'unattributed')}",
        f"QUOTABLE-AS-MINE: {'yes' if is_devi else 'no — narration about me, never quote as \"I said\"'}",
    ]
    if is_devi:
        block.append(f"ADDRESSED-TO: {addressee}")
    for line in v["devanagari"].split(" / "):
        block.append(f"> {line}")
    block.append(f"IAST: {v['iast']}")
    # Vijnanananda is range-numbered. A range covering many verses says nothing
    # verse-specific: inlining it would copy one paragraph onto (e.g.) all 50
    # verses of ch 2, making their embeddings near-identical so retrieval could
    # no longer tell 2.2 from 2.37 — worse than no gloss, because the model would
    # then cite a precise verse number on the strength of a chapter-wide blurb.
    # So inline a MEANING only from a tight range; otherwise name the range and
    # let the verse embed on its own Sanskrit.
    MAX_GLOSS_SPAN = 5
    if g and g[0] <= MAX_GLOSS_SPAN:
        span, a, b, text = g
        stats["gloss"] += 1
        rng = f"{ch}.{a}" if a == b else f"{ch}.{a}-{b}"
        block.append(f"GLOSS-RANGE: Devi Gita {rng} ({span} verse{'s' if span > 1 else ''})")
        block.append(f"MEANING: {text}")
    elif g:
        span, a, b, _ = g
        stats["coarse"] += 1
        block.append(f"GLOSS-RANGE: Devi Gita {ch}.{a}-{b} ({span} verses — too broad to gloss this verse)")
    else:
        stats["nogloss"] += 1
        block.append("GLOSS-RANGE: none")
    out.append("\n".join(block))

Path("ambe_devi_gita_kb.txt").write_text("\n".join(out) + "\n", encoding="utf-8")

print(f"verses written : {len(VERSES)}")
print(f"  Ambe Ma speaks : {stats['devi']}")
print(f"  narration      : {stats['narr']}")
print(f"  with gloss     : {stats['gloss']}  (coarse >5 verses: {stats['coarse']})")
print(f"  no gloss       : {stats['nogloss']}")
print(f"\nwrote ambe_devi_gita_kb.txt ({Path('ambe_devi_gita_kb.txt').stat().st_size/1000:.0f} KB)")
