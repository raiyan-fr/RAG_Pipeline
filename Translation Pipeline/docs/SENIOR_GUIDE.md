# Senior Guide — Scripture RAG System Architecture

This document explains the automation system, the embedding pipeline, and the RAG optimization strategy. Written for someone who manages the embedding and retrieval side and needs to understand how the corpus preparation fits into the larger system.

---

## What problem this solves

The current system queries Gemini directly for scripture-related answers. Two issues:

1. **Cost**: Gemini Pro charges $1.25/1M input tokens and $5.00/1M output tokens. Every user query hits this.
2. **Trust**: Gemini generates answers from its training data, which may include inaccurate translations, mixed-language outputs, or hallucinated scripture references. There is no way to verify if a response is faithful to the original text.

The solution: build our own verified corpus of translations, embed them into a vector database, and use RAG to retrieve relevant passages before generating answers. The LLM then synthesizes an answer grounded in our verified data, not its training data.

---

## System overview

```
                    ┌──────────────────────────────────────────┐
                    │         CORPUS PREPARATION               │
                    │         (runs once per scripture)         │
                    │                                          │
  Scripture files   │   ┌─────────────┐    ┌──────────────┐   │
  (PDF/image/text) ─┼─▶│  pipeline.py │──▶│ translated_   │   │
                    │   │  (OpenAI)    │   │ corpus/       │   │
                    │   └─────────────┘   │ *.txt + .json │   │
                    │                      └──────┬───────┘   │
                    └─────────────────────────────┼───────────┘
                                                  │
                    ┌─────────────────────────────┼───────────┐
                    │         EMBEDDING                       │
                    │         (runs once per corpus update)    │
                    │                      ▼                   │
                    │              ┌──────────────┐            │
                    │              │ embedding.py │            │
                    │              │ (Vertex AI   │            │
                    │              │  or OpenAI)  │            │
                    │              └──────┬───────┘            │
                    │                     ▼                    │
                    │              ┌──────────────┐            │
                    │              │ Vector DB    │            │
                    │              │ (your infra) │            │
                    │              └──────┬───────┘            │
                    └─────────────────────┼───────────────────┘
                                          │
                    ┌─────────────────────┼───────────────────┐
                    │         RUNTIME (per user query)         │
                    │                     ▼                    │
                    │  User query ──▶ Embed query              │
                    │                     │                    │
                    │                     ▼                    │
                    │              Vector similarity           │
                    │              search (top K)              │
                    │                     │                    │
                    │                     ▼                    │
                    │           Retrieved passages             │
                    │           + user query                   │
                    │                     │                    │
                    │                     ▼                    │
                    │              LLM generates               │
                    │              answer (grounded)           │
                    │                     │                    │
                    │                     ▼                    │
                    │              Response to user            │
                    └─────────────────────────────────────────┘
```

The first two boxes run offline, once. Only the bottom box runs per user query. This changes the cost model dramatically.

---

## Provider split — what uses what

This is the most important thing to understand about the architecture:

```
┌───────────────────────────────┐     ┌───────────────────────────────┐
│  OPENAI  (translation only)   │     │  GOOGLE CLOUD  (everything    │
│  ─────────────────────────    │     │  else)                        │
│                               │     │  ──────────────────────────   │
│  • pipeline.py                │     │  • embedding.py (Vertex AI)   │
│  • gpt-4.1-mini              │     │  • Vector DB                  │
│  • Uses YOUR OpenAI credits   │     │  • Firebase backend           │
│  • Runs once per scripture    │     │  • Cloud Run / Cloud Functions│
│  • Output: .txt + .json files │────▶│  • RAG retrieval              │
│                               │     │  • User-facing responses      │
│  One-time cost: ~$0.60/book   │     │  • Existing EmbeddingService  │
└───────────────────────────────┘     └───────────────────────────────┘
         YOUR LAPTOP                       YOUR GCP PROJECT
```

The two sides connect through ONE thing: the `translated_corpus/` folder. OpenAI produces the files. Google Cloud reads them. There is no runtime dependency between them. You could delete your OpenAI key after corpus preparation and everything on the Google Cloud side would still work.

Nothing in your existing GCP/Firebase infrastructure needs to change for the translation step. The only integration point is feeding the translated `.txt` files into your existing `EmbeddingService`.

---

## What the corpus preparation does

The translation pipeline (`server.py` + `services/`) works as follows:

1. Accepts scripture files in any format (PDF, scanned images, text files, any language) via the Web UI at localhost:5000
2. Extracts text using pdfminer (for PDFs) or Tesseract OCR (for images)
3. Detects the source language automatically
4. Splits the text into chapters using pattern recognition (supports English, Hindi, and Sanskrit chapter markers)
5. Breaks each chapter into overlapping chunks of ~8000 characters
6. Sends each chunk to OpenAI gpt-4.1-mini with carefully tuned prompts for pure translation
7. Produces three separate files per scripture: one in English, one in Hindi, one in Sanskrit
8. Writes metadata JSON with checksums, word counts, and provenance info

The output naming convention is flat: `godName_bookName_language.txt`. This is deliberate — a flat folder structure with predictable filenames is the fastest for a vector ingestion pipeline to discover and process.

The translation prompts are tuned to produce pure single-language output. The English file contains only English. The Hindi file uses शुद्ध हिन्दी with traditional vocabulary. The Sanskrit file preserves proper grammar. No language mixing. This matters for embedding quality because mixed-language text produces noisy vectors.

---

## What the embedding pipeline does

The `embedding.py` script:

1. Discovers all translated `.txt` files in the corpus folder
2. Re-chunks them into smaller ~512 character pieces (smaller than translation chunks, optimized for retrieval precision)
3. Tracks which chapter each chunk belongs to
4. Sends chunks to an embedding model (Vertex AI `text-embedding-004` or OpenAI `text-embedding-3-small`)
5. Stores each vector with full metadata: god, book, language, chapter, character offset, source file, checksum

The chunking is sentence-aware and respects Sanskrit verse boundaries (double danda ॥) and Hindi sentence boundaries (danda ।). This means each vector represents a complete thought, not a fragment.

---

## How this connects to the existing EmbeddingService

The current codebase has an `EmbeddingService` class that wraps Vertex AI's `TextEmbeddingModel`. The new `embedding.py` provides a `VertexAIEmbedder` class that does the same thing with the same API calls:

```
Existing:  EmbeddingService._embed_batch_sync() → model.get_embeddings(texts)
New:       VertexAIEmbedder._embed_batch_sync()  → model.get_embeddings(texts)
```

The new code adds retry logic, stats tracking, and an OpenAI alternative. To integrate, either:

**Option A**: Use `embedding.py` as the ingestion script (runs separately, writes to vector DB)
**Option B**: Import `VertexAIEmbedder` into the existing service as a drop-in replacement

The vector store interface in `embedding.py` currently writes to a JSONL file. Replace the `VectorStore.upsert()` method with your actual database calls (Pinecone, FAISS, Qdrant, Weaviate — whatever the infra uses).

---

## Vertex AI vs Gemini — important distinction

These are separate services with separate billing:

| | Vertex AI Embeddings | Gemini |
|---|---|---|
| Purpose | Text → vector (for search) | Text → text (for answers) |
| Model | text-embedding-004 | gemini-pro / gemini-1.5 |
| Cost | $0.025 per 1K chars | $1.25-5.00 per 1M tokens |
| Quota | 600 req/min | 60 req/min |
| Used when | Indexing corpus + encoding queries | Generating final answer |

The embedding step is cheap regardless of provider. The expensive part is the generation step (answering user queries). With RAG, the generation call is smaller because the LLM receives pre-retrieved passages instead of searching its own knowledge — this reduces token usage and improves answer quality.

---

## Cost analysis

### One-time corpus preparation (runs once per scripture)

Using gpt-4.1-mini for translation:

| Scripture | Size | Translation cost | Embedding cost | Total one-time |
|---|---|---|---|---|
| Bhagavad Gita (18 ch.) | ~70K chars | ~$0.60 | ~$0.02 | **$0.62** |
| Single Purana chapter | ~10K chars | ~$0.10 | ~$0.003 | **$0.10** |
| Full Purana (50 ch.) | ~500K chars | ~$4.00 | ~$0.10 | **$4.10** |
| 10 complete scriptures | ~3M chars | ~$25 | ~$0.60 | **$25.60** |

This is a one-time cost. Once the corpus is built and embedded, it never needs to be re-done unless the source material changes.

### Per-query cost comparison

| Approach | What happens per query | Cost per query |
|---|---|---|
| **Current (Gemini direct)** | Send full query to Gemini, it generates from training data | $0.005-0.02 |
| **New (RAG)** | Embed query ($0.00002) + vector search (free) + send retrieved passages + query to LLM ($0.002-0.005) | **$0.002-0.005** |

RAG is 2-4x cheaper per query AND produces verifiable answers grounded in our own data.

### Embedding provider comparison (if considering switching from Vertex AI)

| Provider | Model | Dimensions | Cost per 1M tokens | Notes |
|---|---|---|---|---|
| Vertex AI | text-embedding-004 | 768 | ~$0.10 | Current setup |
| OpenAI | text-embedding-3-small | 1536 | $0.02 | 5x cheaper, higher dim |
| OpenAI | text-embedding-3-large | 3072 | $0.13 | Highest quality |

Recommendation: OpenAI `text-embedding-3-small` gives better price-performance for this use case. The higher dimensionality (1536 vs 768) generally improves retrieval accuracy for multilingual text. But if the existing infrastructure is built around Vertex AI and switching providers requires significant refactoring, the cost difference may not justify the migration effort.

---

## Translation quality guarantees

The pipeline uses purpose-built prompts for each language:

**English**: Formal scholarly prose, no transliterations, standard English deity name spellings

**Hindi**: शुद्ध हिन्दी — traditional register using formal vocabulary (अग्नि instead of आग, जल instead of पानी in sacred context), Devanagari script only, no Roman letters or English loanwords

**Sanskrit**: Classical grammar with proper vibhakti, sandhi, and samasa. If the source is already Sanskrit, it is preserved exactly. Traditional verse markers (॥ १ ॥) are maintained.

Every translation file has a metadata JSON with an MD5 checksum. If a file is modified, the checksum changes. This can be used to track which files have been embedded and which need re-embedding after updates.

---

## Metadata available for RAG filtering

Every vector in the database carries:

```json
{
    "god": "krishna",
    "book": "gita",
    "language": "english",
    "chapter": "Chapter 3",
    "char_offset": 21504,
    "checksum": "a1b2c3d4",
    "source_file": "krishna_gita_english.txt",
    "source_language": "sa"
}
```

This enables filtered vector search:

- "Search only in Krishna-related texts"
- "Search only the Sanskrit translations"
- "Search only Chapter 3 of the Gita"
- "Search across all books but only in Hindi"

The more specific the filter, the faster and cheaper the vector search, and the more relevant the retrieved passages.

---

## Recommended RAG retrieval strategy

For scripture queries, a two-stage retrieval works best:

**Stage 1 — Vector similarity search**
Embed the user query, search top-K vectors (K=10-20) with metadata filters. This returns the most semantically relevant passages.

**Stage 2 — Cross-language augmentation**
If the user asks in Hindi but the best semantic match is in the English translation, also fetch the corresponding Hindi and Sanskrit chunks (same book, same chapter, same character offset range). This gives the LLM all three language perspectives to synthesize a comprehensive answer.

The metadata fields `book`, `chapter`, and `char_offset` make this cross-language lookup possible without additional vector searches.

---

## File inventory

| File | What it does | When it runs |
|---|---|---|
| `server.py` | Web UI entrypoint — orchestrates uploads and translation | During corpus preparation |
| `services/config.py` | All pipeline settings (model, chunk size, output folder) | Config only |
| `services/pipeline.py` | Orchestrates extraction → translation → saving | Called by server.py |
| `services/translator.py` | OpenAI prompts and retry logic | Per translation chunk |
| `services/extractor.py` | PDF/OCR/text extraction | Per file |
| `services/processor.py` | Text cleaning and chapter splitting | Per file |
| `services/gdrive.py` | Optional Google Drive backup after pipeline run | If gdrive_enabled=True |
| `filename_mappings.json` | Maps messy filenames to god/book (auto-populated) | Updated automatically |
| `embedding (later).py` | Embeds translations into vectors (in progress) | Once per corpus update |
| `docs/SETUP_GUIDE.md` | Installation and usage instructions | Reference |
| `docs/SENIOR_GUIDE.md` | This document | Reference |

---

## What would need to change in the existing codebase

1. **Vector store integration**: Replace `VectorStore.upsert()` in `embedding.py` with calls to your actual vector DB
2. **Retrieval endpoint**: Add a route or function that embeds the user query, searches the vector DB with metadata filters, and returns top-K passages
3. **Prompt template**: Update the LLM prompt to include retrieved passages as context, with instructions to only answer based on provided text
4. **Generation call**: The generation step (currently Gemini) can stay as-is or switch to OpenAI — the key change is that it now receives verified passages instead of relying on training data

The corpus preparation and embedding steps run completely independently from the serving infrastructure. They produce files and vectors; the serving side reads them.
