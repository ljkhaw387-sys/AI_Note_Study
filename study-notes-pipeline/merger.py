"""merger.py — Deterministic Chunk Result Merging（§5.6 / §5.7 / §5.10）

将各 chunk 的 LLM 输出（ChunkOutputSchema 形状的 dict）合并为最终 data.json，
并生成 search_index.json 的倒排索引。

核心约束（§5.6）：
- 合并流程必须 deterministic，禁止额外 LLM 调用
- 禁止 semantic / embedding / fuzzy matching（仅 normalized heading 完全一致才 grouping）
- 输出规模限制：bullets ≤ 8、examples ≤ 3、formulas ≤ 5（超出保留前 N 条 + WARNING）
- 相同输入 + 相同配置 → 稳定 JSON 结构（禁止 random ordering / unordered traversal）

合并流程（§5.6 步骤 1-8）：
    1. normalize headings（normalize_text，从 schemas.py import，禁止本地重复定义）
    2. group same normalized headings（按 chunk_id 升序，保证 deterministic）
    3. deduplicate bullets / examples（字符串完全匹配去重，保留首次出现顺序）
    4. merge formulas（字符串完全匹配去重，保留首次出现顺序）
    5. synthesize final section summary（deterministic merge logic，≤ 200 字，
       超长截断至最近句子边界 + DEBUG log，禁止 LLM 压缩）
    6. assign section_index（按输出顺序从 0 开始连续分配）
    7. assign source_chunks（记录来源 chunk_id，1-based）
    8. assign page_range（[min(page_start), max(page_end)]，1-based，inclusive）

search_index（§5.10）：
- 仅索引 summary + bullets（拼接）+ examples（拼接）
- 明确排除：code_blocks、formulas、images.description、heading / raw_heading
- 分词：regex \\w+ 提取英文和数字，中文按单汉字切分
- value 为 0-based section_index，升序去重

日志通过 logging.getLogger("merger") 输出（main.py 配置 handler，§十二）。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from schemas import DataSchema, SectionSchema, normalize_text

logger = logging.getLogger("merger")

# ── 常量（§5.6 输出规模限制 / §5.7 字段规范）──────────────────
BULLETS_MAX = 8            # bullets 上限
EXAMPLES_MAX = 3           # examples 上限
FORMULAS_MAX = 5           # formulas 上限
SUMMARY_MAX_CHARS = 200    # summary 最大长度（超长截断至句子边界）

# 句子结束符（中英文混合，与 chunker.py 保持一致）
_SENTENCE_END_CHARS = "。！？.!?"


# ── 内部工具函数 ─────────────────────────────────────────────

def _dedup_preserve_order(items: list[str]) -> list[str]:
    """字符串完全匹配去重，保留首次出现顺序（§5.6 步骤 3/4）。

    使用 dict（Python 3.7+ 保序）实现 O(n) 去重，确定性由输入顺序保证。
    """
    return list(dict.fromkeys(items))


def _truncate_summary_at_sentence(summary: str) -> str:
    """将 summary 截断至不超过 200 字，截断点对齐最近句子边界（§5.6 步骤 5）。

    若截断后为空（无句子边界）→ 退化为硬截断。
    记录 DEBUG log（禁止调用 LLM 压缩）。
    """
    if len(summary) <= SUMMARY_MAX_CHARS:
        return summary

    # 在 [0, 200] 范围内找最后一个句子边界（结束符后跟空白或结尾）
    cut = SUMMARY_MAX_CHARS
    for i in range(SUMMARY_MAX_CHARS):
        ch = summary[i]
        if ch in _SENTENCE_END_CHARS and (
            i + 1 >= len(summary) or summary[i + 1].isspace()
        ):
            cut = i + 1

    truncated = summary[:cut].rstrip()
    if not truncated:
        # 无句子边界 → 硬截断（防御性保底）
        truncated = summary[:SUMMARY_MAX_CHARS].rstrip()

    logger.debug(
        "summary 长度 %d 超过 %d，已截断至句子边界（%d chars）",
        len(summary),
        SUMMARY_MAX_CHARS,
        len(truncated),
    )
    return truncated


def _merge_summary(summaries: list[str]) -> str:
    """deterministic summary merge（§5.6 步骤 5）。

    策略：去重后拼接（允许策略之一），超 200 字时截断至最近句子边界。
    禁止：additional API call / recursive summarization / semantic synthesis。
    """
    deduped = _dedup_preserve_order([s.strip() for s in summaries if s.strip()])
    if not deduped:
        return ""
    if len(deduped) == 1:
        return _truncate_summary_at_sentence(deduped[0])
    joined = " ".join(deduped)
    return _truncate_summary_at_sentence(joined)


def _merge_images(image_lists: list[list[dict]]) -> list[dict]:
    """合并多个 chunk 的 images 列表：按 path 完全匹配去重，保留首次出现。

    相同 path 的图片保留首个非空 description（后续 chunk 若有更详细的
    description 且首个为空，则采用首个非空值，顺序确定性由输入顺序保证）。
    """
    merged: dict[str, dict] = {}
    for images in image_lists:
        for img in images:
            path = img.get("path", "")
            if not path:
                continue
            if path in merged:
                # 已存在 → 若已有 description 为空且新 description 非空，则补充
                if not merged[path].get("description") and img.get("description"):
                    merged[path]["description"] = img["description"]
            else:
                merged[path] = {
                    "path": path,
                    "description": img.get("description", ""),
                }
    return list(merged.values())


def _merge_code_blocks(block_lists: list[list[dict]]) -> list[dict]:
    """合并多个 chunk 的 code_blocks：按 (language, code) 完全匹配去重，保留首次出现。"""
    merged: dict[tuple[str, str], dict] = {}
    for blocks in block_lists:
        for blk in blocks:
            language = blk.get("language", "")
            code = blk.get("code", "")
            key = (language, code)
            if key not in merged:
                merged[key] = {"language": language, "code": code}
    return list(merged.values())


def _cap_list(items: list[str], limit: int, field_name: str, section_heading: str) -> list[str]:
    """截断列表至 limit 条（保留前 N 条），超出时记录 WARNING（§5.6）。"""
    if len(items) > limit:
        logger.warning(
            "section %r：%s 数量 %d 超过上限 %d，保留前 %d 条",
            section_heading,
            field_name,
            len(items),
            limit,
            limit,
        )
        return items[:limit]
    return items


# ── 主合并入口 ───────────────────────────────────────────────

def merge_chunk_results(
    chunk_results: list[dict],
    chunks: list[dict],
    title: str,
    source_file: str,
) -> dict:
    """合并所有 chunk 的 LLM 输出，生成经 DataSchema 验证的 data.json dict（§5.6 / §5.7）。

    参数：
        chunk_results：ChunkOutputSchema 形状的 dict 列表，
            每项 {"chunk_id": int, "sections": [ChunkSectionSchema 形状的 dict]}
            （chunk_id 为 1-based，与 chunker.py 一致）
        chunks：chunker.py 输出的 chunk 元数据列表，
            每项 {"chunk_id": int, "text": str, "page_start": int, "page_end": int}
        title：文档标题（main.py 经 parser.extract_title() 获取）
        source_file：相对路径（始终正斜杠，如 "input/source.pdf"）

    返回：
        data.json 的完整 dict，经 DataSchema Pydantic v2 验证（model_dump）。

    异常：
        merger.py 失败（如输入结构完全非法）→ 抛出异常，由 main.py 映射为 exit(6)。
    """
    # chunk_id → (page_start, page_end) 映射（来自 chunker.py 元数据，§5.6 步骤 8）
    chunk_meta: dict[int, dict] = {
        int(c["chunk_id"]): c for c in chunks
    }

    # 确定性输入排序：按 chunk_id 升序（§5.6 步骤 2，禁止 unordered traversal）
    sorted_results = sorted(chunk_results, key=lambda r: int(r.get("chunk_id", 0)))

    # ── 步骤 1 + 2：normalize headings + group 相同 normalized heading ──
    # 分组结构：normalized_heading → 该组的所有 (chunk_id, section dict)（按 chunk_id 升序）
    # 组间顺序：按首次出现的顺序（first-appearance order，确定性由输入顺序保证）
    groups: dict[str, list[tuple[int, dict]]] = {}
    group_order: list[str] = []  # 记录 normalized heading 首次出现顺序

    for result in sorted_results:
        chunk_id = int(result.get("chunk_id", 0))
        sections = result.get("sections", []) or []
        for section in sections:
            raw_heading = str(section.get("raw_heading", "") or "")
            # 步骤 1：normalize heading（schemas.normalize_text，幂等）
            heading = normalize_text(raw_heading)
            if heading not in groups:
                groups[heading] = []
                group_order.append(heading)
            # 步骤 2：按 chunk_id 升序追加（sorted_results 已保证整体升序）
            groups[heading].append((chunk_id, section))

    # ── 步骤 3-8：逐组合并生成最终 section ──
    final_sections: list[dict] = []

    for heading in group_order:
        entries = groups[heading]  # 已按 chunk_id 升序（步骤 2）

        # 提取各来源 section 的内容字段（全部按 chunk_id 升序遍历，deterministic）
        summaries: list[str] = []
        bullets: list[str] = []
        examples: list[str] = []
        formulas: list[str] = []
        image_lists: list[list[dict]] = []
        code_block_lists: list[list[dict]] = []
        raw_headings: list[str] = []

        for chunk_id, section in entries:
            summaries.append(str(section.get("summary", "") or ""))
            bullets.extend(
                str(b) for b in (section.get("bullets", []) or [])
            )
            examples.extend(
                str(e) for e in (section.get("examples", []) or [])
            )
            formulas.extend(
                str(f) for f in (section.get("formulas", []) or [])
            )
            image_lists.append(
                [dict(i) for i in (section.get("images", []) or [])]
            )
            code_block_lists.append(
                [dict(b) for b in (section.get("code_blocks", []) or [])]
            )
            raw_headings.append(
                str(section.get("raw_heading", "") or "")
            )

        # 步骤 3：bullets / examples 完全匹配去重（保留首次出现顺序）
        merged_bullets = _dedup_preserve_order(bullets)
        merged_examples = _dedup_preserve_order(examples)

        # 步骤 4：formulas 完全匹配去重（保留首次出现顺序）
        merged_formulas = _dedup_preserve_order(formulas)

        # 步骤 5：deterministic summary merge（≤ 200 字，超长截断至句子边界）
        merged_summary = _merge_summary(summaries)

        # images / code_blocks 合并（完全匹配去重，保留首次出现）
        merged_images = _merge_images(image_lists)
        merged_code_blocks = _merge_code_blocks(code_block_lists)

        # raw_heading：保留首个来源的原始标题（保留原始大小写和标点，§5.5）
        raw_heading = raw_headings[0] if raw_headings else ""

        # 步骤 7：source_chunks = 来源 chunk_id 列表（1-based，去重保序）
        source_chunks = _dedup_preserve_order(
            [str(cid) for cid, _ in entries]
        )
        source_chunks = [int(cid) for cid in source_chunks]

        # 步骤 8：page_range = [min(page_start), max(page_end)]（1-based，inclusive）
        page_starts: list[int] = []
        page_ends: list[int] = []
        for cid in source_chunks:
            meta = chunk_meta.get(cid)
            if meta is not None:
                page_starts.append(int(meta["page_start"]))
                page_ends.append(int(meta["page_end"]))
        # 防御性保底：chunk 元数据缺失时使用第 1 页（正常流程不会发生）
        page_range = [
            min(page_starts) if page_starts else 1,
            max(page_ends) if page_ends else 1,
        ]

        # 步骤 6：section_index 由输出顺序决定，在组装循环结束后统一分配

        # 输出规模限制（§5.6）：超出时保留前 N 条 + WARNING
        merged_bullets = _cap_list(merged_bullets, BULLETS_MAX, "bullets", heading)
        merged_examples = _cap_list(merged_examples, EXAMPLES_MAX, "examples", heading)
        merged_formulas = _cap_list(merged_formulas, FORMULAS_MAX, "formulas", heading)

        final_sections.append(
            {
                "section_index": 0,  # 占位，循环外统一分配（步骤 6）
                "heading": heading,
                "raw_heading": raw_heading,
                "summary": merged_summary,
                "bullets": merged_bullets,
                "examples": merged_examples,
                "formulas": merged_formulas,
                "images": merged_images,
                "code_blocks": merged_code_blocks,
                "source_chunks": source_chunks,
                "page_range": page_range,
            }
        )

    # 步骤 6：按输出顺序从 0 开始连续分配 section_index（0, 1, 2, …）
    for i, section in enumerate(final_sections):
        section["section_index"] = i

    # 顶层字段（§5.7 字段规范）
    # generated_at：UTC ISO8601，禁止 datetime.utcnow()（Python 3.12+ deprecated）
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # source_file：相对路径，始终使用正斜杠（防御性归一化）
    normalized_source = source_file.replace("\\", "/")

    data = {
        "title": title,
        "source_file": normalized_source,
        "generated_at": generated_at,
        "total_sections": len(final_sections),
        "sections": final_sections,
    }

    # DataSchema Pydantic v2 验证（§5.5：所有 LLM 输出必须经过 validation）
    # 验证失败会抛出 ValidationError，由 main.py 映射为 exit(6)
    validated = DataSchema.model_validate(data)

    logger.info(
        "合并完成：%d 个 chunk 结果 → %d 个 section",
        len(chunk_results),
        len(final_sections),
    )
    return validated.model_dump()


# ── Search Index（§5.10）─────────────────────────────────────

# 分词：\w+ 提取英文和数字，中文按单汉字切分（§5.10 分词规则）
_ENGLISH_TOKEN_RE = re.compile(r"\w+")
# 中文范围：CJK Unified Ideographs（基本区 + 扩展A，覆盖常见中文文本）
_CJK_RE = re.compile(r"[一-鿿㐀-䶿]")


def tokenize_text(text: str) -> list[str]:
    """§5.10 分词规则：regex \\w+ 提取英文和数字，中文按单汉字切分。

    确定性：相同输入 → 相同输出（顺序由正则扫描顺序保证）。
    示例："TCP 拥塞控制 cwnd" → ["tcp", "拥", "塞", "控", "制", "cwnd"]
    """
    tokens: list[str] = []
    # 先按 \w+ 切出连续词片段（含中文：\w 在 Python re 中匹配 Unicode 字母）
    # 统一小写化：倒排索引 key 必须与前端 query 分词的 lower() 结果一致（大小写不敏感匹配）
    for segment in _ENGLISH_TOKEN_RE.findall(text.lower()):
        # 每个片段内：连续的中文按单字切分，其余（英文/数字）整体保留
        buffer: list[str] = []
        for ch in segment:
            if _CJK_RE.match(ch):
                # 遇到中文字符 → 先 flush buffer 中的非中文部分，再输出单字
                if buffer:
                    tokens.append("".join(buffer))
                    buffer = []
                tokens.append(ch)
            else:
                buffer.append(ch)
        if buffer:
            tokens.append("".join(buffer))
    return tokens


def build_search_index_from_data(data: dict) -> dict:
    """从 data.json 自动生成倒排索引 search_index.json（§5.10）。

    索引字段（仅以下三个字段参与索引）：
    - summary
    - bullets（所有条目拼接）
    - examples（所有条目拼接）

    明确排除：code_blocks、formulas、images.description、heading / raw_heading

    返回结构：{"token": [section_index, ...]}
    - value 为 data.sections 的 0-based section_index
    - 每个 token 的 section_index 列表升序且无重复（deterministic）
    - token 按 Python dict 插入顺序输出（首次出现顺序，确定性）

    data 非法（缺 sections）→ 抛出异常，由 main.py 捕获后仅禁用搜索。
    """
    sections = data.get("sections", [])
    if sections is None:
        sections = []

    index: dict[str, set[int]] = {}

    for section in sections:
        # 0-based section_index（§5.7：与 search_index value 列表的索引一致）
        section_index = int(section.get("section_index", 0))

        # 仅索引 summary + bullets + examples（§5.10 索引字段）
        indexed_parts: list[str] = [
            str(section.get("summary", "") or ""),
            " ".join(
                str(b) for b in (section.get("bullets", []) or [])
            ),
            " ".join(
                str(e) for e in (section.get("examples", []) or [])
            ),
        ]
        tokens = tokenize_text(" ".join(indexed_parts))

        for token in tokens:
            index.setdefault(token, set()).add(section_index)

    # 输出：value 转为升序列表（确定性排序，禁止 unordered traversal）
    result: dict[str, list[int]] = {}
    for token in index:  # dict 保持首次出现顺序（Python 3.7+）
        result[token] = sorted(index[token])

    return result
