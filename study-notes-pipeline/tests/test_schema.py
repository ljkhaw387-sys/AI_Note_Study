# -*- coding: utf-8 -*-
"""test_schema.py — schemas.py 的 Pydantic v2 校验测试（§13）。

覆盖用例：
1. 合法 data.json 通过 DataSchema 校验
2. 缺失字段抛出 ValidationError
3. formulas 含 $$ 分隔符时被拒绝
4. section_index 非 0-based 时被拒绝
5. total_sections 与实际 sections 数量不符时被拒绝
6. page_range 非 1-based 时被拒绝（如 [0, 3]）
7. page_range start > end 时被拒绝
8. normalize_text() 幂等性：重复调用结果不变

不依赖网络 / LLM / GPU。
"""
import pytest
from pydantic import ValidationError

from schemas import (
    DataSchema,
    SectionSchema,
    normalize_text,
)


def _make_section(section_index: int = 0, **overrides) -> dict:
    """构造一个合法的 SectionSchema 形状 dict（字段可被 overrides 覆盖）。"""
    base = {
        "section_index": section_index,
        "heading": "sample heading",
        "raw_heading": "Sample Heading",
        "summary": "本节介绍传输层的基本概念。",
        "bullets": ["要点一", "要点二"],
        "examples": ["示例一"],
        "formulas": ["E = mc^2"],
        "images": [],
        "code_blocks": [],
        "source_chunks": [1],
        "page_range": [1, 2],
    }
    base.update(overrides)
    return base


def _make_data(sections: list[dict], **overrides) -> dict:
    """构造一个合法的 DataSchema 形状 dict。"""
    base = {
        "title": "测试文档",
        "source_file": "input/source.pdf",
        "generated_at": "2024-01-15T14:23:01Z",
        "total_sections": len(sections),
        "sections": sections,
    }
    base.update(overrides)
    return base


# ---------- 用例 1：合法数据通过校验 ----------

def test_valid_data_passes():
    """合法 data.json 通过 DataSchema Pydantic 校验。"""
    data = _make_data([_make_section(0), _make_section(1, page_range=[3, 5])])
    parsed = DataSchema.model_validate(data)
    assert parsed.total_sections == 2
    assert parsed.sections[1].section_index == 1
    assert parsed.sections[1].page_range == [3, 5]


# ---------- 用例 2：缺失字段 ----------

@pytest.mark.parametrize("missing", [
    "summary",
    "bullets",
    "raw_heading",
    "source_chunks",
    "page_range",
])
def test_missing_field_raises(missing):
    """缺失任一必需字段时抛出 ValidationError。"""
    section = _make_section(0)
    del section[missing]
    with pytest.raises(ValidationError):
        SectionSchema.model_validate(section)


def test_missing_top_field_raises():
    """缺失顶层字段（如 generated_at）时抛出 ValidationError。"""
    data = _make_data([_make_section(0)])
    del data["generated_at"]
    with pytest.raises(ValidationError):
        DataSchema.model_validate(data)


# ---------- 用例 3：formulas 禁止分隔符 ----------

@pytest.mark.parametrize("bad_formula", [
    "$$E = mc^2$$",
    "\\[E = mc^2\\]",
])
def test_formula_delimiters_rejected(bad_formula):
    """formulas 含 $$ / \\[ \\] 分隔符时被拒绝。"""
    section = _make_section(0, formulas=[bad_formula])
    with pytest.raises(ValidationError, match="forbidden delimiter"):
        SectionSchema.model_validate(section)


# ---------- 用例 4：section_index 非 0-based ----------

def test_section_index_not_zero_based_rejected():
    """section_index 从非 0 开始（如 1）时，DataSchema 一致性校验拒绝。"""
    data = _make_data([_make_section(1)])  # 位置 0 的 section_index=1 → 不连续
    with pytest.raises(ValidationError, match="not consecutive"):
        DataSchema.model_validate(data)


def test_section_index_negative_rejected():
    """section_index 为负数时被字段级 validator 拒绝。"""
    with pytest.raises(ValidationError):
        SectionSchema.model_validate(_make_section(-1))


# ---------- 用例 5：total_sections 不一致 ----------

def test_total_sections_mismatch_rejected():
    """total_sections 与实际 sections 数量不符时被拒绝。"""
    data = _make_data([_make_section(0), _make_section(1)], total_sections=5)
    with pytest.raises(ValidationError, match="does not match"):
        DataSchema.model_validate(data)


# ---------- 用例 6 / 7：page_range 校验 ----------

def test_page_range_not_one_based_rejected():
    """page_range 非 1-based（如 [0, 3]）时被拒绝。"""
    with pytest.raises(ValidationError, match="1-based"):
        SectionSchema.model_validate(_make_section(0, page_range=[0, 3]))


def test_page_range_start_greater_than_end_rejected():
    """page_range start > end 时被拒绝。"""
    with pytest.raises(ValidationError, match="must not be greater"):
        SectionSchema.model_validate(_make_section(0, page_range=[5, 3]))


def test_page_range_wrong_length_rejected():
    """page_range 不是两个元素时被拒绝。"""
    with pytest.raises(ValidationError, match="two elements"):
        SectionSchema.model_validate(_make_section(0, page_range=[1, 2, 3]))


# ---------- 用例 8：normalize_text 幂等性 ----------

def test_normalize_text_idempotent():
    """normalize_text 对已 normalized 字符串重复调用结果不变。"""
    samples = [
        " TCP  Overview! ",
        "深度学习与神经网络",
        "Hello,   World?!?  ",
        "already normalized text",
        "MiXeD CaSe ---With--- Punctuation...",
    ]
    for s in samples:
        once = normalize_text(s)
        twice = normalize_text(once)
        assert once == twice, f"幂等性失败: {s!r} → {once!r} → {twice!r}"


def test_normalize_text_basic():
    """normalize_text 基本行为：lowercase、合并空白、去标点。"""
    assert normalize_text(" TCP Overview ") == "tcp overview"
    assert normalize_text("Hello,   World!") == "hello world"


# ---------- 用例 9：CodeBlockItem.unverified 默认值 ----------

def test_code_block_unverified_defaults_false():
    """code_blocks 无 unverified 字段 → 校验通过且默认 False（向后兼容旧
    data.json，此前该 extra 字段被 pydantic 静默丢弃）；显式 True 保留。
    pydantic smart 模式会把 "yes"/"true" 等布尔风格字符串强制转换为
    True，故此处断言强制转换语义而非拒绝。"""
    section = _make_section(
        0,
        code_blocks=[{"language": "python", "code": "print(1)"}],
    )
    parsed = DataSchema.model_validate(_make_data([section]))
    assert parsed.sections[0].code_blocks[0].unverified is False

    section_flagged = _make_section(
        0,
        code_blocks=[{"language": "python", "code": "print(1)", "unverified": True}],
    )
    parsed = DataSchema.model_validate(_make_data([section_flagged]))
    assert parsed.sections[0].code_blocks[0].unverified is True

    section_coerced = _make_section(
        0,
        code_blocks=[{"language": "python", "code": "print(1)", "unverified": "yes"}],
    )
    parsed = DataSchema.model_validate(_make_data([section_coerced]))
    assert parsed.sections[0].code_blocks[0].unverified is True  # smart 强制转换
