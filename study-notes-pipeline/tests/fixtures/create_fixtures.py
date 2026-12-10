# -*- coding: utf-8 -*-
"""create_fixtures.py — 生成最小测试 PDF fixture（§13）。

运行方式（需安装 reportlab，仅 fixture 生成使用，不写入主 requirements.txt）：
    python tests/fixtures/create_fixtures.py

生成的 sample.pdf 为 2 页文档：
- 第 1 页：单栏内容（每行 codepoint 长度 > 60，平均行长 > 60 → 不触发双栏切分）
- 第 2 页：双栏内容（每行 codepoint 长度 ≤ 60，平均行长 ≤ 60 → 触发双栏检测与拼接）
- 两页均含相同 header 文本（用于 header/footer 重复文本检测测试）

同时生成 sample_parsed.txt：parser.py 处理后的期望输出 baseline。
注意：sample.pdf 提交至仓库，无需运行时生成。
"""
import sys
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

# 项目根目录
PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = Path(__file__).resolve().parent

# 两页共享的 header 文本（parser.py 检测到相邻页同区域 normalized 一致后应删除）
SHARED_HEADER = "Lecture Notes on Computer Networks - Chapter 3"

# 第 1 页：单栏正文（每行 > 60 codepoint，平均行长 > 60 → 单栏页面）
SINGLE_COLUMN_BODY = [
    "The transport layer provides logical communication between application processes running on different hosts,",
    "and this chapter focuses on the fundamental principles of reliable data transfer and congestion control.",
    "We begin by examining the stop-and-wait protocol and its limitations in high-latency network environments,",
    "then progress to sliding window protocols that allow multiple packets to be in flight simultaneously,",
    "which dramatically improves throughput on long fat pipes such as transcontinental satellite links.",
    "Next we study TCP congestion control in detail, including slow start, congestion avoidance,",
    "fast retransmit and fast recovery mechanisms that together form the modern TCP congestion control engine.",
    "Finally we compare TCP with UDP and discuss when application developers should choose each protocol.",
]

# 第 2 页：双栏正文（每行 ≤ 60 codepoint → 平均行长 ≤ 60 → 双栏页面）
LEFT_COLUMN = [
    "In sliding window protocols,",
    "the sender maintains a window",
    "of packets that may be sent",
    "without receiving an ACK.",
    "The window size controls",
    "the maximum amount of",
    "unacknowledged data in flight.",
]

RIGHT_COLUMN = [
    "Flow control prevents a",
    "fast sender from overwhelming",
    "a slow receiver, whereas",
    "congestion control prevents",
    "the network itself from being",
    "overloaded, protecting all",
    "sharing flows from collapse.",
]


def build_pdf(pdf_path: Path) -> None:
    """使用 reportlab 生成 2 页测试 PDF。

    页面坐标系：A4 (595 x 842 pt)。reportlab 的 y 轴原点在页面底部，
    而 parser 的 header 候选区按 PyMuPDF 的顶部坐标系判定
    （y1 < page_height * 0.12 ≈ 101，即顶部约 101pt 以内）。
    header 绘制于 y=800（PyMuPDF 顶坐标 y1 ≈ 45.5，安全落在候选区内）；
    正文从 y=680 起绘制（PyMuPDF 顶坐标 y0 ≥ 150，完全避开 header 候选区，
    否则正文首行混入候选区会导致两页 header 区域 normalized 文本不一致，
    重复 header 检测失败）。
    第 2 页正文分左右两栏（左栏 x=50，右栏 x=320），逐行 y 降序绘制。
    """
    c = canvas.Canvas(str(pdf_path), pagesize=A4)
    page_w, page_h = A4

    # ---------- 第 1 页：单栏 ----------
    c.drawString(50, 800, SHARED_HEADER)  # header（与第 2 页相同）
    y = 680
    for line in SINGLE_COLUMN_BODY:
        c.drawString(50, y, line)
        y -= 20

    # ---------- 第 2 页：双栏 ----------
    c.showPage()
    c.drawString(50, 800, SHARED_HEADER)  # header（与第 1 页相同）

    y_left = 680
    for line in LEFT_COLUMN:
        c.drawString(50, y_left, line)   # 左栏 x=50（中线左侧）
        y_left -= 20

    y_right = 680
    for line in RIGHT_COLUMN:
        c.drawString(320, y_right, line)  # 右栏 x=320（中线 297.5 右侧）
        y_right -= 20

    c.showPage()
    c.save()


def build_parsed_baseline(txt_path: Path) -> None:
    """生成 parser.py 期望输出 baseline（结构对比用，非逐字节对比）。

    包含：两页 PAGE 标记、header 被删除（不出现 SHARED_HEADER）、
    第 2 页左栏内容先于右栏内容（双栏正确拼接顺序）。
    """
    lines = ["--- PAGE 1 ---", ""]
    lines.extend(SINGLE_COLUMN_BODY)
    lines.append("")
    lines.append("--- PAGE 2 ---")
    lines.append("")
    lines.extend(LEFT_COLUMN)
    lines.extend(RIGHT_COLUMN)
    lines.append("")
    txt_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    pdf_path = FIXTURE_DIR / "sample.pdf"
    txt_path = FIXTURE_DIR / "sample_parsed.txt"
    build_pdf(pdf_path)
    build_parsed_baseline(txt_path)
    print(f"已生成: {pdf_path}")
    print(f"已生成: {txt_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
