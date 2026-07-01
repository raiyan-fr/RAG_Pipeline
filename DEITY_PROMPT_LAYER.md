# Deity Prompt Layer

How each deity gets its own voice and scripture canon in the LLM-direct chat,
without duplicating the whole system prompt per deity.

> **Domain:** RAG chat prompt composition. Sibling docs: `RAG_ADMIN_PANEL.md`
> (prompt/version management), `../ARCHITECTURE.md` (system flows).

## Why this exists

Retrieval is paused — the chat runs **LLM-direct** (the model answers and quotes
scripture from its own knowledge; no chunks are retrieved). Two consequences drive
this whole design:

1. The post-stream **citation sanitizer is inert** without retrieved chunks
   (`build_allowed_citation_titles` returns an empty set → the sanitizer is a
   no-op). So the **prompt is the only guard** keeping a deity inside its own
   scripture canon.
2. A single "one prompt for every deity" approach means the base prompt's
   *examples* leak one deity's identity onto all of them. V6's canonical example
   was the Bhagavad Gita / "maine Arjun se kaha" — correct for Krishna, wrong for
   Shiva or Durga.

The fix is a **layered prompt**: one deity-neutral *engine* + a small per-deity
*identity* layer. The engine owns behaviour; the deity owns identity and canon.

We deliberately did **not** give each deity a full copy of the ~240-line prompt —
30 deities would mean 30 copies of the three-turn/crisis/language logic and
guaranteed drift. See the `Feature: Per-deity prompt layer` Notion ticket for the
trade-off.

## The two layers

| Layer | Owns | Lives in |
|---|---|---|
| **Base engine** (`v7`) | behaviour: three-turn structure, crisis detection, language detection, safe-messaging, word limits, formatting | `config_profiles/v7` in Firestore (live) — seeded from `prompt_defaults.V7_*` |
| **Deity identity** | identity: voice, personality, scripture canon (allowed/forbidden), per-scripture speaker/listener, behaviour overrides | `app/services/prompt_deities.py` (`DEITY_PERSONAS`) |

`prompt_deities.py` is the **source of truth** for the deity layer; `llm.py` only
imports and renders it into the `_DEITY_PERSONALITY` string surface. That
separation is what lets Phase B move the deity layer into Firestore/admin without
touching `llm.py`.

### V7 = V6 minus Krishna-specific examples

`prompt_defaults.py` **derives V7 from V6 by asserted substring replacement** — it
strips only the Krishna examples (Gita 2.47, "I said to Arjun", the fixed
scripture list) and leaves every behavioural section byte-identical. A silent miss
raises at import, so a Krishna example can never leak back into the neutral base.
V6 is retained as a rollback profile.

## How a request is composed

`god` arrives on the chat websocket (`routers/chat.py` → lowercased) and flows into
`LLMService.generate_stream(..., god=...)`.

```mermaid
flowchart TD
    G["god id (websocket)"] --> RP["resolve_persona(god)\n(prompt_deities.py:\naliases + unknown fallback)"]
    RP -->|known| P[DeityPersona]
    RP -->|unknown/unset| D["DEFAULT_PERSONA\n(logs warning)"]
    P --> ID["render_identity_block()\nidentity + canon + attribution"]
    D --> ID
    ID --> C{compose system prompt}
    B["V7 base engine\n(Firestore config_profiles/v7)"] --> C
    OV["persona.behavior_overrides\n(late / recency)"] --> C
    L["LANGUAGE OVERRIDE\n(detected lang, last)"] --> C
    C --> SP[system_instruction → Gemini]
```

**Order matters** (in `generate_stream`):

```
deity identity (early)  +  V7 base  +  deity behaviour override (late)  +  language override (last)
```

- Identity goes **early** — models weight opening text as "who am I".
- Behaviour overrides go **late** — recency lets a deity override a base rule
  (e.g. Shiva drops the base's binary crisis test).
- The language override stays **last** so the detected-language rule always wins.

Unknown/unset `god` → `DEFAULT_PERSONA` (the formless divine) **and a
`deity_persona_unknown_god_fell_back_to_default` warning**, so a frontend↔RAG
god-id mismatch surfaces instead of silently going generic.

## Scripture canon — the load-bearing guard

Every `DeityPersona` declares its canon:

- `allowed_scriptures` — the only texts it may cite.
- `forbidden_scriptures` — texts it must **never** cite (primarily other deities'
  signature texts; every non-Krishna deity forbids the Bhagavad Gita, including
  Vishnu, so a Vishnu chat never drifts into the Krishna tile).

Because the sanitizer is inert in LLM-direct mode, these lines are the actual
protection, not decoration.

## Attribution: "I said" vs "about me"

Each `Scripture` carries **how** the deity may reference it — a correctness point
that's easy to get wrong:

| Mode | Field | Renders as | Examples |
|---|---|---|---|
| Deity **spoke** it to someone | `addressed_to="X"` | *"I said to X —"* | Gita→Arjun, Bhagavatam(Uddhava Gita)→Uddhava, Shiv Puran→Parvati, Devi Bhagavatam(Devi Gita)→Himalaya, Ram Gita→Lakshmana |
| Text is **about** the deity | `about_deity=True` | *"as it is sung of me / mere baare mein"* — **never** "I said" | Hanuman Chalisa, Vishnu Sahasranama, Durga Saptashati, the narrated epics |
| Neither (a practice tradition) | — | no quote attribution | Shiva's "Puja & Chanting traditions" |

Speaker→listener pairs were grounded in the source texts (see inline comments in
`prompt_deities.py`), not guessed. Adding a new book is one line, e.g.
`Scripture("Radha Rasa Sudha", addressed_to="Radha")`.

### Language is the model's job, not ours

The attribution is passed as **meaning + a trilingual phrasing template** (English
/ Hinglish / Hindi-Devanagari) plus the instruction *"in the user's current
language"*. The existing `LANGUAGE OVERRIDE` (built from the language detector,
injected last) tells Gemini which script to actually emit. So one persona serves
all three languages — no per-language forks — and the model renders
*"मेरे बारे में कहा गया है"* / *"mere baare mein"* / *"as it is sung of me"* as
appropriate.

## Adding or changing a deity

1. Add/edit a `DeityPersona` in `prompt_deities.py` (`id` must match the god id the
   frontend sends). Add alternate spellings to `GOD_ALIASES`.
2. Fill `allowed_scriptures` / `forbidden_scriptures`, set `addressed_to` or
   `about_deity` per scripture.
3. Provide a `format_example` **only** if you have an authentic verse — never
   fabricate a shloka to fill it (an empty example falls back to the base's
   schematic form).

## Go-live

The deity layer ships with the code (next deploy). To activate the **V7 base**:

```bash
python scripts/seed_profiles.py --project <PROJECT>   # no --force → creates the v7 profile, leaves the pointer
```

then flip the production pointer to `v7` in the admin **Settings** (non-destructive;
avoids clobbering admin-edited profiles). Until then the live base stays whatever
`runtime_config/active_profile` points at; the enriched deity layer (with its
forbidden-scripture guards) is already active regardless of the base.

## Roadmap — Phase B

Make the deity layer **admin-editable** by extending the existing `deity_mappings`
record (`corpus_god` / `allowed_books`) with the persona fields and adding an
editor tab, with `prompt_deities.py` remaining the fallback. Tracked in Notion.
