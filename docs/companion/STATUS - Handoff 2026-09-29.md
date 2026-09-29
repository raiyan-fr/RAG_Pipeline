# HareHare Chat Redesign — Handoff / Status (2026-09-29)

_Where we are, so we can resume tomorrow. Nothing is live — no code changed, no commits, no deploys, no admin-panel toggles._

## The decision we landed on
Build a **fresh engine** ("Companion Ledger" — see `09 - New Engine - Companion Ledger.md`), NOT another version of v13/v14. Core:
- **Reflect, don't classify.** The weak model only paraphrases what the user says (works in English/Hindi/Hinglish); it is never asked to tag mood/intent.
- **Progress by a deliverables ledger** (what the god has delivered: explained? verse? remedy?) — NOT by turn count, NOT by mood-tagging.
- **Memory-framed**, and a **returning devotee is asked for an update** on their last issue + the remedy given.
- **The spine is the god explaining the problem back** to the user.
- **Chips: dropped entirely.**

## DONE
- Read the LIVE system end-to-end: universal V13 prompt, live personas (Krishna, Khatu Shyam), and the deployed code.
- Established the facts (see `08`): live chat runs **v13**; a **v14 "read the moment"** engine is deployed but **switched OFF**; deploy = push a `v*` tag / GitHub Actions; live tag **v1.1.32** on branch `deployment`; service = rag-engine, Cloud Run asia-south1, GCP `harahareai` / Firebase `harehare-d441a`.
- Confirmed key facts: `chat_history.py` is per-session only (**no cross-session memory**); chips (`generate_suggestions`) currently produce **questions aimed at the god**; citation sanitizer is **inert without RAG chunks** (grounding hole); Krishna's live persona still endorses the **"na?/suno" fillers** the engine bans; Khatu Shyam's persona is excellent and already close to the new design.
- Cloned `rag-engine` and `server` repos locally under `AI Projects/HareHare/Development/` (read-only; nothing changed).
- Wrote the design set in `AI Projects/HareHare/Development/Prompts/V4 Redesign/`:
  - `00` North Star · `03` content variation (memory-driven, not random) · `04` code spec (memory cost-aware, grounding; chips dropped) · `08` verified coverage & gaps · **`09` the new Companion Ledger engine (the agreed structure)** · this STATUS.
  - (Earlier drafts `01/02/05/06/07` are superseded framing from before the fresh-engine decision — keep for reference but `09` is the current direction.)

## TO DO (next session)
1. **Write the exact per-turn instructions** for the Companion Ledger engine: the opening (returning-update-ask + new-user welcome), and the code-injected directive for each ledger goal (explain / verse / remedy / stay). Black-and-white wording.
2. **Decide how `explained` is recorded** (a stage flag on the god's reply, like the existing stage recording) — so the ledger is deterministic.
3. **Cross-session memory build** (the retention + returning-update-ask feature): summarize each session → store tiny record per (user, deity) → inject at session start only. Cost-aware. Code in `rag-engine` (`chat_history` + `llm.generate_stream`). Delete on account deletion.
4. **Grounding always-on** so "only the books" is a hard guarantee (RAG on for all chat turns; sanitizer active; on empty retrieval, no verse).
5. **Persona alignment** to the new engine: fix Krishna's filler drift; keep Khatu as the model; then Ambe Maa, Ma Kaali, Shiva, Sai Baba, Maata Rani (all live in the admin console).
6. **Test** against real messy Hinglish + the returning-user update-ask in the admin panel Live Preview + `scripts/lang_eval.py`, BEFORE any activation.

## Hard rules for whoever picks this up
- No changes to the live app, no commits, no deploys, no admin-panel production toggles — until it's proven and Aryaman signs off.
- Reading the code/admin panel is fine; the admin panel (Firestore) is the real source of truth for prompts/personas/active-profile.
- Deploy control (when approved): push a `v*` tag or GitHub Actions "Run workflow"; activation of a prompt version = admin panel Settings → production profile (reversible).
