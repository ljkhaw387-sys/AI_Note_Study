# -*- coding: utf-8 -*-
"""server.py — 本地 Web 服务（§七 规范）

职责：
    - 提供 index.html / static 资源 / data.json / search_index.json / 图片
    - /api/images/ 路径穿越防御 + 404 JSON（禁止 Flask 默认 HTML 错误页）
    - /api/status 系统状态
    - 动态 CORS（仅允许 http://localhost[:port]，禁止 *）

监听地址：
    - SERVER_HOST 环境变量，默认 127.0.0.1（禁止默认 0.0.0.0）
    - SERVER_PORT 环境变量，默认 8080

用户操作（§一）：
    python server.py → 浏览器访问 http://localhost:8080
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import subprocess
import sys
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

# ── python-dotenv：在读取 SERVER_HOST / SERVER_PORT 之前加载 .env ──
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    # python-dotenv 未安装 → 忽略，直接使用进程环境变量
    pass

# ── 项目根目录与关键路径 ──
PROJECT_ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = PROJECT_ROOT / "output"
IMAGES_ROOT = (OUTPUT_DIR / "images").resolve()
STATIC_DIR = PROJECT_ROOT / "static"
INDEX_HTML = PROJECT_ROOT / "index.html"
INPUT_DIR = PROJECT_ROOT / "input"

app = Flask(__name__)  # static 文件由显式路由提供，禁用 Flask 默认 static 路由

# 预判 mimetypes（Windows 注册表可能缺失 .png 等映射，防御性补充）
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("image/jpeg", ".jpeg")
mimetypes.add_type("image/gif", ".gif")
mimetypes.add_type("image/webp", ".webp")


# ============================================================
# CORS（§七：动态匹配 Origin，禁止 *）
# ============================================================

# HTTP CORS 规范不支持 http://localhost:* 通配端口（非法格式），
# 必须动态读取 Origin header 并原样回显（仅限 localhost）
_LOCALHOST_ORIGIN_RE = re.compile(r"^http://localhost(:\d+)?$")

# provider → API key 环境变量映射（与 llm_engine.PROVIDER_ENV_KEYS 一致）
_PROVIDER_ENV_KEYS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}


@app.after_request
def add_cors_headers(response):
    """动态 CORS：仅允许 http://localhost 或 http://localhost:任意端口。

    - Origin 不匹配（含缺失）→ 不添加 CORS 头（同源请求无需 CORS）
    - 禁止 Access-Control-Allow-Origin: *
    - 生成接口需要 POST，方法列表统一 GET, POST, OPTIONS
    """
    origin = request.headers.get("Origin", "")
    if _LOCALHOST_ORIGIN_RE.match(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


# ============================================================
# 路由（§七）
# ============================================================

@app.route("/")
def serve_index():
    """GET / → index.html（不存在时返回 503 JSON，禁止 HTML 错误页）。"""
    if not INDEX_HTML.exists():
        return jsonify({"error": "index.html not found"}), 503
    return send_from_directory(PROJECT_ROOT, "index.html")


@app.route("/static/<path:filename>")
def serve_static(filename):
    """GET /static/<path> → static/ 目录文件（send_from_directory 自带防穿越）。"""
    if not STATIC_DIR.exists():
        return jsonify({"error": "static directory not found"}), 503
    return send_from_directory(STATIC_DIR, filename)


@app.route("/api/data")
def serve_data():
    """GET /api/data → output/data.json（不存在时 data_ready=false 同款 JSON 错误）。"""
    data_path = OUTPUT_DIR / "data.json"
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


@app.route("/api/search")
def serve_search():
    """GET /api/search → output/search_index.json（不存在时 404 JSON）。"""
    index_path = OUTPUT_DIR / "search_index.json"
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


@app.route("/api/images/<path:filename>")
def serve_image(filename):
    """GET /api/images/<filename> → output/images/ 中的图片。

    安全规范（§七）：
    1. 路径穿越防御：resolve 后必须仍在 images_root 内，否则 403 JSON
    2. 文件不存在 → 404 JSON（禁止 Flask 默认 HTML 错误页）
    3. 正确 Content-Type（mimetypes 猜测，未知类型回退 application/octet-stream）
    """
    # 路径穿越防御（规范化后前缀校验；Path.resolve 处理 ../、绝对路径注入等）
    try:
        requested = (IMAGES_ROOT / filename).resolve()
    except (OSError, ValueError):
        return jsonify({"error": "forbidden"}), 403
    if not str(requested).startswith(str(IMAGES_ROOT)):
        return jsonify({"error": "forbidden"}), 403
    if not requested.exists():
        return jsonify({"error": "image not found"}), 404
    if not requested.is_file():
        return jsonify({"error": "image not found"}), 404

    # 正确 Content-Type（guess_type 依据扩展名；未知类型用通用二进制流）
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
    """GET /api/status → 系统状态 JSON（§七 返回格式）。

    {
      "data_ready": bool,      # data.json 是否存在
      "search_ready": bool,    # search_index.json 是否存在
      "total_sections": int,   # data.json 中 section 数（不可用时 0）
      "generated_at": str      # data.json 生成时间（不可用时空字符串）
    }
    """
    data_path = OUTPUT_DIR / "data.json"
    search_path = OUTPUT_DIR / "search_index.json"

    data_ready = data_path.exists()
    search_ready = search_path.exists()

    total_sections = 0
    generated_at = ""
    if data_ready:
        # 防御性读取：data.json 损坏不 crash status 接口
        try:
            with open(data_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            total_sections = int(data.get("total_sections", 0))
            generated_at = str(data.get("generated_at", ""))
        except (json.JSONDecodeError, OSError, ValueError, TypeError):
            data_ready = False  # 损坏的 data.json 视为不可用

    return jsonify(
        {
            "data_ready": data_ready,
            "search_ready": search_ready,
            "total_sections": total_sections,
            "generated_at": generated_at,
        }
    )


# ============================================================
# Web 生成流水线（上传 → 配置 → 触发 main.py → 轮询进度）
# ============================================================

# 上传允许的扩展名（与 main.py 一致：仅 .pdf / .pptx）
ALLOWED_UPLOAD_EXTENSIONS = {".pdf", ".pptx"}
# 上传文件大小上限（32 MB，超出返回 413）
MAX_UPLOAD_BYTES = 32 * 1024 * 1024

# 全局生成任务状态（单任务：同一时刻只允许一个 pipeline 运行）
_pipeline_state = {
    "running": False,     # pipeline 进程是否在运行
    "started_at": "",     # 启动时间（ISO 字符串）
    "finished_at": "",    # 结束时间
    "exit_code": None,    # 进程退出码（运行中为 None）
    "provider": "",       # 本次使用的 provider
    "model": "",          # 本次使用的 model
    "log_tail": [],       # 最近若干行 stdout/stderr（环形缓冲）
}
_pipeline_log_lines: list[str] = []   # 全量输出行（每次启动前清空）
_LOG_TAIL_SIZE = 50                   # log_tail 保留的最大行数


def _append_pipeline_log(line: str) -> None:
    """追加一行 pipeline 输出到全局缓冲，并滚动维护 log_tail 环形窗口。"""
    _pipeline_log_lines.append(line)
    tail = _pipeline_log_lines[-_LOG_TAIL_SIZE:]
    _pipeline_state["log_tail"] = tail


def _run_pipeline_async(env_overrides: dict[str, str]) -> None:
    """在后台线程启动 `python main.py` 子进程并等待其退出。

    - 子进程工作目录 = PROJECT_ROOT（main.py 内部全部使用基于
      __file__ 的绝对路径，与工作目录无关，此处仅为稳妥）
    - env_overrides 注入到子进程环境（LLM_PROVIDER / API key 等）
    - 结束后更新 _pipeline_state（exit_code / finished_at），
      供 /api/generate/status 轮询
    - 线程内所有异常均被捕获：任何失败都不允许 crash server
    """
    import threading

    proc_env = os.environ.copy()
    # Windows 下子进程 stdout 管道默认使用区域编码（cp1252），
    # main.py 的中文 print 会抛 UnicodeEncodeError 直接 crash；
    # 强制 UTF-8 输出（服务端读取流已按 utf-8 decode）
    proc_env["PYTHONIOENCODING"] = "utf-8"
    proc_env.update(env_overrides)

    def _worker() -> None:
        try:
            proc = subprocess.Popen(
                [sys.executable, str(PROJECT_ROOT / "main.py")],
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
            _append_pipeline_log(f"[pipeline] 进程退出，exit_code={exit_code}")
        except Exception as exc:  # noqa: BLE001 — 后台线程兜底，禁止 crash server
            _pipeline_state["exit_code"] = -1
            _append_pipeline_log(f"[server] 启动/运行 pipeline 失败: {exc}")
        finally:
            _pipeline_state["running"] = False
            _pipeline_state["finished_at"] = _utc_now_iso()

    _pipeline_state["running"] = True
    _pipeline_state["started_at"] = _utc_now_iso()
    _pipeline_state["exit_code"] = None
    _pipeline_state["log_tail"] = []
    _pipeline_log_lines.clear()
    import threading

    threading.Thread(target=_worker, daemon=True).start()


def _utc_now_iso() -> str:
    """当前 UTC 时间的 ISO 字符串（status 展示用）。"""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# 已保存的 LLM 配置（保存后 provider/model 供前端回显；
# API key 绝不回传前端）
_saved_config: dict[str, str] = {}


@app.route("/api/config", methods=["GET"])
def get_config():
    """GET /api/config → 已保存的 LLM 配置（不含 API key 值）。

    返回 {provider, model, has_key}：
    - provider/model：上次保存值（未保存时空字符串）
    - has_key：对应 provider 的 API key 是否已保存（仅布尔，禁止回传 key）
    """
    provider = _saved_config.get("provider", "")
    has_key = bool(_saved_config.get("api_key"))
    # 进程环境变量中已存在 key 时也视为已配置（命令行 .env 场景）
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
    """POST /api/config → 保存 LLM 配置（provider/model/api_key）。

    Body（JSON）：{provider, model?, api_key?}
    - provider 必须是 openai/anthropic/gemini 之一，否则 400
    - model 可选（空 → 使用 provider 默认模型）
    - api_key 可选（空 → 不修改已保存的 key）
    - key 只保存在 server 进程内存中（_saved_config），不写盘、不回传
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
    """POST /api/upload → 上传 PDF/PPTX 到 input/。

    multipart/form-data，字段名 file。
    校验：
    - 扩展名 .pdf/.pptx（不信任 Content-Type），否则 400
    - 大小 ≤ 32 MB，否则 413
    - 文件名清洗：仅保留安全字符，禁止路径分隔符注入（路径穿越防御）
    写入方式：input/<safe_name>（覆盖同名文件）。
    """
    if "file" not in request.files:
        return jsonify({"error": "no file field in form data"}), 400
    upload = request.files["file"]
    if not upload.filename:
        return jsonify({"error": "empty filename"}), 400

    # 文件名清洗：剥离路径部分，白名单字符之外替换为 _
    raw_name = upload.filename
    base_name = raw_name.replace("\\", "/").rsplit("/", 1)[-1]
    safe_name = re.sub(r"[^A-Za-z0-9._\-一-鿿]", "_", base_name)
    if not safe_name or safe_name.startswith("."):
        return jsonify({"error": "invalid filename"}), 400

    suffix = Path(safe_name).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_EXTENSIONS:
        return jsonify({"error": "only .pdf / .pptx files are allowed"}), 400

    # 读入内存做大小校验（上限 32 MB，可安全整体读入）
    data = upload.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        return jsonify({"error": "file too large (max 32 MB)"}), 413
    if not data:
        return jsonify({"error": "empty file"}), 400

    try:
        INPUT_DIR.mkdir(parents=True, exist_ok=True)
        (INPUT_DIR / safe_name).write_bytes(data)
    except OSError as e:
        return jsonify({"error": f"failed to save file: {e}"}), 500

    return jsonify({"saved": True, "filename": safe_name, "size": len(data)})


@app.route("/api/generate", methods=["POST"])
def start_generation():
    """POST /api/generate → 启动 pipeline（python main.py）。

    Body 可选 JSON：{provider?, model?, api_key?}
    - 提供时先走与 /api/config 相同的校验与保存逻辑
    - key/pipeline 二选一缺失 → 400（provider 已保存或 .env 已提供可免传）
    - 已有 pipeline 在跑 → 409
    - 正常启动 → 202 {started: true, provider, model}

    子进程环境注入：provider/model 对应变量 + API key 环境变量。
    """
    payload = request.get_json(silent=True)
    if isinstance(payload, dict):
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

    # 聚合最终配置：请求体 > 已保存 > 进程环境（.env）
    provider = (
        _saved_config.get("provider")
        or os.getenv("LLM_PROVIDER", "")
    ).strip().lower()
    model = _saved_config.get("model") or os.getenv("LLM_MODEL_NAME", "") or ""
    api_key = (
        _saved_config.get("api_key")
        or os.getenv(_PROVIDER_ENV_KEYS.get(provider, ""), "")
        if provider
        else ""
    )
    if not api_key:
        api_key = os.getenv(_PROVIDER_ENV_KEYS.get(provider, ""), "") if provider else ""

    if not provider or provider not in _PROVIDER_ENV_KEYS:
        return jsonify(
            {"error": "LLM provider 未配置（请在表单中选择 openai/anthropic/gemini）"}
        ), 400
    if not api_key:
        return jsonify({"error": "API key 未配置（请在表单中填写）"}), 400
    if _pipeline_state["running"]:
        return jsonify({"error": "pipeline 正在运行中，请等待完成"}), 409

    # 注入子进程环境（LLM_PROVIDER / LLM_MODEL_NAME / 对应 key 环境变量）
    env_overrides = {"LLM_PROVIDER": provider}
    if model:
        env_overrides["LLM_MODEL_NAME"] = model
    env_overrides[_PROVIDER_ENV_KEYS[provider]] = api_key

    _pipeline_state["provider"] = provider
    _pipeline_state["model"] = model
    _run_pipeline_async(env_overrides)
    return jsonify({"started": True, "provider": provider, "model": model}), 202


@app.route("/api/generate/status")
def generate_status():
    """GET /api/generate/status → 当前 pipeline 任务状态（前端轮询）。"""
    # pipeline 结束且成功（exit 0）→ 附加 data_ready 状态供前端自动刷新
    data_path = OUTPUT_DIR / "data.json"
    return jsonify(
        {
            "running": _pipeline_state["running"],
            "started_at": _pipeline_state["started_at"],
            "finished_at": _pipeline_state["finished_at"],
            "exit_code": _pipeline_state["exit_code"],
            "provider": _pipeline_state["provider"],
            "model": _pipeline_state["model"],
            "log_tail": _pipeline_state["log_tail"],
            "data_ready": data_path.exists(),
        }
    )


# OPTIONS 预检（带 body 的 POST 需要显式响应预检请求）
@app.route("/api/config", methods=["OPTIONS"])
@app.route("/api/upload", methods=["OPTIONS"])
@app.route("/api/generate", methods=["OPTIONS"])
def _preflight():
    return ("", 204)


# ============================================================
# 入口
# ============================================================

def _resolve_host_port() -> tuple[str, int]:
    """读取 SERVER_HOST / SERVER_PORT 环境变量（带默认值与防御性校验）。

    - SERVER_HOST：默认 127.0.0.1（禁止默认 0.0.0.0）
    - SERVER_PORT：默认 8080；非法值（非整数 / 越界）回退默认并 WARNING
    """
    host = os.getenv("SERVER_HOST", "127.0.0.1").strip() or "127.0.0.1"
    # 防御：显式禁止 0.0.0.0 默认监听（环境变量显式设置时尊重用户选择，
    # 但打印 WARNING 提醒暴露风险）
    if host == "0.0.0.0":
        _safe_print(
            "[WARNING] SERVER_HOST=0.0.0.0：服务将监听所有网络接口，"
            "仅建议在受信任的本地网络中使用"
        )

    port_raw = os.getenv("SERVER_PORT", "8080").strip()
    try:
        port = int(port_raw)
        if not (1 <= port <= 65535):
            raise ValueError
    except ValueError:
        _safe_print(f"[WARNING] SERVER_PORT 非法（{port_raw!r}），回退默认 8080")
        port = 8080
    return host, port


def _safe_print(message: str) -> None:
    """控制台安全打印：Windows cp1252 等非 UTF-8 控制台编码下
    打印中文会抛 UnicodeEncodeError，此时回退为 ASCII 替换输出，
    禁止让一条启动提示 crash 整个 server。

    输出统一走 stderr → stdout 的安全通道：WARNING 类提示原本就发 stderr，
    banner 发 stdout；Windows 控制台两者编码一致，无需区分。
    """
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        stream = sys.stdout
        encoding = getattr(stream, "encoding", None) or "ascii"
        try:
            print(message.encode(encoding, "replace").decode(encoding), flush=True)
        except UnicodeEncodeError:
            # 控制台连替换后的 ASCII 都无法输出（极端情况）→ 静默放弃
            pass


if __name__ == "__main__":
    # Windows cp1252 控制台下，Flask/Werkzeug 自身的启动日志（含中文或
    # 非 ASCII 字符）同样会触发 UnicodeEncodeError crash。在入口处将
    # stdout/stderr 一次性 reconfigure 为 UTF-8 + errors="replace"，
    # 保证任何打印都不会终止 server（§十六 健壮性要求）。
    for _stream in (sys.stdout, sys.stderr):
        _reconfigure = getattr(_stream, "reconfigure", None)
        if callable(_reconfigure):
            try:
                _reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    host, port = _resolve_host_port()
    _safe_print(f"Study Notes Web App: http://{host}:{port}")
    _safe_print("按 Ctrl+C 停止服务")
    # debug=False：生产 minded（禁止 Werkzeug 调试器，避免任意代码执行风险）
    app.run(host=host, port=port, debug=False)
