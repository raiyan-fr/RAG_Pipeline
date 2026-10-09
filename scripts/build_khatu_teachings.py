"""Build app/services/khatu_shyam_teachings.json from the Khatu Shyam Knowledge Base v3.

V21 (Aryaman 2026-10-09): Khatu Shyam's quote must come only from his 40 teachings,
credited by each teaching's SOURCE label. The server ships only app/, so the quotes
are extracted here. Re-run whenever the knowledge base file changes:
    python scripts/build_khatu_teachings.py
"""
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
KB = ROOT / "rag_prompt_versions" / "present" / "Khatu Shyam — Knowledge Base v3.md"
OUT = ROOT / "app" / "services" / "khatu_shyam_teachings.json"


def main() -> None:
    text = KB.read_text(encoding="utf-8").replace("\r\n", "\n")
    en = dict(re.findall(r"^A(\d+)\. QUOTE: (.+)$", text, re.M))
    hi = dict(re.findall(r"^B(\d+)\. उद्धरण: (.+)$", text, re.M))
    roman = {}
    source = {}
    for n, block in re.findall(r"^B(\d+)\. (.+?)(?=^B\d+\. |\Z)", text, re.M | re.S):
        r = re.search(r"^\s*ROMAN: (.+)$", block, re.M)
        s = re.search(r"^\s*SOURCE: (\w+)", block, re.M)
        roman[n] = r.group(1).strip() if r else ""
        source[n] = s.group(1).strip().upper() if s else ""
    nums = sorted(set(en) | set(hi), key=int)
    teachings = [{"n": int(n), "en": en.get(n, "").strip(), "hi": hi.get(n, "").strip(),
                  "roman": roman.get(n, ""), "source": source.get(n, "")} for n in nums]
    OUT.write_text(json.dumps(teachings, ensure_ascii=False, indent=1), encoding="utf-8")
    print(len(teachings), "teachings ->", OUT)


if __name__ == "__main__":
    main()
