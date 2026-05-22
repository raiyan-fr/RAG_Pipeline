# Translation Pipeline — Setup & Usage Guide

This pipeline takes scripture files (PDF, image, text) → translates them into English, Hindi, and Sanskrit via OpenAI → outputs structured files ready for RAG ingestion.

---

## How It Works

```
Your scripture files (PDF / image / text)
         │
         ▼
   server.py (Web UI at localhost:5000)
         │
         ▼
   services/extractor.py     ← extracts raw text (pdfminer / Tesseract OCR)
         │
         ▼
   services/processor.py     ← cleans text, detects language, splits chapters
         │
         ▼
   services/translator.py    ← sends chunks to OpenAI, translates to EN/HI/SA
         │
         ▼
   services/pipeline.py      ← saves output files + metadata JSON
         │
         ▼
   translated_corpus/        ← flat .txt files ready for RAG embedding
```

The pipeline groups files by detected god/book (from filename), processes them chapter by chapter, and writes both flat combined files and chapter-wise files.

---

## Project Structure

```
Translation Pipeline/
├── server.py                  ← entrypoint — run this
├── services/
│   ├── config.py              ← all settings (output folder, model, chunk size)
│   ├── extractor.py           ← PDF/OCR/text extraction
│   ├── processor.py           ← cleaning, language detection, chapter splitting
│   ├── translator.py          ← OpenAI translation engine + retry logic
│   ├── gdrive.py              ← optional Google Drive backup
│   └── pipeline.py            ← orchestrates everything
├── static/index.html          ← drag-and-drop web UI
├── uploads/                   ← uploaded files (auto-created)
├── translated_corpus/         ← output (auto-created)
├── filename_mappings.json     ← auto-populated file→god/book mappings
├── requirements.txt
├── SETUP_GUIDE.md             ← this file
└── docs/                      ← detailed reference docs
    ├── ARCHITECTURE.md
    ├── SENIOR_GUIDE.md
    ├── HANDOFF_DOCUMENT.md
    └── SETUP_GUIDE.md         ← extended version with Windows + troubleshooting
```

---

## Setup

### 1. Create a virtual environment

**macOS / Linux:**
```bash
python3 -m venv venv
source venv/bin/activate
```

**Windows (PowerShell):**
```powershell
python -m venv venv
venv\Scripts\Activate.ps1
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Install Tesseract OCR (only if you have image or scanned PDF files)

```bash
# macOS
brew install tesseract tesseract-lang

# Ubuntu/Debian
sudo apt install tesseract-ocr tesseract-ocr-hin tesseract-ocr-san
```

For Windows, see `docs/SETUP_GUIDE.md` — it has the full installer walkthrough.

### 4. Set your OpenAI API key

```bash
# macOS / Linux
export OPENAI_API_KEY="sk-proj-your-key-here"

# Windows PowerShell
$env:OPENAI_API_KEY = "sk-proj-your-key-here"
```

You can also paste the key directly in the Web UI — no env var needed for one-off use.

---

## Running the Pipeline

**You must be inside the `Translation Pipeline/` folder — not in `rag-engine/` or any parent folder.**

```bash
# From anywhere in the repo:
cd "rag-engine/Translation Pipeline"

source venv/bin/activate   # if not already active
python server.py
```

Open **http://localhost:5001** in your browser.

From the Web UI:
1. Paste your OpenAI API key (if not set via env var)
2. Select the model (`gpt-4.1-mini` is the default — good quality, lowest cost)
3. Drag and drop your scripture files onto the upload zone
4. Click **Begin Translation Pipeline**
5. Watch live progress
6. Download results when done

---

## File Naming Convention

The pipeline detects deity and book from the filename. Name your files as:

```
godName_bookName.ext
```

| Filename | Detected as |
|---|---|
| `krishna_gita.pdf` | god: krishna, book: gita |
| `shiva_shivpurana.txt` | god: shiva, book: shivpurana |
| `hanuman_sundarkand.pdf` | god: hanuman, book: sundarkand |
| `rama_ramayana_01.pdf` | god: rama, book: ramayana, chapter: 1 |
| `rama_ramayana_02.pdf` | god: rama, book: ramayana, chapter: 2 |

Multi-chapter books: name files with a number suffix (`_01`, `_02`, etc.) — the pipeline groups them, processes each chapter, then merges into one combined file.

If you have badly named files, add entries to `filename_mappings.json` manually:

```json
{
  "scan_003.jpg": { "god": "krishna", "book": "gita" }
}
```

---

## Output Structure

After the pipeline runs, `translated_corpus/` contains:

**Flat files** (what your RAG reads):
```
translated_corpus/
├── krishna_gita_english.txt
├── krishna_gita_hindi.txt
├── krishna_gita_sanskrit.txt
├── krishna_gita_metadata.json
├── shiva_shivpurana_english.txt
...
```

**Chapter-wise files** (granular backup):
```
translated_corpus/
├── krishna/
│   └── gita/
│       ├── chapter_01/
│       │   ├── english.txt
│       │   ├── hindi.txt
│       │   └── sanskrit.txt
│       ├── chapter_02/
│       ...
```

**Metadata JSON** (one per book):
```json
{
  "god": "krishna",
  "book": "gita",
  "source_language": "sa",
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
  "processing_time_seconds": 142.3,
  "model": "gpt-4.1-mini"
}
```

---

## Ingesting into RAG

Once the pipeline finishes, the flat `.txt` files in `translated_corpus/` need to be embedded and pushed into Firestore so the RAG backend can search them.

**The embedding step is handled by `embedding (later).py`** — this is currently in progress. When ready, the command will be:

```bash
source venv/bin/activate
python "embedding (later).py"
```

This will:
1. Read all `.txt` files from `translated_corpus/`
2. Split them into ~512-char chunks
3. Embed each chunk via Vertex AI (`text-embedding-004`)
4. Write chunks to the Firestore `chunks` collection
5. Skip already-embedded files (idempotent via checksum tracking)

For now, if you need to manually ingest translated files into the RAG backend, use the RAG engine's admin panel (`rag-engine/static/`) to upload files directly.

### What the RAG backend reads

The Firestore `chunks` collection is what the RAG backend searches. Each chunk document has:

```
chunks/{chunk_id}
├── text          ← the passage text
├── embedding     ← vector (768 dims, Vertex AI)
├── language      ← "english" / "hindi" / "sanskrit"
├── metadata
│   ├── god       ← "krishna" — RAG filters by this per deity chat
│   ├── book      ← "gita"
│   ├── chapter   ← "Chapter 2"
│   └── title     ← "Bhagavad Gita"
└── created_at
```

No code changes needed in the RAG backend — it picks up new chunks automatically.

---

## Configuration

All pipeline settings are in `services/config.py`:

| Setting | Default | Description |
|---|---|---|
| `output_folder` | `translated_corpus` | Where output files are saved |
| `model` | `gpt-4.1-mini` | OpenAI model (also changeable in Web UI) |
| `languages` | `english, hindi, sanskrit` | Target languages |
| `chunk_size` | `8000` | Characters per translation chunk |
| `max_concurrent_translations` | `5` | Parallel OpenAI calls |
| `gdrive_enabled` | `False` | Upload output to Google Drive after run |

---

## Cost Reference

Using `gpt-4.1-mini` (default):

| Scripture | Approx. size | Estimated cost | Time |
|---|---|---|---|
| Bhagavad Gita (18 chapters) | ~70K chars | $0.50–0.80 | 4–6 min |
| Single Purana chapter | ~10K chars | $0.08–0.12 | 1 min |
| Full Purana (50+ chapters) | ~500K chars | $3–5 | 30–45 min |

The pipeline prints a cost summary after every run.

---

## Every Time You Use It

```bash
cd "rag-engine/Translation Pipeline"   # must be in this folder
source venv/bin/activate               # macOS/Linux
# venv\Scripts\Activate.ps1           # Windows
export OPENAI_API_KEY="sk-proj-..."
python server.py
# Open http://localhost:5001
```
