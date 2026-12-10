"""parser.py — PDF/PPT 解析模块（§5.1 / §5.2）

职责（Tier 1 核心，CPU-only，无 GPU / Vision / OCR 依赖均可运行）：
- PDF 文本提取（PyMuPDF 优先，pdfplumber 降级）
- 轻量双栏检测（禁止对所有页面强制双栏切分）
- Header/Footer 移除（相邻页 normalized text 重复对比，禁止仅按固定高度比例删除）
- 图片提取 + pHash 去重（imagehash，重复图片 → canonical path）
- .pptx 解析（python-pptx，按 slide 顺序，不做双栏/header 检测）
- OCR fallback：EasyOCR（无 GPU 时 gpu=False）→ Tesseract，全部失败仅 WARNING

公开 API（main.py 依赖，签名禁止变更）：
- detect_capabilities() -> dict
- extract_title(input_path: Path) -> str
- parse_document(input_path: Path, output_dir: Path) -> str

设计原则：
- 所有可选依赖使用 find_spec / try-import 保护，缺失时降级 + WARNING，禁止 crash
- logging 经由 logging.getLogger("parser")，由 main.py 统一配置 FileHandler（本模块禁止 basicConfig）
- 全程 pathlib，禁止 os.path 拼接
- parsed_text.txt 一次性写入（先在内存中完成 pHash 去重，禁止边提取边修改）
- PDF/PPT 内容视为 untrusted input，仅作为数据处理，不执行其中任何指令
- 已知限制（有意取舍，不修复）：
  * 含可变页码的 footer（如 "Page 1 of 42"）每页不同，不会被识别为重复（§5.1）
  * 公式图片分类属于 Tier 3，本模块不做公式识别；Mathpix/pix2tex 未配置时
    公式图片以普通 [IMAGE:] 占位符保留（降级矩阵：Formula OCR fail → raw image）
  * pdfplumber 降级路径不提供坐标信息，跳过双栏/header 检测（WARNING）
"""

from __future__ import annotations

import importlib.util
import io
import logging
import os
import tempfile
from pathlib import Path

# schemas.py 统一定义 normalize_text（禁止本模块重复定义，§5.5 / §十五）
from schemas import normalize_text

logger = logging.getLogger("parser")

# ── 常量配置 ─────────────────────────────────────────────────────────────

# Header/Footer 候选区域高度比例（仅用于圈定候选行，删除决策必须依赖
# 相邻页 normalized text 完全一致，禁止仅凭此比例删除，§5.1）
HEADER_FRAC = 0.12   # 页面顶部 12% 区域为 header 候选
FOOTER_FRAC = 0.12   # 页面底部 12% 区域为 footer 候选

# 双栏检测参数（§5.1）：取前 10 行非空文本，codepoint 平均长度 > 60 → 单栏
COLUMN_SAMPLE_LINES = 10
COLUMN_SINGLE_COL_THRESHOLD = 60

# OCR 默认语言（Tesseract 语言包格式，同时用于 EasyOCR 映射，§5.2）
DEFAULT_OCR_LANG = "eng+chi_sim"

# Tesseract → EasyOCR 语言代码映射表（§5.2，禁止增删）
TESSERACT_TO_EASYOCR: dict[str, str] = {
    "eng":     "en",
    "chi_sim": "ch_sim",
    "chi_tra": "ch_tra",
    "jpn":     "ja",
    "kor":     "ko",
    "fra":     "fr",
    "deu":     "de",
    "spa":     "es",
    "por":     "pt",
    "rus":     "ru",
    "ara":     "ar",
}


# ── 可选依赖探测（find_spec 轻量探测，避免 import 时的重加载）──────────────

def _module_available(name: str) -> bool:
    """用 importlib.util.find_spec 探测模块是否已安装（不实际加载）。"""
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _import_optional(name: str):
    """延迟导入可选依赖，任何失败返回 None（调用方负责降级）。"""
    try:
        return importlib.import_module(name)
    except Exception as exc:  # ImportError 及二进制扩展加载失败均捕获
        logger.warning("可选依赖 %s 导入失败，降级处理: %s", name, exc)
        return None


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔型环境变量（"true"/"1" 为真，其余为假，缺失用默认值）。"""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("true", "1", "yes")


# ── 能力检测（§5.2）───────────────────────────────────────────────────────

def detect_capabilities() -> dict:
    """检测运行环境能力，返回 {"gpu_available", "torch_available", "easyocr_gpu"}。

    torch import 失败时全部返回 False，自动降级 Tesseract，禁止 crash。
    """
    result: dict = {
        "gpu_available": False,
        "torch_available": False,
        "easyocr_gpu": False,
    }
    torch = _import_optional("torch")
    if torch is None:
        logger.warning("torch 不可用，OCR 能力降级至 Tesseract（若可用）")
        return result
    result["torch_available"] = True
    try:
        result["gpu_available"] = bool(torch.cuda.is_available())
    except Exception as exc:
        logger.warning("torch.cuda.is_available() 失败，按无 GPU 处理: %s", exc)
        result["gpu_available"] = False
    # easyocr 与 GPU 相关：GPU 存在且 easyocr 已安装时才启用 GPU 模式
    if result["gpu_available"] and _module_available("easyocr"):
        result["easyocr_gpu"] = True
    return result


# ── OCR 语言处理（§5.2）───────────────────────────────────────────────────

def _tesseract_langs() -> list[str]:
    """解析 OCR_LANG（Tesseract 格式，如 eng+chi_sim）为语言列表。

    语言包缺失时降级 eng only + WARNING（若 eng 亦缺失则返回空列表，OCR 不可用）。
    """
    raw = os.getenv("OCR_LANG", DEFAULT_OCR_LANG).strip()
    langs = [part for part in raw.split("+") if part]
    if not langs:
        langs = ["eng"]
        logger.warning("OCR_LANG 为空，降级 eng only")
    # 检查本机已安装语言包（pytesseract 不可用时跳过检查）
    try:
        import pytesseract  # 延迟导入
        installed = set(pytesseract.get_languages(config=""))
        missing = [l for l in langs if l not in installed]
        if missing:
            logger.warning("Tesseract 语言包缺失 %s，降级 eng only", missing)
            langs = ["eng"] if "eng" in installed else []
            if not langs:
                logger.warning("eng 语言包亦缺失，Tesseract OCR 不可用")
    except Exception as exc:
        # get_languages 依赖 tesseract 可执行文件，失败时不阻断（调用时再降级）
        logger.debug("Tesseract 语言包检测失败（调用时再降级）: %s", exc)
    return langs


def _easyocr_langs() -> list[str]:
    """将 OCR_LANG 的 Tesseract 代码映射为 EasyOCR 语言列表（§5.2 映射表）。

    未在映射表中的代码 → 跳过该语言 + WARNING，禁止 crash。
    """
    raw = os.getenv("OCR_LANG", DEFAULT_OCR_LANG).strip()
    tesseract_codes = [part for part in raw.split("+") if part]
    mapped: list[str] = []
    for code in tesseract_codes:
        easy = TESSERACT_TO_EASYOCR.get(code)
        if easy is None:
            logger.warning("Tesseract 代码 %r 不在 EasyOCR 映射表中，跳过该语言", code)
            continue
        mapped.append(easy)
    if not mapped:
        logger.warning("EasyOCR 语言映射结果为空，回退 ['en']")
        mapped = ["en"]
    return mapped


# ── OCR 执行（EasyOCR → Tesseract fallback，§5.2）────────────────────────

_easyocr_reader_cache = None  # Reader 初始化极重，进程内只建一次


def _get_easyocr_reader():
    """懒加载 EasyOCR Reader（无 GPU 时 gpu=False）。失败返回 None。"""
    global _easyocr_reader_cache
    if _easyocr_reader_cache is not None:
        return _easyocr_reader_cache
    easyocr = _import_optional("easyocr")
    if easyocr is None:
        return None
    try:
        caps = detect_capabilities()
        reader = easyocr.Reader(
            _easyocr_langs(),
            gpu=caps["easyocr_gpu"],
            verbose=False,
        )
        _easyocr_reader_cache = reader
        return reader
    except Exception as exc:
        logger.warning("EasyOCR Reader 初始化失败，降级 Tesseract: %s", exc)
        return None


def _ocr_image_file(image_path: Path) -> str | None:
    """对单张图片执行 OCR（EasyOCR 优先 → Tesseract）。失败返回 None。

    仅返回识别文本，任何异常只记 WARNING，禁止向上抛出。
    """
    if not _env_bool("OCR_ENABLED", True):
        return None
    # 1) EasyOCR 路径
    reader = _get_easyocr_reader()
    if reader is not None:
        try:
            results = reader.readtext(str(image_path), detail=0)
            text = " ".join(str(r) for r in results).strip()
            if text:
                return text
            logger.warning("EasyOCR 未识别出文本（%s），尝试 Tesseract", image_path.name)
        except Exception as exc:
            logger.warning("EasyOCR 执行失败，降级 Tesseract: %s", exc)
    # 2) Tesseract 路径
    try:
        import pytesseract  # 延迟导入
        from PIL import Image
        pytesseract.pytesseract.tesseract_cmd = os.getenv("TESSERACT_CMD", "tesseract")
        langs = _tesseract_langs()
        if not langs:
            logger.warning("Tesseract 无可用语言包，跳过该页 OCR")
            return None
        text = pytesseract.image_to_string(
            Image.open(image_path), lang="+".join(langs)
        ).strip()
        return text or None
    except Exception as exc:
        logger.warning("Tesseract OCR 失败（%s）: %s", image_path.name, exc)
        return None


# ── 标题提取（§5.7 title 字段规范）────────────────────────────────────────

def _title_from_filename(input_path: Path) -> str:
    """文件名派生标题：去扩展名，_ / - 替换为空格，title case。"""
    stem = input_path.stem
    spaced = stem.replace("_", " ").replace("-", " ")
    return spaced.title()


def extract_title(input_path: Path) -> str:
    """优先读取文档元数据标题；为空或仅空白时使用文件名派生标题（§5.7）。"""
    input_path = Path(input_path)
    suffix = input_path.suffix.lower()
    meta_title = ""
    if suffix == ".pdf":
        try:
            fitz = _import_optional("fitz")
            if fitz is not None:
                with fitz.open(input_path) as doc:
                    meta_title = (doc.metadata or {}).get("title", "") or ""
        except Exception as exc:
            logger.warning("读取 PDF 元数据标题失败，使用文件名: %s", exc)
    elif suffix == ".pptx":
        try:
            pptx_mod = _import_optional("pptx")
            if pptx_mod is not None:
                presentation = pptx_mod.Presentation(str(input_path))
                meta_title = (presentation.core_properties.title or "").strip()
        except Exception as exc:
            logger.warning("读取 PPTX 元数据标题失败，使用文件名: %s", exc)
    else:
        logger.warning("extract_title 收到未支持的扩展名 %r，使用文件名派生", suffix)
    # 元数据为空或仅含空白字符 → 文件名派生
    if meta_title and meta_title.strip():
        return meta_title.strip()
    return _title_from_filename(input_path)


# ── 行级数据结构 ─────────────────────────────────────────────────────────
# 每行文本携带 bbox 坐标（fitz 坐标系：原点左上，单位 pt）
# Line = {"text": str, "x0": float, "y0": float, "x1": float, "y1": float}


def _lines_from_fitz_page(page) -> list[dict]:
    """从 PyMuPDF page 提取所有文本行（含 bbox），保持确定性的块顺序。"""
    lines: list[dict] = []
    try:
        raw = page.get_text("dict")
    except Exception as exc:
        logger.warning("第 %d 页 get_text('dict') 失败: %s", page.number + 1, exc)
        return lines
    for block in raw.get("blocks", []):
        if block.get("type", 0) != 0:  # 0 = 文本块，1 = 图片块（图片走提取流程）
            continue
        for line in block.get("lines", []):
            text = "".join(span.get("text", "") for span in line.get("spans", []))
            if not text.strip():
                continue
            x0, y0, x1, y1 = line["bbox"]
            lines.append({"text": text, "x0": x0, "y0": y0, "x1": x1, "y1": y1})
    return lines


def _order_lines_column_aware(lines: list[dict], page_width: float,
                              page_number: int) -> list[str]:
    """轻量双栏检测 + 行排序（§5.1，仅 PDF）。

    1. 取前 10 行非空文本（不足取全部），计算 codepoint 平均长度
    2. 平均 > 60 → 单栏，直接按 (y0, x0) 排序
    3. 否则按页面中线划分左右，左区域按 y 排序、右区域按 y 排序，左块 + 右块拼接
    """
    if not lines:
        return []
    sample = lines[:COLUMN_SAMPLE_LINES]
    avg_len = sum(len(l["text"].strip()) for l in sample) / len(sample)
    if avg_len > COLUMN_SINGLE_COL_THRESHOLD:
        # 单栏：禁止左右切分
        ordered = sorted(lines, key=lambda l: (l["y0"], l["x0"]))
        return [l["text"] for l in ordered]
    # 双栏：中线划分，左右各自按 y 排序后拼接
    mid = page_width / 2.0
    left = sorted([l for l in lines if l["x0"] < mid], key=lambda l: (l["y0"], l["x0"]))
    right = sorted([l for l in lines if l["x0"] >= mid], key=lambda l: (l["y0"], l["x0"]))
    logger.debug("第 %d 页判定为双栏（平均行长 %.1f）", page_number, avg_len)
    return [l["text"] for l in left + right]


def _region_lines(lines: list[dict], page_height: float, top: bool) -> list[dict]:
    """取 header（顶部）或 footer（底部）候选区域的行。"""
    if top:
        return [l for l in lines if l["y1"] < page_height * HEADER_FRAC]
    return [l for l in lines if l["y0"] > page_height * (1.0 - FOOTER_FRAC)]


def _strip_headers_footers(pages: list[dict]) -> None:
    """相邻页重复文本检测移除 header/footer（§5.1，原地修改 pages）。

    每页 dict: {"lines": list[dict], "height": float}
    规则：
    - 第 1 页 → 与第 2 页对比；第 2～倒数第 2 页 → 与前一页对比；
      最后一页 → 与倒数第 2 页对比
    - 仅 1 页 → 完全跳过
    - normalized text 完全一致 → 删除；否则保留原文本（禁止激进删除正文）
    """
    if len(pages) <= 1:
        if pages:
            logger.debug("文档仅 1 页，跳过 header/footer 检测")
        return
    # 先对每页的 header/footer 候选区域取 normalized 快照，再统一比较删除。
    # 原因：若边遍历边删（第 1 页删除 header 后），后续页与"已被修改的前一页"
    # 比较会永远失败（spec 要求两页同区域对比均应删除重复 header/footer）
    region_norms: list[dict[bool, str]] = []
    for page in pages:
        norms: dict[bool, str] = {}
        for top in (True, False):
            own = _region_lines(page["lines"], page["height"], top)
            norms[top] = normalize_text(" ".join(l["text"] for l in own)) if own else ""
        region_norms.append(norms)
    for i, page in enumerate(pages):
        # 邻居页索引（0-based）：第 1 页用第 2 页；其余用前一页；
        # 最后一页例外 → 倒数第 2 页
        if i == 0:
            neighbor = 1
        elif i == len(pages) - 1:
            neighbor = len(pages) - 2
        else:
            neighbor = i - 1
        for top in (True, False):
            own_norm = region_norms[i][top]
            if not own_norm:
                continue
            if own_norm == region_norms[neighbor][top]:
                own_ids = {id(l) for l in _region_lines(page["lines"], page["height"], top)}
                region_name = "header" if top else "footer"
                page["lines"] = [l for l in page["lines"] if id(l) not in own_ids]
                logger.debug("第 %d 页移除重复 %s: %r", i + 1, region_name, own_norm)


# ── 图片提取 + pHash 去重（§5.1）──────────────────────────────────────────

class _ImageCollector:
    """内存中收集全部图片，计算 pHash 去重，最后统一落盘。

    约束：禁止边提取边写 parsed_text.txt —— 占位符路径在去重完成后才确定，
    parsed_text.txt 在全部去重完成后一次性写入。
    """

    def __init__(self, images_dir: Path):
        self.images_dir = images_dir
        # key = (page_no, img_idx) → 原始字节
        self.records: dict[tuple[int, int], bytes] = {}
        # pHash 十六进制 → canonical key（首次出现）
        self.hash_to_key: dict[str, tuple[int, int]] = {}
        # key → canonical 占位符路径（相对项目根，正斜杠）
        self.key_to_path: dict[tuple[int, int], str] = {}

    def add(self, page_no: int, img_idx: int, data: bytes) -> None:
        """登记一张图片（不落盘）。同一 key 重复登记以首次为准（确定性）。"""
        key = (page_no, img_idx)
        if key in self.records:
            return
        self.records[key] = data

    def deduplicate(self) -> None:
        """计算 pHash 并构建 image_reference_map（重复 → canonical path）。

        imagehash / PIL 不可用时跳过去重（每张图片均为独立 canonical，WARNING）。
        无法解码的图片按独立处理，禁止 crash。
        """
        imagehash = _import_optional("imagehash")
        pil_image = _import_optional("PIL.Image") if _module_available("PIL") else None
        if imagehash is None or pil_image is None:
            logger.warning("imagehash/Pillow 不可用，跳过图片去重（每张图片独立保留）")
        # 按 key 升序遍历，保证确定性（禁止无序遍历）
        for key in sorted(self.records.keys()):
            data = self.records[key]
            canonical_path = f"output/images/{self._file_name(key)}"
            hash_hex = None
            if imagehash is not None and pil_image is not None:
                try:
                    img = pil_image.open(io.BytesIO(data))
                    hash_hex = str(imagehash.phash(img))
                except Exception as exc:
                    logger.warning("图片 pHash 计算失败（按独立图片处理）: %s", exc)
            if hash_hex is not None and hash_hex in self.hash_to_key:
                # 重复图片 → 指向首次出现的 canonical path
                first_key = self.hash_to_key[hash_hex]
                self.key_to_path[key] = self.key_to_path[first_key]
                logger.debug("图片 %s 与 %s 重复（pHash=%s），指向 canonical",
                             key, first_key, hash_hex)
                continue
            if hash_hex is not None:
                self.hash_to_key[hash_hex] = key
            self.key_to_path[key] = canonical_path

    def write_all(self) -> None:
        """将 canonical 图片落盘（仅首次出现的图片写文件，重复项不重复写）。

        落盘目录：self.images_dir（由 parse_document 的 output_dir/"images" 传入，
        与 parsed_text.txt 同根，禁止依赖进程 cwd）。
        key_to_path 中保存的占位符路径仍为 "output/images/xxx.png" 相对格式
        （§5.1 规定的占位符格式），落盘时仅取文件名部分拼接到 images_dir 下。
        """
        written = {path for path in self.key_to_path.values()}
        for key in sorted(self.records.keys()):
            path = self.key_to_path.get(key)
            if path is None or path not in written:
                continue  # 非 canonical（重复项），已由首次出现处落盘
            written.discard(path)  # 同一 canonical 只写一次
            target = self.images_dir / Path(path).name
            self._write_image(key, self.records[key], target)

    def _file_name(self, key: tuple[int, int]) -> str:
        """命名规范：page_003_img_01.png（§5.1）。"""
        page_no, img_idx = key
        return f"page_{page_no:03d}_img_{img_idx:02d}.png"

    def _write_image(self, key: tuple[int, int], data: bytes, target: Path) -> None:
        """写单张图片，非 PNG 字节流经 Pillow 转码；Pillow 不可用时原样写出。

        target 为绝对或 images_dir 相对路径（由 write_all 拼接，不依赖 cwd）。
        """
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            pil_image = _import_optional("PIL.Image") if _module_available("PIL") else None
            if pil_image is not None:
                try:
                    img = pil_image.open(io.BytesIO(data))
                    img.save(target, format="PNG")
                    return
                except Exception as exc:
                    logger.warning("图片 %s PNG 转码失败，原样写出: %s", target.name, exc)
            with open(target, "wb") as f:
                f.write(data)
            if data[:8] != b"\x89PNG\r\n\x1a\n":
                logger.warning("图片 %s 非 PNG 字节流（Pillow 不可用），扩展名可能与实际格式不符",
                               target.name)
        except Exception as exc:
            logger.warning("图片落盘失败 %s: %s", target, exc)


# ── PDF 解析主流程 ───────────────────────────────────────────────────────

def _parse_pdf(input_path: Path, images_dir: Path) -> list[str]:
    """解析 PDF，返回每页的文本块列表（index 0 = 第 1 页）。

    PyMuPDF 可用 → 完整功能（双栏检测 / header/footer / 图片提取 / OCR）
    PyMuPDF 不可用但 pdfplumber 可用 → 简化提取（无坐标功能，WARNING）
    两者均不可用 → 抛 RuntimeError（main.py 映射为 exit(4)）
    """
    fitz = _import_optional("fitz")
    if fitz is not None:
        return _parse_pdf_with_fitz(input_path, images_dir)
    pdfplumber = _import_optional("pdfplumber")
    if pdfplumber is not None:
        logger.warning("PyMuPDF 不可用，pdfplumber 降级模式：跳过双栏/header/footer/图片提取")
        pages_text: list[str] = []
        try:
            with pdfplumber.open(str(input_path)) as pdf:
                for page_no, page in enumerate(pdf.pages, start=1):
                    text = (page.extract_text() or "").strip()
                    pages_text.append(text)
                    if not text:
                        logger.warning("第 %d 页无文本（图片页或扫描页），继续", page_no)
            return pages_text
        except Exception as exc:
            raise RuntimeError(f"pdfplumber 解析失败: {exc}") from exc
    raise RuntimeError("PyMuPDF 与 pdfplumber 均不可用，无法解析 PDF")


def _parse_pdf_with_fitz(input_path: Path, images_dir: Path) -> list[str]:
    """PyMuPDF 完整解析路径（双栏检测 + header/footer + 图片 + OCR）。"""
    fitz = _import_optional("fitz")
    assert fitz is not None  # 调用方保证
    collector = _ImageCollector(images_dir)
    # 每页记录：行数据（供 header/footer 与双栏检测）
    page_records: list[dict] = []
    # 每页图片 key 列表（供占位符生成）
    page_image_keys: list[list[tuple[int, int]]] = []
    # 每页 OCR 文本（空文本页的 OCR fallback 结果，None 表示未尝试/失败）
    page_ocr_text: list[str | None] = []

    try:
        doc = fitz.open(str(input_path))
    except Exception as exc:
        raise RuntimeError(f"打开 PDF 失败: {exc}") from exc

    try:
        total_pages = doc.page_count
        logger.info("开始解析 %s，共 %d 页", input_path.name, total_pages)
        with doc:
            for page in doc:
                page_no = page.number + 1
                lines = _lines_from_fitz_page(page)
                page_records.append({"lines": lines, "height": page.rect.height})
                page_image_keys.append(
                    _collect_fitz_page_images(doc, page, page_no, collector)
                )
            # 空文本页尝试 OCR（在关闭文档前渲染页面像素）
            for page in doc:
                page_no = page.number + 1
                if page_records[page_no - 1]["lines"]:
                    page_ocr_text.append(None)
                    continue
                page_ocr_text.append(_ocr_fitz_page(page, page_no))
    except Exception as exc:
        raise RuntimeError(f"PDF 解析失败: {exc}") from exc

    # header/footer 移除（在双栏排序前，基于完整行集）
    _strip_headers_footers(page_records)

    # 全部图片去重（内存中完成，之后才允许生成占位符 / 落盘）
    collector.deduplicate()

    # 组装每页文本（双栏感知排序 + OCR 文本 + 图片占位符）
    pages_text: list[str] = []
    for idx, record in enumerate(page_records):
        page_no = idx + 1
        page = None  # doc 已关闭，仅用已提取数据
        body_lines = _order_lines_column_aware(
            record["lines"], _page_width_from_input(input_path), page_no
        )
        del page  # 显式说明不再访问已关闭的页对象
        ocr_text = page_ocr_text[idx]
        segments: list[str] = []
        if body_lines:
            segments.append("\n".join(body_lines))
        elif ocr_text:
            segments.append(ocr_text)
        else:
            logger.warning("第 %d 页无文本（图片页或解析失败），仅保留图片占位符", page_no)
        for key in page_image_keys[idx]:
            placeholder_path = collector.key_to_path.get(key)
            if placeholder_path is None:
                continue  # 登记失败（已记 WARNING）
            segments.append(f"[IMAGE: {placeholder_path}]")
        pages_text.append("\n\n".join(segments))

    # 图片统一落盘（canonical 去重后）
    collector.write_all()
    return pages_text


def _page_width_from_input(input_path: Path) -> float:
    """获取第一页宽度（双栏检测用）。失败时返回 A4 宽度（595pt）。

    独立函数避免在文档关闭后访问 page 对象。
    """
    fitz = _import_optional("fitz")
    if fitz is None:
        return 595.0
    try:
        with fitz.open(str(input_path)) as doc:
            if doc.page_count == 0:
                return 595.0
            return doc[0].rect.width
    except Exception:
        return 595.0


def _collect_fitz_page_images(doc, page, page_no: int,
                              collector: _ImageCollector) -> list[tuple[int, int]]:
    """提取单页嵌入图片字节流（按 xref 顺序，确定性）。返回登记的 key 列表。"""
    keys: list[tuple[int, int]] = []
    try:
        images = page.get_images(full=True)
    except Exception as exc:
        logger.warning("第 %d 页图片列表提取失败，跳过: %s", page_no, exc)
        return keys
    for img_idx, img_info in enumerate(images, start=1):
        xref = img_info[0]
        key = (page_no, img_idx)
        try:
            base = doc.extract_image(xref)
            data = base.get("image", b"")
            if not data:
                logger.warning("第 %d 页图片 %d 内容为空，跳过", page_no, img_idx)
                continue
            collector.add(page_no, img_idx, data)
            keys.append(key)
        except Exception as exc:
            logger.warning("第 %d 页图片提取失败，跳过: %s", page_no, exc)
    return keys


def _ocr_fitz_page(page, page_no: int) -> str | None:
    """对空文本页执行 OCR（渲染 200dpi 像素 → 临时文件 → OCR）。失败返回 None。"""
    if not _env_bool("OCR_ENABLED", True):
        return None
    try:
        pix = page.get_pixmap(dpi=200)
        png_bytes = pix.tobytes("png")
    except Exception as exc:
        logger.warning("第 %d 页像素渲染失败，跳过 OCR: %s", page_no, exc)
        return None
    tmp_path: Path | None = None
    try:
        # 临时文件放在系统临时目录（不污染 output/images/）
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp.write(png_bytes)
            tmp_path = Path(tmp.name)
        text = _ocr_image_file(tmp_path)
        if text:
            logger.info("第 %d 页 OCR 成功（%d 字符）", page_no, len(text))
        return text
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass


# ── PPTX 解析（§5.1：不做双栏 / header/footer 检测）──────────────────────

def _parse_pptx(input_path: Path, images_dir: Path) -> list[str]:
    """解析 .pptx：按 slide 顺序提取文本框，每张 slide 标记 --- PAGE N ---。"""
    pptx_mod = _import_optional("pptx")
    if pptx_mod is None:
        raise RuntimeError("python-pptx 不可用，无法解析 PPTX")
    collector = _ImageCollector(images_dir)
    slide_texts: list[str] = []
    slide_image_keys: list[list[tuple[int, int]]] = []
    try:
        presentation = pptx_mod.Presentation(str(input_path))
    except Exception as exc:
        raise RuntimeError(f"打开 PPTX 失败: {exc}") from exc
    try:
        total_slides = len(presentation.slides)
        logger.info("开始解析 %s，共 %d 张 slide", input_path.name, total_slides)
        for slide_no, slide in enumerate(presentation.slides, start=1):
            # 文本框：按 shape 文档顺序，段落以换行连接（确定性）
            text_parts: list[str] = []
            image_keys: list[tuple[int, int]] = []
            img_idx = 0
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for paragraph in shape.text_frame.paragraphs:
                        para_text = "".join(run.text for run in paragraph.runs)
                        if para_text.strip():
                            text_parts.append(para_text)
                if shape.shape_type == pptx_mod.enum.shapes.MSO_SHAPE_TYPE.PICTURE:
                    img_idx += 1
                    key = (slide_no, img_idx)
                    try:
                        blob = shape.image.blob
                        if blob:
                            collector.add(slide_no, img_idx, blob)
                            image_keys.append(key)
                    except Exception as exc:
                        logger.warning("slide %d 图片提取失败，跳过: %s", slide_no, exc)
            slide_image_keys.append(image_keys)
            if not text_parts:
                logger.warning("slide %d 无文本内容，继续", slide_no)
            slide_texts.append("\n".join(text_parts))
        # 去重 + 落盘（与 PDF 路径一致：先内存去重，再统一写盘）
        collector.deduplicate()
        collector.write_all()
        # 组装占位符
        pages_text: list[str] = []
        for idx, text in enumerate(slide_texts):
            slide_no = idx + 1
            segments = [text] if text else []
            for key in slide_image_keys[idx]:
                placeholder_path = collector.key_to_path.get(key)
                if placeholder_path is not None:
                    segments.append(f"[IMAGE: {placeholder_path}]")
            pages_text.append("\n\n".join(segments))
        return pages_text
    except Exception as exc:
        raise RuntimeError(f"PPTX 解析失败: {exc}") from exc


# ── 公开入口：parse_document ─────────────────────────────────────────────

def parse_document(input_path: Path, output_dir: Path) -> str:
    """解析输入文档，生成 output/parsed_text.txt 与 output/images/。

    返回完整解析文本（线性纯文本流，--- PAGE N --- 标记 + [IMAGE: path] 占位符）。
    支持扩展名：.pdf / .pptx（其他扩展名抛 ValueError，由 main.py 前置校验拦截）。
    图片 pHash 去重在内存中完成后才写入 parsed_text.txt（禁止边提取边修改）。
    """
    input_path = Path(input_path)
    output_dir = Path(output_dir)
    images_dir = output_dir / "images"

    # 目录创建（幂等，pathlib）
    images_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    suffix = input_path.suffix.lower()
    if suffix not in (".pdf", ".pptx"):
        raise ValueError(f"不支持的文件扩展名: {suffix!r}（仅支持 .pdf / .pptx）")
    if not input_path.exists():
        raise FileNotFoundError(f"输入文件不存在: {input_path}")

    if suffix == ".pdf":
        pages_text = _parse_pdf(input_path, images_dir)
    else:
        pages_text = _parse_pptx(input_path, images_dir)

    if not any(text.strip() for text in pages_text):
        raise RuntimeError("解析结果为空（无任何可解析文本）")

    # 组装最终线性文本流（--- PAGE N --- 独立成行，页间空行分隔）
    parts: list[str] = []
    for page_no, text in enumerate(pages_text, start=1):
        parts.append(f"--- PAGE {page_no} ---")
        if text.strip():
            parts.append(text)
        parts.append("")  # 页间空行，保证占位符与标记各自独立成行
    full_text = "\n".join(parts).rstrip() + "\n"

    # parsed_text.txt 一次性写入（全部去重完成后，§5.1）
    parsed_text_path = output_dir / "parsed_text.txt"
    try:
        with open(parsed_text_path, "w", encoding="utf-8") as f:
            f.write(full_text)
        logger.info("parsed_text.txt 已写入（%d 字符，%d 页）",
                    len(full_text), len(pages_text))
    except Exception as exc:
        raise RuntimeError(f"写入 parsed_text.txt 失败: {exc}") from exc
    return full_text
