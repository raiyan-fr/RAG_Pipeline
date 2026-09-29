# V14 — Feature Coverage & Gaps (VERIFIED against the live system, 2026-09-29)

_Cross-checked against the DEPLOYED code, not my design docs. Source of truth: rag-engine tag **v1.1.32** (branch `deployment`), which contains the v14 "read the moment" engine — seeded INACTIVE (live production profile is still v13). Prompts/personas/active-profile live in Firestore, edited via the admin console._

## Correction to earlier claims
When I earlier said features were "implemented / ready as planned," I was describing my own design docs in this folder — NOT the live system. This document is the corrected, verified picture.

---

## A. Already LIVE in the deployed v14 (verified in code/prompt)

| Feature | Verified where |
|---|---|
| Read-the-moment flow (way forward / to be heard / your word) — replaces turn-count arc | `prompt_defaults.V14_SYSTEM_PROMPT`; `_STAGE_DIRECTIVES[MOOD]` (llm.py:841) |
| Short replies (15–50 words, 80 w/ verse, 120 max) | V14 prompt Rule 10 |
| Never two questions in a row | `chat_flow.questions_in_a_row` + `_NO_QUESTION_NOTE` (llm.py:761) |
| Proactive practice (on ask via regex, or the 6th reply), one per session | `chat_flow.decide_mood_stage` (MOOD_PRACTICE_AFTER=5) |
| ACK — short reply to bare "ok/thanks" | `chat_flow.is_acknowledgment` + ACK directive |
| Safety (code + prompt) — suppresses arc, template crisis reply | `chat_flow.is_safety_signal`, `safety.detect_crisis`, Rule 8 |
| Verse format, one verse per reply | Rule 6 + WISDOM directive |
| Practice Map: accessibility-first, "devotee who wants more", one per problem | V14 PRACTICE block + personas |
| Anti-invention rules (never fabricate verse/reference/mantra) | Rule 12 + `_sanitize_response_citations` (llm.py:421) |
| Language mirror (English↔Hindi↔Hinglish detection) | Rule 2 + `_detect_lang_tag` |
| OPEN conversation after practice; affirm-another-puja | OPEN directive (llm.py:848) |
| Conduct sanitizer (first-person enforcement) | `_sanitize_response_conduct` (llm.py:584) |

**So the read-the-moment redesign already exists and is tested** (eval: v13→v14 naturalness 3.40→4.00, fit 2.76→4.10). It just isn't switched on.

## B. In my design, NOT in the live v14 — PROMPT-side gap (fold into the v14 prompt)

| Feature | Status | Fix location |
|---|---|---|
| **Empathy elevated as THE first principle** | Live v14 says "presence first / loving elder" but does not elevate empathy above all | V14 prompt text |
| **Guarded-user handling: draw-out + reciprocity (god opens quietly) + named safe space** | ABSENT — v14 reads what an *open* person needs, nothing for a hesitant one. This is your core "users won't open up" concern | V14 prompt text (a READ-THE-MOMENT sub-case), maybe a small `chat_flow` signal |
| **The honest word / loving-challenge (anti-sycophancy)** | ABSENT (only Khatu's persona hints at it) | V14 prompt text |
| **Hard "never mix languages" clause** (no Hindi leaking into English) | Rule 2 mirrors language but doesn't ban mixing | V14 prompt Rule 2 |
| **Memory-driven consistency for a returning same-problem** (reaffirm/deepen, not random) | ABSENT (no memory at all — see C) | prompt + depends on C |

## C. MISSING entirely — needs CODE (verified absent)

| Feature | Verified | Fix location |
|---|---|---|
| **Cross-session memory** (retention) | `chat_history.py` is per-session ONLY (last 10 turns); no summarization, no `devotee_memory` | new code in `chat_history` + injection in `llm.generate_stream` + prompt placeholder |
| ~~Chip flip~~ — **DROPPED (Aryaman, 2026-09-29): no chips at all.** The god leads the conversation instead of offering tap-suggestions. `generate_suggestions` (llm.py:1214) should be turned OFF / not surfaced in the UI. | — | remove chips from the client; disable the suggestions call |
| **Grounding always-on** — citation sanitizer is INERT with no RAG chunks, so a weak model *could* invent a verse in direct mode | comment at llm.py:397 confirms | retrieval / `generate_stream` policy |

## D. Persona facts (verified in admin console)
- **Krishna** live config still endorses "na?", "samjhe?", "main hoon na", "dekho", "suno" — contradicts the engine's Rule 11. Needs a personality-field fix.
- **Khatu Shyam** is excellent and already V14-aligned (verse-less via a paired KB, accessibility-first, ends on a statement, honesty incl. "won't bless a bet"). Model to copy.
- Shiv Ji, Sai Baba, Ambe Maa, Ma Kaali, Maata Rani all exist in the console (not on disk).

---

## Bottom line for building the real app
Do NOT deploy my parallel V14 prompt. **Build the gap (B + C + D) onto the LIVE v14** — the read-the-moment engine that's already deployed and tested. B and D are prompt/console edits (no deploy). C is the only real code work (memory, chips, grounding). Then activate v14 via the admin profile toggle when it beats v13 in preview + eval.
