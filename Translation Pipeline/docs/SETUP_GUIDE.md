# Scripture Corpus Creator — Setup Guide

Complete walkthrough to get the pipeline running on your machine. Covers everything from installing Python to getting your first translated output.

---

## Project Structure

```
Translation Pipeline/
├── server.py              ← entrypoint — run this to start the web UI
├── services/
│   ├── config.py          ← all settings (output folder, model, chunk size, etc.)
│   ├── extractor.py       ← PDF/OCR/text extraction
│   ├── processor.py       ← cleaning, language detection, chapter splitting
│   ├── translator.py      ← OpenAI translation engine
│   ├── gdrive.py          ← optional Google Drive backup
│   └── pipeline.py        ← orchestrates the full pipeline
├── static/index.html      ← drag-and-drop web UI (served by server.py)
├── requirements.txt       ← Python dependencies
└── filename_mappings.json ← auto-populated file→god/book mappings
```

---

## Prerequisites

You need three things before starting:

1. **Python 3.9+** installed on your machine
2. **An OpenAI API key** (starts with `sk-proj-...`)
3. **Your scripture files** (PDFs, images, or text files)

Check if Python is installed:

```bash
python3 --version
```

If you see `Python 3.9.x` or higher, you're good. If not, download from [python.org](https://python.org/downloads/).

---

## Step 1: Navigate to the project folder

You must be **inside the `Translation Pipeline/` folder** when you activate the venv and run the server. Running from `rag-engine/` or a parent folder will use the wrong venv and Python.

```bash
cd "path/to/rag-engine/Translation Pipeline"
```

Confirm you're in the right place:

```bash
ls            # should show: server.py  services/  static/  venv/  requirements.txt
```

---

## Step 2: Create a virtual environment and install dependencies

Using a venv keeps all dependencies isolated from your system Python — recommended.

**macOS / Linux:**

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

**Windows (PowerShell):**

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**Windows (CMD):**

```cmd
python -m venv venv
venv\Scripts\activate.bat
pip install -r requirements.txt
```

Your terminal prompt will show `(venv)` when the environment is active. Always activate it before running `server.py`.

To deactivate when you're done:

```bash
deactivate
```

This installs:

- `openai` — talks to the OpenAI API
- `flask` — runs the web UI server
- `pdfminer.six` — extracts text from PDFs
- `Pillow` — handles image files
- `pytesseract` — OCR for scanned images
- `pdf2image` — converts PDF pages to images (fallback OCR)
- `langdetect` — detects source language of your files

---

## Step 3: Install Tesseract OCR (needed for image files)

Tesseract is the engine that reads text from images. Skip this if you only have PDFs and text files.

**Ubuntu / Debian:**

```bash
sudo apt update
sudo apt install tesseract-ocr tesseract-ocr-hin tesseract-ocr-san tesseract-ocr-eng
```

**macOS (Homebrew):**

```bash
brew install tesseract
brew install tesseract-lang   # Hindi and Sanskrit language packs
```

**Windows:**

1. Go to [github.com/UB-Mannheim/tesseract/wiki](https://github.com/UB-Mannheim/tesseract/wiki)
2. Download the latest `.exe` installer
3. Run the installer. On the "Choose Components" screen, expand "Additional language data" and check `Hindi`, `Sanskrit`, `English`
4. Note the install path — typically `C:\Program Files\Tesseract-OCR`
5. Add it to your system PATH:
   - Press `Win + R`, type `sysdm.cpl`, click OK
   - Go to "Advanced" → "Environment Variables"
   - Under "System variables", find `Path`, click "Edit"
   - Click "New" and paste: `C:\Program Files\Tesseract-OCR`
6. **Restart your terminal** after changing PATH

Verify it works:

```bash
tesseract --version
tesseract --list-langs   # should show hin, san, eng
```

---

## Step 4: Get your OpenAI API key

1. Go to [platform.openai.com/api-keys](https://platform.openai.com/api-keys)
2. Click "Create new secret key"
3. Copy the key (starts with `sk-proj-...`)
4. Make sure your account has credits loaded (`gpt-4.1-mini` costs roughly $0.60 per full scripture book translated into 3 languages)

Set it as an environment variable:

**Linux / macOS:**

```bash
export OPENAI_API_KEY="sk-proj-your-key-here"
```

To make this permanent, add that line to your `~/.bashrc` or `~/.zshrc`.

**Windows (PowerShell):**

```powershell
$env:OPENAI_API_KEY = "sk-proj-your-key-here"
```

---

## Step 5: Name and organize your input files

The pipeline reads the filename to know which deity and which book it is. Name your files using this pattern:

```
godName_bookName.ext
```

### Naming examples

| Your file | What the pipeline understands |
|---|---|
| `krishna_gita.pdf` | God: krishna, Book: gita |
| `shiva_shivpurana.txt` | God: shiva, Book: shivpurana |
| `hanuman_sundarkand.pdf` | God: hanuman, Book: sundarkand |
| `rama_ramayana_01.pdf` | God: rama, Book: ramayana, Chapter: 1 |
| `rama_ramayana_02.pdf` | God: rama, Book: ramayana, Chapter: 2 |

### If your files have messy names

The pipeline has automatic detection strategies:

- `gita.pdf` → auto-detects **krishna** (knows Gita belongs to Krishna)
- `bhagavad_gita.pdf` → auto-detects **krishna**
- `Shiva - Shiv Purana.pdf` → normalizes to **shiva / shiv_purana**

For truly unrecognizable names, the pipeline sends the first 800 chars to OpenAI to identify the text, then saves the result to `filename_mappings.json`.

You can also pre-fill `filename_mappings.json` manually:

```json
{
  "scan_003.jpg": { "god": "krishna", "book": "gita" },
  "my weird file.pdf": { "god": "shiva", "book": "shivpurana", "chapter": 4 }
}
```

### If chapters are in separate files

Name them with a number at the end — the pipeline groups them by book and merges automatically:

```
krishna_gita_01.pdf
krishna_gita_02.pdf
...
krishna_gita_18.pdf
```

---

## Step 6: Run the pipeline

```bash
python server.py
```

Open your browser to **http://localhost:5001**. From there:

1. Paste your OpenAI API key in the config panel
2. Choose the model (`gpt-4.1-mini` is the default)
3. Drag and drop your scripture files onto the upload zone
4. Click "Begin Translation Pipeline"
5. Watch live progress
6. Download the results when done

The uploaded files go into `uploads/` and the translated output lands in `translated_corpus/` (relative to where you ran `server.py`).

---

## Step 7: Check your output

```bash
ls translated_corpus/
```

### Flat files (your RAG will read these)

```
translated_corpus/
├── krishna_gita_english.txt
├── krishna_gita_hindi.txt
├── krishna_gita_sanskrit.txt
├── krishna_gita_metadata.json
├── shiva_shivpurana_english.txt
...
```

### Chapter-wise files (granular backup)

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

### Metadata JSON

Each book gets a `_metadata.json`:

```json
{
  "god": "krishna",
  "book": "gita",
  "source_file": "krishna_gita.pdf",
  "source_language": "sa",
  "chapters_count": 18,
  "translated_languages": ["english", "hindi", "sanskrit"],
  "files": {
    "english": {
      "filename": "krishna_gita_english.txt",
      "char_count": 45230,
      "word_count": 7891,
      "checksum": "a1b2c3d4e5f6..."
    }
  },
  "processing_time_seconds": 142.3,
  "model": "gpt-4.1-mini"
}
```

---

## Step 8: Feed into your RAG system

```python
from pathlib import Path
import json

corpus = Path("translated_corpus")

for txt_file in corpus.glob("*_english.txt"):
    meta_name = txt_file.name.replace("_english.txt", "_metadata.json")
    meta = json.loads((corpus / meta_name).read_text())
    text = txt_file.read_text(encoding="utf-8")

    chunks = your_chunker(text)
    for chunk in chunks:
        embedding = your_embed_fn(chunk)
        your_vector_db.upsert(
            vector=embedding,
            metadata={"god": meta["god"], "book": meta["book"], "language": "english"}
        )
```

---

## Configuration

All settings are in `services/config.py`. Key options:

| Setting | Default | Description |
|---|---|---|
| `output_folder` | `translated_corpus` | Where translated files are saved |
| `model` | `gpt-4.1-mini` | OpenAI model (also settable in Web UI) |
| `languages` | `english, hindi, sanskrit` | Target translation languages |
| `chunk_size` | `8000` chars | Characters per translation chunk |
| `max_concurrent_translations` | `5` | Parallel OpenAI API calls |
| `gdrive_enabled` | `False` | Optional Google Drive backup |

To change the output folder, edit line 14 of `services/config.py`:

```python
output_folder: str = "data/translated_corpus"
```

---

## Troubleshooting

### "No module named 'flask'" even though venv is active

This happens when you have two venvs stacked — for example, if you previously activated the `rag-engine/` venv and then activated the Translation Pipeline venv on top of it. The outer venv's `python` shadows the inner one, so `python server.py` runs the wrong interpreter.

Check what Python you're actually using:

```bash
which python
# Should print: .../Translation Pipeline/venv/bin/python
# If it prints .../rag-engine/venv/bin/python you have a stacked venv
```

Fix: deactivate all venvs, then re-activate only the Translation Pipeline one **from inside the Translation Pipeline folder**:

```bash
deactivate   # deactivate inner venv (if stacked)
deactivate   # deactivate outer venv (rag-engine or other)
cd "rag-engine/Translation Pipeline"
source venv/bin/activate
which python  # now should show Translation Pipeline/venv/bin/python
python server.py
```

### "openai package not found"

```bash
pip install openai
```

### "tesseract is not installed or not in PATH"

Install Tesseract (Step 3 above). On Windows, make sure the install folder is in your system PATH.

### "No text extracted from file.pdf"

The PDF is likely a scanned image. Install `pdf2image` — the pipeline automatically falls back to OCR:

```bash
pip install pdf2image
# Also need poppler:
# Ubuntu: sudo apt install poppler-utils
# macOS: brew install poppler
```

### "Rate limit exceeded" or "429 Too Many Requests"

Lower concurrency in `services/config.py`:

```python
max_concurrent_translations: int = 2
```

Or wait a minute — the pipeline has built-in retry logic (3 retries with exponential backoff).

### "API key not found"

Check with:

```bash
echo $OPENAI_API_KEY      # Linux/macOS
echo %OPENAI_API_KEY%     # Windows CMD
```

If empty, re-export it (Step 4 above). You can also paste the key directly in the Web UI.

### Translation quality issues

If translations mix languages, the chunk size is likely too small. Increase it in `services/config.py`:

```python
chunk_size: int = 12000
```

For critical texts, use the full model — change in the Web UI model selector or in `services/config.py`:

```python
model: str = "gpt-4.1"
```

This costs ~10x more but produces noticeably better Sanskrit and formal Hindi.

### Pipeline crashed mid-run

Re-upload via the Web UI. Already-translated output in `translated_corpus/` will be overwritten with fresh translations. Your `filename_mappings.json` is preserved so auto-detected god/book mappings carry over.

---

## Cost reference

| Scripture | Approx. size | Estimated cost | Time |
|---|---|---|---|
| Bhagavad Gita (18 chapters) | ~70K chars | $0.50–0.80 | 4–6 min |
| Single Purana chapter | ~10K chars | $0.08–0.12 | 1 min |
| Full Purana (50+ chapters) | ~500K chars | $3–5 | 30–45 min |
| One scanned page (image) | ~2K chars | $0.02 | 15 sec |

---

## Project files reference

| File | Purpose | You edit it? |
|---|---|---|
| `server.py` | Web UI server — the entrypoint | No |
| `services/config.py` | All pipeline settings | Yes — change output folder, model, languages, chunk size |
| `services/pipeline.py` | Orchestrates extraction → translation → saving | Only if changing pipeline flow |
| `services/translator.py` | OpenAI prompts and retry logic | Yes — if tuning translation quality |
| `services/extractor.py` | PDF/OCR/text extraction | No |
| `services/processor.py` | Text cleaning and chapter splitting | No |
| `services/gdrive.py` | Google Drive backup | No |
| `static/index.html` | Web UI frontend | No |
| `requirements.txt` | Python dependencies | No |
| `filename_mappings.json` | File-to-scripture mappings (auto-populated + manual) | Yes — add entries for badly-named files |
| `pipeline.log` | Runtime log (created on first run) | No — read it to debug issues |

---

## Quick start (copy-paste)

**macOS / Linux:**

```bash
# One-time setup — run from inside Translation Pipeline/
cd "rag-engine/Translation Pipeline"
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
brew install tesseract tesseract-lang   # macOS — skip if no image files
export OPENAI_API_KEY="sk-proj-your-key"

# Every time you want to run it
cd "rag-engine/Translation Pipeline"   # must be here before activating
source venv/bin/activate
python server.py
# Open http://localhost:5001, upload files, done.
```

**Windows (PowerShell):**

```powershell
# One-time setup — run from inside Translation Pipeline/
cd "rag-engine\Translation Pipeline"
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:OPENAI_API_KEY = "sk-proj-your-key"

# Every time you want to run it
cd "rag-engine\Translation Pipeline"
venv\Scripts\Activate.ps1
python server.py
# Open http://localhost:5001, upload files, done.
```
