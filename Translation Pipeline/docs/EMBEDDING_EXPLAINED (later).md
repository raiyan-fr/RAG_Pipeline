# Embedding Code — Explained

A walkthrough of every important part of `embedding.py`. Read this to understand how the embedding pipeline works, what each class and function does, and why certain decisions were made.

---

## The big picture

The embedding pipeline has 5 stages:

```
translated_corpus/*.txt
        │
        ▼
  [1] CorpusReader          ← finds all .txt files, loads their metadata
        │
        ▼
  [2] EmbeddingChunker      ← splits each file into small ~512 char pieces
        │
        ▼
  [3] VertexAIEmbedder      ← sends text to Google/OpenAI, gets back number arrays
     or OpenAIEmbedder
        │
        ▼
  [4] VectorStore           ← saves (vector + metadata) into your database
        │
        ▼
  [5] EmbeddingPipeline     ← orchestrates all 4 steps above
```

---

## EmbeddingConfig (lines ~50-80)

```python
@dataclass
class EmbeddingConfig:
    corpus_folder: str = "translated_corpus"
    provider: str = "vertexai"
    embed_chunk_size: int = 512
    embed_chunk_overlap: int = 50
    ...
```

This is just a settings container. Every tuneable value lives here so you never have to hunt through the code to change a number. The `@dataclass` decorator auto-generates `__init__` so you can do `config = EmbeddingConfig(provider="openai")`.

The `embed_chunk_size = 512` is intentionally smaller than the translation chunk size (1500). Translation needs large context so the LLM understands the passage. Embedding needs small chunks so each vector represents a focused, retrievable piece of text. If your embedding chunks are too large, RAG retrieval becomes vague. If too small, you lose context. 512 is a widely-used sweet spot.

---

## CorpusReader (lines ~95-155)

```python
class CorpusReader:
    def discover_files(self) -> List[Dict]:
```

This class does one thing: scan the `translated_corpus/` folder and find all translation files with their metadata. It reads the flat file naming convention (`krishna_gita_english.txt`) and reverse-engineers the god, book, and language from the filename.

It also looks for the matching `_metadata.json` file. If found, it loads extra info like source language, chapter count, and processing details. This metadata gets attached to every vector in the DB so your RAG can filter by god, book, etc.

The `discover_files()` method returns a list of dictionaries — one per file. Each dict tells the rest of the pipeline everything it needs to know about that file.

---

## EmbeddingChunker (lines ~160-260)

This is the most important class to understand.

```python
class EmbeddingChunker:
    def chunk_file(self, text, god, book, language) -> List[Dict]:
```

### What it does

Takes the full text of a translated file and splits it into small pieces, each ready to be embedded. Every chunk comes with metadata attached.

### Why not just split every 512 characters?

Because naive splitting breaks sentences. The word "Arjuna said to Lord" could get cut into "Arjuna said to" and "Lord Krishna, I cannot". When your RAG retrieves chunk 1, it has an incomplete thought.

### How it actually splits

```python
for delim in ["॥", "।", ".", "\n\n", "\n"]:
    pos = text_clean.rfind(delim, start + self.chunk_size // 2, end)
    if pos != -1:
        end = pos + len(delim)
        break
```

It looks for sentence-ending punctuation near the 512-char boundary. It searches from the midpoint of the chunk to the end — so it always breaks at a natural sentence boundary. The priority order is:

1. `॥` — Sanskrit double danda (verse ending)
2. `।` — Hindi/Sanskrit single danda (sentence ending)
3. `.` — English period
4. `\n\n` — Paragraph break
5. `\n` — Line break

This means Sanskrit text breaks cleanly at verse boundaries, Hindi at sentence dandas, and English at periods.

### Chapter tracking

```python
if stripped.startswith("═══") and stripped.endswith("═══"):
    current_chapter = stripped.replace("═", "").strip()
    chapter_map[len(reconstructed)] = current_chapter
```

The corpus_creator adds chapter headers like `═══ Chapter 1 ═══` inside the text files. The chunker detects these, strips them from the text (so they don't get embedded), and remembers which character offset each chapter starts at. When creating chunks, it looks up which chapter the chunk falls in.

This means every vector in your DB knows its chapter, so your RAG can filter: "find me something from Chapter 3 of the Gita in Hindi."

### Overlap

```python
start = end - self.overlap  # 50 chars overlap
```

Each chunk overlaps the next by 50 characters. This means the last sentence of chunk N appears again at the start of chunk N+1. This helps because:
- If a verse crosses the boundary, at least one chunk has the complete verse
- The embedding model sees sentence continuity rather than abrupt starts

### The output

Each chunk is a dictionary:

```python
{
    "text": "Arjuna said: O Krishna, seeing my own...",
    "chunk_id": "krishna_gita_english_0042",
    "god": "krishna",
    "book": "gita",
    "language": "english",
    "chapter": "Chapter 3",
    "char_offset": 21504,
    "checksum": "a1b2c3d4",
}
```

The `chunk_id` is globally unique: `god_book_language_index`. The `checksum` lets you detect if the text changed between runs (useful for incremental updates).

---

## VertexAIEmbedder (lines ~270-340)

```python
class VertexAIEmbedder:
    def _embed_batch_sync(self, texts: List[str]) -> List[List[float]]:
    async def embed_batch(self, texts: List[str]) -> List[List[float]]:
```

### What is an embedding?

An embedding is a list of numbers (a "vector") that represents the meaning of a text. Similar texts get similar vectors. "Krishna spoke to Arjuna" and "Lord Krishna addressed his friend" would have vectors that are close together in vector space. "The weather is nice" would be far away.

### How Vertex AI works

You send text, it returns a list of floats (768 numbers for `text-embedding-004`). That list IS the vector.

```python
response = model.get_embeddings(texts)
return [r.values for r in response]  # list of list of floats
```

### The batch limit

Vertex AI only accepts 250 texts per request. If you have 1000 chunks, the code automatically splits into 4 batches:

```python
for i in range(0, len(texts), batch_size):  # 0, 250, 500, 750
    batch = texts[i: i + batch_size]
    embeddings = await loop.run_in_executor(
        None, self._embed_batch_sync, batch
    )
```

`run_in_executor` runs the synchronous Vertex AI call in a thread pool so it doesn't block the async event loop. This is the same pattern your existing `EmbeddingService` uses.

### Retry logic

```python
for attempt in range(1, max_retries + 1):
    try:
        response = model.get_embeddings(texts)
        return [r.values for r in response]
    except Exception as e:
        time.sleep(2 ** attempt)  # 2s, 4s, 8s
```

If Vertex AI returns an error (rate limit, network issue), it waits exponentially longer before retrying. Your existing code uses `tenacity` for this — same concept, just a library that wraps the retry loop.

---

## OpenAIEmbedder (lines ~345-420)

Same concept as Vertex, different API:

```python
response = client.embeddings.create(
    model="text-embedding-3-small",
    input=batch,
)
sorted_data = sorted(response.data, key=lambda x: x.index)
all_embeddings.extend([d.embedding for d in sorted_data])
```

The key difference: OpenAI returns embeddings with an `index` field that tells you which input text each embedding corresponds to. We sort by index to make sure the output order matches the input order.

### Why offer OpenAI as an alternative?

Cost. For the same Gita text:

| Provider | Model | Dimensions | Cost per 1M tokens |
|---|---|---|---|
| Vertex AI | text-embedding-004 | 768 | ~$0.025/1K chars ≈ $0.10/1M tokens |
| OpenAI | text-embedding-3-small | 1536 | $0.02/1M tokens |
| OpenAI | text-embedding-3-large | 3072 | $0.13/1M tokens |

OpenAI `text-embedding-3-small` is roughly 5x cheaper than Vertex AI and produces higher-dimensional vectors (1536 vs 768), which generally means slightly better retrieval quality.

---

## FirestoreVectorStore — your actual vector DB

```python
class FirestoreVectorStore:
    async def upsert(self, chunk_data, embedding):
```

This writes directly to your Firestore `chunks` collection — the same collection your `RetrievalService` reads from with `find_nearest()`. The document structure matches your `DocumentChunk` model exactly:

```python
document = {
    "chunk_id": "krishna_gita_english_0042",
    "doc_id": "krishna_gita",             # god + book
    "text": "The soul is eternal...",
    "embedding": Vector(embedding),        # Firestore native Vector
    "language": "english",
    "chunk_index": 42,
    "char_start": 21504,
    "char_end": 22016,
    "metadata": {
        "god": "krishna",
        "book": "gita",
        "chapter": "Chapter 2",
        "checksum": "a1b2c3d4",
        "source_file": "krishna_gita_english.txt",
    },
    "created_at": datetime.utcnow(),
}
```

This is important — every field here matches what your `RetrievalService.retrieve()` reads with `doc.to_dict()`. If you look at your retrieval code:

```python
data = doc.to_dict()
chunk = DocumentChunk(
    chunk_id=data["chunk_id"],
    doc_id=data["doc_id"],
    text=data["text"],
    language=data.get("language", "unknown"),
    chunk_index=data.get("chunk_index", 0),
    char_start=data.get("char_start", 0),
    char_end=data.get("char_end", 0),
    metadata=data.get("metadata", {}),
    created_at=data.get("created_at"),
)
```

Every field it reads, we write. The `embedding` field is stored as a Firestore `Vector` type, which is what `find_nearest()` searches against.

The `delete_by_doc_id()` method is useful when you re-translate a scripture and need to replace the old chunks:

```python
await store.delete_by_doc_id("krishna_gita")  # removes all old chunks
# then re-ingest the new translation
```

If Firestore is unavailable (running locally without GCP credentials), it automatically falls back to writing a JSONL file so you can still test the pipeline.

---

## EmbeddingPipeline (lines ~490-600)

The orchestrator. It wires everything together:

```python
class EmbeddingPipeline:
    async def run(self):
        files = self.reader.discover_files()       # step 1
        for file_info in files:
            chunks = self.chunker.chunk_file(...)   # step 2
            embeddings = await self.embedder.embed_batch(...)  # step 3
            for chunk, emb in zip(chunks, embeddings):
                await self.store.upsert(...)        # step 4
```

The key insight: `chunks` and `embeddings` are parallel lists. `chunks[i]` is the text, `embeddings[i]` is its vector. They stay in the same order because both the Vertex and OpenAI embedders preserve input order.

---

## Vertex AI vs Gemini — they are different things

Your existing code uses Vertex AI for embeddings. This is NOT the same as Gemini:

| | Vertex AI Embeddings | Gemini |
|---|---|---|
| **What it does** | Converts text → number vectors | LLM that generates text |
| **API** | `TextEmbeddingModel.get_embeddings()` | `generative_models.GenerativeModel.generate_content()` |
| **Output** | List of floats (e.g., 768 numbers) | Text string |
| **Billing** | $0.025 per 1K characters | $1.25-5.00 per 1M tokens |
| **Quota** | 600 req/min (separate) | 60 req/min (separate) |
| **Use case** | Indexing/search in RAG | Generating answers in RAG |

They share the same Google Cloud project but have completely separate quotas, rate limits, and billing lines. Hitting Gemini's rate limit does not affect your embedding quota, and vice versa.

The "Gemini is costly" complaint from your current system is about the GENERATION step (asking Gemini to answer questions). The EMBEDDING step (converting text to vectors for search) is much cheaper regardless of provider. The corpus_creator pipeline replaces the "hope Gemini gives trustworthy answers" approach with "we have our own verified translations, so the RAG only searches our data."

---

## How your existing EmbeddingService maps to this code

Your current code:

```python
class EmbeddingService:
    def __init__(self, model_name):
        self._model = TextEmbeddingModel.from_pretrained(model_name)

    def _embed_batch_sync(self, texts):
        response = self._model.get_embeddings(texts)
        return [r.values for r in response]

    async def embed_batch(self, texts):
        for i in range(0, len(texts), 250):
            batch = texts[i : i + 250]
            embeddings = await loop.run_in_executor(None, self._embed_batch_sync, batch)
```

My `VertexAIEmbedder` does the same thing with:
- Added retry logic (your code uses `@retry` decorator, mine does it manually for flexibility)
- Stats tracking (counts API calls, texts processed, errors)
- Config-driven batch size instead of hardcoded 250

If you want to keep using your existing `EmbeddingService` class, just replace the `VertexAIEmbedder` in `embedding.py` with an adapter:

```python
class VertexAIEmbedder:
    def __init__(self, config, logger):
        from your_app.embedding_service import EmbeddingService
        self._service = EmbeddingService(config.vertex_model)
        # ... rest stays the same

    async def embed_batch(self, texts):
        return await self._service.embed_batch(texts)
```

---

## What each CLI flag does

```bash
python embedding.py --corpus ./translated_corpus --provider openai --chunk-size 512
```

| Flag | What it controls | Default |
|---|---|---|
| `--corpus` | Where to find the translated .txt files | `translated_corpus` |
| `--provider` | `vertexai` or `openai` | `vertexai` |
| `--languages` | Which languages to embed (space-separated) | `english hindi sanskrit` |
| `--chunk-size` | Characters per embedding chunk | `512` |
| `--openai-key` | OpenAI API key (if using openai provider) | Reads from `OPENAI_API_KEY` env |
| `--dry-run` | Discover and chunk without calling APIs | `false` |
| `--verbose` | Show debug-level logs | `false` |

Use `--dry-run` first to see how many chunks and API calls the pipeline would make, without spending any money.
