# V4 — Code-side spec for Vansh

_Three changes in the RAG engine to support HareHare V4. Ordered by priority. File/line refs are from `Hard code elements.md`._

_Context: V4 rewrites the chat so it (a) speaks ONLY from real scripture and the Practice Map — never invented advice (this is the product's whole reason to exist), (b) drives the conversation from what the devotee says rather than a turn counter, and (c) remembers the devotee across sessions. (a) and (c) need code. (b) is prompt-only but must not be fought by old code assumptions._

---

## Priority 1 — Cross-session memory (retention)

**Goal:** when a devotee returns, the god remembers what they last carried and what remedy it gave, and greets with that continuity. This is the single biggest retention lever, and the data already exists — every session is already stored (`get_history` / `add_message`, `chat.py:288`). We are not collecting anything new; we are summarizing what's there and feeding it back.

**Design:**

1. **Store a rolling per-devotee, per-deity memory doc** in Firestore, keyed `(uid, deity)`. Keep it small — at most ~6 factual lines, so it is cheap to inject and a lightweight model can actually use it. Example stored value:
   ```
   - 2026-09-10: carried grief over father's death; gave Maha Mrityunjaya, 21× at dawn.
   - 2026-09-18: worried about losing job; gave Gita 2.47; devotee also mentioned a young daughter.
   ```

2. **Generate it with a cheap, separate extraction call** (same pattern as the suggestion-chip call, `generate_suggestions()` `llm.py:638` — no system prompt, tight instruction, JSON out). Run it when a session goes idle / ends, OR lazily the next time the devotee opens that deity. Extract ONLY: the problem(s) they described, the remedy(ies) given, and concrete facts they stated (people named, life events). **The extractor must be grounded too** — it records only what was actually said or given; it never infers or embellishes. Cap length; drop the oldest line when over cap.

3. **Inject it into the prompt** as a new placeholder `{devotee_memory}`, already wired in the V14 prompt (its own section near the top, and referenced in GREET). Assemble it in the same place the rest of the prompt is built (`llm.py` prompt assembly around `resolve_live_prompt()` `llm.py:421` and the layering at `llm.py:953`). If empty, pass an empty string — the prompt already handles "treat as first meeting".

**COST CONTROL (important — memory is a recurring per-message input cost at scale, so be deliberate):**
- **Inject memory ONLY on the first turn of a session** (the greeting / first reply), NOT on every message. Within a session the live chat history already carries context; the memory block's job is *re-entry continuity*. On all later turns of a session, pass `{devotee_memory}` as empty. This alone cuts memory token cost by roughly the turns-per-session factor. (One nuance: if new-problem detection (#19) later fires mid-session, you may re-inject once for the new problem.)
- **Hard-cap the stored memory** at ~6 short factual lines / ~300–400 characters per (user, deity). Roll off the oldest line when over cap. A small block is cheaper to inject AND a weak model uses it better.
- **Summarize cheaply and rarely** — run the extraction once when a session ends (or lazily on next open), on the cheap model, NEVER per message.
- **Store only durable, non-derivable facts** — the problem carried, the remedy given, key life facts (a named person, a bereavement). NOT the transcript (already stored), NOT small talk, NOT anything re-derivable from the session record.

4. **Privacy / lifecycle:** it is the devotee's own data under their uid. Account deletion (`/profile/me DELETE`) must also delete these memory docs. Do not expose one devotee's memory to another. (Aligns with the app's existing per-uid model.)

**Scope for v1:** per-deity memory (each god remembers your conversations with that god). A shared cross-deity "life facts" layer can come later — keep it per-deity first, it matches the "my god knows me" feeling and is simpler.

**Acceptance:** open a deity, describe a problem, get a remedy, close. Re-open the same deity → the greeting references the past problem and asks how it/the remedy has been, without re-asking what happened. `{devotee_memory}` never contains anything the devotee did not actually say.

---

## Priority 2 — Guarantee scripture-grounding (the anti-astrologer guarantee)

**The hole:** the code-side citation sanitizer that strips fabricated/wrong citations (`_sanitize_response_citations`, `llm.py:230`) is **inert in LLM-direct mode** — it only runs when RAG chunks exist (`Hard code elements.md` #2). And the grounding trigger is just `if context_chunks` (`llm.py:1049`). So when RAG is off / returns nothing, there is **no code backstop** preventing the model from inventing a verse. On a weak model, prompt rules alone ("never fabricate") are not a hard guarantee — and "only what the books say" is the entire product promise.

**Ask:**
1. **Keep RAG grounding ON for all devotional chat turns** (master toggle `chat.py:192`). A problem-sharing turn should never run in LLM-direct mode. Warmups already exist (`/chat/warmup`), so latency is manageable.
2. **When retrieval returns nothing usable, do NOT let the model free-generate a verse.** Signal "no scripture found" to the turn so the god comforts without a verse (the V4 VALIDATE action already handles this path: "the scriptures do not name this exact sorrow, but I am with you"). Better: inject a short directive on empty retrieval, e.g. "NO SCRIPTURE WAS FOUND FOR THIS — do not quote any verse this turn."
3. **Keep the sanitizer active whenever a verse is present.** If feasible, extend a minimal citation check to run even in the rare direct path.

**Acceptance:** across a test set of off-canon / obscure problems, the god never produces a verse or reference that is not in the retrieved sources. When nothing is retrieved, it comforts without inventing scripture.

---

## Priority 3 — Let the prompt own the flow (don't let old code fight V4)

V4's conversation flow is **prompt-only** by design (matches how the flow already lives in the prompt, `Hard code elements.md` #9). The classifier in the prompt (`02 - Message Classifier Spec`) chooses each reply's action from what the devotee said — it does NOT count turns. So any code that assumes the old turn-counted arc must stand down or align:

1. **Turn-counter / stage assumptions:** if any hardcoded "understand turns = N" or stage-tracking logic exists (the V3 doc referenced a `chat_flow.py` with `UNDERSTAND_TURNS=2`; it is not in the file list here — confirm whether it is live). If it exists, disable it or make it pass-through. V4 must be free to give the verse on reply 1 when the problem is clear.
2. **"Wisdom already given → shorten" guard** (`_wisdom_already_given()` `llm.py:1011`): this injects a brevity line after it detects a prior verse. It should still work with V4 (a VALIDATE reply contains the verse), but verify it keys off "a verse was given," not off a specific old stage name, so it triggers correctly after VALIDATE and not before.
3. **"Wants a verse" detector** (`_wants_scripture_content()` `llm.py:395`): still useful — maps to V4's step-3 general-question path. No change expected; just confirm it doesn't force a verse when retrieval is empty (see Priority 2).
4. **Predictive chips — DROPPED (Aryaman, 2026-09-29).** No chips at all. The god leads the conversation directly (asks, draws out) instead of offering tap-suggestions. Action: turn OFF the suggestion call (`generate_suggestions()`, llm.py:1214) and remove the chip row from the client UI. Nothing to design here — just remove it.
5. **Retrieval boost by problem-type (optional):** if `build_contextual_query()` (`retrieval.py:58`) can boost/filter by the classifier's problem-type, the 5 returned chunks are richer and variation improves (see `03`). Nice-to-have.

**Acceptance:** a devotee whose first message is a clear problem gets the named validation + verse on reply 1 (no forced questions). No code truncates or reorders that.

---

## What Aryaman can do without you

The V4 prompt itself (`01 - Universal Engine V4`) is deployable via the admin console / Firestore prompt doc (`resolve_live_prompt()` `llm.py:421`), and the content tagging (`03`) is KB work. So the flow change, the verse-in-validation change, and the variation work can ship independently of this spec. Priorities 1 and 2 above are the parts that need you — memory (retention) and the grounding guarantee (authenticity).
