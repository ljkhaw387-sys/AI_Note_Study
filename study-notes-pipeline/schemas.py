"""schemas.py — Pydantic v2 Schema 定义（§5.5）

本模块定义全系统统一的数据校验 Schema 与文本标准化函数：
- normalize_text()：全系统统一的文本标准化函数（parser.py 与 merger.py 共用，
  禁止各模块自行重复定义，见 §5.1 / §5.5 / §十五）
- ImageItem / CodeBlockItem：图片与代码块的最小数据单元
- BaseSectionFields：ChunkSectionSchema 与 SectionSchema 的共用字段与 validator（DRY 基类）
- SectionSchema：最终 data.json 中单个 section 的完整结构（含 merger.py 后处理生成的字段）
- DataSchema：data.json 顶层结构，校验 section_index 连续性与 total_sections 一致性
- ChunkSectionSchema：LLM 单 chunk 输出中的 section 结构（不含 merger.py 生成的字段）
- ChunkOutputSchema：LLM 单 chunk 输出的顶层结构（chunk_id + sections）

设计要点：
- Pydantic v2 语法（field_validator / model_validator）
- 所有 LLM 输出必须经过本模块的 Schema 校验（§5.5）
- ChunkSectionSchema 不含 section_index / source_chunks / page_range，
  这三个字段由 merger.py 在后处理时生成（§5.5 架构说明）
"""

from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, field_validator, model_validator


def normalize_text(text: str) -> str:
    """全系统统一的文本标准化函数（parser.py 和 merger.py 共用）。

    幂等：对已 normalized 的字符串重复调用结果不变。
    用途：
    - parser.py：header/footer 重复文本检测（§5.1，相邻页同区域 normalized text 对比）
    - merger.py：对 LLM 输出的 raw_heading 生成 normalized heading（§5.6 步骤 1）

    标准化步骤：
    1. lowercase + 去除首尾空白
    2. 合并所有连续空白字符为单个空格
    3. 去除所有标点符号（保留 \\w 与空白）
    """
    s = text.lower().strip()
    s = re.sub(r'\s+', ' ', s)
    s = re.sub(r'[^\w\s]', '', s)
    return s


class ImageItem(BaseModel):
    """图片条目（§5.7 data.json 中 sections[].images 的元素结构）。

    path：canonical 图片路径（如 output/images/page_001_img_01.png）
    description：可选 Vision 语义描述，默认空字符串（无 Vision 时为空）
    """

    path: str
    description: str = ""


class CodeBlockItem(BaseModel):
    """代码块条目（§5.7 data.json 中 sections[].code_blocks 的元素结构）。

    language：编程语言标识（如 "python"），前端 Prism.js 渲染时使用
    code：代码原文（纯文本，不经任何转义处理）
    """

    language: str
    code: str


class BaseSectionFields(BaseModel):
    """ChunkSectionSchema 与 SectionSchema 的共用字段和 validator（DRY 基类）。

    包含 LLM 输出的全部内容字段及规模约束：
    - bullets 最多 8 条
    - examples 最多 3 条
    - formulas 最多 5 条，且必须为纯 LaTeX（禁止 $$、\\[、\\] 分隔符）
    """

    summary: str
    bullets: list[str]
    examples: list[str]
    formulas: list[str]
    images: list[ImageItem]
    code_blocks: list[CodeBlockItem]

    @field_validator("bullets")
    @classmethod
    def bullets_max_8(cls, v: list[str]) -> list[str]:
        """校验 bullets 最多 8 条（§5.5 / §5.6 输出规模限制）。"""
        if len(v) > 8:
            raise ValueError("bullets 最多 8 条")
        return v

    @field_validator("examples")
    @classmethod
    def examples_max_3(cls, v: list[str]) -> list[str]:
        """校验 examples 最多 3 条（§5.5 / §5.6 输出规模限制）。"""
        if len(v) > 3:
            raise ValueError("examples 最多 3 条")
        return v

    @field_validator("formulas")
    @classmethod
    def formulas_validate(cls, v: list[str]) -> list[str]:
        """校验 formulas：最多 5 条，且必须为纯 LaTeX。

        禁止含 $$、\\[、\\] 分隔符（前端 KaTeX 渲染时由前端自行包装 $$
        分隔符，存储层必须保持纯 LaTeX，见 §八 KaTeX 规范）。
        """
        if len(v) > 5:
            raise ValueError("formulas 最多 5 条")
        for f in v:
            if "$$" in f or r"\[" in f or r"\]" in f:
                raise ValueError(f"formula 含禁止分隔符: {f!r}")
        return v


class SectionSchema(BaseSectionFields):
    """最终 data.json 中单个 section 的完整结构（§5.5 / §5.7）。

    继承 BaseSectionFields 的 summary / bullets / examples / formulas /
    images / code_blocks 六个内容字段及其全部 validator。
    本类额外包含 merger.py 后处理生成的字段：
    - section_index：0-based 连续编号（与 search_index value 的索引一致）
    - heading：normalized 标题（lowercase、去标点、合并空格，由 merger.py 生成）
    - raw_heading：原始标题文本（来自 LLM 输出，保留原始大小写和标点）
    - source_chunks：来源 chunk_id 列表（1-based，与 checkpoint 对应）
    - page_range：[start_page, end_page]，1-based，inclusive（由 merger.py 生成）
    """

    section_index: int
    heading: str          # normalized：lowercase，去标点，合并空格（由 merger.py 生成）
    raw_heading: str      # 原始标题文本（来自 LLM 输出）
    # summary, bullets, examples, formulas, images, code_blocks 继承自 BaseSectionFields
    source_chunks: list[int]   # 来源 chunk_id 列表（1-based）
    page_range: list[int]      # [start_page, end_page]，1-based，inclusive（由 merger.py 生成）

    @field_validator("section_index")
    @classmethod
    def section_index_non_negative(cls, v: int) -> int:
        """校验 section_index 必须 >= 0（0-based，DataSchema 进一步校验连续性）。"""
        if v < 0:
            raise ValueError("section_index 必须 >= 0")
        return v

    @field_validator("page_range")
    @classmethod
    def page_range_valid(cls, v: list[int]) -> list[int]:
        """校验 page_range：必须为 [start, end] 两个元素，1-based，start <= end。"""
        if len(v) != 2:
            raise ValueError("page_range 必须为 [start, end] 两个元素")
        if v[0] < 1:
            raise ValueError("page_range 必须 1-based（最小值为 1）")
        if v[0] > v[1]:
            raise ValueError("page_range[0]（start）不得大于 page_range[1]（end）")
        return v


class DataSchema(BaseModel):
    """data.json 顶层结构（§5.5 / §5.7）。

    model_validator 校验整体一致性：
    - section_index 必须从 0 开始连续（与 search_index value 列表索引一致）
    - total_sections 必须与 sections 实际数量一致
    """

    title: str
    source_file: str
    generated_at: str     # ISO8601 UTC，格式 YYYY-MM-DDTHH:MM:SSZ
    total_sections: int
    sections: list[SectionSchema]

    @model_validator(mode="after")
    def validate_consistency(self) -> DataSchema:
        """校验整体一致性：section_index 0-based 连续 + total_sections 数量一致。"""
        # section_index 必须 0-based 连续
        for i, s in enumerate(self.sections):
            if s.section_index != i:
                raise ValueError(
                    f"section_index 不连续：位置 {i} 的 section_index={s.section_index}"
                )
        # total_sections 必须与实际数量一致
        if self.total_sections != len(self.sections):
            raise ValueError(
                f"total_sections ({self.total_sections}) 与实际 "
                f"sections 数量 ({len(self.sections)}) 不符"
            )
        return self


class ChunkSectionSchema(BaseSectionFields):
    """LLM 单 chunk 输出中的 section。

    不含 section_index / source_chunks / page_range：
    - section_index：由 merger.py 按输出顺序从 0 开始分配，与 source_chunks 的 chunk_id 无关
    - source_chunks：由 merger.py 记录该 section 来自哪些 chunk_id（1-based）
    - page_range：由 merger.py 从来源 chunk 的 page_start/page_end 元数据中计算
    heading 字段：LLM 只输出 raw_heading，merger.py 调用 normalize_text() 生成 heading。
    """

    raw_heading: str      # LLM 输出原始标题，merger.py 后处理生成 normalized heading


class ChunkOutputSchema(BaseModel):
    """LLM 单 chunk 输出的顶层结构（每个 chunk 一次调用的输出格式，§5.6）。

    chunk_id：1-based，与 chunker.py 生成的 chunk_id 一致（禁止从 0 开始，§5.3）
    sections：该 chunk 内 LLM 提取出的 section 列表（可为空列表）
    """

    chunk_id: int         # 1-based，与 chunker.py 生成的 chunk_id 一致
    sections: list[ChunkSectionSchema]
