# Chat / LLM — Code-side vs Prompt-side Functionality

How every chat/LLM behaviour in the RAG engine is enforced:

- **CODE** = deterministic Python. Runs no matter what the model outputs. Cannot be "disobeyed".
- **PROMPT** = text instructions the model is *asked* to follow. Soft — obeyed probabilistically, no guarantee.

Files: `app/services/llm.py`, `app/routers/chat.py`, `app/services/retrieval.py`,
`app/services/prompt_deities.py`, `app/services/deity_profile_service.py`,
`app/services/prompt_defaults.py` (default is now `"v12"`, `DEFAULT_PROFILE_ID`
in `config_profile_service.py` — see correction below),
`app/services/language_config.py`, `app/routers/admin_api_v2.py`,
`frontend/src/pages/DeityPersonasPage.jsx`.

> **Corrected 2026-07-17.** Every `llm.py:LINE` citation below was re-verified
> against current code — the file grew from ~1071 lines (when this doc was
> written) to 1667 lines, so most had drifted. Citations into
> `prompt_deities.py`/`retrieval.py`/`chat.py` were spot-checked but not all
> individually re-verified; grep the symbol name if a specific line looks off
> rather than trusting the number blindly. Row #9's stage count/order and row
> #21's default-profile version were also wrong (see corrections inline).

---

## Master table

| # | Feature | CODE-side | PROMPT-side |
|---|---|---|---|
| 1 | **Deity identity / persona / voice** | Picks *which* persona (`resolve_persona` + `GOD_ALIASES`, `prompt_deities.py`); layering order (`_load_deity_persona`, `llm.py:834`) | Identity, personality, speech style text (`prompt_deities.py`) |
| 2 | **Scripture canon (allowed / forbidden)** | Sanitizer strips bad citations — **only when RAG chunks exist** (`_sanitize_response_citations`, `llm.py:301`). Inert whenever retrieval returns nothing (not "LLM-direct mode" — that's no longer the standing default, see `DEITY_PROMPT_LAYER.md`) | `allowed_scriptures` / `forbidden_scriptures` rendered as text (`prompt_deities.py`). Prompt-only right now |
| 3 | **Which model / provider runs** | `_select_provider()` `llm.py:1115` — lang tag → GLM vs Gemini; admin override → OpenRouter/Vertex | — |
| 4 | **Provider fallback on error** | `_provider_stream_with_fallback()` `llm.py:1182` — retry on default if nothing emitted yet | — |
| 5 | **RAG on/off + retrieval** | Master toggle `chat_settings_service.resolve_rag_enabled()`, called `chat.py:193` (default `rag_enabled=True`); KNN search, top-k=5, dedup, deity→corpus mapping (`retrieval.py`) | — |
| 6 | **Contextual retrieval query** | `build_contextual_query()` `retrieval.py:65` — folds last 3 user turns into embedding | — |
| 7 | **Grounding policy (quote from chunks)** | Trigger on `context_chunks` presence in `generate_stream()`, `llm.py:1246` | "quote from CONTEXT, don't fabricate" text |
| 8 | **Greeting vs normal turn** | `_is_simple_greeting()` hardcoded set `llm.py:1088`; `is_first_turn` from history length | Greeting wording, "greet only once" (RULE 3) |
| 9 | **Conversation flow — corrected: 4 stages, UNDERSTAND→WISDOM→LISTEN→PRACTICE** | Stage machine now lives partly in code (`chat_flow.py`) — stage is persisted per chat-history message, not re-derived from prompt output alone | Per-stage prompt behavior (`prompt_defaults.py`, default bundle `"v12"`) |
| 10 | **"Wisdom already given → shorten" guard** | No longer a standalone function — inline in `generate_stream()`'s "deterministic post-guidance brevity guard", `llm.py:1427` | The "return to listening" brevity text it injects |
| 11 | **"User wants a verse" detector** | `_wants_scripture_content()` regex `llm.py:618` (stands down guard #10) | — |
| 12 | **Word / length limit** | Hard cap `max_words=140` + sentence-boundary drain `llm.py:1274` (verse lines exempt) | Soft targets ~27/35/100/130/150 per stage |
| 13 | **Crisis / self-harm handling** | Nothing — no code detection at all | 100% prompt: "SAFE MESSAGING HIGHEST PRIORITY", survival-vs-processing test |
| 14 | **Chain-of-thought leak suppression** | `_SUPPRESS_RE` / `_PARTIAL_MARKERS` strip "INTERNAL THOUGHT:/I should/…" `llm.py:1495` | "Never output reasoning" (redundant backup) |
| 15 | **Verse blockquote format** | Word-counter exempts `>` lines; sanitizer parses them | Format spec: first-person intro, `>` every line, meaning after |
| 16 | **Verse chapter.verse numbers** | `_strip_citation_verse_numbers()` `llm.py:535` + `chat_settings_service.resolve_show_verse_numbers()` toggle, called `chat.py:276` | "don't fabricate a number, omit if unsure" |
| 17 | **Follow-up suggestion chips** | Separate no-system-prompt call, JSON parse, 2×60 char cap (`generate_suggestions()` `llm.py:1020`) — uses `vertex_llm_model`/`openrouter_suggestions_model`, a *different* model setting than the main chat reply | Mini-prompt: "2 brief questions" + script rule |
| 18 | **Chat history / memory** | `get_history` (`chat_history.py:45`, called `chat.py:177`) / `add_message` (`chat_history.py:67`, called `chat.py:303`), ordering, persistence | "read history, never repeat" (repetition rule) |
| 19 | **Practice / puja recommendation (once per session)** | — | Prompt-only: "one practice, Turn 3 only, never twice", no sales words |
| 20 | **Name-exactness, first-person "I", no-repetition** | — | Prompt RULES 1/4 + repetition rule |
| 21 | **Prompt source / festival overlay** | `resolve_live_prompt()`, called `llm.py:814` — production base pointer (`DEFAULT_PROFILE_ID`, now `"v12"`) + optional festival overlay, cached; fallback to hardcoded default only if even the base is unresolvable. Subscription tier is not part of this resolution at all | The prompt text itself |
| 22 | **Language (detect + enforce)** | Detection = code (`_detect_lang_instruction` `llm.py:942`: regex/wordlists/unicode; non-Devanagari Indic scripts `llm.py:71`; neutral-word masking) | Enforcement = injected LANGUAGE OVERRIDE + RULE 2 |
| 23 | **Auth / uid gating** | WS auth, uid required, api-key validate (`chat.py`); token deduct upstream in server | — |
| 24 | **Per-deity persona overlay (admin edits)** | `deity_profile_service.overlay_persona()` — Firestore deltas on `deity_mappings/{god}` over code defaults (`prompt_deities.py`), TTL cache, per-field | The overlaid text becomes the persona prompt |
| 25 | **Per-deity Puja / Practice source** | `practice_source` field threaded through dataclass → overlay `_STR_FIELDS` → API upsert → frontend Section | The `YOUR PRACTICE SOURCE:` block rendered into the deity's identity prompt; replaces Shiva's `behavior_overrides` puja hack |

---

## The pattern

- **CODE owns** plumbing + hard safety nets + detection: routing, retrieval, word cap,
  thought-suppression, citation-sanitizing, language detection, auth.
- **PROMPT owns** behaviour + judgment: persona, scripture canon, conversation stages,
  crisis handling, tone, practice recommendation.

### Prompt-only, no code backstop (can't be enforced if the model ignores it)
- **#2** scripture canon (the sanitizer is inert whenever retrieval returns no chunks)
- **#9** conversation flow (behavioral shape; stage tracking itself is code)
- **#13** crisis / self-harm handling
- **#19 / #25** practice & puja rules

---