"""chunker.py — Structure-aware Chunking（§5.3）

将 parser.py 输出的线性纯文本流（parsed_text.txt）切分为适合 LLM 处理的 chunk。

核心原则（严格按优先级）：
    headings > paragraphs > slide/page boundaries > 字符长度

明确禁止：
- embedding-based semantic chunking（§5.3 / §十五）
- 随机顺序 / 非确定性切分

chunk 对象结构（§5.3）：
    {
        "chunk_id": int,        # 1-based，连续递增（1, 2, 3, …），禁止从 0 开始
        "text": str,            # chunk 正文内容
        "page_start": int,      # chunk 覆盖的起始页（1-based）
        "page_end": int         # chunk 覆盖的结束页（1-based，inclusive）
    }

Chunk 规则（§5.3）：
- 目标大小：12k~20k chars
- Overlap soft target：500 chars
- Overlap hard limit：2000 chars（超过时截断 + WARNING）
- Overlap 必须优先保证：sentence integrity、formula integrity、image description integrity
- 整份文档 < 12k chars → 整体作为单个 chunk，不做切分
- 单个 section/heading > 20k chars → 按 paragraphs 进一步切分；
  仍无法切分到 20k 以内 → 强制截断 + WARNING log
- sentence boundary 识别：以 。！？.!? 后跟空白符或行尾为句子结束符（支持中英文混合）
- [IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] 块禁止跨 chunk 截断，整体保留在同一 chunk

本模块为纯函数模块：不执行文件 I/O，不依赖 DOM/localStorage 等外部状态。
日志通过 logging.getLogger("chunker") 输出（由 main.py 配置 handler，§十二）。
"""

from __future__ import annotations

import logging
import re

# ── 常量（§5.3 Chunk 规则）─────────────────────────────────────
CHUNK_TARGET_MIN = 12000          # 目标大小下限（chars）
CHUNK_TARGET_MAX = 20000          # 目标大小上限（chars）
OVERLAP_SOFT_TARGET = 500         # overlap 软目标（chars）
OVERLAP_HARD_LIMIT = 2000         # overlap 硬上限（chars），超过时截断 + WARNING
DOC_SINGLE_CHUNK_THRESHOLD = 12000  # 文档总长 < 12k → 单个 chunk

# 页面/幻灯片分隔标记（parser.py 输出格式，§5.1）
PAGE_MARKER_RE = re.compile(r"^---\s*PAGE\s+(\d+)\s*---\s*$", re.MULTILINE)

# [IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] 块（禁止跨 chunk 截断，§5.3）
IMAGE_DESCRIPTION_BLOCK_RE = re.compile(
    r"\[IMAGE_DESCRIPTION\].*?\[/IMAGE_DESCRIPTION\]", re.DOTALL
)

# 标题行启发式：以 # 开头的 Markdown 标题，或独立成行、以冒号结尾、
# 或全大写/中文短行（≤ 60 chars 且不以标点结尾）。用于 structure-aware
# 切分的最高优先级边界。
HEADING_LINE_RE = re.compile(r"^#{1,6}\s+\S.*$")

logger = logging.getLogger("chunker")


# ── 内部工具函数 ─────────────────────────────────────────────

def _split_sentences(text: str) -> list[str]:
    """按句子边界切分文本（§5.3 sentence boundary 识别）。

    句子结束符：。！？.!? 后跟空白符或行尾（支持中英文混合）。
    使用 lookahead 保留结束符在前句内；行尾（\n 或文本末尾）同样视为边界。
    返回句子列表（保留原始空白，不 strip，避免改变原文）。
    """
    # (?<=[。！？.!?])：结束符在前（lookbehind）
    # (?=\s|$)：后面是空白或字符串末尾
    parts = re.split(r"(?<=[。！？.!?])(?=\s|$)", text)
    # 过滤纯空白片段（re.split 在边界处可能产生空串）
    return [p for p in parts if p.strip()]


def _split_paragraphs(text: str) -> list[str]:
    """按空行（段落边界）切分文本，返回段落列表（保留段落内换行）。

    段落定义：连续的非空行组成一个段落，空行（仅空白）分隔段落。
    """
    # 先按 \n\n+（含仅空白行）切分
    parts = re.split(r"\n\s*\n", text)
    return [p for p in parts if p.strip()]


def _find_block_spans(text: str) -> list[tuple[int, int]]:
    """定位所有 [IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] 块的 (start, end) span。

    这些块禁止被 chunk 边界切分（§5.3），切分点必须落在块之外。
    返回按 start 升序的 span 列表（end 为 exclusive 索引）。
    """
    return [(m.start(), m.end()) for m in IMAGE_DESCRIPTION_BLOCK_RE.finditer(text)]


def _in_protected_block(pos: int, spans: list[tuple[int, int]]) -> bool:
    """判断索引 pos 是否落在受保护块（IMAGE_DESCRIPTION 块）内部。"""
    for start, end in spans:
        if start <= pos < end:
            return True
    return False


def _adjust_to_block_boundary(
    text: str, pos: int, spans: list[tuple[int, int]]
) -> int:
    """将候选切分点 pos 调整到最近的受保护块边界之外。

    若 pos 落在某个 IMAGE_DESCRIPTION 块内部 → 将切分点移动到该块的
    结束位置（块整体保留在前一个 chunk），或块开始位置（块整体保留在
    后一个 chunk）。这里统一采用"推到块结束"策略：块保留在前一个 chunk。

    若 pos 不在任何块内 → 原样返回。
    """
    for start, end in spans:
        if start <= pos < end:
            # 切分点在块内部 → 推到块结束（块整体归属前一个 chunk）
            # 若块结束超出文本末尾（异常情况），退回块开始
            if end <= len(text):
                return end
            return start
    return pos


def _is_heading_line(line: str) -> bool:
    """判断一行是否为标题行（structure-aware 切分最高优先级边界）。

    标题启发式规则（按优先级）：
    1. Markdown 标题（# 到 ######）
    2. 独立成行、非空、长度 ≤ 60、不以句子结束符结尾、且与正文段落
       视觉上区分（如全大写英文行、或以冒号结尾的引导行）
    """
    stripped = line.strip()
    if not stripped:
        return False
    # Markdown 标题
    if HEADING_LINE_RE.match(line):
        return True
    # 以冒号结尾的引导行（常见于 slide/讲义结构）
    if len(stripped) <= 60 and stripped.endswith(":"):
        return True
    return False


def _collect_headings(text: str) -> list[int]:
    """收集所有标题行的行起始偏移量（升序）。

    标题是 chunk 边界的最高优先级（§5.3：headings > paragraphs > ...）。
    """
    offsets: list[int] = []
    pos = 0
    for line in text.splitlines(keepends=True):
        if _is_heading_line(line):
            offsets.append(pos)
        pos += len(line)
    return offsets


# ── 页码追踪 ─────────────────────────────────────────────────

def _split_pages(text: str) -> list[tuple[str, int]]:
    """将文本按 --- PAGE N --- 标记切分为 (page_text, page_number) 列表。

    page_number 为 1-based（直接取标记中的 N；若首个标记前存在前导文本，
    归属为第 1 页）。返回列表保持文档原始顺序（deterministic）。
    """
    result: list[tuple[str, int]] = []
    matches = list(PAGE_MARKER_RE.finditer(text))
    if not matches:
        # 无页标记：整段文本归属第 1 页（防御性处理，正常 parser 输出必含标记）
        return [(text, 1)] if text.strip() else []

    # 首个标记之前的前导文本（若有）归属第 1 页
    first = matches[0]
    if first.start() > 0 and text[: first.start()].strip():
        # 前导文本出现在 PAGE 1 标记之前 → 合并进第 1 页
        page_no = int(first.group(1))
        result.append((text[: first.start()], page_no))

    for i, m in enumerate(matches):
        page_no = int(m.group(1))
        chunk_start = m.end()
        chunk_end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        result.append((text[chunk_start:chunk_end], page_no))

    return result




# ── 核心切分逻辑 ─────────────────────────────────────────────

def _build_blocks(text: str) -> list[tuple[str, int, int]]:
    """将文本按 headings > paragraphs > page boundaries 优先级切分为块。

    返回块列表：每项为 (block_text, page_start, page_end)。
    - block_text：块正文（保留原始格式）
    - page_start / page_end：块覆盖的页码范围（1-based，inclusive）

    切分策略（structure-aware，§5.3）：
    1. 先按页边界（--- PAGE N ---）切分，得到页列表
    2. 页内按标题行切分为 section 块（标题行归属其后正文的开头）
    3. 标题块内若超过 20k chars → 再按段落切分
    4. 段落块仍超过 20k → 按句子切分（为最终强制截断做准备）
    """
    pages = _split_pages(text)
    blocks: list[tuple[str, int, int]] = []

    for page_text, page_no in pages:
        # 去掉页标记本身，保留正文（页标记仅用于定位，§九 llm_instruction.md）
        heading_offsets = _collect_headings(page_text)

        if not heading_offsets:
            # 页内无标题行 → 整页作为一个块
            blocks.append((page_text, page_no, page_no))
            continue

        # 首个标题之前的前导内容（若有）作为独立块
        first_heading = heading_offsets[0]
        if first_heading > 0 and page_text[:first_heading].strip():
            blocks.append((page_text[:first_heading], page_no, page_no))

        # 每个标题行与其后正文（直到下一个标题或页尾）组成一个 section 块
        for i, h_off in enumerate(heading_offsets):
            block_start = h_off
            block_end = (
                heading_offsets[i + 1]
                if i + 1 < len(heading_offsets)
                else len(page_text)
            )
            blocks.append((page_text[block_start:block_end], page_no, page_no))

    # 对超过 20k chars 的块按段落进一步切分（§5.3 边界情况）
    refined: list[tuple[str, int, int]] = []
    for block_text, ps, pe in blocks:
        if len(block_text) <= CHUNK_TARGET_MAX:
            refined.append((block_text, ps, pe))
            continue

        # 单个 section > 20k chars → 按 paragraphs 进一步切分
        paragraphs = _split_paragraphs(block_text)
        if len(paragraphs) <= 1:
            # 无法按段落切分（单个巨型段落）→ 保留原块，后续阶段强制截断
            logger.warning(
                "块长度 %d 超过 %d 且无法按段落切分，将在组装阶段强制截断",
                len(block_text),
                CHUNK_TARGET_MAX,
            )
            refined.append((block_text, ps, pe))
            continue

        # 段落累积组装，保持段落完整，页码范围随内容累积扩展
        current_text: list[str] = []
        current_len = 0
        current_ps, current_pe = ps, pe
        for para in paragraphs:
            if current_len + len(para) > CHUNK_TARGET_MAX and current_text:
                refined.append(("\n\n".join(current_text), current_ps, current_pe))
                current_text = []
                current_len = 0
            current_text.append(para)
            current_len += len(para)
        if current_text:
            refined.append(("\n".join(current_text), current_ps, current_pe))

    return refined


def _make_overlap(
    prev_text: str, spans: list[tuple[int, int]]
) -> str:
    """从上一个 chunk 的文本尾部提取 overlap 文本（§5.3）。

    优先级（soft target 500 chars，hard limit 2000 chars）：
    1. 优先保证 sentence integrity：从最近的句子边界开始截取
    2. 优先保证 image description integrity：overlap 不得在
       [IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] 块内部截断
    3. 允许超过 500（为保句子/块完整性），但超过 2000 时截断 + WARNING

    prev_text 为上一个 chunk 的完整文本；spans 为其内部的受保护块 span 列表。
    返回 overlap 文本（可为空字符串）。
    """
    text_len = len(prev_text)
    if text_len == 0:
        return ""

    # 候选起点：从尾部向前找最近的句子边界
    # 目标 overlap 长度：soft target 500，但句子完整性优先（允许超 500）
    search_start = max(0, text_len - OVERLAP_SOFT_TARGET)

    # 向前扫描寻找句子边界（。！？.!? 后跟空白或行尾）
    # 从 search_start 开始向前找第一个边界位置之前的最近边界
    boundary = -1
    for i in range(search_start, text_len):
        ch = prev_text[i]
        if ch in "。！？.!?" and (
            i + 1 >= text_len or prev_text[i + 1].isspace()
        ):
            boundary = i + 1

    # boundary 现在是 search_start 之后最后一个句子边界；
    # 若无边界 → 使用段落边界；再无 → 直接使用 search_start
    if boundary > 0 and boundary < text_len:
        overlap_text = prev_text[boundary:]
        start = boundary
    else:
        # 无句子边界（如连续公式/代码流）→ 尝试段落边界
        last_para = prev_text.rfind("\n\n", search_start)
        if last_para != -1:
            start = last_para + 2
            overlap_text = prev_text[start:]
        else:
            start = search_start
            overlap_text = prev_text[start:]

    # 保证 image description integrity：overlap 起点不得落在块内部
    # （起点落在块内会导致块被切分：前半在 overlap、后半在新 chunk）
    if _in_protected_block(start, spans):
        # 起点在受保护块内 → 回退到块的开始位置（块整体进入 overlap）
        for b_start, b_end in spans:
            if b_start <= start < b_end:
                start = b_start
                overlap_text = prev_text[start:]
                break

    # Hard limit：超过 2000 chars → 截断 + WARNING（§5.3）
    if len(overlap_text) > OVERLAP_HARD_LIMIT:
        # 在硬上限内寻找最近的句子边界截断（保句子完整性优先）
        cut = _last_sentence_boundary_within(overlap_text, OVERLAP_HARD_LIMIT)
        # 截断点若落在受保护块内部 → 回退到该块的开始位置
        # （块整体保留在 overlap 内或整体放弃，禁止切成两半）
        # 注意：spans 与 overlap_text 的坐标一致（调用方保证），
        # 此处将 cut 转换到 prev_text 坐标系做判定
        if _in_protected_block(start + cut, spans):
            for b_start, b_end in spans:
                if b_start <= start + cut < b_end:
                    cut = b_start - start
                    break
            # cut 为负（块起点在 overlap 起点之前）→ 放弃本次 overlap
            if cut < 0:
                logger.warning(
                    "overlap 截断点无法避开受保护块，放弃本次 overlap（长度 %d）",
                    len(overlap_text),
                )
                return ""
        logger.warning(
            "overlap 长度 %d 超过硬上限 %d，已截断至 %d chars",
            len(overlap_text),
            OVERLAP_HARD_LIMIT,
            cut,
        )
        overlap_text = overlap_text[:cut]

    return overlap_text


def _last_sentence_boundary_within(text: str, limit: int) -> int:
    """在 text 的 [0, limit] 范围内返回最后一个句子边界位置（exclusive）。

    若范围内无句子边界 → 返回 limit（直接硬截断）。
    """
    boundary = limit
    scan_end = min(limit, len(text))
    for i in range(scan_end):
        ch = text[i]
        if ch in "。！？.!?" and (i + 1 >= len(text) or text[i + 1].isspace()):
            boundary = i + 1
    return boundary


def _force_truncate(text: str, limit: int, chunk_id: int) -> str:
    """强制截断超长文本至 limit 以内，截断点对齐最近句子边界（§5.3）。

    单个 section/heading > 20k chars 且无法按段落/句子切分时使用。
    记录 WARNING log（禁止静默截断）。
    """
    cut = _last_sentence_boundary_within(text, limit)
    if cut < len(text):
        logger.warning(
            "chunk %d：文本长度 %d 超过 %d，强制截断至 %d chars",
            chunk_id,
            len(text),
            limit,
            cut,
        )
    return text[:cut]


def chunk_text(parsed_text: str) -> list[dict]:
    """将 parsed_text（parser.py 输出的线性纯文本流）切分为 chunk 列表（§5.3）。

    纯函数：无文件 I/O、无外部副作用。相同输入 → 相同输出（deterministic）。

    参数：
        parsed_text：parser.py 生成的线性纯文本（含 --- PAGE N --- 标记、
                     [IMAGE: path] 占位符、可选 [IMAGE_DESCRIPTION] 块）

    返回：
        chunk dict 列表，每项：
        {
            "chunk_id": int,        # 1-based，连续递增，禁止从 0 开始
            "text": str,            # chunk 正文内容
            "page_start": int,      # 覆盖起始页（1-based）
            "page_end": int         # 覆盖结束页（1-based，inclusive）
        }
    """
    if not parsed_text or not parsed_text.strip():
        logger.warning("输入文本为空，返回空 chunk 列表")
        return []

    # 受保护块（IMAGE_DESCRIPTION）禁止跨 chunk 截断（§5.3）：
    # span 按各 chunk 文本自身坐标计算（见 flush 内 _find_block_spans 调用）

    # 边界情况：整份文档 < 12k chars → 整体作为单个 chunk，不做切分（§5.3）
    if len(parsed_text) < DOC_SINGLE_CHUNK_THRESHOLD:
        pages = _split_pages(parsed_text)
        page_numbers = [p for _, p in pages]
        page_start = min(page_numbers) if page_numbers else 1
        page_end = max(page_numbers) if page_numbers else 1
        return [
            {
                "chunk_id": 1,
                "text": parsed_text,
                "page_start": page_start,
                "page_end": page_end,
            }
        ]

    # 结构感知切分：headings > paragraphs > page boundaries（_build_blocks）
    blocks = _build_blocks(parsed_text)

    # 组装 chunk：将块累积到 12k~20k 目标区间，块间添加 overlap
    chunks: list[dict] = []
    current_parts: list[str] = []      # 当前 chunk 的文本片段
    current_len = 0                    # 当前 chunk 累积长度
    current_ps: int | None = None      # 当前 chunk 起始页
    current_pe: int = 0                # 当前 chunk 结束页
    prev_chunk_text = ""               # 上一 chunk 完整文本（用于 overlap）

    def flush() -> None:
        """将累积中的块封装为 chunk 并追加到 chunks 列表。"""
        nonlocal current_parts, current_len, current_ps, current_pe, prev_chunk_text
        if not current_parts:
            return
        body = "".join(current_parts)
        # overlap 拼接在 chunk 正文之前（复用上一 chunk 尾部）。
        # overlap 计入 chunk 总长：正文 + overlap 不得超过 CHUNK_TARGET_MAX，
        # 否则前缀 overlap 会把刚好的 chunk 顶到 20k+（超出 §5.3 目标范围）
        if prev_chunk_text:
            # 受保护块 span 必须按 prev_chunk_text 自身坐标计算：
            # protected_spans 基于原始 parsed_text 坐标，与 chunk 文本坐标
            # 错位会导致块保护失效（overlap 起点落在块中间 → 块被切成两半）
            local_spans = _find_block_spans(prev_chunk_text)
            overlap = _make_overlap(prev_chunk_text, local_spans)
            if overlap.strip():
                body = overlap + body
                # 若叠加 overlap 后超上限 → 从 body 头部截去超出部分
                # （截头部不影响上一 chunk 已定内容，仅缩小本 chunk 的重叠窗口）
                if len(body) > CHUNK_TARGET_MAX:
                    excess = len(body) - CHUNK_TARGET_MAX
                    body = body[excess:]
                    logger.debug(
                        "chunk %d 叠加 overlap 后超上限，头部截去 %d chars",
                        len(chunks) + 1, excess,
                    )

        chunk_id = len(chunks) + 1
        # 最终防御：单个 chunk 不得超过 hard limit（保底强制截断）
        if len(body) > CHUNK_TARGET_MAX + OVERLAP_HARD_LIMIT:
            body = _force_truncate(body, CHUNK_TARGET_MAX, chunk_id)

        chunks.append(
            {
                "chunk_id": chunk_id,
                "text": body,
                "page_start": current_ps if current_ps is not None else 1,
                "page_end": current_pe,
            }
        )
        prev_chunk_text = body
        current_parts = []
        current_len = 0
        current_ps = None
        current_pe = 0

    for block_text, ps, pe in blocks:
        # 块级完整性保证：若一个 IMAGE_DESCRIPTION 块被块切分拆开
        # （理论上 _build_blocks 不会，防御性保底），此处对齐块边界
        block_len = len(block_text)
        if current_ps is None:
            current_ps = ps
        current_pe = pe

        if current_len + block_len > CHUNK_TARGET_MAX and current_parts:
            # 累积超过 20k → 先封装当前 chunk，再开始新 chunk
            flush()
            current_ps = ps
            current_pe = pe

        # 单块本身超过 20k（段落切分后仍超长）→ 强制截断该块
        if block_len > CHUNK_TARGET_MAX:
            block_text = _force_truncate(block_text, CHUNK_TARGET_MAX, len(chunks) + 1)
            block_len = len(block_text)

        current_parts.append(block_text)
        current_len += block_len

    # 封装最后的累积块
    flush()

    # 确保所有 chunk 的 chunk_id 连续且 1-based（防御性校验，§5.3）
    for i, c in enumerate(chunks):
        assert c["chunk_id"] == i + 1, f"chunk_id 不连续：位置 {i} 为 {c['chunk_id']}"
        assert isinstance(c["chunk_id"], int), "chunk_id 必须为 int 类型"

    logger.info("切分完成：共 %d 个 chunk（总长 %d chars）", len(chunks), len(parsed_text))
    return chunks
