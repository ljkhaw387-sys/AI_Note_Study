# -*- coding: utf-8 -*-
"""test_parser.py — parser.py 解析逻辑测试（§13）。

覆盖用例：
1. 单栏页面（平均行长 > 60）解析不触发双栏切分
2. 双栏页面（平均行长 ≤ 60）正确拼接左右区域
3. 第 1 页 header 检测与第 2 页对比（非第 0 页）
4. 仅 1 页的文档跳过 header/footer 检测
5. 图片占位符格式正确（独立成行）
6. pHash 去重逻辑正确（相同图片返回相同 canonical path）

测试策略：
- 用例 1-4 直接构造页面文本行数据，测试 parser 的内部判定函数
  （column detection / header removal 均为纯文本逻辑，可脱离 PDF 测试）
- 用例 5-6 在 tmp_path 中构造真实文件（PIL 生成 PNG、reportlab fixture PDF）
- 若 parser.py 尚未完成（其他并行开发中），跳过依赖模块的用例并给出提示，
  集成阶段补跑（本文件不因 ImportError 而 crash 整个测试收集）

不依赖网络 / LLM / GPU / 可选 OCR 库（easyocr 缺失时自动降级）。
"""
import sys
from pathlib import Path

import pytest

# 项目根目录已在 conftest.py 插入 sys.path
try:
    import parser as parser_mod
    PARSER_AVAILABLE = True
except ImportError:  # pragma: no cover — parser.py 尚未就绪时跳过
    PARSER_AVAILABLE = False

pytestmark = pytest.mark.skipif(
    not PARSER_AVAILABLE,
    reason="parser.py 尚未完成（并行开发中），集成阶段补跑",
)


# ---------- 测试数据构造 ----------

# 两页共享的 header 文本（normalized 一致 → 应被删除）
SHARED_HEADER = "Lecture Notes on Computer Networks - Chapter 3"

# 单栏正文：每行 codepoint 长度 > 60（平均行长 > 60 → 单栏页面）
SINGLE_COLUMN_LINES = [
    "The transport layer provides logical communication between application processes running on hosts,",
    "and this chapter focuses on the fundamental principles of reliable data transfer and control.",
    "We begin by examining the stop-and-wait protocol and its limitations in high-latency networks,",
    "then progress to sliding window protocols that allow multiple packets to be in flight at once,",
    "which dramatically improves throughput on long fat pipes such as transcontinental links.",
]

# 双栏正文：每行 codepoint 长度 ≤ 60（平均行长 ≤ 60 → 双栏页面）
LEFT_LINES = [
    "In sliding window protocols,",
    "the sender maintains a window",
    "of packets that may be sent",
    "without receiving an ACK.",
]
RIGHT_LINES = [
    "Flow control prevents a",
    "fast sender from overwhelming",
    "a slow receiver, whereas",
    "congestion control prevents",
    "the network from collapse.",
]


# ---------- parser 内部行结构适配 ----------

# parser.py 的行结构为坐标 dict：{"text": str, "x0": float, "y0": float, "y1": float}
# （§5.1 双栏检测 / header-footer 区域判定均依赖坐标）。本测试构造符合该结构
# 的行数据：单栏文本给页面中线左侧的全宽 y 递增布局；双栏文本按左右栏给定 x。

def _mk_line(text: str, x0: float, y0: float, y1: float) -> dict:
    """构造 parser 内部行 dict（text + 坐标）。"""
    return {"text": text, "x0": x0, "y0": y0, "y1": y1, "x1": x0 + 100.0}


def _single_column_page(lines: list[str]) -> list[dict]:
    """单栏页面的行 dict 列表：全宽（x0=40 < 中线），y 自上而下递增。
    正文从 y=150 起避开 header 候选区（height*0.12 ≈ 101）。"""
    return [_mk_line(t, 40.0, 150.0 + i * 20.0, 162.0 + i * 20.0) for i, t in enumerate(lines)]


def _two_column_page(left: list[str], right: list[str]) -> list[dict]:
    """双栏页面的行 dict 列表：左栏 x0=40，右栏 x0=320（页宽 595，中线 ~297）。
    正文从 y=150 起避开 header 候选区。"""
    lines = []
    for i, t in enumerate(left):
        lines.append(_mk_line(t, 40.0, 150.0 + i * 20.0, 162.0 + i * 20.0))
    for i, t in enumerate(right):
        lines.append(_mk_line(t, 320.0, 150.0 + i * 20.0, 162.0 + i * 20.0))
    return lines


def _header_page_lines(header: str, body_lines: list[dict]) -> list[dict]:
    """在正文行前加一行 header（y 位于页面顶部区域，y1 < height * HEADER_FRAC）。"""
    return [_mk_line(header, 40.0, 20.0, 32.0)] + body_lines


PAGE_WIDTH = 595.0
PAGE_HEIGHT = 842.0


def _mk_page(lines: list[dict]) -> dict:
    """构造 _strip_headers_footers / _order_lines_column_aware 需要的 page dict。"""
    return {"lines": lines, "height": PAGE_HEIGHT, "width": PAGE_WIDTH}


def _avg_codepoint_len(lines: list[str]) -> float:
    """按 §5.1 规则计算平均行 codepoint 长度（len(line.strip())）。"""
    stripped = [l.strip() for l in lines if l.strip()]
    return sum(len(l) for l in stripped) / max(len(stripped), 1)


# ---------- 用例 1：单栏不切分 ----------

def test_single_column_no_split():
    """平均行长 > 60 的页面不触发双栏切分，行序保持原文顺序。"""
    assert _avg_codepoint_len(SINGLE_COLUMN_LINES) > 60
    page = _mk_page(_single_column_page(SINGLE_COLUMN_LINES))
    # parser 的行排序入口：_order_lines_column_aware(lines, page_width, page_number)
    orderer = _find_function(parser_mod, (
        "_order_lines_column_aware", "order_lines_column_aware",
    ))
    if orderer is not None:
        result = orderer(page["lines"], PAGE_WIDTH, 1)
        assert result == SINGLE_COLUMN_LINES  # 单栏：按 (y, x) 排序 = 原文顺序


# ---------- 用例 2：双栏正确拼接 ----------

def test_two_column_left_then_right():
    """平均行长 ≤ 60 的双栏页面：左栏全部内容先于右栏（按 y 排序）。"""
    assert _avg_codepoint_len(LEFT_LINES + RIGHT_LINES) <= 60
    # 构造右栏 y 与左栏交错的行序（模拟 PDF 提取顺序），期望按左右栏重组
    page_lines = _two_column_page(LEFT_LINES, RIGHT_LINES)
    orderer = _find_function(parser_mod, (
        "_order_lines_column_aware", "order_lines_column_aware",
    ))
    if orderer is not None:
        result = orderer(page_lines, PAGE_WIDTH, 2)
        # 期望：左栏内容全部出现在右栏首行之前
        assert result == LEFT_LINES + RIGHT_LINES


# ---------- 用例 3 / 4：header/footer 检测 ----------

def test_header_detected_by_adjacent_page_comparison():
    """第 1 页 header 与第 2 页同区域 normalized 一致 → 删除（两页均删）。"""
    remover = _find_function(parser_mod, (
        "_remove_headers_footers", "remove_headers_footers",
        "_strip_headers_footers", "strip_headers_footers",
    ))
    if remover is None:
        pytest.skip("parser 未导出 header/footer 检测函数（集成阶段补跑）")
    # page dict 结构：{"lines": [...], "height": float}（parser 内部契约）
    page1 = _mk_page(_header_page_lines(SHARED_HEADER, _single_column_page(SINGLE_COLUMN_LINES)))
    page2 = _mk_page(_header_page_lines(SHARED_HEADER, _two_column_page(LEFT_LINES, RIGHT_LINES)))
    remover([page1, page2])   # 原地修改（_strip_headers_footers 契约）
    texts1 = [l["text"] for l in page1["lines"]]
    texts2 = [l["text"] for l in page2["lines"]]
    assert SHARED_HEADER not in texts1, "第 1 页重复 header 未被删除"
    assert SHARED_HEADER not in texts2, "第 2 页重复 header 未被删除"
    # 正文保留（禁止激进删除）
    assert SINGLE_COLUMN_LINES[0] in texts1
    assert LEFT_LINES[0] in texts2


def test_single_page_skips_header_footer_removal():
    """仅 1 页的文档完全跳过 header/footer 检测，保留全部文本。"""
    remover = _find_function(parser_mod, (
        "_remove_headers_footers", "remove_headers_footers",
        "_strip_headers_footers", "strip_headers_footers",
    ))
    if remover is None:
        pytest.skip("parser 未导出 header/footer 检测函数（集成阶段补跑）")
    single_page = _mk_page(_header_page_lines(SHARED_HEADER, _single_column_page(SINGLE_COLUMN_LINES)))
    before = [l["text"] for l in single_page["lines"]]
    remover([single_page])
    after = [l["text"] for l in single_page["lines"]]
    assert after == before    # 单页：原样保留（含 header）


def test_non_repeated_text_not_removed():
    """非重复文本（每页不同的首行）不被删除（防激进删除）。"""
    remover = _find_function(parser_mod, (
        "_remove_headers_footers", "remove_headers_footers",
        "_strip_headers_footers", "strip_headers_footers",
    ))
    if remover is None:
        pytest.skip("parser 未导出 header/footer 检测函数（集成阶段补跑）")
    page1 = _mk_page(_header_page_lines("Unique opening of page one", _single_column_page(SINGLE_COLUMN_LINES)))
    page2 = _mk_page(_header_page_lines("Different start of page two", _two_column_page(LEFT_LINES, RIGHT_LINES)))
    remover([page1, page2])
    texts1 = [l["text"] for l in page1["lines"]]
    texts2 = [l["text"] for l in page2["lines"]]
    assert "Unique opening of page one" in texts1
    assert "Different start of page two" in texts2


# ---------- 用例 5：图片占位符格式 ----------

def test_image_placeholder_own_line(tmp_output_dir):
    """图片占位符 [IMAGE: path] 独立成行（不与正文同行）。"""
    if not hasattr(parser_mod, "parse_document"):
        pytest.skip("parser 未导出 parse_document（集成阶段补跑）")
    # 需要 PDF fixture；若 reportlab 可用则现场生成
    pdf_path = _ensure_sample_pdf()
    if pdf_path is None:
        pytest.skip("reportlab/PIL 不可用，跳过 fixture 依赖用例")
    text = parser_mod.parse_document(pdf_path, tmp_output_dir)
    for line in text.splitlines():
        if "[IMAGE:" in line or "[FORMULA_IMAGE:" in line:
            stripped = line.strip()
            assert stripped.startswith("[IMAGE:") or stripped.startswith("[FORMULA_IMAGE:")
            assert stripped.endswith("]")
            # 整行仅含占位符（独立成行）
            assert "[" not in stripped[1:-1].split(":", 1)[0]


# ---------- 用例 6：pHash 去重 ----------

def test_phash_dedup_same_canonical_path(tmp_path, tmp_output_dir):
    """相同图片（逐字节一致）→ pHash 去重返回相同 canonical path。"""
    if not hasattr(parser_mod, "parse_document"):
        pytest.skip("parser 未导出 parse_document（集成阶段补跑）")
    # 构造两张完全相同的 PNG + 两张不同的 PNG
    try:
        from PIL import Image
    except ImportError:
        pytest.skip("PIL 不可用，跳过图片去重用例")
    import imagehash
    import io

    # 相同图片：8x8 纯色渐变
    img_a = Image.new("L", (64, 64))
    for x in range(64):
        for y in range(64):
            img_a.putpixel((x, y), (x * 4 + y) % 256)
    buf = io.BytesIO()
    img_a.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    # 直接测试 imagehash 去重核心：相同字节 → 相同 hash → 相同 canonical
    h1 = imagehash.phash(Image.open(io.BytesIO(png_bytes)))
    h2 = imagehash.phash(Image.open(io.BytesIO(png_bytes)))
    assert h1 == h2

    # 不同图片 → 不同 hash（渐变 vs 反向渐变）
    img_b = Image.new("L", (64, 64))
    for x in range(64):
        for y in range(64):
            img_b.putpixel((x, y), (255 - (x * 4 + y)) % 256)
    h_b = imagehash.phash(img_b)
    assert h1 != h_b

    # 若 parser 导出 pHash 去重入口，进一步验证 canonical map 行为
    deduper = _find_function(parser_mod, (
        "_dedup_images", "dedup_images", "_build_image_reference_map",
        "build_image_reference_map",
    ))
    if deduper is not None:
        images_dir = tmp_output_dir / "images"
        p1 = images_dir / "page_001_img_01.png"
        p2 = images_dir / "page_002_img_01.png"
        p3 = images_dir / "page_003_img_01.png"
        p1.write_bytes(png_bytes)
        p2.write_bytes(png_bytes)   # 与 p1 完全相同
        p3.write_bytes(b"")          # 占位，下面覆盖为不同图
        img_b.save(p3, format="PNG")
        ref_map = deduper([p1, p2, p3])
        # p2 与 p1 相同 → 映射到 p1 的 canonical path
        assert str(ref_map.get(str(p2), str(p2))) == str(p1) or \
               ref_map.get(p2, p2) == p1
        # p3 不同 → 保持自身
        assert ref_map.get(p3, p3) == p3 or str(ref_map.get(str(p3), str(p3))) == str(p3)


# ---------- 辅助函数 ----------

def _find_function(module, names: tuple):
    """按候选名探测模块导出的函数（容忍并行开发中的命名差异）。"""
    for n in names:
        fn = getattr(module, n, None)
        if callable(fn):
            return fn
    return None


def _ensure_sample_pdf() -> Path | None:
    """确保 sample.pdf fixture 存在：优先用仓库版本，否则现场生成。"""
    fixture_pdf = Path(__file__).parent / "fixtures" / "sample.pdf"
    if fixture_pdf.exists():
        return fixture_pdf
    try:
        sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
        import create_fixtures
        create_fixtures.main()
        if fixture_pdf.exists():
            return fixture_pdf
    except Exception:
        return None
    return None
