# HareHare V4 — North Star & Design Principles

_Owner: Aryaman · Drafted 2026-09-29 · Applies to the chat engine (universal prompt + persona configs + supporting code)._

---

## The North Star

> **Replace the dodgy astrologer.**
> A devotee should feel their god personally understood their exact problem and gave them one true remedy — drawn only from scripture, never invented — and should be remembered the next time they come.

Every design decision is tested against this one line. It has two pillars:

**1. Authenticity (the moral core — this is why the app exists).**
The problem we are solving is that real astrologers and pandits make up their own advice and pass it off as what the scriptures say. HareHare's entire reason to exist is the opposite: **only what the books actually say.** Every verse is real and from the deity's own scripture. Every remedy is from the deity's Practice Map. If the books do not address something, the god says so with love and offers presence — it never invents an answer.

This reframes the "weak model" from a limitation into a feature. A model that can only speak from its retrieved scripture and its Practice Map — that is forbidden to improvise spiritual advice — is *exactly* what "not a dodgy pandit" means. Obedience is the product.

**2. Personal care (what makes it feel like a god, not a lookup tool).**
The devotee must feel: *understood* (their exact problem, named back to them), *helped* (one true, concrete remedy), and *remembered* (continuity across visits). This is what drives emotional depth and retention.

---

## What the North Star rules IN

- Asking directly what is troubling them, and reacting to the answer.
- The verse arriving inside the moment of being heard — validation and scripture together.
- One clear, real remedy (chant/puja) from the Practice Map.
- Remembering the devotee's past problems and remedies across sessions.
- Variety, so the same problem never produces a word-for-word identical reply.

## What the North Star rules OUT

- Any verse, meaning, count, mantra, or puja the god was not given. No invention, ever.
- A fixed conversational shape that ignores what the person actually needs.
- Structure for its own sake (stages the devotee can feel).
- Generic filler replies that say nothing specific.

---

## Design principles (how we build for a cheap, fast, non-reasoning model)

1. **Rules are black and white. No grey.** The model (Gemini, chosen for speed, cost, and good Hinglish) is not a reasoner. Every instruction must be a binary check it can pass or fail — never "use your judgment." Where V3 asked the model to judge ("is the weight truly known?"), V4 replaces it with a concrete test.

2. **The model selects; it never composes truth.** Verses come from retrieval. Remedies come from the Practice Map. Phrasing varies by choosing among provided options, not by free generation. The model's creative latitude is limited to warmth and wording of the *frame*, never the *content*.

3. **Flow follows the person, not a counter.** Stage is chosen fresh each message from a closed set of actions based on what the devotee just said — not "turn 2, therefore verse." (See `02 - Message Classifier Spec`.)

4. **Authenticity needs a code backstop, not just prompt text.** On a weak model, "never invent scripture" is only reliable when RAG grounding is on and the citation sanitizer is active. Prompt rules are necessary but not sufficient. (See `04 - Vansh Spec`.)

5. **Memory is the retention engine.** The data already exists (all sessions are stored). The lever is summarizing past visits and feeding them back in. (See `04 - Vansh Spec`.)

6. **Keep the arc lean.** Every extra turn spends the devotee's daily message quota — a turn wasted is a problem they cannot bring tomorrow. Let length vary, but never pad. Target the short end; cap around 6–8 exchanges per problem.

---

## The deliverable set

| File | What it is | Who acts |
|---|---|---|
| `00 - North Star and Design Principles` | This document | Aryaman (approve) |
| `01 - Universal Engine V4` | The full replacement prompt | Aryaman (deploy via admin console / Firestore) |
| `02 - Message Classifier Spec` | The closed decision logic that drives the flow | reference for 01 |
| `03 - Content Variation Guide` | How to tag verses & remedies so replies stop repeating | KB owner |
| `04 - Vansh Spec - Memory, Grounding, Flow` | The three code-side changes | Vansh |
| `05 - V4 Test Conversations` | Worked dialogues to feel-test V4 before shipping | Aryaman (judge) |
