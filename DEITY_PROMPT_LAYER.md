# Deity Prompt Layer

> **Corrected 2026-07-17.** This doc's "retrieval is paused, LLM-direct" framing
> and its "V11 (LIVE)" version claim are both stale — they describe a specific
> earlier snapshot, not current state. **Retrieval is on by default**
> (`rag_enabled=True` in `chat_settings_service.py`) — LLM-direct was a
> testing configuration, not the standing mode. **The live default profile is
> now `"v12"`** (`DEFAULT_PROFILE_ID` in `config_profile_service.py`), with a
> v13 bundle already authored. The current stage machine
> (`chat_flow.py`) is **UNDERSTAND → WISDOM → LISTEN → PRACTICE** (4 stages,
> this order — not the 5-stage `.../PRACTICE/LISTEN/ANSWER` version described
> below for V11). The persona-overlay mechanics below (per-deity system
> prompt composition, `deity_mappings/{god}` overrides) remain accurate — only
> the retrieval-off and version-number framing is out of date.

How each deity gets its own voice and scripture canon in the chat,
without duplicating the whole system prompt per deity.

> **Domain:** RAG chat prompt composition. Sibling docs: `RAG_ADMIN_PANEL.md`
> (prompt/version management), `../ARCHITECTURE.md` (system flows).

## Why this exists (historical framing — see correction above)

At the time this was written, retrieval was paused and the chat ran
**LLM-direct** (the model answers and quotes scripture from its own
knowledge; no chunks retrieved). Two consequences drove this whole design:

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
| **Base engine** (`v11`, live) | behaviour: 5-stage flow (UNDERSTAND/WISDOM/PRACTICE/LISTEN/ANSWER), crisis detection, language detection, safe-messaging, word limits, formatting | `config_profiles/v11` in Firestore (live, `DEFAULT_PROFILE_ID="v11"`) — seeded from `prompt_defaults.V11_*`. Human-readable copy: `Universal Deity Engine v11.md` |
| **Deity identity** | identity: voice, personality, scripture canon (allowed/forbidden), per-scripture speaker/listener, worked examples, behaviour overrides | `app/services/prompt_deities.py` (`DEITY_PERSONAS`), overlaid per-field by admin edits in `deity_mappings/{god}` |

`prompt_deities.py` is the **source of truth** for the deity layer; `llm.py` only
imports and renders it into the `_DEITY_PERSONALITY` string surface. That
separation is what lets Phase B move the deity layer into Firestore/admin without
touching `llm.py`.

### Base version history: V6 → V7 → V11 (live)

- **V6** — the original prompt; deity-neutral in claim but Krishna-flavoured in its
  examples (Gita 2.47, "maine Arjun se kaha"). Kept as a rollback profile.
- **V7** — `prompt_defaults.py` **derives V7 from V6 by asserted substring
  replacement**: strips only the Krishna examples and leaves every behavioural
  section byte-identical (a silent miss raises at import, so a Krishna example can
  never leak back). An intermediate neutral base.
- **V11** — a rewritten, fully deity-neutral stage-machine base in
  `prompt_defaults.V11_SYSTEM_PROMPT`, seeded to `config_profiles/v11`.
  `Universal Deity Engine v11.md` is the human-readable copy of this engine.
  **No longer the live default** — superseded by v12 (`DEFAULT_PROFILE_ID`),
  with a v13 bundle already authored (`prompt_defaults.py`). The stage
  machine also changed shape: current code (`chat_flow.py`) is a 4-stage
  `UNDERSTAND → WISDOM → LISTEN → PRACTICE`, not the 5-stage version V11
  originally shipped with.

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
    B["V11 base engine\n(Firestore config_profiles/v11)"] --> C
    EX["persona.examples\n(worked few-shot, late)"] --> C
    OV["persona.behavior_overrides\n(late / recency)"] --> C
    L["LANGUAGE OVERRIDE\n(detected lang, last)"] --> C
    C --> SP[system_instruction → Gemini]
```

**Order matters** (in `generate_stream`):

```
deity identity (early)  +  V11 base  +  deity worked examples (late)  +  deity behaviour override (late)  +  language override (last)
```

- Identity goes **early** — models weight opening text as "who am I".
- Worked examples + behaviour overrides go **late** — recency lets a deity override a base rule
  (e.g. Shiva drops the base's binary crisis test).
- The language override stays **last** so the detected-language rule always wins.

Unknown/unset `god` → `DEFAULT_PERSONA` (the formless divine) **and a
`deity_persona_unknown_god_fell_back_to_default` warning**, so a frontend↔RAG
god-id mismatch surfaces instead of silently going generic.

## Scripture canon — the load-bearing guard

Every `DeityPersona` declares its canon:

- `allowed_scriptures` — the only texts it may cite.
- `forbidden_scriptures` — texts it must **never** cite (primarily other deities'
  signature texts; every non-Krishna deity forbids the Bhagavad Gita, so e.g. a
  Shiva or Ambe Ma chat never drifts into the Krishna tile).

Because the sanitizer is inert in LLM-direct mode, these lines are the actual
protection, not decoration.

## Attribution: "I said" vs "about me"

Each `Scripture` carries **how** the deity may reference it — a correctness point
that's easy to get wrong:

| Mode | Field | Renders as | Examples |
|---|---|---|---|
| Deity **spoke** it to someone | `addressed_to="X"` | *"I said to X —"* | Gita→Arjun, Srimad Bhagavatam(Uddhava Gita)→Uddhava, Shiv Puran→Parvati, Devi Bhagavatam(Devi Gita)→Himalaya |
| Text is **about** the deity | `about_deity=True` | *"as it is sung of me / mere baare mein"* — **never** "I said" | Sri Suktam, Ganapati Atharvashirsha, Devi Mahatmya (Durga Saptashati), Karpuradi Stotra |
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

## Roster — tied to the voice profiles

The live roster is the **8 gods that also have a voice profile**: `krishna`,
`shiva`, `khatoo_shyam`, `kali`, `ganesh`, `lakshmi`, `ambe_maa`,
`bangla_muki_baba`. Keep the two sides paired — a persona with no voice profile
falls back to the default TTS voice; a voice profile with no persona falls back to
the guard-less `DEFAULT_PERSONA` (no canon). `krishna`, `shiva`, `khatoo_shyam`,
`kali` and `ambe_maa` are fully authored (identity + canon + guard + worked
`examples` + `practice_source`); `ganesh`, `lakshmi` and `bangla_muki_baba` have
identity + canon + forbidden guard but still need worked `examples`.
`GOD_ALIASES` routes alternates (`durga`/`ambe` → `ambe_maa`, `laxmi` →
`lakshmi`, `ganesha` → `ganesh`, `khatushyam` → `khatoo_shyam`, `sai`/`shirdi_sai`
→ `sai_baba`, …) onto these canonical ids.

**`sai_baba` is a full V3 persona but is NOT yet on the live roster** — he has no
voice profile, no `deity_mappings` doc, no frontend `ALL_GODS` entry, and his
Knowledge Base is not ingested. See the Sai Baba checklist under Go-live.

## Go-live

The base engine has since moved past v11 — `DEFAULT_PROFILE_ID` is now
`"v12"` (`config_profile_service.py`), and the production pointer resolves
through `resolve_live_prompt()` (base + optional festival overlay; see
`docs/RAG/01-current-pipeline.md`). The deity layer (`prompt_deities.py` +
`deity_mappings` overlay) ships with the code on deploy. What remains for a
full go-live is the deploy itself
(rag-engine + rebuilt admin static bundle) and authoring worked `examples` for the
three deities that only have identity + canon so far.

### Sai Baba — remaining go-live steps

The persona, canon guard, aliases and citation aliases are in code and tested.
Everything below is data/config that a deploy alone does NOT create:

1. **Ingest the Knowledge Base.** `rag_prompt_versions/present/"Sai Baba — Knowledge
   Base v3.md"` — 53 teachings written twice (SECTION A English A1-A53, SECTION B
   Hindi B1-B53). This is his ONLY wisdom text; he composes none. Tag the chunks
   `god="sai_baba"` — if you tag them anything else, add the mapping to
   `retrieval._CORPUS_GOD_ALIASES` or retrieval silently returns zero chunks
   (the RG-H14 failure mode).
2. ~~**Voice profile**~~ — DONE in code (`_GEMINI_DEITY_CFG`, `_GOD_VOICE_CFG`,
   `_ONBOARDING_SCRIPT_DEFAULTS`). He ships **`enabled: False`**, which is what
   puts him in the panel's deity picker as "· test only" while keeping him out of
   `GET /api/gods` (`server/src/routes/gods_router.py` filters on exactly that
   field). **Flipping `enabled` to true in the Voice Profiles tab is the go-live
   switch — do it last**, after 1, 3 and 4.
3. **`deity_mappings/sai_baba` Firestore doc** — needed for the scripture pin and
   for the admin Deity Personas tab. Note RG-M89: if you set `display_name` there
   it permanently shadows the code value.
4. **Frontend `ALL_GODS` entry + artwork** — he is invisible to users until then.
   RG-M59's TEST ONLY badge lets you test him in the panel before this step. Use
   `sai_baba` as the frontend id too: `server/src/services/deity_id_map.py` passes
   unmapped keys straight through, so a matching id needs no entry there (only
   `khatoo_shyam`/`khatu_shyam` disagree today).

Note that none of this reaches the deployed admin panel until rag-engine is
deployed — the deity picker reads `GET /admin/api/voice-profiles` from the
running service, not from local code.

## Phase B — admin-editable deity personas (SHIPPED)

The deity layer is editable from the RAG admin panel. `deity_profile_service.py`
overlays per-field admin edits (stored on the existing `deity_mappings/{god}`
record) on top of the `prompt_deities.py` code defaults — delta-only, cached, code
as fallback. Endpoints: `GET/PUT/DELETE /admin/api/deity-personas`. UI: the
**Deity Personas** tab (collapsible sections + auto-grow editors), kept separate
from **Voice Profiles** (TTS voice/tempo — how the deity *sounds*, not what it
*says*). `prompt_deities.py` stays the source-of-truth fallback so a Firestore
outage still yields correct personas.
