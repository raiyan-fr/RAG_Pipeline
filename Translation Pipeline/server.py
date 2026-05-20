"""
═══════════════════════════════════════════════════════════════════
  SCRIPTURE CORPUS CREATOR — Web UI Server
  ─────────────────────────────────────────
  Flask app with drag-and-drop file upload.
  Upload files → kicks off pipeline → shows progress → download results.
═══════════════════════════════════════════════════════════════════
"""

import os
import asyncio
import uuid
import threading
from pathlib import Path
from datetime import datetime

from flask import Flask, request, jsonify, send_from_directory, send_file
from werkzeug.utils import secure_filename

from services import CorpusPipeline, PipelineConfig

# ─── App Setup ──────────────────────────────────────────────────
app = Flask(__name__, static_folder="static")
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100MB max upload

UPLOAD_FOLDER = Path("uploads")
OUTPUT_FOLDER = Path("translated_corpus")
UPLOAD_FOLDER.mkdir(exist_ok=True)
OUTPUT_FOLDER.mkdir(exist_ok=True)

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tiff", ".bmp", ".webp", ".txt", ".md"}

# In-memory job tracking
jobs = {}


# ─── Helpers ────────────────────────────────────────────────────

def allowed_file(filename):
    return Path(filename).suffix.lower() in ALLOWED_EXTENSIONS


def run_pipeline_async(job_id: str, file_paths: list, config: PipelineConfig):
    """Run pipeline in a background thread."""
    import time
    jobs[job_id]["status"] = "processing"
    jobs[job_id]["started_at"] = datetime.utcnow().isoformat()

    start_time = time.time()
    try:
        pipeline = CorpusPipeline(config)
        paths = [Path(f) for f in file_paths]
        results = asyncio.run(pipeline.run(paths))

        processing_time = time.time() - start_time
        jobs[job_id]["status"] = "completed"
        jobs[job_id]["results"] = results or []
        jobs[job_id]["completed_at"] = datetime.utcnow().isoformat()
        jobs[job_id]["processing_time"] = round(processing_time, 2)
        jobs[job_id]["stats"] = pipeline.engine.stats
        jobs[job_id]["output_files"] = [
            str(f.relative_to(Path(".")))
            for f in OUTPUT_FOLDER.rglob("*")
            if f.is_file()
        ]

    except Exception as e:
        jobs[job_id]["status"] = "failed"
        jobs[job_id]["error"] = str(e)


# ─── API Routes ─────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory("static", "index.html")


@app.route("/api/upload", methods=["POST"])
def upload_files():
    """Upload files and start the translation pipeline."""
    if "files" not in request.files:
        return jsonify({"error": "No files provided"}), 400

    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files selected"}), 400

    # Get config from form data
    model = request.form.get("model", "gpt-4.1-mini")
    api_key = request.form.get("api_key", os.getenv("OPENAI_API_KEY", ""))
    # --- GEMINI PIVOT (commented out) ---
    # model = request.form.get("model", "gemini-2.5-flash")
    # api_key = request.form.get("api_key", os.getenv("GEMINI_API_KEY", ""))

    # Save uploaded files
    job_id = str(uuid.uuid4())[:8]
    job_upload_dir = UPLOAD_FOLDER / job_id
    job_upload_dir.mkdir(parents=True, exist_ok=True)

    saved_paths = []
    file_info = []
    for f in files:
        if f and allowed_file(f.filename):
            filename = secure_filename(f.filename)
            filepath = job_upload_dir / filename
            f.save(filepath)
            saved_paths.append(str(filepath))
            file_info.append({
                "name": filename,
                "size": filepath.stat().st_size
            })

    if not saved_paths:
        return jsonify({"error": "No valid files uploaded"}), 400

    # Create job
    config = PipelineConfig(
        input_folder=str(job_upload_dir),
        output_folder=str(OUTPUT_FOLDER),
        model=model,
        api_key=api_key,
        gdrive_enabled=os.getenv("GDRIVE_ENABLED", "false").lower() == "true",
        gdrive_credentials=os.getenv("GDRIVE_CREDENTIALS", ""),
        gdrive_folder_id=os.getenv("GDRIVE_FOLDER_ID", ""),
    )

    jobs[job_id] = {
        "id": job_id,
        "status": "queued",
        "files": file_info,
        "created_at": datetime.utcnow().isoformat(),
    }

    # Start pipeline in background
    thread = threading.Thread(
        target=run_pipeline_async,
        args=(job_id, saved_paths, config),
        daemon=True
    )
    thread.start()

    return jsonify({"job_id": job_id, "files": file_info, "status": "queued"})


@app.route("/api/status/<job_id>")
def job_status(job_id):
    """Check the status of a processing job."""
    if job_id not in jobs:
        return jsonify({"error": "Job not found"}), 404
    return jsonify(jobs[job_id])


@app.route("/api/outputs")
def list_outputs():
    """List all generated output files."""
    files = []
    for f in OUTPUT_FOLDER.rglob("*"):
        if f.is_file():
            files.append({
                "path": str(f.relative_to(OUTPUT_FOLDER)),
                "name": f.name,
                "size": f.stat().st_size,
            })
    return jsonify({"files": files})


@app.route("/api/download/<path:filepath>")
def download_file(filepath):
    """Download a specific output file."""
    full_path = OUTPUT_FOLDER / filepath
    if not full_path.exists():
        return jsonify({"error": "File not found"}), 404
    return send_file(full_path, as_attachment=True)


@app.route("/api/download-all/<job_id>")
def download_all(job_id):
    """Download all outputs as a zip."""
    import zipfile
    import io

    if job_id not in jobs or jobs[job_id]["status"] != "completed":
        return jsonify({"error": "Job not ready"}), 400

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in OUTPUT_FOLDER.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(OUTPUT_FOLDER))

    buffer.seek(0)
    return send_file(
        buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"translated_corpus_{job_id}.zip"
    )


# ─── Serve ──────────────────────────────────────────────────────

if __name__ == "__main__":
    print("═" * 50)
    print("  Scripture Corpus Creator — Web UI")
    print("  http://localhost:5001")
    print("═" * 50)
    app.run(host="0.0.0.0", port=5001, debug=True)
