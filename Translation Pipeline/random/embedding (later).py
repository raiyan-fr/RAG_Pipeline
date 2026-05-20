"""
═══════════════════════════════════════════════════════════════════
  SCRIPTURE CORPUS — Embedding & Vector Ingestion Service
  ────────────────────────────────────────────────────────
  Reads translated files from corpus_creator output,
  chunks them for embedding, generates vectors via
  Vertex AI, and upserts into your vector DB.

  ARCHITECTURE NOTE:
  ─────────────────
  Translation (pipeline.py) uses OpenAI (your credits).
  Embedding (this file) uses Vertex AI (your Google Cloud infra).
  These are separate — they only connect via the translated_corpus/ folder.

  The OpenAI embedder is kept as a fallback option, but your
  production path is Vertex AI since your whole app runs on GCP.

Usage:
    python embedding.py --corpus ./translated_corpus
    python embedding.py --corpus ./translated_corpus --provider openai   # fallback only
"""

from __future__ import annotations

import os
import json
import re
import time
import asyncio
import hashlib
import logging
import argparse
import importlib.util
from pathlib import Path
from typing import List, Dict, Tuple
from dataclasses import dataclass, field

# ─── Safe imports ───────────────────────────────────────────────
TENACITY_AVAILABLE = importlib.util.find_spec("tenacity") is not None

try:
    from openai import OpenAI
    OPENAI_AVAILABLE = True
except ImportError:
    OPENAI_AVAILABLE = False

try:
    from vertexai.language_models import TextEmbeddingModel
    VERTEX_AVAILABLE = True
except ImportError:
    VERTEX_AVAILABLE = False


# ═══════════════════════════════════════════════════════════════
#  CONFIGURATION
# ═══════════════════════════════════════════════════════════════

@dataclass
class EmbeddingConfig:
    """All settings for the embedding pipeline."""

    # Source
    corpus_folder: str = "translated_corpus"
    languages: List[str] = field(default_factory=lambda: ["english", "hindi", "sanskrit"])

    # Embedding provider: "vertexai" or "openai"
    provider: str = "vertexai"

    # Vertex AI settings
    vertex_model: str = "text-embedding-004"
    vertex_batch_size: int = 250        # Vertex AI limit per request
    vertex_max_tokens_per_request: int = 20000  # Vertex AI token limit

    # OpenAI settings
    openai_model: str = "text-embedding-3-small"
    openai_api_key: str = ""
    openai_batch_size: int = 100        # OpenAI recommended batch size

    # Chunking for embedding (different from translation chunking)
    embed_chunk_size: int = 512         # chars per embedding chunk
    embed_chunk_overlap: int = 50       # overlap between chunks

    # Processing
    max_concurrent: int = 5
    dry_run: bool = False               # if True, skip actual embedding calls

    # Logging
    log_level: str = "INFO"


# ═══════════════════════════════════════════════════════════════
#  LOGGING
# ═══════════════════════════════════════════════════════════════

def setup_logging(config: EmbeddingConfig) -> logging.Logger:
    logger = logging.getLogger("embedding_service")
    logger.setLevel(getattr(logging, config.log_level))
    if not logger.handlers:
        fmt = logging.Formatter(
            "%(asctime)s │ %(levelname)-7s │ %(message)s",
            datefmt="%H:%M:%S"
        )
        ch = logging.StreamHandler()
        ch.setFormatter(fmt)
        logger.addHandler(ch)
    return logger


# ═══════════════════════════════════════════════════════════════
#  CORPUS READER
# ═══════════════════════════════════════════════════════════════

class CorpusReader:
    """
    Reads the translated_corpus/ output from corpus_creator.
    Discovers all text files and their metadata.
    """

    def __init__(self, config: EmbeddingConfig, logger: logging.Logger):
        self.config = config
        self.log = logger
        self.corpus_dir = Path(config.corpus_folder)

    def discover_files(self) -> List[Dict]:
        """
        Find all translation files and pair them with metadata.

        Returns list of:
        {
            "text_file": Path,
            "metadata_file": Path or None,
            "god": str,
            "book": str,
            "language": str,
            "metadata": dict or {}
        }
        """
        if not self.corpus_dir.exists():
            self.log.error(f"Corpus folder not found: {self.corpus_dir}")
            return []

        files = []

        for lang in self.config.languages:
            # Match flat files: godName_bookName_language.txt
            for txt_file in self.corpus_dir.glob(f"*_{lang}.txt"):
                # Derive god and book from filename
                # filename format: god_book_language.txt
                name = txt_file.stem                      # e.g. "krishna_gita_english"
                # Remove the language suffix
                name_without_lang = name[: -(len(lang) + 1)]  # "krishna_gita"

                parts = name_without_lang.split("_", 1)
                god = parts[0] if len(parts) > 0 else "unknown"
                book = parts[1] if len(parts) > 1 else "unknown"

                # Find matching metadata
                meta_filename = f"{name_without_lang}_metadata.json"
                meta_file = self.corpus_dir / meta_filename
                metadata = {}
                if meta_file.exists():
                    try:
                        metadata = json.loads(meta_file.read_text(encoding="utf-8"))
                    except Exception as e:
                        self.log.warning(f"Could not read metadata {meta_filename}: {e}")

                files.append({
                    "text_file": txt_file,
                    "metadata_file": meta_file if meta_file.exists() else None,
                    "god": god,
                    "book": book,
                    "language": lang,
                    "metadata": metadata,
                })

        self.log.info(f"Discovered {len(files)} translation files in {self.corpus_dir}")
        return files


# ═══════════════════════════════════════════════════════════════
#  CHUNKER  (for embedding — smaller chunks than translation)
# ═══════════════════════════════════════════════════════════════

class EmbeddingChunker:
    """
    Chunks translated text into small pieces for embedding.

    WHY different from translation chunking:
    - Translation chunks are ~1500 chars (big enough for context)
    - Embedding chunks are ~512 chars (small enough for precise retrieval)
    - RAG works best when each vector represents a focused passage
    """

    def __init__(self, config: EmbeddingConfig, logger: logging.Logger):
        self.chunk_size = config.embed_chunk_size
        self.overlap = config.embed_chunk_overlap
        self.log = logger

    # Verse patterns (same as RAG backend's ScriptureChunker)
    _VERSE_RE = re.compile(
        r"(?:"
        r"॥\s*(\d+)\s*॥"
        r"|(?:verse|shloka|श्लोक)\s*(\d+)"
        r"|(\d+)\s*[.]\s*(\d+)"
        r")"
    )

    def chunk_file(self, text: str, god: str, book: str,
                   language: str) -> List[Dict]:
        """
        Split text into chunks with full metadata attached.

        Returns list of:
        {
            "text": str,           ← the chunk text for embedding
            "chunk_id": str,       ← unique ID for vector DB
            "god": str,
            "book": str,
            "language": str,
            "chapter": str or None,
            "char_offset": int,    ← position in the source file
        }
        """
        chunks = []
        current_chapter = None

        # Detect chapter headers in the text
        lines = text.split("\n")
        reconstructed = ""
        chapter_map = {}  # char_offset → chapter_name

        for line in lines:
            stripped = line.strip()
            # Detect chapter headers like ═══ Chapter 1 ═══ or ═══ अध्याय 1 ═══
            if stripped.startswith("═══") and stripped.endswith("═══"):
                current_chapter = stripped.replace("═", "").strip()
                chapter_map[len(reconstructed)] = current_chapter
                continue
            reconstructed += line + "\n"

        # Now chunk the reconstructed text (without chapter header lines)
        text_clean = reconstructed.strip()
        if not text_clean:
            return []

        start = 0
        chunk_idx = 0

        while start < len(text_clean):
            end = start + self.chunk_size

            # Try to break at sentence boundary
            if end < len(text_clean):
                for delim in ["॥", "।", ".", "\n\n", "\n"]:
                    pos = text_clean.rfind(delim, start + self.chunk_size // 2, end)
                    if pos != -1:
                        end = pos + len(delim)
                        break

            chunk_text = text_clean[start:end].strip()

            if chunk_text and len(chunk_text) > 20:
                # Find which chapter this chunk belongs to
                chapter = None
                for offset, ch_name in sorted(chapter_map.items()):
                    if offset <= start:
                        chapter = ch_name

                # Extract chapter number from chapter name (e.g., "Chapter 2" → "2")
                chapter_num = ""
                if chapter:
                    ch_digits = re.search(r"(\d+)", chapter)
                    if ch_digits:
                        chapter_num = ch_digits.group(1)

                # Detect verse number from chunk text
                verse_num = ""
                verse_match = self._VERSE_RE.search(chunk_text)
                if verse_match:
                    verse_num = (
                        verse_match.group(1) or verse_match.group(2)
                        or verse_match.group(4) or ""
                    )

                chunk_id = f"{god}_{book}_{language}_{chunk_idx:04d}"

                chunks.append({
                    "text": chunk_text,
                    "chunk_id": chunk_id,
                    "god": god,
                    "book": book,
                    "language": language,
                    "chapter": chapter_num or chapter,
                    "verse": verse_num,
                    "char_offset": start,
                    "checksum": hashlib.md5(chunk_text.encode()).hexdigest()[:8],
                })

                chunk_idx += 1

            start = end - self.overlap
            if start <= (end - self.chunk_size):
                start = end

        self.log.info(
            f"  Chunked {god}/{book}/{language}: "
            f"{len(text_clean)} chars → {len(chunks)} embedding chunks"
        )
        return chunks


# ═══════════════════════════════════════════════════════════════
#  EMBEDDING PROVIDERS
# ═══════════════════════════════════════════════════════════════

class VertexAIEmbedder:
    """
    Vertex AI text-embedding-004 provider.

    Limits:
    - 250 texts per batch request
    - 20,000 tokens per request (~80K chars for English, ~50K for Devanagari)
    - Rate: 600 requests per minute (default quota)

    Cost:
    - $0.025 per 1,000 characters (all models)
    - This is DIFFERENT from Gemini pricing
    - Gemini is the LLM, Vertex Embeddings is the vector service
    - They share the Google Cloud project but have separate quotas and billing
    """

    def __init__(self, config: EmbeddingConfig, logger: logging.Logger):
        self.config = config
        self.log = logger
        self._model = None
        self._stats = {"calls": 0, "texts": 0, "errors": 0}

    def _get_model(self):
        if self._model is None:
            if not VERTEX_AVAILABLE:
                raise ImportError(
                    "vertexai not installed. Run: pip install google-cloud-aiplatform"
                )
            self._model = TextEmbeddingModel.from_pretrained(self.config.vertex_model)
            self.log.info(f"Loaded Vertex AI model: {self.config.vertex_model}")
        return self._model

    def _embed_batch_sync(self, texts: List[str]) -> List[List[float]]:
        """Synchronous batch embed with retry."""
        model = self._get_model()

        # Retry logic (manual if tenacity not available)
        max_retries = 3
        for attempt in range(1, max_retries + 1):
            try:
                response = model.get_embeddings(texts)
                self._stats["calls"] += 1
                self._stats["texts"] += len(texts)
                return [r.values for r in response]
            except Exception as e:
                self._stats["errors"] += 1
                self.log.warning(f"Vertex embed attempt {attempt}/{max_retries}: {e}")
                if attempt < max_retries:
                    time.sleep(2 ** attempt)
        raise RuntimeError("All Vertex AI embed retries exhausted")

    async def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """
        Async wrapper that splits into sub-batches of 250
        and runs each via thread executor.
        """
        loop = asyncio.get_event_loop()
        all_embeddings: List[List[float]] = []
        batch_size = self.config.vertex_batch_size

        for i in range(0, len(texts), batch_size):
            batch = texts[i: i + batch_size]
            embeddings = await loop.run_in_executor(
                None, self._embed_batch_sync, batch
            )
            all_embeddings.extend(embeddings)

        return all_embeddings

    @property
    def stats(self):
        return self._stats


class OpenAIEmbedder:
    """
    OpenAI text-embedding-3-small provider.

    Limits:
    - 8,191 tokens per text (single input)
    - Batch up to ~100 texts per request (practical limit)
    - Rate: 3,000 RPM (tier 1), 5,000 RPM (tier 2+)

    Cost:
    - text-embedding-3-small: $0.02 per 1M tokens (~$0.00002 per 1K tokens)
    - text-embedding-3-large: $0.13 per 1M tokens
    - Small is ~10x cheaper than Vertex AI for the same content
    """

    def __init__(self, config: EmbeddingConfig, logger: logging.Logger):
        self.config = config
        self.log = logger
        self._client = None
        self._stats = {"calls": 0, "texts": 0, "errors": 0}

    def _get_client(self):
        if self._client is None:
            if not OPENAI_AVAILABLE:
                raise ImportError("openai not installed. Run: pip install openai")
            api_key = self.config.openai_api_key or os.getenv("OPENAI_API_KEY", "")
            self._client = OpenAI(api_key=api_key)
            self.log.info(f"Initialized OpenAI embedder: {self.config.openai_model}")
        return self._client

    async def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """
        Embed a list of texts using OpenAI's embedding API.
        Auto-splits into sub-batches.
        """
        client = self._get_client()
        loop = asyncio.get_event_loop()
        all_embeddings: List[List[float]] = []
        batch_size = self.config.openai_batch_size

        for i in range(0, len(texts), batch_size):
            batch = texts[i: i + batch_size]

            max_retries = 3
            for attempt in range(1, max_retries + 1):
                try:
                    response = await loop.run_in_executor(
                        None,
                        lambda b=batch: client.embeddings.create(
                            model=self.config.openai_model,
                            input=b,
                        )
                    )
                    self._stats["calls"] += 1
                    self._stats["texts"] += len(batch)

                    # Sort by index to preserve order
                    sorted_data = sorted(response.data, key=lambda x: x.index)
                    all_embeddings.extend([d.embedding for d in sorted_data])
                    break

                except Exception as e:
                    self._stats["errors"] += 1
                    self.log.warning(f"OpenAI embed attempt {attempt}/{max_retries}: {e}")
                    if attempt < max_retries:
                        await asyncio.sleep(2 ** attempt)
                    else:
                        raise

        return all_embeddings

    @property
    def stats(self):
        return self._stats


# ═══════════════════════════════════════════════════════════════
#  VECTOR STORE — Firestore with native vector search
# ═══════════════════════════════════════════════════════════════
#
#  This matches your existing Firestore schema exactly:
#    Collection: "chunks"
#    Fields:     chunk_id, doc_id, text, embedding (Vector),
#                language, chunk_index, char_start, char_end,
#                metadata, created_at
#
#  Your RetrievalService reads from this same collection
#  using find_nearest() with DistanceMeasure.COSINE.
# ═══════════════════════════════════════════════════════════════

class FirestoreVectorStore:
    """
    Stores embedding chunks into Firestore's "chunks" collection,
    matching the DocumentChunk schema your RetrievalService expects.

    Each document in Firestore:
    {
        chunk_id: str,
        doc_id: str,              ← "{god}_{book}"
        text: str,
        embedding: Vector([...]),  ← Firestore native Vector type
        language: str,
        chunk_index: int,
        char_start: int,
        char_end: int,
        metadata: {god, book, chapter, source_file, ...},
        created_at: datetime
    }
    """

    def __init__(self, db=None, collection_name: str = "chunks",
                 logger: logging.Logger = None):
        self._db = db
        self._collection = collection_name
        self.log = logger
        self._count = 0
        self._firestore_available = False

        if db is not None:
            self._firestore_available = True
        else:
            # Try to initialize Firestore client
            try:
                from google.cloud.firestore_v1 import AsyncClient
                self._db = AsyncClient()
                self._firestore_available = True
                if self.log:
                    self.log.info("Firestore client initialized")
            except Exception as e:
                if self.log:
                    self.log.warning(
                        f"Firestore not available — falling back to JSONL: {e}"
                    )

    # Book name → human-readable title for LLMService._build_context()
    _BOOK_TITLES = {
        "gita": "Bhagavad Gita",
        "bhagavad_gita": "Bhagavad Gita",
        "mahabharata": "Mahabharata",
        "ramayana": "Ramayana",
        "ramcharitmanas": "Ramcharitmanas",
        "sundarkand": "Sundara Kanda",
        "shivpurana": "Shiva Purana",
        "shiv_purana": "Shiva Purana",
        "vishnupurana": "Vishnu Purana",
        "vishnu_purana": "Vishnu Purana",
        "garudpurana": "Garuda Purana",
        "durgasaptashati": "Durga Saptashati",
        "bhagavatam": "Srimad Bhagavatam",
        "upanishad": "Upanishad",
        "vedas": "Vedas",
        "rigveda": "Rig Veda",
        "hanuman_chalisa": "Hanuman Chalisa",
    }

    def _build_title(self, god: str, book: str) -> str:
        """
        Build a human-readable title for the LLM context.
        LLMService._build_context() reads metadata.title and shows it
        as the scripture reference (e.g., "Bhagavad Gita Ch.2").
        Without this, every chunk shows as "Scripture" which is useless.
        """
        title = self._BOOK_TITLES.get(book, book.replace("_", " ").title())
        return title

    async def upsert(self, chunk_data: Dict, embedding: List[float]) -> None:
        """
        Store one chunk with its embedding into Firestore.

        Args:
            chunk_data: dict from EmbeddingChunker.chunk_file() with keys:
                text, chunk_id, god, book, language, chapter,
                char_offset, checksum
            embedding: list of floats from the embedding model
        """
        if self._firestore_available:
            await self._upsert_firestore(chunk_data, embedding)
        else:
            self._upsert_jsonl(chunk_data, embedding)

        self._count += 1

    async def _upsert_firestore(self, chunk_data: Dict,
                                embedding: List[float]) -> None:
        """Write to Firestore matching DocumentChunk schema."""
        from google.cloud.firestore_v1.vector import Vector
        from datetime import datetime

        doc_id = f"{chunk_data['god']}_{chunk_data['book']}"
        chunk_id = chunk_data["chunk_id"]

        document = {
            "chunk_id": chunk_id,
            "doc_id": doc_id,
            "text": chunk_data["text"],
            "embedding": Vector(embedding),
            "language": chunk_data["language"],
            "chunk_index": int(chunk_id.split("_")[-1]),  # extract index from "god_book_lang_0042"
            "char_start": chunk_data.get("char_offset", 0),
            "char_end": chunk_data.get("char_offset", 0) + len(chunk_data["text"]),
            "metadata": {
                "god": chunk_data["god"],
                "book": chunk_data["book"],
                "title": self._build_title(chunk_data["god"], chunk_data["book"]),
                "chapter": chunk_data.get("chapter"),
                "verse": chunk_data.get("verse", ""),
                "checksum": chunk_data.get("checksum", ""),
                "source_file": chunk_data.get("source_file", ""),
                "source_language": chunk_data.get("source_language", ""),
                "model_used": chunk_data.get("model_used", ""),
            },
            "created_at": datetime.utcnow(),
        }

        await self._db.collection(self._collection).document(chunk_id).set(document)

    def _upsert_jsonl(self, chunk_data: Dict, embedding: List[float]) -> None:
        """Fallback: write to JSONL file when Firestore is unavailable."""
        record = {
            "chunk_id": chunk_data["chunk_id"],
            "doc_id": f"{chunk_data['god']}_{chunk_data['book']}",
            "text": chunk_data["text"][:100] + "...",
            "embedding_dim": len(embedding),
            "language": chunk_data["language"],
            "metadata": {
                "god": chunk_data["god"],
                "book": chunk_data["book"],
                "chapter": chunk_data.get("chapter"),
            },
        }
        with open("vectors_fallback.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    async def upsert_batch(self, items: List[Tuple[Dict, List[float]]]) -> None:
        """Batch upsert multiple chunks."""
        for chunk_data, embedding in items:
            await self.upsert(chunk_data, embedding)

    async def delete_by_doc_id(self, doc_id: str) -> int:
        """
        Delete all chunks for a given doc_id (e.g., "krishna_gita").
        Useful before re-ingesting an updated translation.
        """
        if not self._firestore_available:
            return 0

        deleted = 0
        query = self._db.collection(self._collection).where("doc_id", "==", doc_id)
        docs = query.stream()
        async for doc in docs:
            await doc.reference.delete()
            deleted += 1

        if self.log:
            self.log.info(f"Deleted {deleted} chunks for doc_id={doc_id}")
        return deleted

    @property
    def count(self):
        return self._count


# ═══════════════════════════════════════════════════════════════
#  MAIN EMBEDDING PIPELINE
# ═══════════════════════════════════════════════════════════════

class EmbeddingPipeline:
    """
    Full pipeline:
    1. Discover translated files in corpus folder
    2. Chunk each file into embedding-sized pieces
    3. Generate embeddings via Vertex AI or OpenAI
    4. Upsert into vector store with metadata
    """

    def __init__(self, config: EmbeddingConfig):
        self.config = config
        self.log = setup_logging(config)
        self.reader = CorpusReader(config, self.log)
        self.chunker = EmbeddingChunker(config, self.log)
        self.store = FirestoreVectorStore(logger=self.log)

        # Pick embedding provider
        if config.provider == "openai":
            self.embedder = OpenAIEmbedder(config, self.log)
        else:
            self.embedder = VertexAIEmbedder(config, self.log)

    async def run(self):
        """Run the full embedding pipeline."""
        self.log.info("╔═══════════════════════════════════════╗")
        self.log.info("║  SCRIPTURE EMBEDDING PIPELINE         ║")
        self.log.info("╚═══════════════════════════════════════╝")
        self.log.info(f"Provider: {self.config.provider}")
        self.log.info(f"Languages: {', '.join(self.config.languages)}")
        self.log.info(f"Chunk size: {self.config.embed_chunk_size} chars")
        self.log.info("")

        start_time = time.time()

        # 1. Discover files
        files = self.reader.discover_files()
        if not files:
            self.log.warning("No translation files found. Run corpus_creator first.")
            return

        # 2. Process each file
        total_chunks = 0
        total_embedded = 0
        total_skipped = 0

        # Load ingestion tracking file (records which files have been embedded)
        tracking_file = Path(self.config.corpus_folder) / ".embed_tracking.json"
        tracking = {}
        if tracking_file.exists():
            try:
                tracking = json.loads(tracking_file.read_text())
            except Exception:
                pass

        for file_info in files:
            txt_path = file_info["text_file"]
            self.log.info(f"\nProcessing: {txt_path.name}")

            # Read text
            text = txt_path.read_text(encoding="utf-8")
            if len(text.strip()) < 50:
                self.log.warning(f"  Skipping — too short ({len(text)} chars)")
                continue

            # Skip-if-already-embedded: check if file content unchanged
            file_checksum = hashlib.md5(text.encode()).hexdigest()
            if txt_path.name in tracking and tracking[txt_path.name] == file_checksum:
                self.log.info("  Already embedded (checksum match) — skipping")
                total_skipped += 1
                continue

            # 3. Chunk the text
            chunks = self.chunker.chunk_file(
                text,
                god=file_info["god"],
                book=file_info["book"],
                language=file_info["language"],
            )
            total_chunks += len(chunks)

            if not chunks:
                continue

            # 4. Generate embeddings in batches
            chunk_texts = [c["text"] for c in chunks]

            if self.config.dry_run:
                self.log.info(f"  [DRY RUN] Would embed {len(chunks)} chunks")
                continue

            try:
                embeddings = await self.embedder.embed_batch(chunk_texts)
            except Exception as e:
                self.log.error(f"  Embedding failed for {txt_path.name}: {e}")
                continue

            # 5a. Delete old chunks for this doc before re-ingesting
            doc_id = f"{file_info['god']}_{file_info['book']}"
            if txt_path.name in tracking:
                # File changed — clear old vectors first
                self.log.info(f"  File changed — clearing old chunks for {doc_id}")
                await self.store.delete_by_doc_id(doc_id)

            # 5b. Upsert into vector store (Firestore "chunks" collection)
            for chunk, embedding in zip(chunks, embeddings):
                # Enrich chunk data with source metadata
                chunk["source_file"] = txt_path.name
                if file_info["metadata"]:
                    chunk["source_language"] = file_info["metadata"].get(
                        "source_language", "unknown"
                    )
                    chunk["model_used"] = file_info["metadata"].get("model", "")

                await self.store.upsert(chunk, embedding)
                total_embedded += 1

            self.log.info(f"  ✓ {len(embeddings)} vectors upserted")

            # Track this file as embedded
            tracking[txt_path.name] = file_checksum

        # Save tracking file
        try:
            with open(tracking_file, "w") as f:
                json.dump(tracking, f, indent=2)
        except Exception as e:
            self.log.warning(f"Could not save tracking file: {e}")

        # 6. Summary
        elapsed = time.time() - start_time
        self.log.info(f"\n{'═'*60}")
        self.log.info("  EMBEDDING COMPLETE")
        self.log.info(f"{'═'*60}")
        self.log.info(f"Files processed:    {len(files)}")
        self.log.info(f"Skipped (unchanged):{total_skipped}")
        self.log.info(f"Total chunks:       {total_chunks}")
        self.log.info(f"Vectors upserted:   {total_embedded}")
        self.log.info(f"Embed API calls:    {self.embedder.stats['calls']}")
        self.log.info(f"Embed errors:       {self.embedder.stats['errors']}")
        self.log.info(f"Time:               {elapsed:.1f}s")

        if self.config.provider == "openai":
            # Rough cost estimate for OpenAI embeddings
            # text-embedding-3-small: $0.02 per 1M tokens
            est_chars = sum(
                len(c["text"]) for f in files
                for c in self.chunker.chunk_file(
                    f["text_file"].read_text(encoding="utf-8"),
                    f["god"], f["book"], f["language"]
                )
            ) if total_embedded > 0 else 0
            est_tokens = est_chars / 4
            est_cost = (est_tokens / 1_000_000) * 0.02
            self.log.info(f"Est. embed cost:    ${est_cost:.4f}")

        self.log.info(f"Vector store:       Firestore '{self.store._collection}' collection")


# ═══════════════════════════════════════════════════════════════
#  CLI
# ═══════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="Embed translated scriptures into vectors for RAG"
    )
    parser.add_argument("--corpus", "-c", default="translated_corpus",
                        help="Path to translated corpus folder")
    parser.add_argument("--provider", "-p", default="vertexai",
                        choices=["vertexai", "openai"],
                        help="Embedding provider")
    parser.add_argument("--languages", "-l", nargs="+",
                        default=["english", "hindi", "sanskrit"],
                        help="Languages to embed")
    parser.add_argument("--chunk-size", type=int, default=512,
                        help="Characters per embedding chunk")
    parser.add_argument("--openai-key", default=None,
                        help="OpenAI API key (if using openai provider)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Discover and chunk without making API calls")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Debug logging")

    args = parser.parse_args()

    config = EmbeddingConfig(
        corpus_folder=args.corpus,
        provider=args.provider,
        languages=args.languages,
        embed_chunk_size=args.chunk_size,
        openai_api_key=args.openai_key or os.getenv("OPENAI_API_KEY", ""),
        dry_run=args.dry_run,
        log_level="DEBUG" if args.verbose else "INFO",
    )

    pipeline = EmbeddingPipeline(config)
    asyncio.run(pipeline.run())


if __name__ == "__main__":
    main()
