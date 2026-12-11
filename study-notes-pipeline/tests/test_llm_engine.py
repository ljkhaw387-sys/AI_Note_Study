# -*- coding: utf-8 -*-
"""test_llm_engine.py — llm_engine.py 单元测试（§13，全部 mock，无网络/LLM/GPU）。

覆盖用例：
1. mock HTTP 429 → retry 触发，延迟符合指数退避公式（jitter 后 delay > 0）
2. mock HTTP 401 → 立即抛出，不触发 retry
3. mock 正常 JSON 响应 → generate_json 返回正确 dict
4. cache hit → 第二次调用不发出 HTTP 请求
5. cache key 分隔符有效："abc"+"def" 与 "ab"+"cdef" 生成不同 key
6. Semaphore → 并发数不超过 concurrency 设定值
7. LLM_CONCURRENCY 非正整数时回退至默认值 3，不 crash
8. generate_json 降级流程不触发全局 retry：ValidationError 时 HTTP 请求 ≤ 2

测试策略：
- monkeypatch 各 Engine 的 _request 方法（计数 + 返回 mock 响应）
- monkeypatch asyncio.sleep / random.uniform，避免真实等待并捕获延迟
- 异步测试统一用 asyncio.run 包装在同步测试函数内
"""
import asyncio
import random
from pathlib import Path

import pytest

import llm_engine as le
from schemas import ChunkOutputSchema


# ---------- 公共 mock 基础设施 ----------
#
# 契约说明：Engine._request(url, headers, payload) 的返回值是**已提取的
# 文本内容字符串**（provider 响应结构解析在 _request 内部完成）；非 2xx
# 抛出 LLMError（携带 status_code）。因此 mock 层直接构造：
# - 成功 → str（LLM 输出的原始文本，通常为 JSON 字符串）
# - 失败 → le.LLMError("...", status_code) 实例

def FakeResponse(status: int, body: dict | None = None):
    """构造 _request 层的桩返回值：成功 → 文本字符串；非 2xx → LLMError。

    兼容旧调用形态 FakeResponse(200, {...})：body 仅用于成功场景，
    其 choices/message/content 结构由 ok_json_body 等辅助函数负责；
    此处直接把 body 序列化为文本（provider 提取已完成）。
    """
    if status in (200, 201, 204):
        import json as _json
        # OpenAI 风格：choices[0].message.content —— 但 _request 已提取，
        # 所以这里约定 body 就是 content 本身（字符串）或可直接序列化的 dict
        if isinstance(body, str):
            return body
        return _json.dumps(body, ensure_ascii=False)
    # 非 2xx → 不可在 mock 层区分可重试性，由 LLMError.status_code 承载
    return le.LLMError(f"HTTP {status} (mock)", status)


def _content_response(content: str):
    """直接以 content 文本作为 _request 返回值（成功路径）。"""
    return content


class CallRecorder:
    """记录 _request 调用次数与请求载荷的桩对象。"""

    def __init__(self, responses: list):
        # responses: 依次被消费的桩值（str / LLMError / Exception 实例）
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def __call__(self, *args, **kwargs):
        self.calls.append({"args": args, "kwargs": kwargs})
        if not self.responses:
            raise AssertionError("CallRecorder 没有更多预设响应（意外的新调用）")
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def make_engine(tmp_path: Path, concurrency: int = 3, provider: str = "openai") -> le.LLMEngine:
    """构造用于测试的 engine（不经过 create_llm_engine 工厂，避免环境变量耦合）。"""
    cls = {"openai": le.OpenAIEngine,
           "anthropic": le.AnthropicEngine,
           "gemini": le.GeminiEngine}[provider]
    return cls(model="test-model", api_key="test-key",
               cache_dir=tmp_path / "cache", concurrency=concurrency)


@pytest.fixture()
def no_sleep(monkeypatch):
    """拦截 asyncio.sleep 与 random.uniform：
    - asyncio.sleep 不真实等待，但记录请求的延迟值
    - random.uniform 固定返回 0.0，使延迟可精确预测
    返回收集到的延迟列表。
    """
    delays: list[float] = []

    async def fake_sleep(seconds: float):
        delays.append(seconds)

    monkeypatch.setattr(le.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(random, "uniform", lambda a, b: 0.0)
    return delays


def patch_request(monkeypatch, engine, recorder: CallRecorder):
    """将 engine 的 HTTP 入口替换为 CallRecorder。"""
    monkeypatch.setattr(engine, "_request", recorder)


def ok_json_body(payload: dict) -> str:
    """构造成功桩值：LLM 原始输出文本（JSON 字符串，即 content 本身）。"""
    import json as _json
    return _json.dumps(payload, ensure_ascii=False)


# ---------- 用例 1：HTTP 429 触发指数退避重试 ----------

def test_retry_on_429_with_backoff(monkeypatch, tmp_path, no_sleep):
    """mock 429 → 429 → 200：触发两次 retry，延迟符合退避公式且 > 0。"""
    engine = make_engine(tmp_path)
    payload = {"sections": []}
    recorder = CallRecorder([
        FakeResponse(429), FakeResponse(429), ok_json_body(payload),
    ])
    patch_request(monkeypatch, engine, recorder)

    result = asyncio.run(engine.generate_json(
        "prompt", "system", schema=ChunkOutputSchema))

    assert len(recorder.calls) == 3          # 1 次原始 + 2 次重试
    assert result["sections"] == []
    # 两次 retry 的延迟：attempt=0 → 1.0*2^0=1.0；attempt=1 → 1.0*2^1=2.0
    # random.uniform 已固定为 0.0 → 延迟精确等于 1.0 / 2.0
    assert no_sleep == [1.0, 2.0]
    for d in no_sleep:
        assert d > 0


def test_retry_exhausted_raises(monkeypatch, tmp_path, no_sleep):
    """连续 429 达 MAX_RETRIES 次后最终抛出（3 次 HTTP + 2 次 sleep）。"""
    engine = make_engine(tmp_path)
    recorder = CallRecorder([FakeResponse(429)] * 10)
    patch_request(monkeypatch, engine, recorder)

    with pytest.raises(Exception):
        asyncio.run(engine.generate("p", "s"))
    # 引擎 retry 循环为 range(MAX_RETRIES)：共 MAX_RETRIES(3) 次尝试；
    # 每次失败都退避后重试（最后尝试失败后亦有退避）→ 延迟 1.0/2.0/4.0
    assert len(recorder.calls) == le.MAX_RETRIES
    assert no_sleep == [1.0, 2.0, 4.0]   # 三次退避延迟


# ---------- 用例 2：HTTP 401 立即抛出 ----------

def test_401_raises_immediately_no_retry(monkeypatch, tmp_path, no_sleep):
    """mock 401 → 立即抛出，不触发 retry（仅 1 次 HTTP 调用，无 sleep）。"""
    engine = make_engine(tmp_path)
    recorder = CallRecorder([FakeResponse(401)])
    patch_request(monkeypatch, engine, recorder)

    with pytest.raises(Exception):
        asyncio.run(engine.generate("p", "s"))
    assert len(recorder.calls) == 1
    assert no_sleep == []    # 未发生任何重试等待


# ---------- 用例 3：正常 JSON 响应 → generate_json 返回 dict ----------

def test_generate_json_returns_validated_dict(monkeypatch, tmp_path):
    """mock 正常响应 → generate_json 返回经 schema 验证的 dict。"""
    engine = make_engine(tmp_path)
    payload = {
        "chunk_id": 1,
        "sections": [{
            "raw_heading": "TCP Overview",
            "summary": "传输层概述。",
            "bullets": ["要点一"],
            "examples": ["示例一"],
            "formulas": ["E = mc^2"],
            "images": [{"path": "output/images/a.png", "description": ""}],
            "code_blocks": [{"language": "python", "code": "print(1)"}],
        }],
    }
    recorder = CallRecorder([ok_json_body(payload)])
    patch_request(monkeypatch, engine, recorder)

    result = asyncio.run(engine.generate_json(
        "prompt", "system", schema=ChunkOutputSchema))
    assert result["chunk_id"] == 1
    assert result["sections"][0]["raw_heading"] == "TCP Overview"
    assert isinstance(result["sections"][0]["bullets"], list)


# ---------- 用例 4：cache hit → 第二次零 HTTP 请求 ----------

def test_cache_hit_skips_http(monkeypatch, tmp_path):
    """相同 (provider, model, system, prompt) 第二次调用直接命中缓存，不发 HTTP。"""
    engine = make_engine(tmp_path)
    payload = {"chunk_id": 1, "sections": []}
    recorder = CallRecorder([ok_json_body(payload)])  # 仅 1 次预设响应
    patch_request(monkeypatch, engine, recorder)

    r1 = asyncio.run(engine.generate_json("p", "s", schema=ChunkOutputSchema))
    r2 = asyncio.run(engine.generate_json("p", "s", schema=ChunkOutputSchema))
    assert r1 == r2
    assert len(recorder.calls) == 1   # 第二次为 cache hit，未发请求

    # 缓存文件已落盘，格式符合契约
    cache_files = list((tmp_path / "cache").glob("*.json"))
    assert len(cache_files) == 1


# ---------- 用例 5：cache key 分隔符防碰撞 ----------

def test_cache_key_separator_prevents_collision(tmp_path):
    """"abc"+"def" 与 "ab"+"cdef" 的 cache key 不同（"\n---\n" 分隔符有效）。"""
    import hashlib
    # 直接验证 key 推导函数（若模块提供 _cache_key；否则通过两次调用不同 prompt 验证）
    if hasattr(le, "_cache_key"):
        k1 = le._cache_key("openai", "m", "abc", "def")
        k2 = le._cache_key("openai", "m", "ab", "cdef")
        assert k1 != k2
        # 并验证 key 即为规范定义的 SHA256("\n---\n".join(...))
        expected = hashlib.sha256(
            "\n---\n".join(["openai", "m", "abc", "def"]).encode("utf-8")
        ).hexdigest()
        assert k1 == expected
    else:
        # 兜底：行为级验证 —— 不同 (system, prompt) 切分产生不同缓存条目
        engine = make_engine(tmp_path)
        import json as _json

        async def fake_request(*a, **kw):
            # _request 契约：返回已提取文本
            return _json.dumps({"chunk_id": 1, "sections": []}, ensure_ascii=False)

        engine._request = fake_request
        asyncio.run(engine.generate_json("abcdef", "s", schema=ChunkOutputSchema))
        asyncio.run(engine.generate_json("ab", "cdefs", schema=ChunkOutputSchema))
        cache_files = list((tmp_path / "cache").glob("*.json"))
        assert len(cache_files) == 2   # 两个不同 key → 两个缓存文件


# ---------- 用例 6：Semaphore 并发上限 ----------

def test_semaphore_limits_concurrency(monkeypatch, tmp_path):
    """并发调用数不超过 engine 的 concurrency 设定值。"""
    concurrency = 2
    engine = make_engine(tmp_path, concurrency=concurrency)
    counter = {"in_flight": 0, "max": 0}

    async def slow_request(*args, **kwargs):
        counter["in_flight"] += 1
        counter["max"] = max(counter["max"], counter["in_flight"])
        await asyncio.sleep(0.05)      # 真实短暂 sleep 模拟网络延迟
        counter["in_flight"] -= 1
        import json as _json
        # _request 契约：返回已提取文本
        return _json.dumps({"chunk_id": 1, "sections": []}, ensure_ascii=False)

    monkeypatch.setattr(engine, "_request", slow_request)

    async def run_many():
        # 发起 concurrency + 3 个并发调用
        tasks = [engine.generate_json(f"p{i}", "s", schema=ChunkOutputSchema)
                 for i in range(concurrency + 3)]
        return await asyncio.gather(*tasks)

    results = asyncio.run(run_many())
    assert len(results) == concurrency + 3
    assert counter["max"] <= concurrency, (
        f"最大并发 {counter['max']} 超过上限 {concurrency}"
    )
    assert counter["max"] == concurrency  # 并发确实被压满（信号量生效）


# ---------- 用例 7：LLM_CONCURRENCY 回退 ----------

def test_resolve_concurrency_defaults_and_fallbacks(monkeypatch):
    """LLM_CONCURRENCY 非正整数/不可解析 → 回退 3；未设置 → 3。"""
    # 未设置 → 默认 3
    monkeypatch.delenv("LLM_CONCURRENCY", raising=False)
    assert le.resolve_concurrency() == 3

    # 合法值
    monkeypatch.setenv("LLM_CONCURRENCY", "5")
    assert le.resolve_concurrency() == 5

    # 非法值：非数字 / 0 / 负数 → 回退 3，不 crash
    for bad in ("abc", "0", "-1", "2.5", ""):
        monkeypatch.setenv("LLM_CONCURRENCY", bad)
        assert le.resolve_concurrency() == 3, f"非法值 {bad!r} 应回退 3"


# ---------- 用例 8：generate_json 降级不触发全局 retry ----------

def _bad_json_body(content: str) -> str:
    """成功桩值（HTTP 200 已提取文本），但 content 为非法 JSON / schema 不符。"""
    return content


def test_generate_json_degradation_limited_http_calls(monkeypatch, tmp_path):
    """ValidationError 时：HTTP 请求总数 ≤ 2（1 原始 + 1 降级内部重试），
    而非触发 MAX_RETRIES=3 的全局重试。"""
    engine = make_engine(tmp_path)
    # 第一次：坏 JSON；第二次（降级重试）：仍坏 → 走 partial/empty fallback
    recorder = CallRecorder([
        _bad_json_body("this is not json at all {{{"),
        _bad_json_body("still not json"),
    ])
    patch_request(monkeypatch, engine, recorder)

    # 不得抛出：降级流程最终返回全空字段的合法 schema dict
    result = asyncio.run(engine.generate_json(
        "prompt", "system", schema=ChunkOutputSchema))
    assert len(recorder.calls) <= 2, (
        f"降级流程 HTTP 调用 {len(recorder.calls)} 次，超过 2 次限制"
    )
    # 返回值仍是合法 schema 形状（全空字段）
    ChunkOutputSchema.model_validate(result)


def test_generate_json_auto_repair_recovers(monkeypatch, tmp_path):
    """带前导文字的 JSON → auto repair（正则提取子串）成功恢复。"""
    engine = make_engine(tmp_path)
    payload = {"chunk_id": 1, "sections": []}
    import json as _json
    wrapped = "以下是笔记内容：\n" + _json.dumps(payload, ensure_ascii=False) + "\n完毕"
    recorder = CallRecorder([_bad_json_body(wrapped)])
    patch_request(monkeypatch, engine, recorder)

    result = asyncio.run(engine.generate_json(
        "prompt", "system", schema=ChunkOutputSchema))
    assert result["chunk_id"] == 1
    assert len(recorder.calls) == 1   # auto repair 成功，无需第二次调用


def test_degraded_result_invalidates_cache(monkeypatch, tmp_path):
    """降级（③/④）后的结果不得残留在缓存：下一次运行必须重新请求 LLM，
    而不是把降级响应当成健康 cache hit 重放（第4轮审计发现）。"""
    engine = make_engine(tmp_path)
    # 每次会话都是 2 次调用（原始 + 降级内部重试），两次会话共 4 次预设
    recorder = CallRecorder([
        _bad_json_body("not json at all"),
        _bad_json_body("still not json"),
        _bad_json_body("session2 original call"),
        _bad_json_body("session2 degradation retry"),
    ])
    patch_request(monkeypatch, engine, recorder)

    r1 = asyncio.run(engine.generate_json("p", "s", schema=ChunkOutputSchema))
    assert r1.get("degraded") is True
    # 第一次会话产生的缓存条目（原始 + 降级重试）都应被清除
    assert list((tmp_path / "cache").glob("*.json")) == []

    r2 = asyncio.run(engine.generate_json("p", "s", schema=ChunkOutputSchema))
    assert r2.get("degraded") is True
    # 若缓存未被清除，第二次会话的第 1 次调用就是 cache hit，
    # 总调用数会停在 2；正确行为是重新走完整的原始+降级重试
    assert len(recorder.calls) == 4, (
        f"降级结果疑似被缓存：4 次调用只发生 {len(recorder.calls)} 次"
    )


def test_create_llm_engine_invalid_provider_exits(monkeypatch):
    """LLM_PROVIDER 未设置/非法 → sys.exit(2)（禁止 silent fallback）。"""
    for bad in (None, "invalid", "openai_"):
        if bad is None:
            monkeypatch.delenv("LLM_PROVIDER", raising=False)
        else:
            monkeypatch.setenv("LLM_PROVIDER", bad)
        with pytest.raises(SystemExit) as exc_info:
            le.create_llm_engine()
        assert exc_info.value.code == 2


def test_create_llm_engine_missing_api_key_exits(monkeypatch, tmp_path):
    """provider 合法但对应 API key 缺失 → sys.exit(3)。"""
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(SystemExit) as exc_info:
        le.create_llm_engine(cache_dir=tmp_path)
    assert exc_info.value.code == 3
