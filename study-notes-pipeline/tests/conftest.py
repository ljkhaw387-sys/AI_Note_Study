# -*- coding: utf-8 -*-
"""pytest 全局配置：
1. 将项目根目录加入 sys.path，使测试可直接 import parser/chunker/merger 等模块
2. 提供公共 fixture：干净的临时输出目录、环境变量隔离
"""
import os
import sys
from pathlib import Path

import pytest

# 项目根目录（tests/ 的上一级），加入 sys.path 首位，保证模块导入优先命中本地实现
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """环境变量隔离：每个测试运行前清除 LLM 相关变量，
    避免开发者本机 .env 或全局变量影响测试结果。"""
    for var in (
        "LLM_PROVIDER",
        "LLM_MODEL_NAME",
        "LLM_CONCURRENCY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "VISION_ENABLED",
        "OCR_LANG",
    ):
        monkeypatch.delenv(var, raising=False)
    yield


@pytest.fixture()
def tmp_output_dir(tmp_path):
    """提供一个预先创建好子目录的临时输出目录（模拟 output/ 结构）。
    parser 等模块需要 output/images/ 等目录存在才可写入。"""
    out = tmp_path / "output"
    for sub in ("images", "cache", "checkpoints", "logs"):
        (out / sub).mkdir(parents=True, exist_ok=True)
    return out
