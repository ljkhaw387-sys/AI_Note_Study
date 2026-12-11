# -*- coding: utf-8 -*-
"""server.py — Local web server (§7 spec + multi-subject library + code sandbox)

Responsibilities:
    - Serve index.html / static assets / data.json / search_index.json / images
    - /api/images/ path traversal defense + 404 JSON (no Flask default HTML error pages)
    - /api/status system status (?subject= selects subject, default "default")
    - /api/library list all subjects (library bookshelf)
    - /api/run restricted Python sandbox execution (run code blocks from notes)
    - Dynamic CORS (only http://localhost[:port] allowed, no *)

Multi-subject (library mode):
    - Subject directories: library/<subject>/ (input/ + output/)
    - All read endpoints accept ?subject= parameter (default "default")
    - Write endpoints (upload/generate) accept a subject field in the JSON body

Listen address:
    - SERVER_HOST env var, default 127.0.0.1 (default 0.0.0.0 is forbidden)
    - SERVER_PORT env var, default 8080

User flow (§1):
    python server.py → open http://localhost:8080 in a browser
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote as _url_quote

from flask import Flask, jsonify, request, send_from_directory

# ── python-dotenv: load .env before reading SERVER_HOST / SERVER_PORT ──
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    # python-dotenv not installed → ignore, fall back to process env vars
    pass

# ── Project root and key paths ──
PROJECT_ROOT = Path(__file__).resolve().parent
LIBRARY_ROOT = PROJECT_ROOT / "library"
DEFAULT_SUBJECT = "default"
STATIC_DIR = PROJECT_ROOT / "static"
INDEX_HTML = PROJECT_ROOT / "index.html"

# Subject name validity (consistent with main.py _valid_subject: no path separators/dots allowed)
_SUBJECT_RE = re.compile(r"^[A-Za-z0-9_\-一-鿿]{1,64}$")


def _valid_subject(subject: str) -> bool:
    return bool(subject) and _SUBJECT_RE.fullmatch(subject) is not None


def _subject_output(subject: str) -> Path:
    """Return the subject's output directory (must pass _valid_subject before calling)."""
    return LIBRARY_ROOT / subject / "output"


def _current_subject_strict() -> tuple[str, str | None]:
    """Read the subject name from request query/body. Unset → ("default", None).
    An explicitly supplied INVALID subject is an error (returning wrong-subject
    content silently would mislead the user). Returns (subject, error_message)."""
    subject = (request.args.get("subject") or "").strip()
    if not subject:
        payload = request.get_json(silent=True)
        if isinstance(payload, dict):
            subject = str(payload.get("subject", "")).strip()
    if not subject:
        return DEFAULT_SUBJECT, None
    if _valid_subject(subject):
        return subject, None
    return subject, "invalid subject name (letters/digits/underscore/hyphen/CJK only, ≤64 chars)"

app = Flask(__name__)  # static files served by explicit routes; Flask's default static route is disabled

# Pre-register mimetypes (Windows registry may lack .png etc. mappings, defensive supplement)
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("image/jpeg", ".jpeg")
mimetypes.add_type("image/gif", ".gif")
mimetypes.add_type("image/webp", ".webp")


# ============================================================
# CORS (§7: dynamic Origin matching, * is forbidden)
# ============================================================

# The HTTP CORS spec does not support http://localhost:* wildcard ports (invalid format),
# so the Origin header must be read dynamically and echoed back as-is (localhost only)
_LOCALHOST_ORIGIN_RE = re.compile(r"^http://localhost(:\d+)?$")

# provider → API key env var mapping (consistent with llm_engine.PROVIDER_ENV_KEYS)
_PROVIDER_ENV_KEYS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


@app.after_request
def add_cors_headers(response):
    """Dynamic CORS: only allow http://localhost or http://localhost:<any port>.

    - Origin mismatch (including missing) → no CORS headers added (same-origin requests don't need CORS)
    - Access-Control-Allow-Origin: * is forbidden
    - Generation endpoints need POST; notes editing needs PATCH, so the method
      list is unified as GET, POST, DELETE, PATCH, OPTIONS
    """
    origin = request.headers.get("Origin", "")
    if _LOCALHOST_ORIGIN_RE.match(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, PATCH, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


# JSON error handlers: Flask's default HTML error pages are forbidden anywhere
# in this API (probe finding: unknown routes / wrong methods previously served
# the default HTML 404/405 page, violating the "no HTML error pages" contract)
@app.errorhandler(404)
def _json_404(_e):
    return jsonify({"error": "not found", "path": request.path}), 404


@app.errorhandler(405)
def _json_405(_e):
    return jsonify({"error": "method not allowed", "path": request.path, "method": request.method}), 405


@app.errorhandler(500)
def _json_500(e):
    return jsonify({"error": "internal server error", "detail": str(e)}), 500


# ============================================================
# Routes (§7)
# ============================================================

@app.route("/")
def serve_index():
    """GET / → index.html (returns 503 JSON if missing; HTML error pages are forbidden)."""
    if not INDEX_HTML.exists():
        return jsonify({"error": "index.html not found"}), 503
    return send_from_directory(PROJECT_ROOT, "index.html")


@app.route("/static/<path:filename>")
def serve_static(filename):
    """GET /static/<path> → files in the static/ directory (send_from_directory has built-in traversal protection)."""
    if not STATIC_DIR.exists():
        return jsonify({"error": "static directory not found"}), 503
    return send_from_directory(STATIC_DIR, filename)


@app.route("/api/data")
def serve_data():
    """GET /api/data[?subject=] → library/<subject>/output/data.json."""
    subject, subject_err = _current_subject_strict()
    if subject_err:
        return jsonify({"error": subject_err, "subject": subject}), 400
    data_path = _subject_output(subject) / "data.json"
    if not data_path.exists():
        return jsonify({"error": "data.json not found; run python main.py first"}), 404
    try:
        with open(data_path, "r", encoding="utf-8") as f:
            return app.response_class(
                json.dumps(json.load(f), ensure_ascii=False),
                mimetype="application/json",
            )
    except (json.JSONDecodeError, OSError) as e:
        return jsonify({"error": f"failed to read data.json: {e}"}), 500


@app.route("/api/export/markdown")
def export_markdown():
    """GET /api/export/markdown[?subject=] → the full notes as a Markdown file download.

    Converts data.json sections → GitHub-flavored Markdown:
    title → H1, chapters → H2 groups, sections → H3 with summary / bullets /
    examples / formulas ($$…$$, the MathJax/KaTeX convention) / code blocks.
    Image descriptions are included (the images themselves are referenced by
    their output path so an export stays a text artifact).
    Missing/corrupt data.json → 404/500 like /api/data. An explicitly invalid
    subject → 400 (silently exporting the wrong subject would mislead the user).
    """
    subject, subject_err = _current_subject_strict()
    if subject_err:
        return jsonify({"error": subject_err, "subject": subject}), 400
    data_path = _subject_output(subject) / "data.json"
    if not data_path.exists():
        return jsonify({"error": "data.json not found; run python main.py first"}), 404
    try:
        with open(data_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        return jsonify({"error": f"failed to read data.json: {e}"}), 500

    lines: list[str] = []
    lines.append(f"# {data.get('title', subject)}")
    if data.get("document_summary"):
        lines.append("")
        # The pipeline joins per-section summaries into one concatenated string
        # ("Heading：summary" repeated). Split on the heading boundary — a
        # Latin/digit heading immediately followed by the CJK colon — so each
        # section's summary becomes its own list line (splitting on sentence
        # punctuation alone would shred version numbers like "3.14.6").
        summary = str(data["document_summary"])
        # The pipeline concatenates "Heading：summary" runs with no separator.
        # A new run begins right after a sentence ender (。) when the text
        # between it and the next "：" looks like a heading (short, no inner
        # sentence enders) — so each section becomes one "- Heading：summary"
        # line. Version numbers like "3.14.6" survive: the rule only cuts at
        # heading boundaries, never at inner punctuation.
        rest = summary.strip()
        cuts = [0]
        for m in re.finditer(r"[。！？]", rest):
            after = m.end()
            nxt = rest.find("：", after)
            if nxt == -1:
                continue
            candidate = rest[after:nxt]
            if candidate and len(candidate) < 80 and not re.search(r"[。！？]", candidate):
                cuts.append(after)
        cuts = sorted(set(cuts))
        for i in range(len(cuts)):
            end = cuts[i + 1] if i + 1 < len(cuts) else len(rest)
            part = rest[cuts[i] : end].strip()
            if part:
                lines.append(f"- {part}")
    lines.append("")

    sections = data.get("sections") or []
    chapters = data.get("chapters") or [
        {"name": "", "section_indices": list(range(len(sections)))}
    ]
    for ch in chapters:
        name = ch.get("name") or ""
        indices = ch.get("section_indices") or []
        if name:
            lines.append(f"## {name}")
            lines.append("")
        for si in indices:
            if not isinstance(si, int) or not (0 <= si < len(sections)):
                continue
            s = sections[si]
            lines.append(f"### {s.get('raw_heading', '')}")
            lines.append("")
            if s.get("summary"):
                lines.append(str(s["summary"]))
                lines.append("")
            for b in s.get("bullets") or []:
                lines.append(f"- {b}")
            if s.get("bullets"):
                lines.append("")
            for ex in s.get("examples") or []:
                lines.append(f"> {ex}")
            if s.get("examples"):
                lines.append("")
            for formula in s.get("formulas") or []:
                lines.append(f"$$")
                lines.append(str(formula))
                lines.append("$$")
            if s.get("formulas"):
                lines.append("")
            for cb in s.get("code_blocks") or []:
                if not isinstance(cb, dict):
                    continue
                lines.append(f"```{cb.get('language', '')}")
                lines.append(str(cb.get("code", "")))
                lines.append("```")
                lines.append("")
            for img in s.get("images") or []:
                if not isinstance(img, dict):
                    continue
                lines.append(_export_image_markdown(img, subject))
            if s.get("images"):
                lines.append("")

    body = "\n".join(lines).rstrip() + "\n"
    download_name = f"{subject}_notes.md"
    return app.response_class(
        body,
        mimetype="text/markdown",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{_url_quote(download_name)}"},
    )


def _export_image_markdown(img: dict, subject: str) -> str:
    """One image → a markdown line. Raw data.json paths like "output/images/xxx.png"
    are re-rooted to the server's /api/images URL (with subject qualification)
    so the exported file's image links are live while the server runs; the
    description is kept as alt text (falls back to the raw path when absent)."""
    desc = img.get("description", "")
    path = str(img.get("path", ""))
    if not path:
        return desc
    filename = path.replace("\\", "/").rsplit("/", 1)[-1]
    url = f"/api/images/{_url_quote(filename)}?subject={_url_quote(subject)}"
    return f"![{desc}]({url})"


@app.route("/api/search")
def serve_search():
    """GET /api/search[?subject=] → library/<subject>/output/search_index.json."""
    subject, subject_err = _current_subject_strict()
    if subject_err:
        return jsonify({"error": subject_err, "subject": subject}), 400
    index_path = _subject_output(subject) / "search_index.json"
    if not index_path.exists():
        return jsonify({"error": "search_index.json not found; search disabled"}), 404
    try:
        with open(index_path, "r", encoding="utf-8") as f:
            return app.response_class(
                json.dumps(json.load(f), ensure_ascii=False),
                mimetype="application/json",
            )
    except (json.JSONDecodeError, OSError) as e:
        return jsonify({"error": f"failed to read search_index.json: {e}"}), 500


@app.route("/api/library")
def serve_library():
    """GET /api/library → list of all subjects (library bookshelf).

    Returns {subjects: [{name, title, data_ready, total_sections}]}:
    - Scans valid subject directories under library/
    - title comes from the subject's data.json (empty string if not generated)
    - Deterministic ordering (by subject name)
    """
    subjects: list[dict] = []
    if LIBRARY_ROOT.exists():
        for entry in sorted(LIBRARY_ROOT.iterdir(), key=lambda p: p.name):
            if not entry.is_dir() or not _valid_subject(entry.name):
                continue
            data_path = entry / "output" / "data.json"
            title = ""
            data_ready = data_path.exists()
            total_sections = 0
            if data_ready:
                try:
                    with open(data_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    title = str(data.get("title", ""))
                    total_sections = int(data.get("total_sections", 0))
                except (json.JSONDecodeError, OSError, ValueError, TypeError):
                    data_ready = False
            subjects.append(
                {
                    "name": entry.name,
                    "title": title,
                    "data_ready": data_ready,
                    "total_sections": total_sections,
                }
            )
    return jsonify({"subjects": subjects})


@app.route("/api/images/<path:filename>")
def serve_image(filename):
    """GET /api/images/<filename>?subject= → images in library/<subject>/output/images/.

    Security rules (§7):
    1. Path traversal defense: after resolve, the path must still be inside images_root, otherwise 403 JSON
    2. File missing → 404 JSON (Flask default HTML error pages are forbidden)
    3. Correct Content-Type (guessed by mimetypes, unknown types fall back to application/octet-stream)
    """
    subject, subject_err = _current_subject_strict()
    if subject_err:
        return jsonify({"error": subject_err, "subject": subject}), 400
    images_root = (_subject_output(subject) / "images").resolve()
    # Path traversal defense (prefix check after normalization; Path.resolve handles ../, absolute path injection, etc.)
    try:
        requested = (images_root / filename).resolve()
    except (OSError, ValueError):
        return jsonify({"error": "forbidden"}), 403
    if not str(requested).startswith(str(images_root)):
        return jsonify({"error": "forbidden"}), 403
    if not requested.exists():
        return jsonify({"error": "image not found"}), 404
    if not requested.is_file():
        return jsonify({"error": "image not found"}), 404

    # Correct Content-Type (guess_type by extension; unknown types use a generic binary stream)
    mime_type, _ = mimetypes.guess_type(requested.name)
    if mime_type is None:
        mime_type = "application/octet-stream"
    try:
        with open(requested, "rb") as f:
            data = f.read()
    except OSError:
        return jsonify({"error": "image not found"}), 404
    return app.response_class(data, mimetype=mime_type)


@app.route("/api/status")
def serve_status():
    """GET /api/status[?subject=] → system status JSON (§7 return format + subject name)."""
    subject, subject_err = _current_subject_strict()
    if subject_err:
        return jsonify({"error": subject_err, "subject": subject}), 400
    output_dir = _subject_output(subject)
    data_path = output_dir / "data.json"
    search_path = output_dir / "search_index.json"

    data_ready = data_path.exists()
    search_ready = search_path.exists()

    total_sections = 0
    generated_at = ""
    if data_ready:
        # Defensive read: a corrupted data.json must not crash the status endpoint
        try:
            with open(data_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            total_sections = int(data.get("total_sections", 0))
            generated_at = str(data.get("generated_at", ""))
        except (json.JSONDecodeError, OSError, ValueError, TypeError):
            data_ready = False  # a corrupted data.json is treated as unavailable

    return jsonify(
        {
            "subject": subject,
            "data_ready": data_ready,
            "search_ready": search_ready,
            "total_sections": total_sections,
            "generated_at": generated_at,
        }
    )


# ============================================================
# Web generation pipeline (upload → configure → trigger main.py → poll progress)
# ============================================================

# Allowed upload extensions (consistent with main.py: only .pdf / .pptx)
ALLOWED_UPLOAD_EXTENSIONS = {".pdf", ".pptx"}
# Upload size limit (32 MB; 413 when exceeded)
MAX_UPLOAD_BYTES = 32 * 1024 * 1024

# Global generation task state (single task: only one pipeline may run at a time)
_pipeline_state = {
    "running": False,     # whether the pipeline process is running
    "started_at": "",     # start time (ISO string)
    "finished_at": "",    # end time
    "exit_code": None,    # process exit code (None while running)
    "provider": "",       # provider used for this run
    "model": "",          # model used for this run
    "subject": "",        # subject for this run (--subject)
    "log_tail": [],       # recent stdout/stderr lines (ring buffer)
}
_pipeline_log_lines: list[str] = []   # full output lines (cleared before each start)
_LOG_TAIL_SIZE = 50                   # max number of lines kept in log_tail


def _append_pipeline_log(line: str) -> None:
    """Append one line of pipeline output to the global buffer and maintain the log_tail ring window."""
    _pipeline_log_lines.append(line)
    tail = _pipeline_log_lines[-_LOG_TAIL_SIZE:]
    _pipeline_state["log_tail"] = tail


def _run_pipeline_async(env_overrides: dict[str, str], subject: str) -> None:
    """Start the `python main.py --subject <subject>` subprocess in a background thread and wait for it to exit.

    - Subprocess cwd = PROJECT_ROOT (main.py internally uses absolute paths
      based on __file__ and is independent of cwd; this is just for safety)
    - env_overrides are injected into the subprocess environment (LLM_PROVIDER / API key etc.)
    - On completion, _pipeline_state is updated (exit_code / finished_at)
      for /api/generate/status polling
    - All exceptions in the thread are caught: no failure may crash the server
    """
    proc_env = os.environ.copy()
    # On Windows, the subprocess stdout pipe defaults to the locale encoding (cp1252),
    # and main.py's Chinese prints would raise UnicodeEncodeError and crash;
    # force UTF-8 output (the server-side read stream already decodes as utf-8)
    proc_env["PYTHONIOENCODING"] = "utf-8"
    proc_env.update(env_overrides)

    def _worker() -> None:
        try:
            proc = subprocess.Popen(
                [sys.executable, str(PROJECT_ROOT / "main.py"), "--subject", subject],
                cwd=str(PROJECT_ROOT),
                env=proc_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            for line in proc.stdout:
                _append_pipeline_log(line.rstrip("\n"))
            exit_code = proc.wait()
            _pipeline_state["exit_code"] = exit_code
            _append_pipeline_log(f"[pipeline] process exited, exit_code={exit_code}")
        except Exception as exc:  # noqa: BLE001 — last-resort catch in background thread; never crash the server
            _pipeline_state["exit_code"] = -1
            _append_pipeline_log(f"[server] failed to start/run pipeline: {exc}")
        finally:
            _pipeline_state["running"] = False
            _pipeline_state["finished_at"] = _utc_now_iso()

    _pipeline_state["running"] = True
    _pipeline_state["started_at"] = _utc_now_iso()
    _pipeline_state["exit_code"] = None
    _pipeline_state["log_tail"] = []
    _pipeline_log_lines.clear()

    threading.Thread(target=_worker, daemon=True).start()


def _utc_now_iso() -> str:
    """ISO string of the current UTC time (for status display)."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Saved LLM config (provider/model echoed back to the frontend after saving;
# the API key is never sent back to the frontend)
# Pre-filled from .env at startup (.env is the authoritative config source,
# so /api/config immediately echoes the existing config and users don't re-enter it every time)
_saved_config: dict[str, str] = {}


def _bootstrap_saved_config_from_env() -> None:
    """Pre-fill _saved_config from the process environment (.env already loaded) at server startup.

    Only provider/model are echoed; the API key does not enter _saved_config
    (main.py reads it from the environment itself at generate time; this only affects echo).
    """
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if provider in _PROVIDER_ENV_KEYS:
        _saved_config["provider"] = provider
        model = os.getenv("LLM_MODEL_NAME", "").strip()
        _saved_config["model"] = model


_bootstrap_saved_config_from_env()


@app.route("/api/config", methods=["GET"])
def get_config():
    """GET /api/config → saved LLM config (without the API key value).

    Returns {provider, model, has_key}:
    - provider/model: last saved values (empty strings if never saved)
    - has_key: whether an API key is saved for the provider (boolean only; the key itself is never sent back)
    """
    provider = _saved_config.get("provider", "")
    has_key = bool(_saved_config.get("api_key"))
    # A key already present in the process environment also counts as configured (command-line .env scenario)
    if not has_key and provider:
        env_key = _PROVIDER_ENV_KEYS.get(provider)
        has_key = bool(env_key and os.getenv(env_key))
    return jsonify(
        {
            "provider": provider,
            "model": _saved_config.get("model", ""),
            "has_key": has_key,
        }
    )


@app.route("/api/config", methods=["POST"])
def save_config():
    """POST /api/config → save LLM config (provider/model/api_key).

    Body (JSON): {provider, model?, api_key?}
    - provider must be one of openai/anthropic/gemini, otherwise 400
    - model optional (empty → use the provider's default model)
    - api_key optional (empty → keep the previously saved key)
    - the key is only stored in the server process memory (_saved_config); never written to disk or sent back
    """
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "invalid JSON body"}), 400
    provider = str(payload.get("provider", "")).strip().lower()
    if provider not in _PROVIDER_ENV_KEYS:
        return jsonify(
            {"error": "provider must be one of: openai, anthropic, gemini"}
        ), 400
    model = str(payload.get("model", "")).strip()
    api_key = str(payload.get("api_key", "")).strip()

    _saved_config["provider"] = provider
    _saved_config["model"] = model
    if api_key:
        _saved_config["api_key"] = api_key

    has_key = bool(_saved_config.get("api_key")) or bool(
        os.getenv(_PROVIDER_ENV_KEYS[provider])
    )
    return jsonify({"provider": provider, "model": model, "has_key": has_key})


@app.route("/api/upload", methods=["POST"])
def upload_file():
    """POST /api/upload → upload a PDF/PPTX to library/<subject>/input/.

    multipart/form-data with field name "file" + optional subject (form or query).
    Validation:
    - Extension .pdf/.pptx (Content-Type is not trusted), otherwise 400
    - Size ≤ 32 MB, otherwise 413
    - Filename sanitization: keep only safe characters; path separator injection is forbidden (traversal defense)
    - Subject name validity check (default "default")
    Written as: library/<subject>/input/<safe_name> (overwrites same-name files).
    """
    if "file" not in request.files:
        return jsonify({"error": "no file field in form data"}), 400
    upload = request.files["file"]
    if not upload.filename:
        return jsonify({"error": "empty filename"}), 400

    subject = (request.form.get("subject") or request.args.get("subject") or "").strip()
    if not subject:
        subject = DEFAULT_SUBJECT
    if not _valid_subject(subject):
        return jsonify({"error": f"invalid subject name: {subject!r}"}), 400

    # Filename sanitization: strip path parts, replace anything outside the whitelist with _
    raw_name = upload.filename
    base_name = raw_name.replace("\\", "/").rsplit("/", 1)[-1]
    safe_name = re.sub(r"[^A-Za-z0-9._\-一-鿿]", "_", base_name)
    if not safe_name or safe_name.startswith("."):
        return jsonify({"error": "invalid filename"}), 400

    suffix = Path(safe_name).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_EXTENSIONS:
        return jsonify({"error": "only .pdf / .pptx files are allowed"}), 400

    # Read into memory for the size check (32 MB cap; safe to read fully)
    data = upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        return jsonify({"error": "file too large (max 32 MB)"}), 413
    if not data:
        return jsonify({"error": "empty file"}), 400

    try:
        input_dir = LIBRARY_ROOT / subject / "input"
        input_dir.mkdir(parents=True, exist_ok=True)
        (input_dir / safe_name).write_bytes(data)
    except OSError as e:
        return jsonify({"error": f"failed to save file: {e}"}), 500

    return jsonify(
        {"saved": True, "filename": safe_name, "size": len(data), "subject": subject}
    )


@app.route("/api/generate", methods=["POST"])
def start_generation():
    """POST /api/generate → start the pipeline (python main.py --subject <s>).

    Optional JSON body: {subject?, provider?, model?, api_key?}
    - When provided, runs the same validation and save logic as /api/config first
    - Missing key or provider → 400 (can be omitted if the provider is already saved or provided via .env)
    - A pipeline is already running → 409
    - Started successfully → 202 {started: true, provider, model, subject}

    Subprocess environment injection: provider/model variables + the API key env var.
    """
    payload = request.get_json(silent=True)
    subject = DEFAULT_SUBJECT
    if isinstance(payload, dict):
        raw_subject = str(payload.get("subject", "")).strip()
        if raw_subject:
            if not _valid_subject(raw_subject):
                return jsonify({"error": f"invalid subject name: {raw_subject!r}"}), 400
            subject = raw_subject
        provider = str(payload.get("provider", "")).strip().lower()
        if provider and provider not in _PROVIDER_ENV_KEYS:
            return jsonify({"error": "invalid provider"}), 400
        model = str(payload.get("model", "")).strip()
        api_key = str(payload.get("api_key", "")).strip()
        if provider:
            _saved_config["provider"] = provider
        if model:
            _saved_config["model"] = model
        if api_key:
            _saved_config["api_key"] = api_key
    else:
        provider = ""
        model = ""
        api_key = ""

    # Aggregate final config: request body > saved config > process environment (.env)
    provider = (
        provider
        or _saved_config.get("provider")
        or os.getenv("LLM_PROVIDER", "")
    ).strip().lower()
    model = model or _saved_config.get("model") or os.getenv("LLM_MODEL_NAME", "") or ""
    api_key = api_key or (
        _saved_config.get("api_key")
        or os.getenv(_PROVIDER_ENV_KEYS.get(provider, ""), "")
        if provider
        else ""
    )
    if not api_key:
        api_key = os.getenv(_PROVIDER_ENV_KEYS.get(provider, ""), "") if provider else ""

    if not provider or provider not in _PROVIDER_ENV_KEYS:
        return jsonify(
            {"error": "LLM provider not configured (select openai/anthropic/gemini in the form)"}
        ), 400
    if not api_key:
        return jsonify({"error": "API key not configured (fill it in the form)"}), 400
    if _pipeline_state["running"]:
        return jsonify({"error": "pipeline is running; please wait for it to finish"}), 409

    # Inject into the subprocess environment (LLM_PROVIDER / LLM_MODEL_NAME / the provider's key env var)
    env_overrides = {"LLM_PROVIDER": provider}
    if model:
        env_overrides["LLM_MODEL_NAME"] = model
    env_overrides[_PROVIDER_ENV_KEYS[provider]] = api_key

    _pipeline_state["provider"] = provider
    _pipeline_state["model"] = model
    _pipeline_state["subject"] = subject
    _run_pipeline_async(env_overrides, subject)
    return jsonify(
        {"started": True, "provider": provider, "model": model, "subject": subject}
    ), 202


@app.route("/api/generate/status")
def generate_status():
    """GET /api/generate/status → current pipeline task status (polled by the frontend)."""
    subject, subject_err = _current_subject_strict()
    if subject_err:
        return jsonify({"error": subject_err, "subject": subject}), 400
    # When the pipeline finished successfully (exit 0) → attach data_ready so the frontend can auto-refresh
    data_path = _subject_output(subject) / "data.json"
    return jsonify(
        {
            "running": _pipeline_state["running"],
            "started_at": _pipeline_state["started_at"],
            "finished_at": _pipeline_state["finished_at"],
            "exit_code": _pipeline_state["exit_code"],
            "provider": _pipeline_state["provider"],
            "model": _pipeline_state["model"],
            "subject": _pipeline_state.get("subject", ""),
            "log_tail": _pipeline_state["log_tail"],
            "data_ready": data_path.exists(),
        }
    )


# ============================================================
# Code sandbox execution (run code blocks from notes + multi-language playground)
# ============================================================

# Sandbox limits (educational use: common learning libraries like numpy/pandas are allowed; resources are hard-limited)
RUN_CODE_TIMEOUT_SECONDS = 15          # per-execution timeout (seconds; Java/R start slowly)
RUN_CODE_MAX_SOURCE_BYTES = 64 * 1024  # source size limit (64 KB)
RUN_CODE_MAX_OUTPUT_CHARS = 20_000     # combined stdout+stderr output limit


def _run_process(cmd: list[str], cwd: str) -> dict:
    """subprocess execution wrapper: kill on timeout + output truncation + a unified result shape."""
    # matplotlib headless: the run sandbox has no GUI, and on some installs the
    # default backend tries to open a window / Tk and crashes with TclError.
    # Agg renders to memory (figure saving still works; plt.show() is a no-op).
    env = dict(os.environ)
    env.setdefault("MPLBACKEND", "Agg")
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=RUN_CODE_TIMEOUT_SECONDS,
        )
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": proc.stdout or "",
            "stderr": proc.stderr or "",
            "timed_out": False,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "exit_code": None,
            "stdout": "",
            "stderr": f"[sandbox] execution timed out (>{RUN_CODE_TIMEOUT_SECONDS}s), terminated. Check for infinite loops.",
            "timed_out": True,
        }


def _sandbox_result_to_response(result: dict) -> tuple:
    """Convert a sandbox result → (jsonify response, status). Truncates output when over the limit."""
    stdout, stderr = result["stdout"], result["stderr"]
    if len(stdout) + len(stderr) > RUN_CODE_MAX_OUTPUT_CHARS:
        stdout = stdout[: RUN_CODE_MAX_OUTPUT_CHARS // 2] + "\n…[output truncated]"
        stderr = stderr[: RUN_CODE_MAX_OUTPUT_CHARS // 2] + "\n…[output truncated]"
    return (
        jsonify(
            {
                "ok": result["ok"],
                "exit_code": result["exit_code"],
                "stdout": stdout,
                "stderr": stderr,
                "timed_out": result["timed_out"],
                # Inline plot images (base64 data URLs); present only when the
                # language hook captured PNGs (python matplotlib / R graphics)
                "images": result.get("images") or [],
            }
        ),
        200,
    )


# ── Multi-language runner registry ─────────────────────────────────────
# Adding a language = add one registry entry; no changes to /api/run's core logic (no hardcoding).
#
# Entry fields:
#   aliases     : language identifiers (matched against the frontend's language field, all lowercase)
#   filename    : source file name inside the sandbox
#   build_cmd   : (script_path) → command-line list; None = no server-side runner
#                 (e.g. js / html run locally in the browser)
#   detect      : returns the executable path or None (runtime detection: shutil.which)
#   client_side : True = executed by the frontend browser (server refuses and tells the frontend to run locally)
from shutil import which as _shutil_which

LANGUAGE_RUNNERS = {
    "python": {
        "aliases": ["python", "python3", "py"],
        "filename": "snippet.py",
        # -E (ignore PYTHON* env vars) instead of -I: -I implies -s, which
        # drops the user site-packages — that is where the common data-science
        # libraries (numpy/pandas/matplotlib…) live on a Microsoft Store
        # Python, and student code legitimately imports them. The sandbox cwd
        # is a fresh temp dir containing only our snippet file, so -I's
        # script-directory isolation adds nothing here.
        "build_cmd": lambda sp: [sys.executable, "-E", str(sp)],
        "detect": lambda: sys.executable,
        "client_side": False,
    },
    "java": {
        "aliases": ["java"],
        "filename": "Main.java",
        # Java single-file execution (supported by java 11+; no manual javac needed)
        "build_cmd": lambda sp: ["java", str(sp)],
        "detect": lambda: _shutil_which("java"),
        "client_side": False,
    },
    "javascript": {
        "aliases": ["javascript", "js", "node"],
        "filename": "snippet.js",
        "build_cmd": None,  # node is optional on the server side; the MVP runs it in the browser
        "detect": lambda: _shutil_which("node"),
        "client_side": True,
    },
    "html": {
        "aliases": ["html", "htm"],
        "filename": "snippet.html",
        "build_cmd": None,  # browser iframe preview
        "detect": lambda: "browser",
        "client_side": True,
    },
    "r": {
        "aliases": ["r", "rscript"],
        "filename": "snippet.R",
        "build_cmd": lambda sp: ["Rscript", str(sp)],
        "detect": lambda: _shutil_which("Rscript"),
        "client_side": False,
    },
    "php": {
        "aliases": ["php"],
        "filename": "snippet.php",
        "build_cmd": lambda sp: ["php", str(sp)],
        "detect": lambda: _shutil_which("php"),
        "client_side": False,
    },
}


def _lookup_runner(language: str) -> tuple[str | None, dict | None]:
    """Language name → (registry key, runner config). Unknown language → (None, None)."""
    lang = (language or "").strip().lower()
    if not lang:
        lang = "python"
    for key, cfg in LANGUAGE_RUNNERS.items():
        if lang in cfg["aliases"] or lang == key:
            return key, cfg
    return None, None


@app.route("/api/notes", methods=["DELETE"])
def delete_notes():
    """DELETE /api/notes?subject= → delete the subject's generated notes (output/).

    Removes library/<subject>/output/ entirely (data.json, search index, cache,
    extracted images, logs — and files_state.json, so a later regeneration is a
    FULL rerun from scratch: LLM responses are re-requested and re-billed).
    The input/ directory (uploaded PDF/PPTX sources) is kept, so the source
    files need no re-upload. The frontend reloads into the
    data-not-ready branch afterwards.

    Safety:
    - subject validated via _valid_subject (path traversal defense)
    - a running pipeline for the same subject → 409 (refuse to delete mid-run)
    - missing output/ → still 200 (idempotent delete)
    """
    subject, subject_err = _current_subject_strict()
    if subject_err:
        return jsonify({"error": subject_err, "subject": subject}), 400
    if _pipeline_state["running"] and _pipeline_state.get("subject") == subject:
        return jsonify({"error": "pipeline is running for this subject; wait for it to finish"}), 409
    output_dir = _subject_output(subject)
    if output_dir.exists():
        try:
            shutil.rmtree(output_dir)
        except OSError as e:
            return jsonify({"error": f"failed to delete output directory: {e}"}), 500
    return jsonify({"deleted": True, "subject": subject})


@app.route("/api/notes", methods=["OPTIONS"])
def _notes_options():
    # Kept as its own handler only so /api/notes OPTIONS stays discoverable
    # next to the DELETE/PATCH routes it serves; same 204 as _preflight below
    return ("", 204)


# Editable section fields (whitelist: only these may be PATCHed; structural
# fields like section_index / page_range / source_chunks stay server-owned)
_EDITABLE_SECTION_FIELDS = (
    "summary",
    "bullets",
    "examples",
    "formulas",
    "code_blocks",
    "images",
    "raw_heading",
)

# Sections[].images entries: only description may be edited (path is
# server-managed; the frontend never rewrites image file locations)
_EDITABLE_IMAGE_FIELDS = ("description",)


@app.route("/api/notes", methods=["PATCH"])
def edit_notes():
    """PATCH /api/notes?subject= → edit fields of one section of data.json.

    Body JSON: {section_index: int, changes: {field: value, ...}}
    - section_index must reference an existing section (0-based)
    - changes is a whitelist-restricted partial update (only the content
      fields in _EDITABLE_SECTION_FIELDS); unknown keys → 400
    - the merged section must still pass SectionSchema validation
      (size limits, formula delimiters, page_range shape etc.)
    - data.json is rewritten atomically (tmp + os.replace) and the inverted
      search index is rebuilt from the updated data (a heading/summary edit
      must be searchable immediately)
    - a pipeline run for the same subject → 409 (refuse concurrent writes)

    images editing is limited to the description text: PATCHing an image's
    path would break the /api/images/ link, so it is rejected (400).
    """
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON body required"}), 400

    subject, subject_err = _current_subject_strict()
    if subject_err:
        return jsonify({"error": subject_err, "subject": subject}), 400
    if _pipeline_state["running"] and _pipeline_state.get("subject") == subject:
        return jsonify({"error": "pipeline is running for this subject; wait for it to finish"}), 409

    # ── Locate + load the current data.json ──
    data_path = _subject_output(subject) / "data.json"
    if not data_path.exists():
        return jsonify({"error": "data.json not found; run python main.py first"}), 404
    try:
        with open(data_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        return jsonify({"error": f"failed to read data.json: {e}"}), 500

    raw_index = payload.get("section_index")
    sections = data.get("sections")
    if not isinstance(sections, list):
        return jsonify({"error": "data.json has no sections array"}), 400
    if not isinstance(raw_index, int) or isinstance(raw_index, bool) or not (0 <= raw_index < len(sections)):
        return jsonify({"error": f"section_index must be an integer in [0, {len(sections) - 1}]"}), 400
    section = sections[raw_index]

    changes = payload.get("changes")
    if not isinstance(changes, dict) or not changes:
        return jsonify({"error": "changes must be a non-empty object"}), 400

    # ── Whitelist check (structural fields are server-owned; images.path too) ──
    unknown = [k for k in changes if k not in _EDITABLE_SECTION_FIELDS]
    if unknown:
        return jsonify(
            {
                "error": f"non-editable field(s): {', '.join(sorted(unknown))}",
                "editable": list(_EDITABLE_SECTION_FIELDS),
            }
        ), 400
    if "images" in changes and isinstance(changes["images"], list):
        for img in changes["images"]:
            if isinstance(img, dict):
                bad_img_keys = [k for k in img if k not in _EDITABLE_IMAGE_FIELDS]
                if bad_img_keys:
                    return jsonify(
                        {"error": f"image entries only allow editing: {', '.join(_EDITABLE_IMAGE_FIELDS)}"}
                    ), 400

    # ── Merge + validate the updated section through the schema ──
    # (shallow copy; the field values themselves come from the request)
    merged = dict(section)
    merged.update(changes)
    from schemas import SectionSchema  # local import: keeps startup lightweight

    try:
        SectionSchema.model_validate(merged)
    except Exception as e:  # noqa: BLE001 — validation error detail goes to the client
        return jsonify({"error": f"validation failed: {e}"}), 400

    # ── Commit: write data.json atomically + rebuild the search index ──
    # Capture the PRE-edit heading before the update: _record_user_edit uses it
    # as the overlay anchor, and the anchor must match the heading a
    # regeneration would produce (the pre-edit one). Section 3's drifted-index
    # fallback also matches on this value — a post-edit anchor would never
    # line up after the user renames a heading, dropping the edit on regen.
    pre_edit_heading = section.get("raw_heading", "")
    section.update(changes)
    from merger import build_search_index_from_data

    try:
        _write_json_atomic(data_path, data)
        search_path = _subject_output(subject) / "search_index.json"
        _write_json_atomic(search_path, build_search_index_from_data(data))
        # Persist the edit into the overlay so a pipeline re-run re-applies it
        # (regeneration rebuilds data.json from scratch; without the overlay
        # every manual edit would be silently lost). See apply_user_edits().
        try:
            _record_user_edit(
                subject, raw_index, section, changes,
                pre_edit_heading=pre_edit_heading,
            )
        except OSError as e:
            # Overlay failure is non-fatal: data.json is already saved; the
            # edit just won't survive a regeneration
            return jsonify(
                {
                    "saved": True,
                    "subject": subject,
                    "section_index": raw_index,
                    "overlay_warning": f"edit saved but not persisted for regeneration: {e}",
                }
            )
    except OSError as e:
        return jsonify({"error": f"failed to write files: {e}"}), 500

    return jsonify({"saved": True, "subject": subject, "section_index": raw_index})


def _edits_path(subject: str) -> Path:
    """The per-subject user-edit overlay file (library/<subject>/output/edits.json)."""
    return _subject_output(subject) / "edits.json"


def _record_user_edit(
    subject: str, section_index: int, section: dict, changes: dict,
    pre_edit_heading: str = "",
) -> None:
    """Append/update one section's edits in the overlay file (edits.json).

    Layout: {"version": 1, "edits": {"<section_index>": {
        "anchor_heading": <heading BEFORE the edit>, ← matching anchor
        "fields": {field: value, ...}                ← the edited values
    }}}

    The pre-edit raw_heading is stored as an anchor: after a regeneration the
    section_index may drift (new sections inserted), so apply_user_edits()
    falls back to matching by heading when the index no longer lines up.
    The caller must capture the heading BEFORE applying changes (the
    post-edit heading is what the edited section has, not what regeneration
    produces; passing the updated section's heading here would break anchor
    matching after a heading rename).
    """
    if not pre_edit_heading:
        # Defensive fallback (old callers): read from the section as-is.
        pre_edit_heading = section.get("raw_heading", "")
    path = _edits_path(subject)
    overlay = {"version": 1, "edits": {}}
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict) and isinstance(loaded.get("edits"), dict):
                overlay = loaded
        except (json.JSONDecodeError, OSError):
            pass  # corrupted overlay → start fresh (the in-file data.json is the truth)
    key = str(section_index)
    entry = overlay["edits"].get(key)
    if not isinstance(entry, dict):
        entry = {"fields": {}}
        # Anchor: the heading as it was before this first edit — the heading a
        # regeneration reproduces, so drifted-index fallback can find the
        # section again. Subsequent edits keep the first anchor unchanged
        # (the original pre-edit heading stays the stable reference).
        entry["anchor_heading"] = pre_edit_heading
        overlay["edits"][key] = entry
    entry["fields"].update(changes)
    _write_json_atomic(path, overlay)


def apply_user_edits(output_dir: Path, data: dict, logger=None) -> dict:
    """Re-apply the user-edit overlay (edits.json) onto freshly generated data.

    Called by main.py after the pipeline writes the new data.json, so manual
    edits survive regeneration. Matching strategy per edit entry:
    1. section_index still in range AND (heading matches OR no anchor) → apply directly
    2. otherwise: find a section whose normalized heading matches the anchor
       (normalize_text from schemas, the same normalization merger.py uses)
    3. no match → the section was restructured away; drop the edit, log a
       warning (never fail the pipeline because of the overlay)

    Returns {applied: n, dropped: m} for logging.
    """
    from schemas import normalize_text

    edits_path = output_dir / "edits.json"
    if not edits_path.exists():
        return {"applied": 0, "dropped": 0}
    try:
        with open(edits_path, "r", encoding="utf-8") as f:
            overlay = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        if logger:
            logger.warning(f"edits.json unreadable ({e}); skipping edit re-apply")
        return {"applied": 0, "dropped": 0}
    edits = overlay.get("edits") if isinstance(overlay, dict) else None
    if not isinstance(edits, dict) or not edits:
        return {"applied": 0, "dropped": 0}

    sections = data.get("sections", [])
    if not isinstance(sections, list) or not sections:
        return {"applied": 0, "dropped": len(edits)}

    def warn(msg: str) -> None:
        if logger:
            logger.warning(msg)

    # Pre-compute normalized headings for fallback matching
    normalized_headings = [
        normalize_text(s.get("raw_heading", "")) if isinstance(s, dict) else ""
        for s in sections
    ]

    applied = dropped = 0
    rekeys = []  # (old_key, new_key, entry, allowed) — applied after the loop
    for key, entry in edits.items():
        try:
            idx = int(key)
        except (TypeError, ValueError):
            warn(f"edits.json: bad section key {key!r}; dropping")
            dropped += 1
            continue
        fields = entry.get("fields") if isinstance(entry, dict) else None
        if not isinstance(fields, dict) or not fields:
            dropped += 1
            continue
        anchor = entry.get("anchor_heading", "")
        anchor_norm = normalize_text(anchor) if isinstance(anchor, str) else ""

        # Strategy 1: index in range and (anchor matches or missing)
        target = None
        if 0 <= idx < len(sections) and isinstance(sections[idx], dict):
            current_norm = normalized_headings[idx]
            if not anchor_norm or current_norm == anchor_norm:
                target = idx
        # Strategy 2: heading fallback (index drifted or heading mismatch)
        if target is None and anchor_norm:
            for si, nh in enumerate(normalized_headings):
                if nh and nh == anchor_norm:
                    target = si
                    break
        if target is None:
            warn(
                f"edits.json: edit for section {idx} (heading {anchor!r}) no longer "
                f"matches any section; dropped"
            )
            dropped += 1
            continue

        # Only re-apply whitelisted content fields (a future schema change can't
        # smuggle structural fields back in)
        allowed = {k: v for k, v in fields.items() if k in _EDITABLE_SECTION_FIELDS}
        if not allowed:
            dropped += 1
            continue
        sections[target].update(allowed)
        # Re-key the overlay entry to the new index (keeps a second regen
        # correct); deferred to after the loop — mutating during iteration
        # would raise RuntimeError
        if target != idx:
            rekeys.append((key, str(target), entry, allowed))
        applied += 1

    for old_key, new_key, entry, allowed in rekeys:
        edits.pop(old_key, None)
        entry["fields"] = allowed
        edits[new_key] = entry

    # Persist re-keyed (or entry-pruned) overlays: without this the drift
    # correction lived only in memory, so every regeneration re-ran the
    # heading fallback instead of the direct index match. Write failures are
    # non-fatal (the in-memory application above already succeeded).
    if rekeys and overlay is not None:
        try:
            _write_json_atomic(edits_path, overlay)
        except OSError as e:
            if logger:
                logger.warning(f"edits.json re-key write failed ({e}); kept in memory only")

    if logger and (applied or dropped):
        logger.info(f"user edits re-applied: {applied} applied, {dropped} dropped")
    return {"applied": applied, "dropped": dropped}


def _write_json_atomic(path: Path, data: dict) -> None:
    """Atomically write a JSON file (tmp + os.replace; same convention as main.py).

    Keeps a crash mid-write from ever leaving a truncated data.json /
    search_index.json behind (the read endpoints would otherwise flip into
    the corrupted-file branch).
    """
    tmp_path = path.with_suffix(".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


@app.route("/api/run", methods=["POST"])
def run_code():
    """POST /api/run → execute a code snippet in the restricted sandbox (educational trial run, multi-language).

    Body JSON: {code: str, language: str}
    - language is resolved via the LANGUAGE_RUNNERS registry; unknown language → 400
    - client_side languages (js / html) → 400 with client_side: true attached,
      the frontend executes them locally in the browser (the sandbox is a browser iframe)
    - server-side languages: runtime detection (detect); not installed → 400 with
      runtime_missing attached (the frontend shows "this language's runtime is not installed")
    - Code is written to a temp directory and run via subprocess: 15s timeout kill + output cap

    Security boundary (honest disclaimer): a local educational sandbox, not a hard-isolated container.
    Implemented: isolated temp cwd / timeout kill / 64KB source cap / output cap.
    Suitable for the trusted scenario of "students running example code from notes";
    not a defense against malicious code (the service only listens on 127.0.0.1,
    the attack surface is the local user themselves).
    """
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON body required"}), 400
    code = payload.get("code")
    if not isinstance(code, str) or not code.strip():
        return jsonify({"error": "code field required"}), 400
    if len(code.encode("utf-8")) > RUN_CODE_MAX_SOURCE_BYTES:
        return jsonify({"error": "source too large (max 64 KB)"}), 400

    language = str(payload.get("language", "python"))
    key, runner = _lookup_runner(language)
    if runner is None:
        return jsonify(
            {
                "error": f"language {language!r} not supported",
                "supported": [
                    alias
                    for cfg in LANGUAGE_RUNNERS.values()
                    for alias in cfg["aliases"]
                ],
            }
        ), 400

    # Browser-executed languages (js / html): the server refuses and tells the frontend to run locally
    if runner["client_side"]:
        return jsonify(
            {
                "error": f"{key} runs in the browser (client-side), not in the server sandbox",
                "client_side": True,
            }
        ), 400

    # Server-side runner: runtime detection
    exe = runner["detect"]()
    if not exe:
        return jsonify(
            {
                "error": f"{key} runtime not installed on this machine",
                "runtime_missing": True,
            }
        ), 400

    with tempfile.TemporaryDirectory(prefix="notes_run_") as sandbox_dir:
        script_path = Path(sandbox_dir) / runner["filename"]
        # Plot support: prepend the language's hook so figure-producing code
        # saves PNGs into the sandbox cwd; they are collected afterwards and
        # returned inline (base64 data URLs) — see _collect_sandbox_images.
        final_code = _prepend_plot_hook(key, code)
        script_path.write_text(final_code, encoding="utf-8")
        try:
            result = _run_process(runner["build_cmd"](script_path), sandbox_dir)
        except OSError as e:
            return jsonify({"error": f"failed to start sandbox: {e}"}), 500
        # Collect generated plots (PNG) as base64 data URLs (python/r hooks)
        result["images"] = _collect_sandbox_images(Path(sandbox_dir))

    return _sandbox_result_to_response(result)


# Plot hook: Python — matplotlib.show() patched to savefig into cwd.
# Educational snippets end with plt.show(); in a headless sandbox that call
# would silently do nothing. The hook saves the current figure(s) instead,
# numbered __plot_1__.png, __plot_2__.png, … (plt.close keeps numbering sane).
_PY_PLOT_HOOK = (
    "import matplotlib\n"
    "matplotlib.use('Agg')\n"
    "import matplotlib.pyplot as __plt\n"
    "__plot_n = [0]\n"
    "def __sandbox_show(*__a, **__kw):\n"
    "    __figs = [__plt.figure(f) for f in __plt.get_fignums()]\n"
    "    for __f in __figs:\n"
    "        __plot_n[0] += 1\n"
    "        __f.savefig('__plot_%d__.png' % __plot_n[0], dpi=110,\n"
    "                    bbox_inches='tight')\n"
    "    __plt.close('all')\n"
    "__plt.show = __sandbox_show\n"
)

# Plot hook: R — redirect the base graphics device to a PNG file. Rscript has
# no display; plot() would raise "cannot open device" on some builds or draw
# into a null device on others. options(device=) accepts a FUNCTION, so both
# R's auto-open path (plot() with no device open, including after dev.off())
# and explicit dev.new() call our numbered png opener. No device is pre-opened:
# if the user's code never plots, no __plot_*.png file is created at all (a
# pre-opened device would flush a blank white image for comment-only triggers).
# Verified live: auto-open after dev.off() goes through options(device=...)
# (the binding-level dev.new wrap missed it and wrote Rplot001.png instead);
# the function form unifies every path. A dev.off() shim additionally makes
# "dev.off() before any plot" a no-op instead of a script-halting error.
# Consecutive high-level plots on the SAME device overwrite each other —
# standard R semantics, not a capture bug.
_R_PLOT_HOOK = (
    ".sandbox_plot_n <- 0\n"
    ".sandbox_next_plot <- function(...) {\n"
    "  .sandbox_plot_n <<- .sandbox_plot_n + 1\n"
    "  png(sprintf('__plot_%d__.png', .sandbox_plot_n), width = 900, height = 600, res = 110)\n"
    "  dev.control('enable')\n"
    "  invisible(NULL)\n"
    "}\n"
    "options(device = .sandbox_next_plot)\n"
    "# A dev.off() on the null device (the classic 'clean slate' prelude)\n"
    "# errors in base R and halts the whole script — the plots after it would\n"
    "# never run. Shadow it with a null-device-tolerant shim (the real one is\n"
    "# resolved from grDevices via getFromNamespace so the shim cannot recurse\n"
    "# into itself).\n"
    ".sandbox_real_dev_off <- utils::getFromNamespace('dev.off', 'grDevices')\n"
    "dev.off <- function(...) {\n"
    "  if (identical(as.integer(dev.cur()), 1L) && length(dev.list()) == 0) {\n"
    "    invisible(NULL)\n"
    "  } else {\n"
    "    .sandbox_real_dev_off(...)\n"
    "  }\n"
    "}\n"
)


def _prepend_plot_hook(lang_key: str, code: str) -> str:
    """Prepend the language's plot-capture hook to the user's code.

    Unknown languages (java/php/…) get the code unchanged. If the user's code
    contains an explicit savefig() to a .png path, the hook is still harmless
    (it only wraps show()/the graphics device).
    """
    if lang_key == "python":
        # Only hook when the code references matplotlib (a plain print script
        # shouldn't pay the ~0.4s import cost of matplotlib)
        if "matplotlib" in code or "plt." in code:
            return _PY_PLOT_HOOK + "\n" + code
        return code
    if lang_key == "r":
        # Only hook when the code calls a plotting function
        plot_calls = ("plot(", "barplot(", "hist(", "curve(", "ggplot(", "boxplot(", "image(")
        if any(pc in code for pc in plot_calls):
            hooked = _R_PLOT_HOOK + "\n" + code
            # Consecutive-plot hint: count distinct top-level plotting calls in
            # the ORIGINAL user code. ≥2 without a dev.new() between them means
            # all but the last overwrite each other on the same device (R
            # semantics); students misread that as "my first plot failed".
            # Attach a notice the frontend renders under the output.
            if _R_COUNT_PLOTS(code) >= 2 and "dev.new" not in code:
                hooked += (
                    "\nmessage('NOTE: %d plot() calls share one graphics device in R —"
                    " only the LAST drawing is kept. Insert dev.new() between plots"
                    " to keep every figure.')\n" % _R_COUNT_PLOTS(code)
                )
            return hooked
        return code
    return code


def _R_COUNT_PLOTS(code: str) -> int:
    """Count distinct top-level plotting calls in R code (for the overwrite hint).

    Matches the same function names as _prepend_plot_hook's plot_calls tuple,
    at the start of a line (top-level or inside a block), so a loop body with
    one plot() still counts once — the hint is about SEPARATE consecutive
    plot statements, not iteration.
    """
    import re

    n = 0
    for line in code.splitlines():
        stripped = line.strip()
        for fn in ("plot", "barplot", "hist", "curve", "boxplot", "image", "ggplot"):
            if re.match(r"^(?:[A-Za-z.][A-Za-z0-9._]*\$)?" + fn + r"\s*\(", stripped):
                n += 1
                break
    return n


# Sandbox image collection limits
_SANDBOX_IMAGE_EXTENSIONS = {".png"}
_SANDBOX_MAX_IMAGES = 6               # cap the count (a runaway loop must not spam)
_SANDBOX_MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MB per image before b64 (≈2.7 MB encoded)


def _collect_sandbox_images(sandbox_dir: Path) -> list:
    """Collect PNGs produced inside the sandbox → [{"data": base64, "mime": "image/png"}].

    Sorted by filename so __plot_1__, __plot_2__, … keep creation order.
    Over-limit images are skipped silently (the stdout/stderr output still
    goes through; plots are a bonus, not a contract).
    """
    images = []
    try:
        candidates = sorted(
            p
            for p in sandbox_dir.iterdir()
            if p.suffix.lower() in _SANDBOX_IMAGE_EXTENSIONS and p.is_file()
        )
    except OSError:
        return images
    import base64

    for p in candidates[:_SANDBOX_MAX_IMAGES]:
        try:
            blob = p.read_bytes()
        except OSError:
            continue
        if not blob or len(blob) > _SANDBOX_MAX_IMAGE_BYTES:
            continue
        images.append({"data": base64.b64encode(blob).decode("ascii"), "mime": "image/png"})
    return images


@app.route("/api/runtimes")
def runtimes():
    """GET /api/runtimes → runtime availability per language (drives the frontend playground's language button states).

    Returns {languages: [{name, aliases, mode, available}]}:
    - mode: "server" (server-side sandbox) / "browser" (browser execution)
    - available: server-side language = runtime installed; browser language = always true
    Generated dynamically from the LANGUAGE_RUNNERS registry (new languages appear automatically).
    """
    languages = []
    for key, cfg in LANGUAGE_RUNNERS.items():
        if cfg["client_side"]:
            available = True
            mode = "browser"
        else:
            available = bool(cfg["detect"]())
            mode = "server"
        languages.append(
            {"name": key, "aliases": cfg["aliases"], "mode": mode, "available": available}
        )
    return jsonify({"languages": languages})


# OPTIONS preflight (POSTs with a body need an explicit preflight response)
@app.route("/api/config", methods=["OPTIONS"])
@app.route("/api/upload", methods=["OPTIONS"])
@app.route("/api/generate", methods=["OPTIONS"])
@app.route("/api/run", methods=["OPTIONS"])
def _preflight():
    return ("", 204)


# ============================================================
# Entry point
# ============================================================

def _resolve_host_port() -> tuple[str, int]:
    """Read SERVER_HOST / SERVER_PORT env vars (with defaults and defensive validation).

    - SERVER_HOST: default 127.0.0.1 (default 0.0.0.0 is forbidden)
    - SERVER_PORT: default 8080; invalid values (non-integer / out of range) fall back to the default with a WARNING
    """
    host = os.getenv("SERVER_HOST", "127.0.0.1").strip() or "127.0.0.1"
    # Defense: 0.0.0.0 is explicitly forbidden as the default listen address (when set
    # explicitly via env var we respect the user's choice, but print a WARNING about exposure)
    if host == "0.0.0.0":
        _safe_print(
            "[WARNING] SERVER_HOST=0.0.0.0: the service will listen on all network interfaces; "
            "recommended only on trusted local networks"
        )

    port_raw = os.getenv("SERVER_PORT", "8080").strip()
    try:
        port = int(port_raw)
        if not (1 <= port <= 65535):
            raise ValueError
    except ValueError:
        _safe_print(f"[WARNING] SERVER_PORT invalid ({port_raw!r}); falling back to default 8080")
        port = 8080
    return host, port


def _safe_print(message: str) -> None:
    """Safe console print: on non-UTF-8 console encodings such as Windows cp1252,
    printing Chinese text raises UnicodeEncodeError; in that case fall back to
    ASCII replacement output. A single startup message must never crash the server.

    Output goes through the stdout-safe channel uniformly: WARNING-type messages
    go to stderr and the banner to stdout; on Windows consoles both share the
    same encoding, so no distinction is needed.
    """
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        stream = sys.stdout
        encoding = getattr(stream, "encoding", None) or "ascii"
        try:
            print(message.encode(encoding, "replace").decode(encoding), flush=True)
        except UnicodeEncodeError:
            # Console cannot even output the ASCII-replaced text (extreme case) → give up silently
            pass


if __name__ == "__main__":
    # On Windows cp1252 consoles, Flask/Werkzeug's own startup logs (containing Chinese
    # or non-ASCII characters) can also trigger a UnicodeEncodeError crash. At the entry
    # point, reconfigure stdout/stderr once to UTF-8 + errors="replace" so that no
    # print can terminate the server (§16 robustness requirement).
    for _stream in (sys.stdout, sys.stderr):
        _reconfigure = getattr(_stream, "reconfigure", None)
        if callable(_reconfigure):
            try:
                _reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    host, port = _resolve_host_port()
    _safe_print(f"Study Notes Web App: http://{host}:{port}")
    _safe_print("Press Ctrl+C to stop the server")
    # debug=False: production-minded (Werkzeug debugger is forbidden to avoid arbitrary code execution risk)
    app.run(host=host, port=port, debug=False)
