# -*- coding: utf-8 -*-
"""
llm_engine.py — Unified LLM Provider Layer

Design highlights (per SPEC §5.4):
- Unified Provider Interface (LLMEngine base class); hardcoding a single vendor is forbidden
- Instantiated via the create_llm_engine() factory; invalid LLM_PROVIDER → exit(2)
- Concurrency control: asyncio.Semaphore (falls back to the default of 3 if LLM_CONCURRENCY
  fails validation)
- Retry: exponential backoff + jitter; retryable (429/5xx/network errors/timeouts),
  non-retryable (400/401/403)
- Response Cache: SHA256("\n---\n".join([provider, model, system, prompt])) as the key
  (the "\n---\n" separator is mandatory to prevent hash collisions from
  uns separated concatenation)
- generate_json failure degradation: auto repair → 1 extra LLM retry → partial parse →
  a valid all-zero-values dict
  (this degradation flow is isolated from the global HTTP retry rules; they never conflict)

All LLM requests: temperature=0 (default), guaranteeing deterministic output —
except reasoning models (gpt-5/o-series, thinking Claude, Gemini 2.5+), where
the payload omits temperature entirely (those models reject non-default values
with a non-retryable HTTP 400; see each engine's REASONING_MODEL_PREFIXES).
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

# ── Retry parameters (SPEC §5.4) ──────────────────────────────────
MAX_RETRIES = 3            # Maximum number of attempts (including the first)
BASE_DELAY_SECONDS = 1.0   # Base backoff delay
MAX_DELAY_SECONDS = 30.0   # Upper bound on the delay
JITTER_RANGE = 0.5         # ±0.5s jitter range

# Retryable HTTP status codes (rate limiting and server-side errors)
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
# Non-retryable HTTP status codes (the request itself is malformed; retrying is
# pointless, so raise immediately)
NON_RETRYABLE_STATUS_CODES = {400, 401, 403}

# Request timeout (seconds); timeouts are treated as retryable errors
REQUEST_TIMEOUT_SECONDS = 120

# ── Provider default models (SPEC §5.4) ───────────────────────────
DEFAULT_MODELS = {
    # Strongest reasoning model per provider (notes quality is the product;
    # the user explicitly wants maximum reasoning capability on every call —
    # cost-tier models are opt-in via LLM_MODEL_NAME, not the default)
    "openai": "gpt-5",
    "anthropic": "claude-sonnet-5-5",
    "gemini": "gemini-2.5-pro",
}


class LLMError(Exception):
    """Exception raised when an LLM request fails. status_code is the HTTP status
    code (None for network errors)."""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


def _compute_delay(attempt: int) -> float:
    """Compute the exponential backoff delay (with jitter, always positive).

    delay = min(BASE * 2^attempt, MAX) + uniform(-JITTER, JITTER), with a floor
    of 0.1s. Exposed as a module-level function so tests can verify the backoff
    formula.
    """
    delay = min(
        BASE_DELAY_SECONDS * (2 ** attempt), MAX_DELAY_SECONDS
    ) + random.uniform(-JITTER_RANGE, JITTER_RANGE)
    return max(delay, 0.1)


def resolve_concurrency() -> int:
    """Read and validate the LLM_CONCURRENCY environment variable.

    Non-positive integers or parse failures (e.g. "abc", "0", negative values)
    → WARNING log + fall back to the default of 3. Never crash:
    asyncio.Semaphore(0) would permanently block every chunk, and
    Semaphore(-1) raises ValueError outright, so validation must happen
    before initialization.
    """
    raw = os.getenv("LLM_CONCURRENCY")
    if raw is None:
        return 3
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning("Invalid LLM_CONCURRENCY value %r, falling back to default 3", raw)
        return 3
    if value <= 0:
        logger.warning("LLM_CONCURRENCY must be a positive integer, got %r, falling back to default 3", raw)
        return 3
    return value


def _cache_key(provider: str, model: str, system: str, prompt: str) -> str:
    """Generate the response cache key.

    Must use "\\n---\\n" as the field separator before computing SHA256;
    concatenating without a separator is forbidden (it would let "abc"+"def"
    collide with "ab"+"cdef").
    """
    joined = "\n---\n".join([provider, model, system, prompt])
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, data: dict) -> None:
    """Atomically write JSON: write to .tmp first, then replace, preventing file
    corruption if the process is interrupted.

    os.replace: cross-platform atomic replacement (on Windows, Path.rename
    raises FileExistsError WinError 183 when the target already exists).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


# ── JSON repair utilities (step ① of the generate_json degradation flow) ──

_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _extract_json_substring(text: str) -> Optional[str]:
    """Extract the outermost JSON object substring from LLM output.

    Handles common cases: output wrapped in Markdown code fences, or surrounded
    by explanatory text.
    """
    if not text:
        return None
    # Strip Markdown code fence markers (```json ... ``` or ``` ... ```)
    stripped = re.sub(r"```(?:json)?\s*", "", text)
    stripped = stripped.replace("```", "")
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    return stripped[start : end + 1]


def _auto_repair_json(text: str) -> Optional[dict]:
    """Auto repair: extract the JSON substring and fix common syntax errors
    (trailing commas, missing quotes).

    Returns the parsed dict; returns None when repair is impossible.
    """
    # Fast path: parse directly
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except (json.JSONDecodeError, ValueError):
        pass
    # Retry after extracting the substring
    candidate = _extract_json_substring(text)
    if candidate is None:
        return None
    for attempt_text in (
        candidate,
        # Fix trailing commas: {"a": 1,} / [1, 2,]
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
    """Return the zero value for a field's type (used to replace invalid fields
    during partial parse)."""
    origin = getattr(annotation, "__origin__", None)
    if origin is list:
        return []
    if annotation is int:
        return 0
    if annotation is float:
        return 0.0
    if annotation is bool:
        return False
    # str / Optional[str] / other types all use an empty string
    return ""


def _partial_validate(schema: type[BaseModel], data: object) -> dict:
    """Fallback partial parse: validate each field individually.

    Valid fields are kept; invalid fields are replaced with their type's zero
    value and a WARNING is logged. Returns a valid dict.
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
                    "partial parse: field %r is invalid, replacing with zero value %r",
                    name, zeros[name],
                )
    return result


class LLMEngine:
    """Abstract base class for the unified LLM provider interface.

    Subclasses only need to implement:
    - PROVIDER: the provider identifier string (used for cache keys / logging)
    - _build_request(): construct (url, headers, payload)
    - _extract_content(): extract the text content from the response JSON

    HTTP transport goes through self._request() uniformly (which tests can
    monkeypatch); retry / cache / concurrency control / generate_json
    degradation are all implemented by the base class.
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
        # Concurrency must have been validated as a positive integer before
        # construction (guaranteed by resolve_concurrency / the caller)
        if concurrency <= 0:
            logger.warning("Invalid concurrency %r, falling back to 3", concurrency)
            concurrency = 3
        self.concurrency = concurrency
        self._semaphore = asyncio.Semaphore(concurrency)
        # Cache hit counter (for the §12 completion summary stats, replacing
        # timing-based heuristics)
        self.cache_hits = 0

    # ── Subclass interface ─────────────────────────────────────────

    def _build_request(
        self, prompt: str, system: str, temperature: float, max_tokens: int
    ) -> tuple[str, dict, dict]:
        """Return (url, headers, payload). Must be implemented by subclasses."""
        raise NotImplementedError

    def _extract_content(self, response_json: dict) -> str:
        """Extract the text content from the provider's response JSON.
        Must be implemented by subclasses."""
        raise NotImplementedError

    # ── HTTP transport layer (monkeypatchable) ─────────────────────

    async def _request(self, url: str, headers: dict, payload: dict) -> str:
        """Execute a single HTTP POST request and return the extracted text
        content.

        Non-2xx responses raise LLMError (carrying status_code); network errors /
        timeouts raise the original exception directly (retryability is decided
        by the retry logic above).
        """
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=timeout) as resp:
                body = await resp.text()
                if resp.status in NON_RETRYABLE_STATUS_CODES:
                    raise LLMError(
                        f"HTTP {resp.status} (non-retryable): {body[:300]}", resp.status
                    )
                if resp.status >= 400:
                    raise LLMError(
                        f"HTTP {resp.status}: {body[:300]}", resp.status
                    )
                try:
                    response_json = json.loads(body)
                except (json.JSONDecodeError, ValueError) as e:
                    raise LLMError(f"Response is not valid JSON: {e}", resp.status) from e
                return self._extract_content(response_json)

    # ── Retry classification ──────────────────────────────────────

    def _is_retryable(self, exc: Exception) -> bool:
        """Determine whether an exception is retryable (applies only to the
        HTTP transport layer)."""
        if isinstance(exc, LLMError):
            return exc.status_code in RETRYABLE_STATUS_CODES
        # Network connection errors / timeouts → retryable
        if isinstance(exc, (aiohttp.ClientConnectionError, asyncio.TimeoutError)):
            return True
        return False

    async def _request_with_retry(
        self, url: str, headers: dict, payload: dict
    ) -> str:
        """Request with global retry (exponential backoff + jitter).

        Retryable: HTTP 429/500/502/503/504, connection errors, timeouts
        Non-retryable: HTTP 400/401/403 → raise immediately
        """
        last_exc: Exception | None = None
        for attempt in range(MAX_RETRIES):
            try:
                return await self._request(url, headers, payload)
            except Exception as exc:
                if not self._is_retryable(exc):
                    # Non-retryable error (e.g. 401), raise immediately
                    raise
                last_exc = exc
                delay = _compute_delay(attempt)
                logger.warning(
                    "[%s] Request attempt %d/%d failed: %s, retrying in %.1fs",
                    self.PROVIDER, attempt + 1, MAX_RETRIES, exc, delay,
                )
                await asyncio.sleep(delay)
        # Retries exhausted; raise the last exception
        assert last_exc is not None
        raise last_exc

    # ── Cache ─────────────────────────────────────────────────────

    def _cache_read(self, key: str) -> Optional[str]:
        """Read a cache hit; return None if the file is missing or corrupted
        (treated as a miss — never crash)."""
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
            logger.warning("Malformed cache file %s, treating as a miss", cache_path)
        except (OSError, json.JSONDecodeError, ValueError) as e:
            logger.warning("Failed to read cache %s: %s, treating as a miss", cache_path, e)
        return None

    def _cache_write(self, key: str, response: str) -> None:
        """Write the response cache (atomic write). Failures only log a WARNING
        and never affect the main flow."""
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
            logger.warning("Failed to write cache: %s (ignored, continuing main flow)", e)

    def _cache_invalidate(self, key: str) -> None:
        """Delete a cache entry (used when generate_json degrades).

        Rationale (round-4 audit): a response that could only be salvaged by
        the partial-parse/zero-fill fallback is NOT a good response, yet its
        raw text was already cached by generate(). Without invalidation the
        next run hits the cache and skips the degradation flow entirely —
        the degraded marker disappears and the incomplete notes look healthy.
        Deleting the entry makes the next run retry the LLM honestly.
        Failures only log and never affect the main flow.
        """
        try:
            (self.cache_dir / f"{key}.json").unlink(missing_ok=True)
        except OSError as e:
            logger.warning("Failed to invalidate degraded cache entry: %s (ignored)", e)

    # ── Public API ────────────────────────────────────────────────

    async def generate(
        self,
        prompt: str,
        system: str,
        temperature: float = 0,
        max_tokens: int = 2048,
        _cache_key_out: Optional[list] = None,
    ) -> str:
        """Generate text. A cache hit returns directly (no HTTP); a miss goes
        through retry and is then written to the cache.

        _cache_key_out: an optional one-element list the caller can pass to
        receive this call's cache key (generate_json uses it to invalidate
        the entry when the response only survives via degradation). Internal
        plumbing — regular callers ignore it.
        """
        key = _cache_key(self.PROVIDER, self.model, system, prompt)
        if _cache_key_out is not None:
            _cache_key_out.append(key)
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
        """Generate and validate JSON. Returns the dict from
        schema.model_validate(...).

        Degradation flow (isolated from the global retry rules; ValidationError
        never triggers an HTTP retry):
        ① auto repair (extract the JSON substring, fix trailing commas, etc.)
        ② auto repair still fails → at most 1 extra LLM call (not counted toward
          the global MAX_RETRIES)
        ③ fallback partial parse (validate field by field; replace invalid
          fields with their type's zero value)
        ④ everything fails → return a valid all-zero-values schema dict; the
          workflow continues — never crash

        Any dict returned via ③/④ carries ``degraded: True`` so the caller can
        surface partial/empty results instead of silently merging them as if
        the LLM had actually produced them.
        """
        # Cache keys of every LLM call this method made — invalidated when the
        # response only survives via ③/④ degradation (the raw text stays in the
        # cache otherwise and the next run replays the bad output as a healthy
        # cache hit, hiding the degraded marker — round-4 audit finding)
        call_keys: list[str] = []

        # First call (internally includes HTTP-layer retry + cache)
        raw = await self.generate(
            prompt, system, temperature=0, max_tokens=max_tokens,
            _cache_key_out=call_keys,
        )

        parsed = _auto_repair_json(raw)
        if parsed is not None:
            try:
                return schema.model_validate(parsed).model_dump()
            except ValidationError:
                # JSON is valid but does not match the schema → go to ③ partial parse
                logger.warning("JSON parsed but schema validation failed, entering partial parse")

        # ② Still no parseable JSON after auto repair → 1 extra LLM call
        # This retry uses a DIFFERENT prompt (with the repair instruction appended),
        # so it writes its own cache entry and can never alias the original
        # prompt's cache slot.
        if parsed is None:
            repair_prompt = (
                prompt
                + "\n\n---\n[IMPORTANT] The previous output was not valid JSON or "
                "could not be parsed. Please output again, strictly as valid JSON, "
                "with no leading text, explanatory text, or Markdown code fence "
                "markers. "
                "The content requirements are unchanged: transcribe every formula, "
                "value, and code fragment with complete precision."
            )
            logger.warning("auto repair failed, running 1 degradation retry (not counted toward global MAX_RETRIES)")
            raw2 = await self.generate(
                repair_prompt, system, temperature=0, max_tokens=max_tokens,
                _cache_key_out=call_keys,
            )
            parsed = _auto_repair_json(raw2)
            if parsed is not None:
                try:
                    return schema.model_validate(parsed).model_dump()
                except ValidationError:
                    logger.warning("degradation retry output failed schema validation, entering partial parse")

        # ③ partial parse: validate field by field
        partial = _partial_validate(schema, parsed if isinstance(parsed, dict) else {})
        try:
            result = schema.model_validate(partial).model_dump()
        except ValidationError:
            # ④ everything failed → return a valid all-zero-values dict
            logger.warning("partial parse still failed, returning an all-zero-values schema dict")
            zeros = {name: _zero_value(f.annotation) for name, f in schema.model_fields.items()}
            result = schema.model_validate(zeros).model_dump()
        result["degraded"] = True
        # The salvaged response must not masquerade as a healthy cache hit on
        # the next run: drop every cache entry this call produced
        for k in call_keys:
            self._cache_invalidate(k)
        logger.warning(
            "generate_json degraded for schema %s (fields may be zero-filled); "
            "caller should treat this result as partial",
            schema.__name__,
        )
        return result


class OpenAIEngine(LLMEngine):
    """OpenAI Chat Completions provider."""

    PROVIDER = "openai"
    API_URL = "https://api.openai.com/v1/chat/completions"
    # Optional base URL override (self-hosted gateway / proxy scenarios):
    # when OPENAI_BASE_URL is set it takes precedence over the official endpoint
    # (a trailing /v1/chat/completions is appended automatically)
    BASE_URL_ENV = "OPENAI_BASE_URL"

    # Reasoning models (gpt-5 / o-series / gpt-oss) reject the legacy
    # max_tokens parameter AND any temperature other than the default 1,
    # each with a non-retryable HTTP 400 — the payload must adapt instead
    # of failing the call
    REASONING_MODEL_PREFIXES = ("gpt-5", "o1", "o3", "o4", "gpt-oss")

    def _is_reasoning_model(self) -> bool:
        name = (self.model or "").lower()
        return name.startswith(self.REASONING_MODEL_PREFIXES)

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
        }
        if self._is_reasoning_model():
            payload["max_completion_tokens"] = max_tokens
        else:
            payload["temperature"] = temperature
            payload["max_tokens"] = max_tokens
        return self._resolve_url("chat/completions"), headers, payload

    def _resolve_url(self, path: str) -> str:
        """Resolve the actual request endpoint from the OPENAI_BASE_URL
        environment variable.

        - Not set → official endpoint (API_URL)
        - Set to a full URL (path already included, e.g. .../v1/chat/completions)
          → use as-is
        - Set to a base (e.g. https://gw.example.com/v1) → append path
        """
        base = os.getenv(self.BASE_URL_ENV)
        if not base:
            return self.API_URL
        base = base.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return f"{base}/{path}"
        return f"{base}/v1/{path}"

    def _extract_content(self, response_json: dict) -> str:
        # Standard response structure: choices[0].message.content
        choices = response_json.get("choices") or []
        if choices:
            message = choices[0].get("message") or {}
            content = message.get("content")
            if isinstance(content, str):
                return content
        raise LLMError(f"Unexpected OpenAI response structure: {json.dumps(response_json, ensure_ascii=False)[:300]}")


class AnthropicEngine(LLMEngine):
    """Anthropic Messages API provider."""

    PROVIDER = "anthropic"
    API_URL = "https://api.anthropic.com/v1/messages"
    # Optional base URL override (Anthropic-compatible gateway, e.g.
    # api.ilmu.ai/anthropic): when ANTHROPIC_BASE_URL is set it takes precedence
    # over the official endpoint (a trailing /v1/messages is appended automatically)
    BASE_URL_ENV = "ANTHROPIC_BASE_URL"

    # Thinking-capable Claude models reject temperature other than 1 when
    # extended thinking is on, same class of non-retryable 400 as OpenAI's
    # reasoning models — omit it rather than fail the call
    REASONING_MODEL_PREFIXES = (
        "claude-opus-4", "claude-sonnet-4", "claude-haiku-4",
        "claude-opus-5", "claude-sonnet-5", "claude-haiku-5",
    )

    def _is_reasoning_model(self) -> bool:
        name = (self.model or "").lower()
        return name.startswith(self.REASONING_MODEL_PREFIXES)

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
            "max_tokens": max_tokens,
        }
        if not self._is_reasoning_model():
            payload["temperature"] = temperature
        return self._resolve_url("messages"), headers, payload

    def _resolve_url(self, path: str) -> str:
        """Resolve the actual request endpoint from the ANTHROPIC_BASE_URL
        environment variable.

        - Not set → official endpoint (API_URL)
        - Set to a full URL (path already included, e.g. .../v1/messages)
          → use as-is
        - Set to a base (e.g. https://gw.example.com/anthropic) → append
          /v1/messages
        """
        base = os.getenv(self.BASE_URL_ENV)
        if not base:
            return self.API_URL
        base = base.rstrip("/")
        if base.endswith(f"/{path}"):
            return base
        if base.endswith("/v1"):
            return f"{base}/{path}"
        return f"{base}/v1/{path}"

    def _extract_content(self, response_json: dict) -> str:
        # Standard response structure: content[0].text (concatenate all text blocks)
        content_blocks = response_json.get("content") or []
        texts = [
            block.get("text", "")
            for block in content_blocks
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ]
        if texts:
            return "".join(texts)
        raise LLMError(f"Unexpected Anthropic response structure: {json.dumps(response_json, ensure_ascii=False)[:300]}")


class GeminiEngine(LLMEngine):
    """Google Gemini generateContent provider (the REST endpoint corresponding
    to the new google-genai SDK)."""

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
        generation_config: dict = {"maxOutputTokens": max_tokens}
        # Gemini 2.5-class models (thinking) ignore/reject non-default
        # temperature — align with the other providers' reasoning guards
        name = (self.model or "").lower()
        if not name.startswith(("gemini-2.5", "gemini-3")):
            generation_config["temperature"] = temperature
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        }
        return url, headers, payload

    def _extract_content(self, response_json: dict) -> str:
        # Standard response structure: candidates[0].content.parts[*].text
        # (concatenate all parts)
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
        raise LLMError(f"Unexpected Gemini response structure: {json.dumps(response_json, ensure_ascii=False)[:300]}")


# ── Mapping of provider env variables to API keys ────────────────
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
    """Factory function: instantiate the matching engine from the LLM_PROVIDER
    environment variable.

    - LLM_PROVIDER unset or invalid → logging.error + sys.exit(2)
    - Corresponding API key missing → logging.error + sys.exit(3)
    - Silent fallback to any provider is forbidden
    - When LLM_MODEL_NAME is unset, each provider's default model is used
    """
    provider = os.getenv("LLM_PROVIDER")
    if not provider or provider not in ENGINE_CLASSES:
        logging.getLogger("llm_engine").error("LLM_PROVIDER unset or invalid: %r", provider)
        sys.exit(2)

    # Model name: environment variable takes precedence, otherwise the
    # provider's default
    model = os.getenv("LLM_MODEL_NAME") or DEFAULT_MODELS[provider]

    # API key validation (missing → exit(3))
    api_key = os.getenv(PROVIDER_ENV_KEYS[provider], "")
    if not api_key:
        logging.getLogger("llm_engine").error(
            "API key missing: %s is not set (provider=%s)",
            PROVIDER_ENV_KEYS[provider], provider,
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
        "LLM engine initialized: provider=%s model=%s concurrency=%d",
        provider, model, engine.concurrency,
    )
    return engine
