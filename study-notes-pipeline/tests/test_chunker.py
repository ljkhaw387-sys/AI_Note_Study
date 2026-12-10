# -*- coding: utf-8 -*-
"""test_chunker.py — chunker.py 结构感知分块测试（§13）。

覆盖用例：
1. chunk 大小在 12k~20k chars 范围内（正常大文档）
2. 文档 < 12k chars 时整体作为单个 chunk
3. overlap 不超过 2000 chars hard limit
4. sentence integrity 不被截断（句子末尾符完整）
5. [IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] 块不被截断跨 chunk
6. chunk_id 从 1 开始，连续递增，类型为 int
7. 每个 chunk 包含 page_start 和 page_end 字段，且均为 1-based

所有测试数据为代码内构造的合成文本（无网络 / LLM / GPU 依赖）。
"""
from chunker import chunk_text

# 长句模板：单句 codepoint 长度 > 100，保证切分时句子边界明显
_SENTENCE = (
    "The transport layer provides logical communication between application "
    "processes running on different hosts and this is a fairly long sentence "
    "designed to occupy meaningful space within a chunk boundary test setup. "
)

# 句子结尾符集合（中英文混合，§5.3）
_ENDINGS = "。！？.!?"


def _page_text(n_sentences: int) -> str:
    """构造一页的正文：n_sentences 个以句号结尾的句子。"""
    return _SENTENCE * n_sentences


def _build_parsed_text(pages: list[str]) -> str:
    """将多页正文包装为 parsed_text.txt 格式（--- PAGE N --- 标记）。"""
    parts = []
    for i, body in enumerate(pages, start=1):
        parts.append(f"--- PAGE {i} ---")
        parts.append("")
        parts.append(body)
        parts.append("")
    return "\n".join(parts)


# ---------- 用例 6 / 7：chunk_id 与 page 元数据（小文档基础校验） ----------

def test_chunk_ids_start_at_one_and_consecutive():
    """chunk_id 从 1 开始，连续递增，类型为 int。"""
    parsed = _build_parsed_text([_page_text(20)])
    chunks = chunk_text(parsed)
    assert len(chunks) >= 1
    for expected_id, chunk in enumerate(chunks, start=1):
        assert chunk["chunk_id"] == expected_id
        assert isinstance(chunk["chunk_id"], int)
        assert not isinstance(chunk["chunk_id"], bool)


def test_chunks_have_page_metadata_one_based():
    """每个 chunk 含 page_start / page_end，均为 1-based int。"""
    # 3 页文档，每页 30 句（约 15k+ chars → 可能 1~2 个 chunk）
    parsed = _build_parsed_text([_page_text(30), _page_text(30), _page_text(30)])
    chunks = chunk_text(parsed)
    for chunk in chunks:
        assert "page_start" in chunk and "page_end" in chunk
        assert isinstance(chunk["page_start"], int) and chunk["page_start"] >= 1
        assert isinstance(chunk["page_end"], int) and chunk["page_end"] >= 1
        assert chunk["page_start"] <= chunk["page_end"]
        assert chunk["page_start"] <= 3 and chunk["page_end"] <= 3
    # 覆盖连续性：所有 chunk 的页范围合并后应覆盖全部页面
    covered = set()
    for c in chunks:
        covered.update(range(c["page_start"], c["page_end"] + 1))
    assert covered == {1, 2, 3}


# ---------- 用例 2：小文档单 chunk ----------

def test_small_document_single_chunk():
    """文档 < 12k chars 时整体作为单个 chunk，不做切分。"""
    parsed = _build_parsed_text([_page_text(3)])
    assert len(parsed) < 12_000
    chunks = chunk_text(parsed)
    assert len(chunks) == 1
    assert chunks[0]["chunk_id"] == 1
    assert chunks[0]["page_start"] == 1 and chunks[0]["page_end"] == 1


# ---------- 用例 1：大文档 chunk 大小范围 ----------

def test_chunk_sizes_within_target_range():
    """正常大文档：chunk 大小在 12k~20k chars 范围内（末尾 chunk 除外）。"""
    # 构造约 60k chars 文档（4 页 x 100 句/页，每句约 150 chars）
    parsed = _build_parsed_text([_page_text(100)] * 4)
    assert len(parsed) > 40_000
    chunks = chunk_text(parsed)
    assert len(chunks) >= 3
    # 中间 chunk 必须落在 12k~20k 区间；首末 chunk 允许略小/略大（边界效应）
    for chunk in chunks[1:-1]:
        assert 12_000 <= len(chunk["text"]) <= 20_000, (
            f"中间 chunk 大小 {len(chunk['text'])} 超出 12k~20k 范围"
        )
    # 所有 chunk 至少不应超过 20k + overlap hard limit 的合理上界
    for chunk in chunks:
        assert len(chunk["text"]) <= 22_000  # 20k + 2000 overlap 容差


# ---------- 用例 3：overlap 硬限制 ----------

def test_overlap_within_hard_limit():
    """相邻 chunk 的 overlap 不超过 2000 chars hard limit。

    overlap 通过相邻 chunk 文本的前后缀匹配长度估计（无显式 overlap 字段时）。
    """
    parsed = _build_parsed_text([_page_text(100)] * 4)
    chunks = chunk_text(parsed)
    if len(chunks) < 2:
        # 文档不足触发切分时跳过（前面用例已覆盖单 chunk 场景）
        return
    for prev, cur in zip(chunks, chunks[1:]):
        # 估算 overlap：取 prev 尾部与 cur 头部的最长公共子串（限制搜索窗口 2200）
        prev_tail = prev["text"][-2200:]
        cur_head = cur["text"][:2200]
        # 逐窗口滑动：找 cur 开头与 prev 尾部的最大重叠
        max_overlap = 0
        for size in range(min(len(prev_tail), len(cur_head)), 0, -1):
            if cur_head.startswith(prev_tail[-size:]):
                max_overlap = size
                break
        assert max_overlap <= 2000, (
            f"chunk {prev['chunk_id']}→{cur['chunk_id']} overlap {max_overlap} "
            f"超过 2000 hard limit"
        )


# ---------- 用例 4：句子完整性 ----------

def test_sentence_integrity_preserved():
    """chunk 边界不截断句子：每个 chunk 文本以句子结尾符收尾（PAGE 标记除外）。"""
    parsed = _build_parsed_text([_page_text(100)] * 4)
    chunks = chunk_text(parsed)
    for chunk in chunks:
        text = chunk["text"].rstrip()
        # 以句子结尾符或 PAGE 标记收尾均视为完整边界
        assert text[-1] in _ENDINGS or text.endswith("---") or text == "", (
            f"chunk {chunk['chunk_id']} 末尾非句子边界: ...{text[-30:]!r}"
        )


# ---------- 用例 5：IMAGE_DESCRIPTION 块原子性 ----------

def test_image_description_block_not_split():
    """[IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] 块不跨 chunk 截断。

    构造一个 > 2000 chars 的描述块，确保若 chunk 边界落在块内，
    整块必须归属同一 chunk。
    """
    # 长描述块：内容约 2500 chars（单个"句子"但被标签包裹 → 必须整体保留）
    long_desc = "word " * 500  # 2500 chars
    desc_block = f"[IMAGE_DESCRIPTION]\n{long_desc}\n[/IMAGE_DESCRIPTION]"
    # 前后各放置足量正文使总长 > 24k chars（跨越 chunk 边界）
    pages = [_page_text(80), _page_text(80)]
    parsed = _build_parsed_text(pages)
    # 在文档中段插入描述块（模拟图片占位符旁的 Vision 描述）
    mid = len(parsed) // 2
    # 插入位置对齐到行首，避免破坏格式
    insert_at = parsed.find("\n", mid) + 1
    parsed = parsed[:insert_at] + desc_block + "\n" + parsed[insert_at:]
    assert len(parsed) > 24_000

    chunks = chunk_text(parsed)
    assert len(chunks) >= 2
    for chunk in chunks:
        text = chunk["text"]
        opens = text.count("[IMAGE_DESCRIPTION]")
        closes = text.count("[/IMAGE_DESCRIPTION]")
        # 开标签与闭标签数量必须相等（块不跨 chunk 截断的直接证据）
        assert opens == closes, (
            f"chunk {chunk['chunk_id']} 内 IMAGE_DESCRIPTION 标签不配对 "
            f"(open={opens}, close={closes})"
        )
    # 整个文档层面：包含完整描述块的 chunk 应恰好存在一个
    containing = [c for c in chunks if "[IMAGE_DESCRIPTION]" in c["text"]]
    assert len(containing) == 1
    assert long_desc.strip() in containing[0]["text"]
