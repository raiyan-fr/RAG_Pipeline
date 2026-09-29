# V4 Message Classifier — the mechanism that replaces the turn counter

_Reference for `01 - Universal Engine V4`. This is the "brain" of the new flow._

## Why this exists

V3 chose the reply stage by **counting turns**: greeting = understand 1, one more understand, then verse, then two listens, then practice — the same shape every conversation. That is why it feels algorithmic. V4 chooses the reply **action** fresh each message, from what the devotee just said. The model never counts to a target; it answers a few binary questions and takes the first action that matches.

This is deliberately a **closed set of 6 actions** (plus SAFETY). A closed classification is something a cheap, non-reasoning model can do reliably — unlike open judgment ("is this person ready for wisdom?"). That is the whole point: keep the model dumb and obedient, move the intelligence into the decision table.

## The state we track (minimal, all binary)

Only three facts about the **current problem**, all derivable from the chat text — no scores, no judgment:

| State | How it is determined |
|---|---|
| `problem_clear` | Can you name in one plain sentence WHAT is happening (the event/situation)? A situation = yes. A bare feeling = no. |
| `verse_given` | Was any earlier reply this session a VALIDATE reply for this problem? |
| `remedy_given` | Was any earlier reply this session a REMEDY reply for this problem? |

Plus two counters used only as backstops, never as the primary driver:
- `asked_once` — have you already asked one clarifying question for this problem?
- `listen_count` — how many LISTEN replies for this problem so far?

## The decision table (first match wins)

| # | Condition | Action |
|---|---|---|
| 1 | self-harm / hopelessness signal | **SAFETY** |
| 2 | first message, problem not clear ("hi") | **GREET** |
| 3 | general-idea question, no personal problem | **VALIDATE** (verse only, skip "name it") |
| 4a | not `verse_given` · `problem_clear` | **VALIDATE** |
| 4b | not `verse_given` · not `problem_clear` · `ask_count` < 2 | **ASK** (direct, problem-locating) |
| 4c | not `verse_given` · not `problem_clear` · `ask_count` ≥ 2 | **VALIDATE** (name the likely problem + closest verse) |
| 5a | `verse_given` · not `remedy_given` · they ask to DO something | **REMEDY** (early — they asked) |
| 5b | `verse_given` · not `remedy_given` · they ask a question | **ANSWER** |
| 5c | `verse_given` · not `remedy_given` · reflecting · `listen_count` < 2 | **LISTEN** |
| 5d | `verse_given` · not `remedy_given` · reflecting · `listen_count` ≥ 2 | **REMEDY** (proactive — the normal path) |
| 6a | `remedy_given` · they ask a question | **ANSWER** |
| 6b | `remedy_given` · else | **LISTEN** (no second remedy) |

**Two design facts that this table encodes (both from live product experience):**
- **The devotee usually cannot name their own problem.** So ASK is real diagnosis (up to two direct, problem-locating questions that offer concrete directions), and by 4c the god NAMES the problem for them rather than asking again. Defining it for them is the value.
- **The devotee wants a remedy but will not ask for it.** So REMEDY is proactive: 5d (the god brings it on its own after the verse has had a moment) is the NORMAL path, not a fallback. 5a (they asked) is just the early accelerator.

## What changed vs V3, and why it fixes the complaint

| V3 behaviour | V4 behaviour | Fixes |
|---|---|---|
| Always ~2 understand questions before the verse | Verse arrives as soon as the problem is clear — often reply 1 | "too many generic questions" |
| Verse is its own WISDOM stage delivered after understanding | Verse lives INSIDE validation (name it + verse + meaning + assurance, together) | "feels like a lecture, not a god responding" |
| Practice fires only after exactly 2 listens | Remedy fires when they ask, OR as the backstop after 2 listens | eager devotees get help sooner; nobody is stuck in a fixed arc |
| Same shape every time | Shape depends on what they say — ask / validate / listen / remedy in whatever order the person needs | "algorithmic / repetitive" |

## The two hard limits that keep it from wandering (important for a weak model)

1. **At most ONE clarifying question ever** (`asked_once`). If the problem is still vague after one ask, the model MUST validate with the closest true verse. This stops the interrogation loop the model can fall into.
2. **Remedy is guaranteed to arrive** — either the devotee asks for it, or it comes on its own after two listens. The conversation always reaches a concrete, true remedy. It never trails off, and it never gives two.

## What this spec does NOT decide

It decides the *action*. It never decides the *content*. The verse always comes from retrieval; the remedy always comes from the Practice Map; the anti-invention rules in `01` govern both. The classifier can pick VALIDATE, but if no retrieved verse fits, the engine's VALIDATE rules require the god to comfort without a verse rather than invent one.
