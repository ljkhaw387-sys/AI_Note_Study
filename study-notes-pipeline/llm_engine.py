# -*- coding: utf-8 -*-
"""
llm_engine.py — 统一 LLM Provider 层

设计要点（对应 SPEC §5.4）：
- 统一 Provider Interface（LLMEngine 基类），禁止 hardcode 单一厂商
- 通过 create_llm_engine() 工厂函数实例化，LLM_PROVIDER 非法 → exit(2)
- 并发控制：asyncio.Semaphore（LLM_CONCURRENCY 校验失败回退默认值 3）
- Retry：指数退避 + jitter，可重试（429/5xx/网络错误/超时），不可重试（400/401/403）
- Response Cache：SHA256("\n---\n".join([provider, model, system, prompt])) 作为 key
  （必须使用 "\n---\n" 分隔符，防止无分隔符拼接导致 hash 碰撞）
- generate_json 失败降级：auto repair → 1 次额外 LLM 重试 → partial parse → 全零值合法 dict
  （此降级流程与全局 HTTP retry 规则隔离，互不冲突）

所有 LLM 请求：temperature=0（默认），保证确定性输出。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import aiohttp
from pydantic import BaseModel, ValidationError

logger = logging.getLogger("llm_engine")

# ── Retry 参数（SPEC §5.4）────────────────────────────────────────
MAX_RETRIES = 3            # 最大尝试次数（含首次）
BASE_DELAY_SECONDS = 1.0   # 退避基准延迟
MAX_DELAY_SECONDS = 30.0   # 延迟上限
JITTER_RANGE = 0.5         # ±0.5s 抖动范围

# 可重试 HTTP 状态码（限流与服务端错误）
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
# 不可重试 HTTP 状态码（请求本身有误，重试无意义，立即抛出）
NON_RETRYABLE_STATUS_CODES = {400, 401, 403}

# 请求超时（秒）；超时视为可重试错误
REQUEST_TIMEOUT_SECONDS = 120

# ── Provider 默认模型（SPEC §5.4）──────────────────────────────────
DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-3-5-haiku-20241022",
    "gemini": "gemini-1.5-flash",
}


class LLMError(Exception):
    """LLM 请求失败异常。status_code 为 HTTP 状态码（网络错误时为 None）。"""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def _compute_delay(attempt: int) -> float:
    """计算指数退避延迟（含 jitter，恒为正）。

    delay = min(BASE * 2^attempt, MAX) + uniform(-JITTER, JITTER)，下限 0.1s。
    暴露为模块级函数便于测试验证退避公式。
    """
    delay = min(
        BASE_DELAY_SECONDS * (2 ** attempt), MAX_DELAY_SECONDS
    ) + random.uniform(-JITTER_RANGE, JITTER_RANGE)
    return max(delay, 0.1)


def resolve_concurrency() -> int:
    """读取并校验 LLM_CONCURRENCY 环境变量。

    非正整数或解析失败（如 "abc"、"0"、负数）→ WARNING log + 回退默认值 3。
    禁止 crash：asyncio.Semaphore(0) 会导致所有 chunk 永久阻塞，
    Semaphore(-1) 直接抛 ValueError，必须在初始化前校验。
    """
    raw = os.getenv("LLM_CONCURRENCY")
    if raw is None:
        return 3
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning("LLM_CONCURRENCY 值非法 %r，回退至默认值 3", raw)
        return 3
    if value <= 0:
        logger.warning("LLM_CONCURRENCY 必须为正整数，当前 %r，回退至默认值 3", raw)
        return 3
    return value


def _cache_key(provider: str, model: str, system: str, prompt: str) -> str:
    """生成响应缓存 key。

    必须使用 "\\n---\\n" 作为字段分隔符再计算 SHA256，
    禁止无分隔符直接拼接（防止 "abc"+"def" 与 "ab"+"cdef" 碰撞）。
    """
    joined = "\n---\n".join([provider, model, system, prompt])
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, data: dict) -> None:
    """原子写入 JSON：先写 .tmp，再 rename 替换，防止进程中断时文件损坏。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp_path.rename(path)


# ── JSON 修复工具（generate_json 降级流程第 ① 步）─────────────────

_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _extract_json_substring(text: str) -> Optional[str]:
    """从 LLM 输出中提取最外层 JSON 对象子串。

    处理常见情况：输出被 Markdown 代码块包裹、前后带解释文字。
    """
    if not text:
        return None
    # 剥离 Markdown 代码块标记（```json ... ``` 或 ``` ... ```）
    stripped = re.sub(r"```(?:json)?\s*", "", text)
    stripped = stripped.replace("```", "")
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    return stripped[start : end + 1]


def _auto_repair_json(text: str) -> Optional[dict]:
    """auto repair：提取 JSON 子串 + 修复常见语法错误（末尾逗号、缺失引号）。

    返回解析后的 dict；无法修复时返回 None。
    """
    # 直接解析（最快路径）
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except (json.JSONDecodeError, ValueError):
        pass
    # 提取子串后重试
    candidate = _extract_json_substring(text)
    if candidate is None:
        return None
    for attempt_text in (
        candidate,
        # 修复末尾逗号：{"a": 1,} / [1, 2,]
        _TRAILING_COMMA_RE.sub(r"\1", candidate),
    ):
        try:
            obj = json.loads(attempt_text)
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, ValueError):
            continue
    return None


def _zero_value(annotation) -> object:
    """按字段类型返回零值（partial parse 时替换无效字段）。"""
    origin = getattr(annotation, "__origin__", None)
    if origin is list:
        return []
    if annotation is int:
        return 0
    if annotation is float:
        return 0.0
    if annotation is bool:
        return False
    # str / Optional[str] / 其他类型统一用空字符串
    return ""


def _partial_validate(schema: type[BaseModel], data: object) -> dict:
    """fallback partial parse：逐字段单独 validate。

    有效字段保留，无效字段替换为类型零值，记录 WARNING。返回合法 dict。
    """
    fields = schema.model_fields
    zeros = {name: _zero_value(f.annotation) for name, f in fields.items()}
    result = dict(zeros)
    if isinstance(data, dict):
        for name in fields:
            if name not in data:
                continue
            candidate = dict(zeros)
            candidate[name] = data[name]
            try:
                schema.model_validate(candidate)
                result[name] = data[name]
            except ValidationError:
                logger.warning(
                    "partial parse：字段 %r 无效，替换为零值 %r", name, zeros[name]
                )
    return result


class LLMEngine:
    """统一 LLM Provider 抽象基类。

    子类只需实现：
    - PROVIDER：provider 标识字符串（用于 cache key / 日志）
    - _build_request()：构造 (url, headers, payload)
    - _extract_content()：从响应 JSON 中提取文本内容

    HTTP 传输统一走 self._request()（可被测试 monkeypatch），
    retry / cache / 并发控制 / generate_json 降级均由基类统一实现。
    """

    PROVIDER: str = "base"

    def __init__(
        self,
        model: str,
        api_key: str,
        cache_dir: Path | None = None,
        concurrency: int = 3,
    ):
        self.model = model
        self.api_key = api_key
        self.cache_dir = Path(cache_dir) if cache_dir else Path("output/cache")
        # 并发数在构造前必须已校验为正整数（由 resolve_concurrency / 调用方保证）
        if concurrency <= 0:
            logger.warning("concurrency 非法 %r，回退至 3", concurrency)
            concurrency = 3
        self.concurrency = concurrency
        self._semaphore = asyncio.Semaphore(concurrency)
        # 缓存命中计数（§12 完成摘要统计用，替代耗时启发式判断）
        self.cache_hits = 0

    # ── 子类接口 ──────────────────────────────────────────────────

    def _build_request(
        self, prompt: str, system: str, temperature: float, max_tokens: int
    ) -> tuple[str, dict, dict]:
        """返回 (url, headers, payload)。子类必须实现。"""
        raise NotImplementedError

    def _extract_content(self, response_json: dict) -> str:
        """从 provider 响应 JSON 中提取文本内容。子类必须实现。"""
        raise NotImplementedError

    # ── HTTP 传输层（可 monkeypatch）────────────────────────────────

    async def _request(self, url: str, headers: dict, payload: dict) -> str:
        """执行单次 HTTP POST 请求并返回提取后的文本内容。

        非 2xx 响应抛出 LLMError（携带 status_code），
        网络错误 / 超时直接抛出原始异常（由上层 retry 逻辑判定可重试性）。
        """
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=timeout) as resp:
                body = await resp.text()
                if resp.status in NON_RETRYABLE_STATUS_CODES:
                    raise LLMError(
                        f"HTTP {resp.status}（不可重试）: {body[:300]}", resp.status
                    )
                if resp.status >= 400:
                    raise LLMError(
                        f"HTTP {resp.status}: {body[:300]}", resp.status
                    )
                try:
                    response_json = json.loads(body)
                except (json.JSONDecodeError, ValueError) as e:
                    raise LLMError(f"响应非合法 JSON: {e}", resp.status) from e
                return self._extract_content(response_json)

    # ── Retry 判定 ────────────────────────────────────────────────

    def _is_retryable(self, exc: Exception) -> bool:
        """判定异常是否可重试（仅作用于 HTTP 传输层）。"""
        if isinstance(exc, LLMError):
            return exc.status_code in RETRYABLE_STATUS_CODES
        # 网络连接错误 / 超时 → 可重试
        if isinstance(exc, (aiohttp.ClientConnectionError, asyncio.TimeoutError)):
            return True
        return False

    async def _request_with_retry(
        self, url: str, headers: dict, payload: dict
    ) -> str:
        """带全局 retry 的请求（指数退避 + jitter）。

        可重试：HTTP 429/500/502/503/504、连接错误、超时
        不可重试：HTTP 400/401/403 → 立即抛出
        """
        last_exc: Exception | None = None
        for attempt in range(MAX_RETRIES):
            try:
                return await self._request(url, headers, payload)
            except Exception as exc:
                if not self._is_retryable(exc):
                    # 不可重试错误（如 401），立即抛出
                    raise
                last_exc = exc
                delay = _compute_delay(attempt)
                logger.warning(
                    "[%s] 第 %d/%d 次请求失败：%s，%.1fs 后重试",
                    self.PROVIDER, attempt + 1, MAX_RETRIES, exc, delay,
                )
                await asyncio.sleep(delay)
        # 重试耗尽，抛出最后一次异常
        assert last_exc is not None
        raise last_exc

    # ── 缓存 ──────────────────────────────────────────────────────

    def _cache_read(self, key: str) -> Optional[str]:
        """读取缓存命中；文件不存在或损坏返回 None（视为 miss，禁止 crash）。"""
        cache_path = self.cache_dir / f"{key}.json"
        if not cache_path.exists():
            return None
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                entry = json.load(f)
            response = entry.get("response")
            if isinstance(response, str):
                logger.info("[CACHE HIT] key=%s...", key[:12])
                self.cache_hits += 1
                return response
            logger.warning("缓存文件格式异常 %s，视为 miss", cache_path)
        except (OSError, json.JSONDecodeError, ValueError) as e:
            logger.warning("读取缓存失败 %s：%s，视为 miss", cache_path, e)
        return None

    def _cache_write(self, key: str, response: str) -> None:
        """写入响应缓存（原子写入）。失败仅 WARNING，不影响主流程。"""
        entry = {
            "cache_key": key,
            "provider": self.PROVIDER,
            "model": self.model,
            "response": response,
            "cached_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        try:
            _atomic_write_json(self.cache_dir / f"{key}.json", entry)
        except OSError as e:
            logger.warning("写入缓存失败：%s（忽略，继续主流程）", e)

    # ── 公开 API ──────────────────────────────────────────────────

    async def generate(
        self,
        prompt: str,
        system: str,
        temperature: float = 0,
        max_tokens: int = 2048,
    ) -> str:
        """生成文本。缓存命中直接返回（不发 HTTP）；未命中经 retry 后写入缓存。"""
        key = _cache_key(self.PROVIDER, self.model, system, prompt)
        cached = self._cache_read(key)
        if cached is not None:
            return cached

        url, headers, payload = self._build_request(prompt, system, temperature, max_tokens)
        async with self._semaphore:
            text = await self._request_with_retry(url, headers, payload)
        self._cache_write(key, text)
        return text

    async def generate_json(
        self,
        prompt: str,
        system: str,
        schema: type[BaseModel],
        max_tokens: int = 2048,
    ) -> dict:
        """生成并验证 JSON。返回 schema.model_validate(...) 后的 dict。

        降级流程（与全局 retry 规则隔离，ValidationError 不触发 HTTP 重试）：
        ① auto repair（提取 JSON 子串、修复末尾逗号等）
        ② auto repair 仍失败 → 额外调用 LLM 最多 1 次（不计入全局 MAX_RETRIES）
        ③ fallback partial parse（逐字段 validate，无效字段替换为类型零值）
        ④ 全部失败 → 返回全零值的合法 schema dict，workflow 继续，禁止 crash
        """
        # 第一次调用（内部含 HTTP 层 retry + cache）
        raw = await self.generate(prompt, system, temperature=0, max_tokens=max_tokens)

        parsed = _auto_repair_json(raw)
        if parsed is not None:
            try:
                return schema.model_validate(parsed).model_dump()
            except ValidationError:
                # JSON 合法但 schema 不符 → 转入 ③ partial parse
                logger.warning("JSON 可解析但 schema 验证失败，进入 partial parse")

        # ② auto repair 后仍无法得到可解析 JSON → 额外 1 次 LLM 调用
        if parsed is None:
            repair_prompt = (
                prompt
                + "\n\n---\n【重要】上一次输出不是合法 JSON 或无法解析。"
                "请重新输出，严格输出合法 JSON，不得包含任何前导文字、"
                "解释文字或 Markdown 代码块标记。"
            )
            logger.warning("auto repair 失败，执行 1 次降级重试（不计入全局 MAX_RETRIES）")
            raw2 = await self.generate(
                repair_prompt, system, temperature=0, max_tokens=max_tokens
            )
            parsed = _auto_repair_json(raw2)
            if parsed is not None:
                try:
                    return schema.model_validate(parsed).model_dump()
                except ValidationError:
                    logger.warning("降级重试输出 schema 验证失败，进入 partial parse")

        # ③ partial parse：逐字段 validate
        partial = _partial_validate(schema, parsed if isinstance(parsed, dict) else {})
        try:
            return schema.model_validate(partial).model_dump()
        except ValidationError:
            # ④ 全部失败 → 返回全零值合法 dict
            logger.warning("partial parse 仍失败，返回全零值 schema dict")
            zeros = {name: _zero_value(f.annotation) for name, f in schema.model_fields.items()}
            return schema.model_validate(zeros).model_dump()


class OpenAIEngine(LLMEngine):
    """OpenAI Chat Completions provider。"""

    PROVIDER = "openai"
    API_URL = "https://api.openai.com/v1/chat/completions"

    def _build_request(
        self, prompt: str, system: str, temperature: float, max_tokens: int
    ) -> tuple[str, dict, dict]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        return self.API_URL, headers, payload

    def _extract_content(self, response_json: dict) -> str:
        # 标准响应结构：choices[0].message.content
        choices = response_json.get("choices") or []
        if choices:
            message = choices[0].get("message") or {}
            content = message.get("content")
            if isinstance(content, str):
                return content
        raise LLMError(f"OpenAI 响应结构异常: {json.dumps(response_json, ensure_ascii=False)[:300]}")


class AnthropicEngine(LLMEngine):
    """Anthropic Messages API provider。"""

    PROVIDER = "anthropic"
    API_URL = "https://api.anthropic.com/v1/messages"

    def _build_request(
        self, prompt: str, system: str, temperature: float, max_tokens: int
    ) -> tuple[str, dict, dict]:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        return self.API_URL, headers, payload

    def _extract_content(self, response_json: dict) -> str:
        # 标准响应结构：content[0].text（拼接所有 text 块）
        content_blocks = response_json.get("content") or []
        texts = [
            block.get("text", "")
            for block in content_blocks
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ]
        if texts:
            return "".join(texts)
        raise LLMError(f"Anthropic 响应结构异常: {json.dumps(response_json, ensure_ascii=False)[:300]}")


class GeminiEngine(LLMEngine):
    """Google Gemini generateContent provider（新版 google-genai 对应的 REST 端点）。"""

    PROVIDER = "gemini"
    API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    def _build_request(
        self, prompt: str, system: str, temperature: float, max_tokens: int
    ) -> tuple[str, dict, dict]:
        url = f"{self.API_BASE}/{self.model}:generateContent"
        headers = {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        return url, headers, payload

    def _extract_content(self, response_json: dict) -> str:
        # 标准响应结构：candidates[0].content.parts[*].text（拼接所有 part）
        candidates = response_json.get("candidates") or []
        if candidates:
            parts = (candidates[0].get("content") or {}).get("parts") or []
            texts = [
                part.get("text", "")
                for part in parts
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            ]
            if texts:
                return "".join(texts)
        raise LLMError(f"Gemini 响应结构异常: {json.dumps(response_json, ensure_ascii=False)[:300]}")


# ── Provider 环境变量与 key 的映射 ─────────────────────────────────
PROVIDER_ENV_KEYS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}

ENGINE_CLASSES = {
    "openai": OpenAIEngine,
    "anthropic": AnthropicEngine,
    "gemini": GeminiEngine,
}


def create_llm_engine(cache_dir: Path | None = None) -> LLMEngine:
    """工厂函数：按 LLM_PROVIDER 环境变量实例化对应 engine。

    - LLM_PROVIDER 未设置或非法 → logging.error + sys.exit(2)
    - 对应 API Key 缺失 → logging.error + sys.exit(3)
    - 禁止 silent fallback 至任意 provider
    - LLM_MODEL_NAME 未设置时使用各 provider 默认模型
    """
    provider = os.getenv("LLM_PROVIDER")
    if not provider or provider not in ENGINE_CLASSES:
        logging.getLogger("llm_engine").error("LLM_PROVIDER 未设置或非法: %r", provider)
        sys.exit(2)

    # 模型名：环境变量优先，否则 provider 默认值
    model = os.getenv("LLM_MODEL_NAME") or DEFAULT_MODELS[provider]

    # API Key 校验（缺失 → exit(3)）
    api_key = os.getenv(PROVIDER_ENV_KEYS[provider], "")
    if not api_key:
        logging.getLogger("llm_engine").error(
            "API Key 缺失：%s 未设置（provider=%s）", PROVIDER_ENV_KEYS[provider], provider
        )
        sys.exit(3)

    engine_cls = ENGINE_CLASSES[provider]
    engine = engine_cls(
        model=model,
        api_key=api_key,
        cache_dir=cache_dir if cache_dir is not None else Path("output/cache"),
        concurrency=resolve_concurrency(),
    )
    logging.getLogger("llm_engine").info(
        "LLM engine 初始化：provider=%s model=%s concurrency=%d",
        provider, model, engine.concurrency,
    )
    return engine
