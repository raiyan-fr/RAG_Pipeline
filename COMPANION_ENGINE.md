# Companion Engine + Cross-Session Memory — README

_A new deity-chat engine ("Companion") and per-deity cross-session memory for the HareHare rag-engine. Written 2026-09-29. Everything here is on the branch `feat/companion-memory` (off `deployment`), compiles, and is **gated off** — deploying it changes nothing for current v13/v14 users until the `companion` profile is activated._

---

## 1. Why

The live chat (v13) marches every conversation through a fixed arc gated by **message number** (understand ×2 → verse on msg 3 → listen ×2 → practice on msg 6). v14 ("read the moment") replaced that with a per-turn **mood classification** of the user. Both are unreliable for us: the turn-count feels robotic, and a cheap model can't reliably classify a user's mood in mixed English/Hindi/Hinglish.

The Companion engine keeps the three things we actually want — **explain the problem → verse → remedy** — but drives them by **what the god has already said in the transcript**, not by a clock and not by tagging the user. Plus it **remembers the devotee across sessions**.

## 2. The three layers (how the system is defined)

1. **Universal prompt** (Firestore, admin console) — the deity-neutral rules + conversation shape. New profile: **`companion`**.
2. **God prompt** (Firestore, admin console → Deity Personas) — each deity's identity, voice, scripture canon, Practice Map, worked examples.
3. **Hard code** (this repo) — assembles the two prompts + retrieved scripture + memory each turn, decides the stage, and enforces guardrails.

## 3. How a turn flows (Companion)

The hard code reads the transcript and picks **one** directive for the turn — no counting, no mood-tag:

- **No verse in the transcript yet →** `EXPLAIN`: lead with empathy, reflect and **name the problem** for the devotee (they often can't name it themselves), and give ONE real, retrieved verse the moment the god can name it. If they say "I don't know", offer gentle directions (home / work / health / a person). No verse until the problem is named — however many gentle exchanges that honestly takes. **No message-number ever forces the verse.**
- **A verse exists, no remedy yet →** `PRACTICE` (remedy): once the verse has landed and the devotee has responded, the god gives the ONE practice from its Practice Map (decision B — the remedy is the god's next move, so it "breathes" one exchange).
- **A remedy exists →** `OPEN` (stay present).
- **Overrides:** safety (self-harm) always wins; an explicit remedy ask is handled naturally by the above.

**Verse-less deities (Khatu Shyam):** his wisdom is a story, not a `>` verse, so the code never trips the "taught" signal and never forces his remedy. This is intentional — his own persona/KB drives his flow, and **his KB is left unchanged.**

## 4. Cross-session memory

- **What:** each deity keeps a short note per devotee — the problem carried, the remedy given, whether it resolved, key life facts. On a returning devotee, the god's first reply **asks for an update** ("how has the last problem been? did you keep up the remedy?").
- **Where it's saved:** the rag-engine's own Firestore DB (`settings.firestore_ai_database` = `harehare-ai`), collection **`devotee_memory`**, document id **`{uid}__{god}`**. The deity is in the key, so **Krishna's note and Khatu's are different documents** — no cross-deity leakage, structurally.
- **When:** the note is **loaded and injected only at session start** (one read + one injection per conversation, not per message — cost-aware). After each reply, a **background** task rewrites the note using the cheap suggestions model (never blocks the reply).
- **Never:** never records self-harm/crisis content; never invents; never tells the user it has "notes".
- **Account deletion:** `devotee_memory.delete_memory(db, uid)` clears all of a user's notes. **This must be called from the server's account-deletion path** — the memory lives in a DIFFERENT Firestore DB than the server's `users/{uid}`, so the server's user-delete does NOT reach it. **(Not yet wired — see §8.)**

## 5. Grounding fix ("only what the books say")

The citation sanitizer is inert when retrieval returns no chunks, so an ungrounded turn could invent a verse. Fixed deterministically: when nothing is retrieved (and it's not a greeting), the code injects "NO SCRIPTURE WAS RETRIEVED — do not quote or invent any verse; comfort without one." This is the code-side half of the authenticity guarantee.

## 6. Gating (important)

Memory and the companion behaviour only run when the **`companion` profile is the active one** (`stage_result["companion"]`, set in `generate_stream`). Deploying this branch changes **nothing** for v13/v14 users. The only switch that turns the new engine on is activating the `companion` profile in the admin console — reversible by pointing back to v13.

## 7. Files changed (branch `feat/companion-memory`)

| File | Change |
|---|---|
| `app/services/chat_flow.py` | New `EXPLAIN` stage + `decide_companion_stage()` (transcript-driven; verse-less deities exempt). |
| `app/services/llm.py` | `_COMPANION_PROFILES`; branch to `decide_companion_stage`; `EXPLAIN` directive; grounding "no scripture" note; memory injection (gated on companion); `summarize_memory_note()` (cheap model); `stage_result["companion"]`. |
| `app/routers/chat.py` | Load memory at session start; pass to `generate_stream`; fire background `update_memory` after each reply (gated on companion). |
| `app/services/devotee_memory.py` | **New.** Per-(uid, deity) storage in `harehare-ai`, summariser, `delete_memory`. |

Compiles clean (`python -m py_compile`). Not committed/pushed by the author yet.

## 8. To test / ship (all reversible)

1. Review + merge the branch (PR).
2. Create a Firestore prompt profile id **`companion`** — text in the shared drive: `AI Projects/HareHare/Development/Prompts/V4 Redesign/11 - Companion Universal Prompt`. Easiest: duplicate the `v14` profile, replace the **system prompt**, and set the greeting to the simple **"How are you feeling today?"**.
3. **Wire `delete_memory(uid)` into account deletion** (server side — separate DB).
4. Deploy (`v*` tag / Actions "Run workflow") — safe, gated.
5. Activate `companion` (Settings → production profile) and test; compare to v13 in Live Preview + `scripts/lang_eval`. Roll back by pointing to v13.

## 9. Deferred on purpose

Per-deity **persona refinement** (worked examples that model the new flow instead of the old arc; verse/Practice-Map coverage for the common problems) is intentionally left until after the first live test — we tune the personas against real output, not in the dark. All gods get this equally.

## 10. Design docs

`AI Projects/HareHare/Development/Prompts/V4 Redesign/` — `09 New Engine (Companion Ledger)`, `10 Final Logic & Prompt`, `11 Companion Universal Prompt`, `04 memory/grounding spec`, `08 coverage & gaps`.
