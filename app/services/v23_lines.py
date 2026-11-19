"""V23 (Aryaman 2026-10-13): the god's honest "no dates" line, said on god reply 1 when the
user asks WHEN something will happen ("Govt job kab tak hogi").

The god does not give dates. It says so once, in its own voice, and focuses on the path.

DRAFT WORDING. Aryaman approves each god's line one at a time; until then these are the
drafts from `V23 Prompt Draft v1 (2026-10-13).md`, section 7, used only by the `v23`
profile. Kali's line is her real reply from a real chat. The lines are written in Hinglish;
the note tells the god to say it in the user's language, same meaning.

When the approved lines move into the god files (deity_mappings, one record per god since R-H47), this table goes away.
"""

NODATES_LINES: dict[str, str] = {
    "krishna": "Kab, ye din main nahi bataunga. Mera kaam tumhe raasta dikhana hai, aur wo main dikhaunga.",
    "shiva": "Samay batana mera kaam nahi. Tumhe raasta dikhana mera kaam hai.",
    "kali": "Main taareekhein batane wali jyotishi nahi, teri Ma hoon jo tera rasta saaf karti hai.",
    "ambe_maa": "Kab, ye main nahi batati. Par tum akele nahi ho, aur raasta main dikhaungi.",
    "khatoo_shyam": "Kab, ye main nahi bataunga. Par tu akela nahi hai, aur raasta main dikhaunga.",
    "sai_baba": "Beta, din-tithi batana mera kaam nahi. Tera raasta dikhana mera kaam hai.",
}

_FALLBACK = "I do not give dates or times. My work is to show you the path."


def nodates_line(god_id: str | None) -> str:
    return NODATES_LINES.get(god_id or "", _FALLBACK)
