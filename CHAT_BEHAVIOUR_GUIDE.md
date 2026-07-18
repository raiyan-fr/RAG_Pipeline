# Chat Behaviour Guide

How the HareHareAI chat engine decides what to say, in what language, and in what style.

---

## 1. Config Profiles — The Master Control

A **config profile** is a named bundle of three prompt templates that define the deity's entire personality and response style.

### What's inside a profile

| Field | What it controls |
|---|---|
| `system_prompt` | Core personality, rules, what the deity can/can't discuss |
| `augmented_query_template` | How retrieved scripture + the user's question are assembled into the final prompt |
| `greeting_template` | Short response when a user sends a simple greeting (hi, namaste, etc.) |

### How the active profile is picked (corrected 2026-07-17)

`resolve_live_prompt()` is what `llm.py` actually calls on every query:

1. **Base profile** — the `runtime_config/active_profile` pointer, or
   `DEFAULT_PROFILE_ID` (currently `"v12"`) if the pointer is unset/dangling.
2. **Festival overlay** — if one is marked active, it's composed **on top**
   of the base (system prompt appended; templates overridden only if the
   festival sets a non-empty one), not swapped in wholesale.
3. **Hardcoded fallback** — only if even the base profile is unresolvable.

There is **no subscription-tier branch in this path at all** —
`resolve_production_profile()`'s own docstring says festival/subscription
`active` flags are "intentionally NOT consulted" for the live prompt. (A
subscription-aware selector may exist elsewhere in the panel/admin surface,
but it does not gate what real users receive.)

Only one festival profile can be active at a time — activating a new one auto-deactivates the previous.

### Admin UI: Prompt Editor tab → manage profiles

Stored in Firestore: `config_profiles/{profile_id}`

---

## 2. RAG Context — How Scriptures Feed Into Answers

Every user message triggers a two-stage retrieval pipeline before the LLM is called.

### Stage 1 — Vector search
- The user's query is embedded (768-dim vector) and matched against the `chunks` collection using cosine similarity
- Up to **20 candidate chunks** are returned (configurable via `max_retrieval_docs`)
- Optionally filtered by deity (`metadata.god`) and book (`metadata.book`)

### Stage 2 — Reranking
- The 20 candidates are re-scored using dot-product similarity
- The top **5 chunks** are kept (configurable via `rerank_top_k`)
- The best-scoring chunk is marked with ★ in the prompt so the LLM knows to prioritise it

### How context lands in the prompt
The `augmented_query_template` in the active profile has a `{context_text}` placeholder. The 5 ranked chunks are assembled here — each one shows its title, chapter, verse, and text.

### Citation sanitizer
After the LLM responds, any scripture citation in the answer that wasn't in the retrieved chunks is automatically stripped. This prevents the model from hallucinating cross-deity references (e.g. Shiva quoting the Bhagavad Gita).

### If retrieval fails
The chat falls back to LLM-only mode with no scripture context. The deity still responds, just without grounded references.

**Key limits:**

| Setting | Default |
|---|---|
| Retrieval candidates | 20 chunks |
| Final chunks used | 5 chunks |
| Chunk size | 512 characters |
| Chunk overlap | 64 characters |

---

## 3. Language Controls — How Response Language Is Decided

Language detection is **automatic** based on the user's message text. The explicit `language` parameter sent by the client is only used as a tiebreaker.

### Detection logic (in order)

1. **Devanagari script** — if the message contains Hindi script characters (`क`, `ख`, etc.) → respond in Hindi Devanagari
2. **Romanised Hindi words** — if the message contains words from the Roman Hindi word list (see section 5) → respond in Hinglish/Hindi romanised
3. **Too short to decide** (≤2 words) → fall back to the `language` field from the client request
4. **Default** → English

### What gets injected into the prompt
A high-priority language override block is added to the system prompt:
```
LANGUAGE OVERRIDE — HIGHEST PRIORITY
[RESPOND IN HINDI DEVANAGARI SCRIPT]
```
This is appended on top of the system prompt so it overrides any language instructions inside the profile itself.

### Supported languages
Managed in the `languages` Firestore collection. Each language has a `code`, `name`, `native` name, and `active` flag.

Built-in fallback codes: `en`, `hi`, `te`, `ta`, `bn`, `mr`

---

## 4. Romanised Hindi Words — Hinglish Detection

The system maintains a curated list of ~119 Roman Hindi words used to detect when a user is writing in Hinglish (Hindi words typed in English letters).

### Examples
`kya`, `hai`, `mera`, `tera`, `krishna`, `bhakti`, `dharma`, `namaste`, `aawaz`, `pyaar`, `bhaiya`, `mandir`, etc.

### How it works
When a user types something like *"krishna ke baare mein batao"*, the system detects multiple words from this list and automatically responds in Hindi.

### Where it's stored
- **File:** `app/config_data/hindi_roman_words.json` (loaded at startup)
- **Firestore:** `admin_config/hindi_roman_words` (live updates, takes precedence over file)

### Updating the list
Via the Admin UI → Hindi Roman Words tab, or directly via `PUT /admin/api/hindi-roman-words`. Changes take effect immediately without a server restart — the in-memory set is hot-reloaded.

---

## 5. Chat History — How Conversation Context Is Kept

### Storage
Each user session has its own subcollection in Firestore:
```
chat_sessions/{session_id}/messages/{auto_id}
  role:      "user" | "assistant"
  content:   str
  timestamp: datetime
```

### How much history is used
- The last **10 turns** (= 20 messages) are loaded for each request
- History is sent to the LLM in chronological order before the current question
- Older messages are not deleted — they stay in Firestore but are simply not included in the prompt window

### Effect on responses
The model uses prior turns to understand follow-up questions ("tell me more about that"), maintain context ("you just said…"), and avoid repeating itself within a session.

### Clearing history
`ChatHistoryService.clear_session(session_id)` deletes all messages. Useful for starting a fresh conversation.

**Limit:** 10 turns (20 messages) — configurable via `max_history_turns` in `app/config.py`

---

## 6. Voice Conversation — TTS Behaviour

### How it works
The chat WebSocket streams **text only**. Voice conversion happens after the text response is received. There is no difference in how the LLM generates responses for voice vs text — same prompt, same language detection, same scripture retrieval.

### Per-deity voice configuration
Each deity has a voice profile with:

| Field | What it does |
|---|---|
| `voice` | Gemini TTS voice name (e.g. "Alnilam" for Krishna, "Charon" for Shiva) |
| `tempo` | Speech speed (0.25–3.0, default 1.0) |
| `style` | Natural language instruction describing tone, delivery, pronunciation style |

### Fallback TTS (Google Cloud Neural2)
If Gemini TTS fails, the system falls back to Google Cloud Neural2 voices, selected by language and gender:

| Language | Male voice | Female voice |
|---|---|---|
| Hindi | hi-IN-Neural2-B | hi-IN-Neural2-A |
| English | en-IN-Neural2-B | en-IN-Neural2-A |
| Telugu | te-IN-Standard-B | te-IN-Standard-A |
| Tamil | ta-IN-Neural2-D | ta-IN-Neural2-C |
| Bengali | bn-IN-Wavenet-B | bn-IN-Wavenet-A |
| Marathi | mr-IN-Wavenet-A | mr-IN-Wavenet-A |

### Updating voice profiles
Admin UI → Voice Profiles tab, or via `POST /admin/api/voice-profiles/{deity}`.
Changes stored in `voice_profiles/{deity_key}` in Firestore.

---

## 7. Pooja Recommendation

The deity recommends pooja **automatically** when the user's message matches a trigger. No prompt editing is required.

### What triggers it
Any message containing words from these categories:

| Category | Examples |
|---|---|
| Life events seeking blessing | naukri, job, shaadi, bimari, bachcha, pariksha, result, vyapar |
| "What exactly should I do?" (treated as direct pooja intent) | kya karun, kya karna chahiye, what should I do, tell me exactly what to do, remedy/upay |
| Emotional distress | bahut dukh, bahut pareshan, very sad, depressed |
| Devotion / connecting | pooja, puja, mandir, darshan, bhakti, aarti, pranam |

### What it says
- **Direct pooja intent** (including "what should I do?"): the answer prioritizes pooja guidance from ingested scripture context and recommends one concrete ritual with: name, when to do it, how to do it (simple steps), and expected benefit.
- **Indirect trigger** (problem statement): one pooja nudge sentence is woven into the closing.

Example direct output style:

> *"Tumhare iss sankat ke liye Somvar Rudrabhishek karo. Isse pratahkal Shivling par jal, doodh aur belpatra chadhaao, fir Mahamrityunjaya mantra ka 108 baar jap karo. Is vidhi se bhay aur rukavat dheere dheere kam hoti hai."*

Example indirect nudge style:

> *"Agar mann kare, mere naam ki pooja mein aao — main wahan bhi hoon."*

### What it never does
- Repeats within the same session (once a pooja mention has appeared, it won't fire again)
- Appears as a standalone paragraph or call-to-action
- Fires on intellectual questions ("what is karma?", "explain dharma")
- Uses words like "book", "product", "service", or "offer"

### Where this lives in code
`app/services/llm.py` → `_build_pooja_hint()`, `_POOJA_DIRECT_QUERY_RE`, `_POOJA_TRIGGER_RE`.

`app/routers/chat.py` → secondary pooja retrieval supplement. For trigger matches, the router runs an additional retrieval pass using `pooja vidhi upay {query}` (or the query as-is when pooja terms are already present) and merges those chunks into context.

---

## 8. Quick Reference — Key Limits

| Setting | Default | Where to change |
|---|---|---|
| Chat history turns | 10 turns | `app/config.py → max_history_turns` |
| Max retrieval candidates | 20 chunks | `app/config.py → max_retrieval_docs` |
| Final chunks used in prompt | 5 chunks | `app/config.py → rerank_top_k` |
| Chunk size | 512 chars | `app/config.py → chunk_size` |
| Chunk overlap | 64 chars | `app/config.py → chunk_overlap` |
| Roman Hindi word list | ~119 words | Admin UI or Firestore `admin_config/hindi_roman_words` |
| Active festival profiles | 1 at a time | Admin UI → Prompt Editor |
| Gemini TTS tempo range | 0.25 – 3.0 | Admin UI → Voice Profiles |

---

## 9. How Everything Fits Together (Per Request)

```
User message arrives
        │
        ├─ Load active config profile (festival → subscription → base → fallback)
        ├─ Detect language (Devanagari → Roman Hindi words → client param → English)
        ├─ Load last 10 turns of chat history
        ├─ Embed query → KNN search (top 20) → rerank (top 5 chunks)
        ├─ If pooja-trigger matched: run secondary pooja-focused retrieval and merge chunks
        │
        ▼
  Assemble prompt:
    system_prompt (from profile)
  + language override block
  + chat history (last 20 messages)
  + augmented_query_template filled with:
      {context_text}  ← top 5 scripture chunks
      {lang_instruction}
      {query}         ← user's message
        │
        ▼
  LLM streams response
        │
        ├─ Citation sanitizer strips hallucinated references
        └─ Text sent to client → TTS converts to audio (client-side)
```
