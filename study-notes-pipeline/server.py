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


@app.after_request
def add_cors_headers(response):
    """动态 CORS：仅允许 http://localhost 或 http://localhost:任意端口。

    - Origin 不匹配（含缺失）→ 不添加 CORS 头（同源请求无需 CORS）
    - 禁止 Access-Control-Allow-Origin: *
    """
    origin = request.headers.get("Origin", "")
    if _LOCALHOST_ORIGIN_RE.match(origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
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
        print(
            "[WARNING] SERVER_HOST=0.0.0.0：服务将监听所有网络接口，"
            "仅建议在受信任的本地网络中使用",
            file=sys.stderr,
        )

    port_raw = os.getenv("SERVER_PORT", "8080").strip()
    try:
        port = int(port_raw)
        if not (1 <= port <= 65535):
            raise ValueError
    except ValueError:
        print(
            f"[WARNING] SERVER_PORT 非法（{port_raw!r}），回退默认 8080",
            file=sys.stderr,
        )
        port = 8080
    return host, port


if __name__ == "__main__":
    host, port = _resolve_host_port()
    print(f"Study Notes Web App: http://{host}:{port}")
    print("按 Ctrl+C 停止服务")
    # debug=False：生产 minded（禁止 Werkzeug 调试器，避免任意代码执行风险）
    app.run(host=host, port=port, debug=False)
