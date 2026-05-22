# Scripture Corpus Creator v2.0

**Automated translation pipeline for religious scriptures → RAG vector ingestion.**

Extracts text from PDFs, images (OCR), and text files → translates into **pure Hindi, English, and Sanskrit** via OpenAI → saves in a flat, RAG-friendly folder structure with metadata JSON.

---

## Project Structure

```
Translation Pipeline/
├── server.py              ← entrypoint — run this
├── services/
│   ├── config.py          ← PipelineConfig (all tuneable settings)
│   ├── extractor.py       ← PDF/OCR/text extraction
│   ├── processor.py       ← cleaning, language detection, chunking
│   ├── translator.py      ← OpenAI translation engine
│   ├── gdrive.py          ← optional Google Drive backup
│   └── pipeline.py        ← orchestrates everything
├── static/index.html      ← drag-and-drop web UI
├── requirements.txt
└── filename_mappings.json ← auto-populated file→scripture mappings
```

---

## Quick Start

**Run these commands from inside the `Translation Pipeline/` folder — not from `rag-engine/`.**

```bash
# 0. Navigate to the right folder
cd "rag-engine/Translation Pipeline"

# 1. Create and activate the venv (one-time)
python3 -m venv venv
source venv/bin/activate       # macOS/Linux
# venv\Scripts\Activate.ps1   # Windows

# 2. Install dependencies
pip install -r requirements.txt

# 3. Install Tesseract OCR (for image/scanned PDF files)
# Ubuntu/Debian:
sudo apt install tesseract-ocr tesseract-ocr-hin tesseract-ocr-san
# macOS:
brew install tesseract

# 4. Set your OpenAI API key
export OPENAI_API_KEY="sk-your-key-here"

# 5. Run the Web UI
python server.py
# Open http://localhost:5001
```

---

## File Naming Convention

Name your input files as: **`godName_bookName.ext`**

| Filename | God | Book |
|---|---|---|
| `krishna_gita.pdf` | krishna | gita |
| `shiva_shivpurana.txt` | shiva | shivpurana |
| `vishnu_vishnupurana.jpg` | vishnu | vishnupurana |
| `hanuman_sundarkand.pdf` | hanuman | sundarkand |

---

## Output Structure (RAG-Friendly Flat Format)

```
translated_corpus/
├── krishna_gita_english.txt
├── krishna_gita_hindi.txt
├── krishna_gita_sanskrit.txt
├── krishna_gita_metadata.json
├── shiva_shivpurana_english.txt
├── shiva_shivpurana_hindi.txt
├── shiva_shivpurana_sanskrit.txt
├── shiva_shivpurana_metadata.json
└── ...
```

**Why flat?** Your RAG system can glob `*.txt` in one directory — no recursive scanning needed. The metadata JSON has everything the vector DB needs for filtering.

---

## Metadata JSON (for RAG Indexing)

Each file group gets a `_metadata.json`:

```json
{
  "god": "krishna",
  "book": "gita",
  "source_file": "krishna_gita.pdf",
  "source_language": "hi",
  "chapters_count": 18,
  "translated_languages": ["english", "hindi", "sanskrit"],
  "files": {
    "english": {
      "filename": "krishna_gita_english.txt",
      "char_count": 45230,
      "word_count": 7891,
      "checksum": "a1b2c3d4..."
    }
  },
  "processing_time_seconds": 42.3,
  "model": "gpt-4.1-mini"
}
```

Use this metadata to:
- Filter vectors by god/book/language
- Track which files have been embedded
- Verify file integrity via checksums

---

## Configuration

All settings live in `services/config.py` (`PipelineConfig`). Key defaults:

| Setting | Default | Change via |
|---|---|---|
| `output_folder` | `translated_corpus` | Web UI form or edit config.py |
| `model` | `gpt-4.1-mini` | Web UI model selector |
| `languages` | `english, hindi, sanskrit` | Edit config.py |
| `chunk_size` | `8000` chars | Edit config.py |
| `max_concurrent_translations` | `5` | Edit config.py |

To change the output folder to `data/translated_corpus`, edit `services/config.py` line 14:

```python
output_folder: str = "data/translated_corpus"
```

---

## Cost Optimization — What to Tell Your Senior

### Current (Gemini) vs Recommended (OpenAI gpt-4.1-mini):

| Factor | Gemini Pro | gpt-4.1-mini | Savings |
|---|---|---|---|
| Input cost | $1.25/1M tokens | $0.40/1M tokens | **68% cheaper input** |
| Output cost | $5.00/1M tokens | $1.60/1M tokens | **68% cheaper output** |
| Quality | Good general | Excellent for translation | Better |
| Rate limits | Restrictive | Generous | Faster throughput |

### Concrete example:
- **Bhagavad Gita** (~70,000 words source) → ~100K tokens input
- Translating to 3 languages = ~300K input tokens + ~300K output tokens
- **gpt-4.1-mini cost**: ~$0.12 input + ~$0.48 output = **$0.60 total**
- **Gemini Pro cost**: ~$0.38 input + ~$1.50 output = **$1.88 total**

### Additional savings strategies:
1. **Batch API** (50% discount): OpenAI offers batch processing for non-urgent jobs
2. **Caching**: Pipeline caches by content hash — re-runs skip already-translated chunks
3. **Chunk size tuning**: Larger chunks = fewer API calls = lower overhead
4. **Use gpt-4.1-mini for bulk, gpt-4.1 for quality-critical texts only**

**Key pitch**: "We save ~68% per translation AND get more reliable, pure-language output that makes our RAG vectors more accurate."

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│  INPUT FILES  (PDF / Image / Text — any language)           │
└──────────────────────┬──────────────────────────────────────┘
                       │
          ┌────────────▼────────────┐
          │   TEXT EXTRACTION       │
          │  ┌──────────────────┐   │
          │  │ PDF → pdfminer   │   │
          │  │ Image → OCR      │   │
          │  │ Text → direct    │   │
          │  └──────────────────┘   │
          └────────────┬────────────┘
                       │
          ┌────────────▼────────────┐
          │   PROCESSING            │
          │  • Clean text           │
          │  • Detect language      │
          │  • Split chapters       │
          │  • Smart chunking       │
          │    (sentence-aware,     │
          │     overlapping)        │
          └────────────┬────────────┘
                       │
          ┌────────────▼────────────┐
          │   TRANSLATION (OpenAI)  │
          │  • Pure English         │
          │  • शुद्ध हिन्दी         │
          │  • शास्त्रीय संस्कृतम्    │
          │  • Async + retry        │
          │  • Concurrency control  │
          └────────────┬────────────┘
                       │
          ┌────────────▼────────────┐
          │   OUTPUT                │
          │  • Flat .txt files      │
          │  • Metadata JSON        │
          │  • Ready for RAG        │
          └─────────────────────────┘
```

---

## Key Design Decisions

### 1. Smart Chunking (not naive splitting)
- Breaks at sentence boundaries (period, danda ।, double danda ॥)
- Overlaps chunks by 200 chars so translations don't lose context at boundaries
- Respects Sanskrit/Hindi punctuation

### 2. Pure Language Prompts
- Each language has specific script/tone instructions
- Hindi uses शुद्ध हिन्दी vocabulary (अग्नि not आग, जल not पानी)
- Sanskrit preserves vibhakti, sandhi, samasa
- English avoids transliterations

### 3. OCR Enhancement
- Images are preprocessed: grayscale → contrast boost → sharpen → upscale
- Multi-language OCR (hin+san+eng) for mixed-script documents
- Scanned PDFs automatically fall back to OCR

### 4. RAG-Friendly Output
- Flat directory = O(1) file discovery, no recursive walks
- Metadata JSON has everything needed for vector DB filtering
- Checksums for dedup and change detection

---

## For Your RAG Pipeline

After running corpus creator, your RAG ingestion looks like:

```python
from pathlib import Path
import json

corpus_dir = Path("translated_corpus")

# Load all English translations for embedding
for txt_file in corpus_dir.glob("*_english.txt"):
    # Load metadata
    meta_file = txt_file.with_name(
        txt_file.name.replace("_english.txt", "_metadata.json")
    )
    meta = json.loads(meta_file.read_text())

    # Read text
    text = txt_file.read_text()

    # Chunk for embedding (your RAG chunker)
    chunks = your_chunker(text)

    for chunk in chunks:
        embedding = your_embed_fn(chunk)
        your_vector_db.upsert(
            id=f"{meta['god']}_{meta['book']}_{chunk_id}",
            vector=embedding,
            metadata={
                "god": meta["god"],
                "book": meta["book"],
                "language": "english",
                "source": meta["source_file"],
            }
        )
```
