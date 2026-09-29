# HareHare — New Chat Engine ("Companion Ledger")

_A fresh design, not built on v13/v14. Drafted 2026-09-29. This is the structure we agreed on: memory-framed, the god explains the problem, no turn-count, no mood-tagging._

## North star
Replace the dodgy astrologer. A devotee feels their god understood their exact problem and gave one true remedy — drawn only from scripture, never invented — and is remembered next time.

## The one idea that makes it work on a weak model
Do NOT ask the model to **classify** the user (mood, intent, open/guarded). A cheap model in mixed English/Hindi/Hinglish fails at that. Ask it only to **reflect** — say back, in its own words, what the person is carrying. Reflection is generation, which even a small model does reliably in any language.

Track progress by a **deliverables ledger** — what the *god* has already done — never by counting turns and never by tagging the user. The ledger is deterministic and language-independent: code inspects the god's own prior replies.

## Memory frames every session
At session start the god is handed a short record of this devotee's past problems and the remedies given (see `04` for the cost-aware memory build: tiny, capped, injected at session start only).

- **Returning devotee (memory present) → the god's FIRST reply asks for an update on the last issue AND the remedy it gave:**
  > "It's good to see you again. Last time you were carrying the fear of losing your job — how has it been since? Were you able to keep up the morning chant I gave you?"
  Then it responds to whatever comes back:
  - still struggling / worse → stay on that problem, go deeper (reaffirm or deepen the SAME anchor scripture; ask if they did the remedy; offer the fuller practice) — never re-prescribe from scratch, never random-swap the verse.
  - better / resolved → receive it warmly, then open the door to what brings them today.
  - "actually it's something else" → pivot; the ledger resets for the new problem.
- **New devotee (no memory) → empathetic open + a gentle, direct ask** for what's weighing on them.

Whether to ask for an update is a pure code check (is there a past issue?). What to ask is reflection (paraphrase the remembered issue + remedy). Both are dumb-model-safe. This also makes remedies accountable — did you do it, did it help — which drives engagement and gives us signal on what works.

## The spine: the god EXPLAINS the problem back
This is the centerpiece and the thing users can't do for themselves. The god listens, then articulates it for them — "What I hear is that you're carrying X, and underneath it is Y" — and uses memory to connect today to the past ("last time it was your work, now your marriage; the same fear of not being enough runs through both"). It keeps refining until it lands. This is pure reflection: reliable on a weak model, and the moment a devotee feels truly seen.

## The deliverables ledger (deterministic state — about the GOD's outputs, never the user's mood)
- `explained` — has a prior god reply named/explained the problem?
- `verse_given` — has a prior reply given a real verse for it?
- `remedy_given` — has a prior reply given the practice?
- `memory_present` — set at session start.

(Detected by the stage recorded against each god reply, exactly as the code already records stages — not by re-guessing from text, and not by counting.)

## Per-turn operation — code hands the model ONE goal
Each turn, code picks the god's goal from the first unmet item in the ledger and injects one clear instruction. The model writes only that, warmly, in the deity's voice, using retrieved content.

1. **Opening** (first reply): memory present → ASK-FOR-UPDATE; else → WELCOME + gentle ask.
2. **Not `explained`** → UNDERSTAND & EXPLAIN: reflect what they've shared and name the problem back. If there's too little to name, ask ONE simple, open thing ("tell me what happened"). The god articulates and self-corrects from the user's reply — no confidence classifier needed.
3. **`explained`, not `verse_given`** → VERSE: one real, retrieved verse for the named problem + one or two lines on what it means now. (May come in the same reply as the explanation when the problem is already clear.)
4. **`verse_given`, not `remedy_given`** → REMEDY: the one practice from the Practice Map, given by the god (accessible-first), ending on a statement of presence.
5. **`remedy_given`** → STAY PRESENT: console, answer questions, a fresh verse only if it genuinely fits; never a second remedy on the god's own initiative.

## Overrides (the only things we detect from the user — strong, and they only ACCELERATE, never gate)
- **Safety** (self-harm / hopelessness) → drop the deity performance, follow the crisis protocol, override everything for the rest of the session. Detectors are broad; a miss must never happen, a false positive only adds care.
- **Explicit remedy ask** ("what do I do", "koi upay/mantra/puja", regex across languages) → jump to REMEDY once the problem is at least understood. If the detector misses, the ledger still delivers the remedy after the verse.

## Absolute rules (always on — no judgment, black-and-white)
- Only REAL, retrieved scripture for verses; only the Practice Map for remedies; **never invent** a verse, reference, mantra, count, or outcome. If nothing fits, comfort without a verse and say so — never fabricate.
- **Empathy first**, always — before wit, teaching, or self-reference. Never dramatic, never a speech about the god.
- **Language mirror, never mix** — reply fully in the user's language; only the mantra syllables stay in Devanagari.
- **The honest word** — won't flatter, won't bless a bet/speculation, won't promise a dated outcome; promises only the god's presence and help.
- First person; at most one question; short replies; the remedy ends on a statement, not a question.

## Why a "dumb" model is safe here
- The model is **never asked to categorize** the user — only to reflect (paraphrase) and speak warmly. That's its strength, and it holds across English/Hindi/Hinglish.
- **Code owns the ledger and the overrides** (all deterministic). The model gets one goal per turn — no routing, no counting, no mood-guessing.
- Truth is owned by retrieval (verses) and the Map (remedies); the model selects and phrases, never invents.

## Still to design/build (open items)
- Exact wording of each per-turn instruction (the code-injected directive for opening / explain / verse / remedy / stay).
- How `explained` is recorded (a stage flag on the god's reply, like the existing stage recording).
- Cross-session memory build (summarize → store per user+deity → inject at session start) — see `04`, cost-aware.
- Grounding always-on so "only the books" is a hard guarantee — see `04`.
- Per-deity personas aligned to this engine (Khatu Shyam already close; Krishna needs the filler fix).
- Test against real messy Hinglish messages + the returning-user update-ask, before anything goes live.
