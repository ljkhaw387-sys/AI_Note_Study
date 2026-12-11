# -*- coding: utf-8 -*-
"""test_merger.py — merger.py 确定性合并测试（§13）。

覆盖用例：
1. heading normalization 输出一致（使用 schemas.normalize_text）
2. 相同 normalized heading 被正确 group
3. bullet deduplication 正确（完全匹配去重，保留顺序）
4. section_index 0-based 且连续，与 source_chunks 的 chunk_id 数值无关
5. 合并后 bullets ≤ 8、examples ≤ 3、formulas ≤ 5
6. page_range 正确：值为来源 chunk 的 [min(page_start), max(page_end)]
7. summary 超 200 字时被截断至句子边界，不超过 200 字

不依赖网络 / LLM / GPU。merger 禁止额外 LLM 调用，全部为确定性逻辑。
"""
import pytest

from merger import build_search_index_from_data, merge_chunk_results
from schemas import DataSchema, normalize_text


def _chunk_meta(chunk_id: int, page_start: int, page_end: int) -> dict:
    """构造 chunker.py 输出形状的 chunk 元数据。"""
    return {"chunk_id": chunk_id, "text": "...", "page_start": page_start, "page_end": page_end}


def _section(raw_heading: str, **overrides) -> dict:
    """构造 ChunkSectionSchema 形状的 section dict。"""
    base = {
        "raw_heading": raw_heading,
        "summary": f"{raw_heading} 的摘要内容。",
        "bullets": [f"{raw_heading} 要点"],
        "examples": [],
        "formulas": [],
        "images": [],
        "code_blocks": [],
    }
    base.update(overrides)
    return base


def _chunk_result(chunk_id: int, sections: list[dict]) -> dict:
    """构造 ChunkOutputSchema 形状的 chunk 结果。"""
    return {"chunk_id": chunk_id, "sections": sections}


# ---------- 用例 1：heading normalization 一致性 ----------

def test_heading_normalization_uses_normalize_text():
    """合并结果的 heading 与 normalize_text(raw_heading) 完全一致。"""
    results = [
        _chunk_result(1, [_section("  TCP  Overview! ")]),
    ]
    chunks = [_chunk_meta(1, 1, 2)]
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")
    section = data["sections"][0]
    assert section["heading"] == normalize_text("  TCP  Overview! ")
    assert section["heading"] == "tcp overview"
    assert section["raw_heading"] == "  TCP  Overview! "  # 原始文本保留


# ---------- 用例 2：相同 normalized heading 分组 ----------

def test_same_normalized_headings_grouped():
    """不同 chunk 中 normalized heading 相同的 section 被合并为同一 section。"""
    results = [
        _chunk_result(1, [_section("TCP Overview", bullets=["要点A"])]),
        _chunk_result(2, [_section("tcp  overview", bullets=["要点B"])]),
    ]
    chunks = [_chunk_meta(1, 1, 2), _chunk_meta(2, 3, 4)]
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")
    assert data["total_sections"] == 1
    section = data["sections"][0]
    # 两个 chunk 的 bullets 合并到同一 section
    assert "要点A" in section["bullets"]
    assert "要点B" in section["bullets"]
    # source_chunks 记录两个来源 chunk（1-based，chunk_id 升序）
    assert section["source_chunks"] == [1, 2]


def test_different_headings_not_grouped():
    """normalized heading 不同的 section 不合并（禁止 fuzzy/semantic 匹配）。"""
    results = [
        _chunk_result(1, [_section("TCP Overview")]),
        _chunk_result(2, [_section("UDP Overview")]),
    ]
    chunks = [_chunk_meta(1, 1, 2), _chunk_meta(2, 3, 4)]
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")
    assert data["total_sections"] == 2
    headings = {s["heading"] for s in data["sections"]}
    assert headings == {"tcp overview", "udp overview"}


# ---------- 用例 3：bullet 完全匹配去重，保留顺序 ----------

def test_bullet_exact_dedup_preserves_order():
    """字符串完全匹配的 bullets 去重，保留首次出现顺序。"""
    results = [
        _chunk_result(1, [_section(
            "TCP Overview",
            bullets=["第一条", "第二条", "第三条"],
        )]),
        _chunk_result(2, [_section(
            "tcp overview",
            bullets=["第二条", "第四条", "第一条"],  # 与 chunk 1 有完全重复项
        )]),
    ]
    chunks = [_chunk_meta(1, 1, 2), _chunk_meta(2, 3, 4)]
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")
    assert data["total_sections"] == 1
    # 去重后顺序：chunk1 顺序在前，chunk2 新增项按出现顺序追加
    assert data["sections"][0]["bullets"] == ["第一条", "第二条", "第三条", "第四条"]


def test_examples_formulas_exact_dedup():
    """examples / formulas 同样按完全匹配去重，保留首次出现顺序。"""
    results = [
        _chunk_result(1, [_section(
            "TCP Overview",
            examples=["示例1", "示例2"],
            formulas=["E = mc^2", "F = ma"],
        )]),
        _chunk_result(2, [_section(
            "tcp overview",
            examples=["示例2"],
            formulas=["F = ma", "PV = nRT"],
        )]),
    ]
    chunks = [_chunk_meta(1, 1, 2), _chunk_meta(2, 3, 4)]
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")
    section = data["sections"][0]
    assert section["examples"] == ["示例1", "示例2"]
    assert section["formulas"] == ["E = mc^2", "F = ma", "PV = nRT"]


# ---------- 用例 4：section_index 0-based 连续 ----------

def test_section_index_zero_based_consecutive():
    """section_index 0-based 连续，与 source_chunks 的 chunk_id 数值无关。"""
    results = [
        _chunk_result(5, [_section("第五 chunk 的主题")]),   # chunk_id=5
        _chunk_result(9, [_section("第九 chunk 的主题")]),   # chunk_id=9
        _chunk_result(1, [_section("第一 chunk 的主题")]),   # chunk_id=1
    ]
    chunks = [
        _chunk_meta(5, 10, 12),
        _chunk_meta(9, 20, 22),
        _chunk_meta(1, 1, 3),
    ]
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")
    # 3 个不同 heading → 3 个 section，index 0/1/2 按输出顺序分配
    for i, section in enumerate(data["sections"]):
        assert section["section_index"] == i
    # source_chunks 保留原始 chunk_id（1-based），与 section_index 无关
    by_heading = {s["heading"]: s["source_chunks"] for s in data["sections"]}
    assert by_heading["第五 chunk 的主题"] == [5]
    assert by_heading["第九 chunk 的主题"] == [9]
    assert by_heading["第一 chunk 的主题"] == [1]


# ---------- 用例 5：合并后规模上限 ----------

def test_merged_output_caps():
    """合并后 bullets ≤ 8、examples ≤ 3、formulas ≤ 5（超出时保留前 N 条）。"""
    # 三个 chunk、相同 heading，各 6 条 bullets → 去重后仍 18 条 → 截断至 8
    results = []
    chunks = []
    for cid in (1, 2, 3):
        results.append(_chunk_result(cid, [_section(
            "TCP Overview",
            bullets=[f"要点{cid}-{i}" for i in range(6)],   # 每 chunk 6 条不重复
            examples=[f"示例{cid}-{i}" for i in range(3)],   # 合并后 9 条 → 截断至 3
            formulas=[f"F_{cid}{i} = {i}" for i in range(3)],  # 合并后 9 条 → 截断至 5
        )]))
        chunks.append(_chunk_meta(cid, cid, cid))
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")
    assert data["total_sections"] == 1
    section = data["sections"][0]
    assert len(section["bullets"]) <= 8
    assert len(section["examples"]) <= 3
    assert len(section["formulas"]) <= 5
    # 截断保留前 N 条（首次出现顺序）
    assert section["bullets"][:2] == ["要点1-0", "要点1-1"]
    assert section["examples"] == ["示例1-0", "示例1-1", "示例1-2"]
    assert section["formulas"][:3] == ["F_10 = 0", "F_11 = 1", "F_12 = 2"]
    # 输出整体仍通过 DataSchema 校验
    DataSchema.model_validate(data)


# ---------- 用例 6：page_range 计算 ----------

def test_page_range_min_max():
    """page_range = [min(source chunk page_start), max(source chunk page_end)]。"""
    results = [
        _chunk_result(2, [_section("TCP Overview")]),  # chunk 2：pages 5-8
        _chunk_result(7, [_section("tcp overview")]),  # chunk 7：pages 20-25
        _chunk_result(4, [_section("tcp overview")]),  # chunk 4：pages 12-15
    ]
    chunks = [
        _chunk_meta(2, 5, 8),
        _chunk_meta(7, 20, 25),
        _chunk_meta(4, 12, 15),
    ]
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")
    assert data["total_sections"] == 1
    section = data["sections"][0]
    # min(5, 20, 12)=5, max(8, 25, 15)=25
    assert section["page_range"] == [5, 25]
    # source_chunks 按 chunk_id 升序
    assert section["source_chunks"] == [2, 4, 7]


# ---------- 用例 7：summary 截断 ----------

def test_summary_truncated_at_sentence_boundary():
    """summary > 200 字时截断至最近句子边界（不超过 200 字）。"""
    # 三个 chunk 相同 heading，summary 各约 100 字（句子组成）→ 拼接后 > 200
    long_sentence = "这是一个用于测试摘要截断逻辑的完整句子包含足够多的字符数量。" * 4  # ~100 字
    results = []
    chunks = []
    for cid in (1, 2, 3):
        results.append(_chunk_result(cid, [_section(
            "TCP Overview", summary=long_sentence,
        )]))
        chunks.append(_chunk_meta(cid, cid, cid))
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")
    section = data["sections"][0]
    assert len(section["summary"]) <= 200, (
        f"summary 长度 {len(section['summary'])} 超过 200"
    )
    # 截断至句子边界：以中文句号或英文句结尾符收尾
    assert section["summary"].rstrip()[-1] in "。！？.!?", (
        f"summary 末尾非句子边界: ...{section['summary'][-20:]!r}"
    )
    DataSchema.model_validate(data)


# ---------- 附加：确定性 ----------

def test_merge_is_deterministic():
    """相同输入 → 稳定输出（两次调用结果完全一致）。"""
    results = [
        _chunk_result(1, [_section("TCP Overview", bullets=["b1", "b2"])]),
        _chunk_result(2, [_section("tcp overview", bullets=["b2", "b3"])]),
        _chunk_result(3, [_section("UDP Basics")]),
    ]
    chunks = [
        _chunk_meta(1, 1, 2),
        _chunk_meta(2, 3, 4),
        _chunk_meta(3, 5, 6),
    ]
    d1 = merge_chunk_results(list(results), list(chunks), "T", "input/a.pdf")
    d2 = merge_chunk_results(list(results), list(chunks), "T", "input/a.pdf")
    # generated_at 由时间生成，仅比较结构字段
    d1.pop("generated_at")
    d2.pop("generated_at")
    assert d1 == d2


# ---------- 附加：search index 构建（§5.10） ----------

def _valid_data() -> dict:
    """构造最小合法 data.json dict。"""
    return merge_chunk_results(
        [
            _chunk_result(1, [
                _section("TCP Overview",
                         summary="TCP 拥塞控制 congestion control 机制",
                         bullets=["slow start 慢启动"],
                         examples=["fast retransmit"]),
            ]),
            _chunk_result(2, [
                _section("UDP Basics", summary="UDP 无连接 connectionless"),
            ]),
        ],
        [_chunk_meta(1, 1, 2), _chunk_meta(2, 3, 4)],
        "标题",
        "input/source.pdf",
    )


def test_search_index_indexes_summary_bullets_examples():
    """索引仅覆盖 summary / bullets / examples 三个字段。"""
    index = build_search_index_from_data(_valid_data())
    # 英文词（\w+）与中文单字均被索引
    assert 0 in index.get("tcp", [])
    assert 0 in index.get("拥", [])
    assert 0 in index.get("congestion", [])
    assert 0 in index.get("slow", [])
    assert 0 in index.get("fast", [])
    assert 1 in index.get("udp", [])
    assert 1 in index.get("无", [])


def test_search_index_excludes_formulas_code_includes_headings():
    """formulas / images.path 不参与索引；raw_heading 与 code_blocks 参与索引。"""
    data = merge_chunk_results(
        [_chunk_result(1, [_section(
            "Xylophone Topic",   # 独特 heading 词 → 应入索引（可搜章节标题）
            summary="正常摘要内容",
            # bullets/examples 覆盖为空：_section 默认会把 heading 拼进 bullets，
            # 那会经 bullets（合法索引字段）混入 heading 词；此处显式清空以
            # 单独验证 raw_heading 字段本身的索引行为
            bullets=[],
            examples=[],
            formulas=["zzz_unique_formula"],
            code_blocks=[{"language": "python", "code": "qqq_unique_code"}],
            images=[{"path": "p.png", "description": "www_unique_desc"}],
        )])],
        [_chunk_meta(1, 1, 1)],
        "标题",
        "input/source.pdf",
    )
    index = build_search_index_from_data(data)
    assert "xylophone" in index               # raw_heading 参与索引（修订：章节标题可搜）
    assert "topic" in index                   # heading 全词索引
    assert "zzz_unique_formula" not in index  # formulas 不索引
    assert "qqq_unique_code" in index         # code_blocks 参与索引（修订：代码内容可搜）
    assert "python" in index                  # code_blocks 的 language 也入索引
    assert "www_unique_desc" not in index     # images.description 不索引
    # summary 正常索引：中文按单字切分（已知限制：MVP 单字策略）
    assert "正" in index and "常" in index


def test_search_index_values_zero_based_sorted():
    """倒排索引 value 为 0-based section_index，升序去重。"""
    data = merge_chunk_results(
        [_chunk_result(cid, [_section(f"Topic {cid}", summary="common 共同词")])
         for cid in (1, 2, 3)],
        [_chunk_meta(cid, cid, cid) for cid in (1, 2, 3)],
        "标题",
        "input/source.pdf",
    )
    index = build_search_index_from_data(data)
    hits = index.get("common")
    assert hits == [0, 1, 2]
    hits_cn = index.get("共")
    assert hits_cn == [0, 1, 2]
    # value 列表无重复
    for token, values in index.items():
        assert values == sorted(set(values)), f"token {token!r} 的 value 未排序或含重复"


# ---------- 用例 8：code block 保真标记（unverified）贯通到 data.json ----------

def test_code_fidelity_flag_survives_merge():
    """verbatim 命中 → unverified=False；LLM 改写/幻觉 → unverified=True
    且该标记必须通过 DataSchema 校验存活到最终 data.json（此前 extra
    字段被 pydantic 静默丢弃，前端永远看不到警示，第5轮审计发现）。"""
    verbatim_code = "x <- c(1, 2, 3)"
    hallucinated_code = "x <- c(999, 888, 777)"
    results = [
        _chunk_result(1, [
            _section(
                "Mixed Fidelity",
                code_blocks=[
                    {"language": "r", "code": verbatim_code},
                    {"language": "r", "code": hallucinated_code},
                ],
            ),
        ]),
    ]
    # chunk 文本包含 verbatim_code，但不包含 hallucinated_code
    chunks = [_chunk_meta(1, 1, 2)]
    chunks[0]["text"] = f"原始内容如下：{verbatim_code}\n后续文本。"
    data = merge_chunk_results(results, chunks, "标题", "input/source.pdf")

    blocks = data["sections"][0]["code_blocks"]
    assert len(blocks) == 2
    assert blocks[0]["unverified"] is False   # 逐字命中：不标记
    assert blocks[1]["unverified"] is True    # 非原文子串：保真标记存活
