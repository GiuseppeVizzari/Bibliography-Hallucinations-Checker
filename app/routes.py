import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List
from flask import Blueprint, render_template, request, current_app, jsonify
from werkzeug.utils import secure_filename

from .pdf_processor import extract_bibliography
from .checkers import check_reference
from .checkers.config import MAX_WORKERS

logger = logging.getLogger(__name__)

bp = Blueprint('main', __name__)

ALLOWED_EXTENSIONS = {'pdf'}

_upload_folder_ready = None


def _ensure_upload_folder(folder: str) -> None:
    """Create the uploads folder once per process (cheap after first call)."""
    global _upload_folder_ready
    if _upload_folder_ready != folder:
        os.makedirs(folder, exist_ok=True)
        _upload_folder_ready = folder

# In-memory job tracker for AJAX polling
# job_id -> {status, total, checked, results, filepath, error, completed_at}
_jobs = {}
_jobs_lock = threading.Lock()
# Cleanup thread control
_cleanup_stop = threading.Event()
_cleanup_thread = None


def _cleanup_worker() -> None:
    """Background thread: remove jobs completed more than 5 minutes ago."""
    while not _cleanup_stop.is_set():
        _cleanup_stop.wait(60)  # run every 60 seconds
        now = time.time()
        cutoff = now - 300  # 5 minutes
        to_remove = []
        with _jobs_lock:
            for job_id, job in _jobs.items():
                if job["status"] in ("complete", "error") and job.get("completed_at", 0) < cutoff:
                    to_remove.append(job_id)
            for job_id in to_remove:
                del _jobs[job_id]
        if to_remove:
            logger.info(f"Cleaned up {len(to_remove)} expired job(s)")


# Lock that serialises cleanup-thread startup (separate from _jobs_lock)
_cleanup_start_lock = threading.Lock()


def _ensure_cleanup_thread() -> None:
    """Start the cleanup thread if not already running.

    Thread-safe: only one cleanup thread is ever started, even if this
    function is called from multiple request threads simultaneously.
    """
    global _cleanup_thread
    with _cleanup_start_lock:
        if _cleanup_thread is not None and _cleanup_thread.is_alive():
            return
        _cleanup_stop.clear()
        _cleanup_thread = threading.Thread(target=_cleanup_worker, daemon=True)
        _cleanup_thread.start()


def allowed_file(filename: str) -> bool:
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def _check_single_ref(index: int, ref: str, total: int) -> Dict[str, Any]:
    """Worker function: check one reference, return result dict."""
    logger.info(f"[{index}/{total}]")
    check_result = check_reference(ref)
    return {
        "original": ref,
        "original_url": check_result.get("original_url"),
        "check": check_result,
        "number": index
    }


def _process_job(job_id: str, filepath: str, refs: List[str]) -> None:
    """Background worker: process a bibliography job and update job state."""
    total = len(refs)
    results = [None] * total
    checked = 0

    try:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = {
                executor.submit(_check_single_ref, i, ref, total): i
                for i, ref in enumerate(refs, 1)
            }
            for future in as_completed(futures):
                try:
                    result = future.result()
                    results[result["number"] - 1] = result
                except Exception as e:
                    logger.error(f"Error in worker: {e}", exc_info=True)
                    idx = futures[future]
                    results[idx - 1] = {
                        "original": refs[idx - 1],
                        "original_url": None,
                        "check": {"status": "error", "message": str(e), "similarity": 0.0},
                        "number": idx
                    }

                # Update progress after each completed reference
                checked += 1
                with _jobs_lock:
                    if job_id in _jobs:
                        _jobs[job_id]["checked"] = checked

        with _jobs_lock:
            if job_id in _jobs:
                _jobs[job_id]["results"] = results
                _jobs[job_id]["status"] = "complete"
                _jobs[job_id]["completed_at"] = time.time()

    except Exception as e:
        logger.error(f"Error processing job {job_id}: {e}", exc_info=True)
        with _jobs_lock:
            if job_id in _jobs:
                _jobs[job_id]["error"] = str(e)
                _jobs[job_id]["status"] = "error"
                _jobs[job_id]["completed_at"] = time.time()
    finally:
        # Clean up uploaded file
        if os.path.exists(filepath):
            os.remove(filepath)


@bp.route('/status/<job_id>', methods=['GET'])
def job_status(job_id: str):
    """Polling endpoint: return job progress as JSON."""
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            return jsonify({"status": "not_found", "error": "Job not found"}), 404
        return jsonify({
            "status": job["status"],
            "total": job["total"],
            "checked": job["checked"],
            "error": job.get("error"),
            "results": job.get("results") if job["status"] == "complete" else None
        })


@bp.route('/', methods=['GET', 'POST'])
def index():
    if request.method == 'POST':
        # Check if file is present
        if 'file' not in request.files:
            return jsonify({"error": "No file part"}), 400

        file = request.files['file']

        if file.filename == '':
            return jsonify({"error": "No selected file"}), 400

        if file and allowed_file(file.filename):
            filename = secure_filename(file.filename)
            # Save temporarily
            upload_folder = os.path.join(current_app.root_path, 'uploads')
            _ensure_upload_folder(upload_folder)
            filepath = os.path.join(upload_folder, filename)
            
            try:
                file.save(filepath)
            except OSError as e:
                logger.error(f"Failed to save uploaded file {filepath}: {e}", exc_info=True)
                return jsonify({"error": "Failed to save uploaded file. Please try again."}), 500

            # Process PDF
            try:
                refs = extract_bibliography(filepath)
                if not refs:
                    # Clean up the file before returning error
                    if os.path.exists(filepath):
                        os.remove(filepath)
                    return jsonify({"error": "No references found or bibliography section not detected."}), 400

                total_refs = len(refs)

                logger.info(f"\n{'='*60}")
                logger.info(f"Processing {total_refs} references")
                logger.info(f"{'='*60}\n")

                # Create async job for AJAX clients
                job_id = str(uuid.uuid4())
                with _jobs_lock:
                    _jobs[job_id] = {
                        "status": "processing",
                        "total": total_refs,
                        "checked": 0,
                        "results": None,
                        "filepath": filepath,
                        "error": None
                    }

                _ensure_cleanup_thread()

                # Launch background worker
                threading.Thread(
                    target=_process_job,
                    args=(job_id, filepath, refs),
                    daemon=True
                ).start()

                return jsonify({"job_id": job_id, "status": "processing"})

            except Exception as e:
                logger.error(f"Error processing file: {e}", exc_info=True)
                # Clean up on error
                if os.path.exists(filepath):
                    try:
                        os.remove(filepath)
                    except OSError:
                        pass
                return jsonify({"error": str(e)}), 500

    return render_template('index.html')
