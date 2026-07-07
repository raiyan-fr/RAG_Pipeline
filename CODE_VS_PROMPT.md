# Chat / LLM — Code-side vs Prompt-side Functionality

How every chat/LLM behaviour in the RAG engine is enforced:

- **CODE** = deterministic Python. Runs no matter what the model outputs. Cannot be "disobeyed".
- **PROMPT** = text instructions the model is *asked* to follow. Soft — obeyed probabilistically, no guarantee.

Files: `app/services/llm.py`, `app/routers/chat.py`, `app/services/retrieval.py`,
`app/services/prompt_deities.py`, `app/services/deity_profile_service.py`,
`app/services/prompt_defaults.py` (V11 is live), `app/services/language_config.py`,
`app/routers/admin_api_v2.py`, `frontend/src/pages/DeityPersonasPage.jsx`.

---

## Master table

| # | Feature | CODE-side | PROMPT-side |
|---|---|---|---|
| 1 | **Deity identity / persona / voice** | Picks *which* persona (`resolve_persona` + `GOD_ALIASES`, `prompt_deities.py:493`); layering order (`llm.py:953`) | Identity, personality, speech style text (`prompt_deities.py:167`) |
| 2 | **Scripture canon (allowed / forbidden)** | Sanitizer strips bad citations — **only when RAG chunks exist** (`_sanitize_response_citations`, `llm.py:230`). Inert in LLM-direct mode | `allowed_scriptures` / `forbidden_scriptures` rendered as text (`prompt_deities.py:95`). Prompt-only right now |
| 3 | **Which model / provider runs** | `_select_provider()` `llm.py:733` — lang tag → GLM vs Gemini; admin override → OpenRouter/Vertex | — |
| 4 | **Provider fallback on error** | `_provider_stream_with_fallback()` `llm.py:800` — retry on default if nothing emitted yet | — |
| 5 | **RAG on/off + retrieval** | Master toggle `chat.py:192`; KNN search, top-k=5, dedup, deity→corpus mapping (`retrieval.py`) | — |
| 6 | **Contextual retrieval query** | `build_contextual_query()` `retrieval.py:58` — folds last 3 user turns into embedding | — |
| 7 | **Grounding policy (quote from chunks)** | Only the trigger `if context_chunks` `llm.py:1049` | "quote from CONTEXT, don't fabricate" text |
| 8 | **Greeting vs normal turn** | `_is_simple_greeting()` hardcoded set `llm.py:706`; `is_first_turn` from history length | Greeting wording, "greet only once" (RULE 3) |
| 9 | **Conversation flow (5 stages: UNDERSTAND→WISDOM→PRACTICE→LISTEN→ANSWER)** | — | Entire prompt state-machine (`V11_SYSTEM_PROMPT`) |
| 10 | **"Wisdom already given → shorten" guard** | `_wisdom_already_given()` `llm.py:1011` detects prior verse/long reply, injects brevity line | The "return to listening, ~35 words" text it injects |
| 11 | **"User wants a verse" detector** | `_wants_scripture_content()` regex `llm.py:395` (stands down guard #10) | — |
| 12 | **Word / length limit** | Hard cap `max_words=140` + sentence-boundary drain `llm.py:876` (verse lines exempt) | Soft targets ~27/35/100/130/150 per stage |
| 13 | **Crisis / self-harm handling** | Nothing — no code detection at all | 100% prompt: "SAFE MESSAGING HIGHEST PRIORITY", survival-vs-processing test |
| 14 | **Chain-of-thought leak suppression** | `_SUPPRESS_RE` / `_PARTIAL_MARKERS` strip "INTERNAL THOUGHT:/I should/…" `llm.py:1071` | "Never output reasoning" (redundant backup) |
| 15 | **Verse blockquote format** | Word-counter exempts `>` lines; sanitizer parses them | Format spec: first-person intro, `>` every line, meaning after |
| 16 | **Verse chapter.verse numbers** | `_strip_citation_verse_numbers()` + Firestore `show_verse_numbers` toggle `chat.py:261` | "don't fabricate a number, omit if unsure" |
| 17 | **Follow-up suggestion chips** | Separate no-system-prompt call, JSON parse, 2×60 char cap (`generate_suggestions()` `llm.py:638`) | Mini-prompt: "2 brief questions" + script rule |
| 18 | **Chat history / memory** | `get_history` / `add_message`, ordering, persistence (`chat.py:288`) | "read history, never repeat" (repetition rule) |
| 19 | **Practice / puja recommendation (once per session)** | — | Prompt-only: "one practice, Turn 3 only, never twice", no sales words |
| 20 | **Name-exactness, first-person "I", no-repetition** | — | Prompt RULES 1/4 + repetition rule |
| 21 | **Prompt source / festival overlay** | `resolve_live_prompt()` Firestore base+festival, string-cache model (`llm.py:421`); fallback to hardcoded V11 | The prompt text itself |
| 22 | **Language (detect + enforce)** | Detection = code (`_detect_lang_instruction` `llm.py:560`: regex/wordlists/unicode; Indic scripts `llm.py:52`; neutral-word masking) | Enforcement = injected LANGUAGE OVERRIDE (`llm.py:948`) + RULE 2 |
| 23 | **Auth / uid gating** | WS auth, uid required, api-key validate (`chat.py`); token deduct upstream in server | — |
| 24 | **Per-deity persona overlay (admin edits)** | `deity_profile_service.overlay_persona()` — Firestore deltas over code defaults, 5s TTL cache, per-field | The overlaid text becomes the persona prompt |
| 25 | **Per-deity Puja / Practice source** *(NEW — `feat/deity-persona-puja`)* | New `practice_source` field threaded through dataclass → overlay `_STR_FIELDS` → API upsert → frontend Section (see below) | The `YOUR PRACTICE SOURCE:` block rendered into the deity's identity prompt; replaces Shiva's `behavior_overrides` puja hack |

---

## The pattern

- **CODE owns** plumbing + hard safety nets + detection: routing, retrieval, word cap,
  thought-suppression, citation-sanitizing, language detection, auth.
- **PROMPT owns** behaviour + judgment: persona, scripture canon, conversation stages,
  crisis handling, tone, practice recommendation.

### Prompt-only, no code backstop (can't be enforced if the model ignores it)
- **#2** scripture canon (in LLM-direct mode the sanitizer is inert)
- **#9** conversation flow
- **#13** crisis / self-harm handling
- **#19 / #25** practice & puja rules

---