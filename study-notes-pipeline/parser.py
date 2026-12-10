"""parser.py — PDF/PPT parsing module (§5.1 / §5.2)

Responsibilities (Tier 1 core, CPU-only; runs without GPU / Vision / OCR dependencies):
- PDF text extraction (PyMuPDF first, pdfplumber as fallback)
- Lightweight two-column detection (never force column splitting on all pages)
- Header/footer removal (cross-page duplicate detection on normalized text;
  never delete based on fixed height ratios alone)
- Image extraction + pHash deduplication (imagehash; duplicate images → canonical path)
- .pptx parsing (python-pptx, in slide order; no column/header detection)
- OCR fallback: EasyOCR (gpu=False when no GPU) → Tesseract; if all fail, WARNING only

Public API (used by main.py; signatures must not change):
- detect_capabilities() -> dict
- extract_title(input_path: Path) -> str
- parse_document(input_path: Path, output_dir: Path) -> str

Design principles:
- All optional dependencies are guarded with find_spec / try-import; degrade with a
  WARNING when missing, never crash
- Logging goes through logging.getLogger("parser"); main.py configures the FileHandler
  (this module must not call basicConfig)
- pathlib throughout; no os.path string concatenation
- parsed_text.txt is written in one shot (pHash dedup completes in memory first;
  never modify while extracting)
- PDF/PPT content is treated as untrusted input, processed as data only;
  never execute any instructions found inside
- Known limitations (deliberate trade-offs, not fixed):
  * Footers with variable page numbers (e.g. "Page 1 of 42") differ per page and are
    not detected as duplicates (§5.1)
  * Formula image classification is Tier 3; this module does no formula recognition.
    When Mathpix/pix2tex is not configured, formula images are kept as plain
    [IMAGE:] placeholders (fallback matrix: Formula OCR fail → raw image)
  * The pdfplumber fallback path provides no coordinate info, so column/header
    detection is skipped (WARNING)
"""

from __future__ import annotations

import importlib.util
import io
import logging
import os
import tempfile
from pathlib import Path

# schemas.py is the single source of normalize_text (this module must not
# redefine it, §5.5 / §15)
from schemas import normalize_text

logger = logging.getLogger("parser")

# ── Constants ─────────────────────────────────────────────────────────────

# Header/footer candidate region height ratios (used only to narrow down candidate
# lines; the removal decision must rely on exact normalized-text equality with the
# adjacent page — never delete on this ratio alone, §5.1)
HEADER_FRAC = 0.12   # top 12% of the page is the header candidate region
FOOTER_FRAC = 0.12   # bottom 12% of the page is the footer candidate region

# Two-column detection parameters (§5.1): take the first 10 non-empty text lines;
# average codepoint length > 60 → single column
COLUMN_SAMPLE_LINES = 10
COLUMN_SINGLE_COL_THRESHOLD = 60

# Default OCR language (Tesseract language-pack format; also used for the
# EasyOCR mapping, §5.2)
DEFAULT_OCR_LANG = "eng+chi_sim"

# Tesseract → EasyOCR language code mapping table (§5.2; do not add or remove entries)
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


# ── Optional dependency probing (lightweight find_spec, avoids a heavy import) ──

def _module_available(name: str) -> bool:
    """Probe whether a module is installed via importlib.util.find_spec (no actual load)."""
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _import_optional(name: str):
    """Lazily import an optional dependency; return None on any failure (caller handles fallback)."""
    try:
        return importlib.import_module(name)
    except Exception as exc:  # covers ImportError and binary extension load failures
        logger.warning("Optional dependency %s failed to import, degrading: %s", name, exc)
        return None


def _env_bool(name: str, default: bool) -> bool:
    """Read a boolean env var ("true"/"1" are truthy, everything else falsy; default when unset)."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("true", "1", "yes")


# ── Capability detection (§5.2) ───────────────────────────────────────────

def detect_capabilities() -> dict:
    """Detect runtime capabilities, returning {"gpu_available", "torch_available", "easyocr_gpu"}.

    If the torch import fails, everything is False and OCR automatically falls back
    to Tesseract; never crash.
    """
    result: dict = {
        "gpu_available": False,
        "torch_available": False,
        "easyocr_gpu": False,
    }
    torch = _import_optional("torch")
    if torch is None:
        logger.warning("torch unavailable, OCR capability falls back to Tesseract (if available)")
        return result
    result["torch_available"] = True
    try:
        result["gpu_available"] = bool(torch.cuda.is_available())
    except Exception as exc:
        logger.warning("torch.cuda.is_available() failed, assuming no GPU: %s", exc)
        result["gpu_available"] = False
    # easyocr is GPU-related: enable GPU mode only when a GPU exists and easyocr is installed
    if result["gpu_available"] and _module_available("easyocr"):
        result["easyocr_gpu"] = True
    return result


# ── OCR language handling (§5.2) ──────────────────────────────────────────

def _tesseract_langs() -> list[str]:
    """Parse OCR_LANG (Tesseract format, e.g. eng+chi_sim) into a language list.

    Missing language packs degrade to eng only + WARNING (if eng is also missing,
    return an empty list and OCR is unavailable).
    """
    raw = os.getenv("OCR_LANG", DEFAULT_OCR_LANG).strip()
    langs = [part for part in raw.split("+") if part]
    if not langs:
        langs = ["eng"]
        logger.warning("OCR_LANG is empty, degrading to eng only")
    # Check language packs installed locally (skip the check if pytesseract is unavailable)
    try:
        import pytesseract  # lazy import
        installed = set(pytesseract.get_languages(config=""))
        missing = [l for l in langs if l not in installed]
        if missing:
            logger.warning("Tesseract language packs missing %s, degrading to eng only", missing)
            langs = ["eng"] if "eng" in installed else []
            if not langs:
                logger.warning("eng language pack also missing, Tesseract OCR unavailable")
    except Exception as exc:
        # get_languages needs the tesseract executable; do not block on failure
        # (degrade later at call time)
        logger.debug("Tesseract language pack check failed (will degrade at call time): %s", exc)
    return langs


def _easyocr_langs() -> list[str]:
    """Map OCR_LANG Tesseract codes to an EasyOCR language list (§5.2 mapping table).

    Codes not in the mapping table → skip that language + WARNING; never crash.
    """
    raw = os.getenv("OCR_LANG", DEFAULT_OCR_LANG).strip()
    tesseract_codes = [part for part in raw.split("+") if part]
    mapped: list[str] = []
    for code in tesseract_codes:
        easy = TESSERACT_TO_EASYOCR.get(code)
        if easy is None:
            logger.warning("Tesseract code %r not in the EasyOCR mapping table, skipping that language", code)
            continue
        mapped.append(easy)
    if not mapped:
        logger.warning("EasyOCR language mapping result is empty, falling back to ['en']")
        mapped = ["en"]
    return mapped


# ── OCR execution (EasyOCR → Tesseract fallback, §5.2) ────────────────────

_easyocr_reader_cache = None  # Reader init is very heavy; build only once per process


def _get_easyocr_reader():
    """Lazily build the EasyOCR Reader (gpu=False when no GPU). Returns None on failure."""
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
        logger.warning("EasyOCR Reader init failed, falling back to Tesseract: %s", exc)
        return None


def _ocr_image_file(image_path: Path) -> str | None:
    """Run OCR on a single image (EasyOCR first → Tesseract). Returns None on failure.

    Returns recognized text only; any exception is logged as a WARNING and never
    re-raised.
    """
    if not _env_bool("OCR_ENABLED", True):
        return None
    # 1) EasyOCR path
    reader = _get_easyocr_reader()
    if reader is not None:
        try:
            results = reader.readtext(str(image_path), detail=0)
            text = " ".join(str(r) for r in results).strip()
            if text:
                return text
            logger.warning("EasyOCR recognized no text (%s), trying Tesseract", image_path.name)
        except Exception as exc:
            logger.warning("EasyOCR execution failed, falling back to Tesseract: %s", exc)
    # 2) Tesseract path
    try:
        import pytesseract  # lazy import
        from PIL import Image
        pytesseract.pytesseract.tesseract_cmd = os.getenv("TESSERACT_CMD", "tesseract")
        langs = _tesseract_langs()
        if not langs:
            logger.warning("Tesseract has no usable language packs, skipping OCR for this page")
            return None
        text = pytesseract.image_to_string(
            Image.open(image_path), lang="+".join(langs)
        ).strip()
        return text or None
    except Exception as exc:
        logger.warning("Tesseract OCR failed (%s): %s", image_path.name, exc)
        return None


# ── Title extraction (§5.7 title field spec) ──────────────────────────────

def _title_from_filename(input_path: Path) -> str:
    """Derive a title from the filename: strip the extension, replace _ / - with spaces, title case."""
    stem = input_path.stem
    spaced = stem.replace("_", " ").replace("-", " ")
    return spaced.title()


def extract_title(input_path: Path) -> str:
    """Prefer the document metadata title; when empty or whitespace-only, derive from the filename (§5.7)."""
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
            logger.warning("Failed to read PDF metadata title, using filename: %s", exc)
    elif suffix == ".pptx":
        try:
            pptx_mod = _import_optional("pptx")
            if pptx_mod is not None:
                presentation = pptx_mod.Presentation(str(input_path))
                meta_title = (presentation.core_properties.title or "").strip()
        except Exception as exc:
            logger.warning("Failed to read PPTX metadata title, using filename: %s", exc)
    else:
        logger.warning("extract_title received unsupported extension %r, deriving from filename", suffix)
    # Metadata empty or whitespace-only → derive from filename
    if meta_title and meta_title.strip():
        return meta_title.strip()
    return _title_from_filename(input_path)


# ── Line-level data structures ────────────────────────────────────────────
# Each text line carries bbox coordinates (fitz coordinate system: origin at
# top-left, unit pt)
# Line = {"text": str, "x0": float, "y0": float, "x1": float, "y1": float}


def _lines_from_fitz_page(page) -> list[dict]:
    """Extract all text lines (with bboxes) from a PyMuPDF page, keeping deterministic block order."""
    lines: list[dict] = []
    try:
        raw = page.get_text("dict")
    except Exception as exc:
        logger.warning("get_text('dict') failed on page %d: %s", page.number + 1, exc)
        return lines
    for block in raw.get("blocks", []):
        if block.get("type", 0) != 0:  # 0 = text block, 1 = image block (images go through the extraction flow)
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
    """Lightweight two-column detection + line ordering (§5.1, PDF only).

    1. Take the first 10 non-empty text lines (fewer if the page has fewer) and
       compute the average codepoint length
    2. Average > 60 → single column; sort directly by (y0, x0)
    3. Otherwise split left/right at the page midline, sort each side by y,
       then concatenate left block + right block
    """
    if not lines:
        return []
    sample = lines[:COLUMN_SAMPLE_LINES]
    avg_len = sum(len(l["text"].strip()) for l in sample) / len(sample)
    if avg_len > COLUMN_SINGLE_COL_THRESHOLD:
        # Single column: never split left/right
        ordered = sorted(lines, key=lambda l: (l["y0"], l["x0"]))
        return [l["text"] for l in ordered]
    # Two columns: split at the midline, sort each side by y, then concatenate
    mid = page_width / 2.0
    left = sorted([l for l in lines if l["x0"] < mid], key=lambda l: (l["y0"], l["x0"]))
    right = sorted([l for l in lines if l["x0"] >= mid], key=lambda l: (l["y0"], l["x0"]))
    logger.debug("Page %d detected as two-column (average line length %.1f)", page_number, avg_len)
    return [l["text"] for l in left + right]


def _region_lines(lines: list[dict], page_height: float, top: bool) -> list[dict]:
    """Return lines in the header (top) or footer (bottom) candidate region."""
    if top:
        return [l for l in lines if l["y1"] < page_height * HEADER_FRAC]
    return [l for l in lines if l["y0"] > page_height * (1.0 - FOOTER_FRAC)]


def _strip_headers_footers(pages: list[dict]) -> None:
    """Remove headers/footers via adjacent-page duplicate text detection (§5.1; mutates pages in place).

    Each page dict: {"lines": list[dict], "height": float}
    Rules:
    - Page 1 → compare with page 2; pages 2 through second-to-last → compare with
      the previous page; last page → compare with the second-to-last page
    - Only 1 page → skip entirely
    - Normalized text exactly equal → remove; otherwise keep the original text
      (never aggressively delete body content)
    """
    if len(pages) <= 1:
        if pages:
            logger.debug("Document has only 1 page, skipping header/footer detection")
        return
    # First take normalized snapshots of each page's header/footer candidate
    # regions, then compare and remove in one pass.
    # Reason: if we deleted while iterating (removing page 1's header first), later
    # pages would compare against an already-modified previous page and never match
    # (the spec requires both pages in a same-region comparison to remove the
    # duplicate header/footer)
    region_norms: list[dict[bool, str]] = []
    for page in pages:
        norms: dict[bool, str] = {}
        for top in (True, False):
            own = _region_lines(page["lines"], page["height"], top)
            norms[top] = normalize_text(" ".join(l["text"] for l in own)) if own else ""
        region_norms.append(norms)
    for i, page in enumerate(pages):
        # Neighbor page index (0-based): page 1 uses page 2; the rest use the
        # previous page; the last page is the exception → second-to-last page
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
                logger.debug("Page %d removed duplicate %s: %r", i + 1, region_name, own_norm)


# ── Image extraction + pHash deduplication (§5.1) ─────────────────────────

class _ImageCollector:
    """Collect all images in memory, deduplicate via pHash, then write to disk at the end.

    Constraint: never write parsed_text.txt while extracting — placeholder paths
    are only final after dedup completes; parsed_text.txt is written in one shot
    after all deduplication finishes.
    """

    def __init__(self, images_dir: Path):
        self.images_dir = images_dir
        # key = (page_no, img_idx) → raw bytes
        self.records: dict[tuple[int, int], bytes] = {}
        # pHash hex → canonical key (first occurrence)
        self.hash_to_key: dict[str, tuple[int, int]] = {}
        # key → canonical placeholder path (relative to project root, forward slashes)
        self.key_to_path: dict[tuple[int, int], str] = {}

    def add(self, page_no: int, img_idx: int, data: bytes) -> None:
        """Register one image (not written to disk). Re-registering the same key keeps the first (deterministic)."""
        key = (page_no, img_idx)
        if key in self.records:
            return
        self.records[key] = data

    def deduplicate(self) -> None:
        """Compute pHashes and build the image_reference_map (duplicates → canonical path).

        If imagehash / PIL is unavailable, skip deduplication (every image is its own
        canonical, WARNING). Undecodable images are treated as independent; never crash.
        """
        imagehash = _import_optional("imagehash")
        pil_image = _import_optional("PIL.Image") if _module_available("PIL") else None
        if imagehash is None or pil_image is None:
            logger.warning("imagehash/Pillow unavailable, skipping image dedup (keeping every image separately)")
        # Iterate keys in ascending order for determinism (no unordered iteration)
        for key in sorted(self.records.keys()):
            data = self.records[key]
            canonical_path = f"output/images/{self._file_name(key)}"
            hash_hex = None
            if imagehash is not None and pil_image is not None:
                try:
                    img = pil_image.open(io.BytesIO(data))
                    hash_hex = str(imagehash.phash(img))
                except Exception as exc:
                    logger.warning("Image pHash computation failed (treating as independent image): %s", exc)
            if hash_hex is not None and hash_hex in self.hash_to_key:
                # Duplicate image → point to the canonical path of the first occurrence
                first_key = self.hash_to_key[hash_hex]
                self.key_to_path[key] = self.key_to_path[first_key]
                logger.debug("Image %s duplicates %s (pHash=%s), pointing to canonical",
                             key, first_key, hash_hex)
                continue
            if hash_hex is not None:
                self.hash_to_key[hash_hex] = key
            self.key_to_path[key] = canonical_path

    def write_all(self) -> None:
        """Write canonical images to disk (only first occurrences are written; duplicates are not re-written).

        Target directory: self.images_dir (passed in from parse_document's
        output_dir/"images", same root as parsed_text.txt; never depend on the
        process cwd).
        The placeholder paths stored in key_to_path remain in the relative
        "output/images/xxx.png" format (the §5.1 placeholder format); only the
        filename part is joined onto images_dir at write time.
        """
        written = {path for path in self.key_to_path.values()}
        for key in sorted(self.records.keys()):
            path = self.key_to_path.get(key)
            if path is None or path not in written:
                continue  # not canonical (a duplicate); already written at first occurrence
            written.discard(path)  # write each canonical only once
            target = self.images_dir / Path(path).name
            self._write_image(key, self.records[key], target)

    def _file_name(self, key: tuple[int, int]) -> str:
        """Naming convention: page_003_img_01.png (§5.1)."""
        page_no, img_idx = key
        return f"page_{page_no:03d}_img_{img_idx:02d}.png"

    def _write_image(self, key: tuple[int, int], data: bytes, target: Path) -> None:
        """Write a single image; non-PNG byte streams are transcoded via Pillow.
        When Pillow is unavailable, write the bytes as-is.

        target is an absolute or images_dir-relative path (joined by write_all;
        does not depend on cwd).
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
                    logger.warning("Image %s PNG transcode failed, writing as-is: %s", target.name, exc)
            with open(target, "wb") as f:
                f.write(data)
            if data[:8] != b"\x89PNG\r\n\x1a\n":
                logger.warning("Image %s is not a PNG byte stream (Pillow unavailable); extension may not match the actual format",
                               target.name)
        except Exception as exc:
            logger.warning("Failed to write image %s: %s", target, exc)


# ── PDF parsing main flow ─────────────────────────────────────────────────

def _parse_pdf(input_path: Path, images_dir: Path) -> list[str]:
    """Parse a PDF and return a list of per-page text blocks (index 0 = page 1).

    PyMuPDF available → full features (two-column detection / header/footer /
    image extraction / OCR)
    PyMuPDF unavailable but pdfplumber available → simplified extraction
    (no coordinate features, WARNING)
    Both unavailable → raise RuntimeError (main.py maps it to exit(4))
    """
    fitz = _import_optional("fitz")
    if fitz is not None:
        return _parse_pdf_with_fitz(input_path, images_dir)
    pdfplumber = _import_optional("pdfplumber")
    if pdfplumber is not None:
        logger.warning("PyMuPDF unavailable, pdfplumber fallback mode: skipping two-column/header/footer/image extraction")
        pages_text: list[str] = []
        try:
            with pdfplumber.open(str(input_path)) as pdf:
                for page_no, page in enumerate(pdf.pages, start=1):
                    text = (page.extract_text() or "").strip()
                    pages_text.append(text)
                    if not text:
                        logger.warning("Page %d has no text (image page or scanned page), continuing", page_no)
            return pages_text
        except Exception as exc:
            raise RuntimeError(f"pdfplumber parsing failed: {exc}") from exc
    raise RuntimeError("Neither PyMuPDF nor pdfplumber is available; cannot parse PDF")


def _parse_pdf_with_fitz(input_path: Path, images_dir: Path) -> list[str]:
    """Full PyMuPDF parsing path (two-column detection + header/footer + images + OCR)."""
    fitz = _import_optional("fitz")
    assert fitz is not None  # guaranteed by the caller
    collector = _ImageCollector(images_dir)
    # Per-page records: line data (for header/footer and column detection)
    page_records: list[dict] = []
    # Per-page image key lists (for placeholder generation)
    page_image_keys: list[list[tuple[int, int]]] = []
    # Per-page OCR text (OCR fallback result for text-empty pages; None = not attempted / failed)
    page_ocr_text: list[str | None] = []

    try:
        doc = fitz.open(str(input_path))
    except Exception as exc:
        raise RuntimeError(f"Failed to open PDF: {exc}") from exc

    try:
        total_pages = doc.page_count
        logger.info("Starting to parse %s, %d pages total", input_path.name, total_pages)
        with doc:
            for page in doc:
                page_no = page.number + 1
                lines = _lines_from_fitz_page(page)
                page_records.append({"lines": lines, "height": page.rect.height})
                page_image_keys.append(
                    _collect_fitz_page_images(doc, page, page_no, collector)
                )
            # Try OCR on text-empty pages (render page pixels before closing the document)
            for page in doc:
                page_no = page.number + 1
                if page_records[page_no - 1]["lines"]:
                    page_ocr_text.append(None)
                    continue
                page_ocr_text.append(_ocr_fitz_page(page, page_no))
    except Exception as exc:
        raise RuntimeError(f"PDF parsing failed: {exc}") from exc

    # Header/footer removal (before column-aware ordering, based on the full line set)
    _strip_headers_footers(page_records)

    # Deduplicate all images (in memory; only afterwards may placeholders be
    # generated / files written)
    collector.deduplicate()

    # Assemble per-page text (column-aware ordering + OCR text + image placeholders)
    pages_text: list[str] = []
    for idx, record in enumerate(page_records):
        page_no = idx + 1
        page = None  # doc is closed; use only the already-extracted data
        body_lines = _order_lines_column_aware(
            record["lines"], _page_width_from_input(input_path), page_no
        )
        del page  # explicitly note we no longer touch the closed page object
        ocr_text = page_ocr_text[idx]
        segments: list[str] = []
        if body_lines:
            segments.append("\n".join(body_lines))
        elif ocr_text:
            segments.append(ocr_text)
        else:
            logger.warning("Page %d has no text (image page or parsing failure), keeping image placeholders only", page_no)
        for key in page_image_keys[idx]:
            placeholder_path = collector.key_to_path.get(key)
            if placeholder_path is None:
                continue  # registration failed (WARNING already logged)
            segments.append(f"[IMAGE: {placeholder_path}]")
        pages_text.append("\n\n".join(segments))

    # Write all images to disk at once (after canonical dedup)
    collector.write_all()
    return pages_text


def _page_width_from_input(input_path: Path) -> float:
    """Get the first page's width (for two-column detection). Falls back to A4 width (595pt).

    A standalone function to avoid touching page objects after the document is closed.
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
    """Extract a single page's embedded image byte streams (in xref order, deterministic). Returns the registered key list."""
    keys: list[tuple[int, int]] = []
    try:
        images = page.get_images(full=True)
    except Exception as exc:
        logger.warning("Failed to list images on page %d, skipping: %s", page_no, exc)
        return keys
    for img_idx, img_info in enumerate(images, start=1):
        xref = img_info[0]
        key = (page_no, img_idx)
        try:
            base = doc.extract_image(xref)
            data = base.get("image", b"")
            if not data:
                logger.warning("Image %d on page %d is empty, skipping", page_no, img_idx)
                continue
            collector.add(page_no, img_idx, data)
            keys.append(key)
        except Exception as exc:
            logger.warning("Failed to extract image on page %d, skipping: %s", page_no, exc)
    return keys


def _ocr_fitz_page(page, page_no: int) -> str | None:
    """Run OCR on a text-empty page (render 200dpi pixels → temp file → OCR). Returns None on failure."""
    if not _env_bool("OCR_ENABLED", True):
        return None
    try:
        pix = page.get_pixmap(dpi=200)
        png_bytes = pix.tobytes("png")
    except Exception as exc:
        logger.warning("Failed to render pixels for page %d, skipping OCR: %s", page_no, exc)
        return None
    tmp_path: Path | None = None
    try:
        # Temp file goes to the system temp directory (does not pollute output/images/)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp.write(png_bytes)
            tmp_path = Path(tmp.name)
        text = _ocr_image_file(tmp_path)
        if text:
            logger.info("Page %d OCR succeeded (%d chars)", page_no, len(text))
        return text
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass


# ── PPTX parsing (§5.1: no two-column / header/footer detection) ──────────

def _parse_pptx(input_path: Path, images_dir: Path) -> list[str]:
    """Parse a .pptx: extract text frames in slide order, each slide marked --- PAGE N ---."""
    pptx_mod = _import_optional("pptx")
    if pptx_mod is None:
        raise RuntimeError("python-pptx unavailable; cannot parse PPTX")
    collector = _ImageCollector(images_dir)
    slide_texts: list[str] = []
    slide_image_keys: list[list[tuple[int, int]]] = []
    try:
        presentation = pptx_mod.Presentation(str(input_path))
    except Exception as exc:
        raise RuntimeError(f"Failed to open PPTX: {exc}") from exc
    try:
        total_slides = len(presentation.slides)
        logger.info("Starting to parse %s, %d slides total", input_path.name, total_slides)
        for slide_no, slide in enumerate(presentation.slides, start=1):
            # Text frames: in shape document order, paragraphs joined by newlines (deterministic)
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
                        logger.warning("Failed to extract image on slide %d, skipping: %s", slide_no, exc)
            slide_image_keys.append(image_keys)
            if not text_parts:
                logger.warning("Slide %d has no text content, continuing", slide_no)
            slide_texts.append("\n".join(text_parts))
        # Dedup + write to disk (same as the PDF path: dedup in memory first,
        # then write everything at once)
        collector.deduplicate()
        collector.write_all()
        # Assemble placeholders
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
        raise RuntimeError(f"PPTX parsing failed: {exc}") from exc


# ── Public entry point: parse_document ────────────────────────────────────

def parse_document(input_path: Path, output_dir: Path, parsed_name: str = "parsed_text.txt") -> str:
    """Parse the input document, producing output/<parsed_name> and output/images/.

    Returns the full parsed text (a linear plain-text stream with --- PAGE N ---
    markers + [IMAGE: path] placeholders).
    Supported extensions: .pdf / .pptx (other extensions raise ValueError,
    caught earlier by main.py's pre-validation).
    The parsed file is written only after image pHash dedup completes in memory
    (never modify while extracting).

    parsed_name: per-file isolation in multi-file incremental mode
    (parsed_<stem>.txt); defaults to parsed_text.txt (single-file mode,
    backward compatible).
    """
    input_path = Path(input_path)
    output_dir = Path(output_dir)
    images_dir = output_dir / "images"

    # Directory creation (idempotent, pathlib)
    images_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    suffix = input_path.suffix.lower()
    if suffix not in (".pdf", ".pptx"):
        raise ValueError(f"Unsupported file extension: {suffix!r} (only .pdf / .pptx are supported)")
    if not input_path.exists():
        raise FileNotFoundError(f"Input file does not exist: {input_path}")

    if suffix == ".pdf":
        pages_text = _parse_pdf(input_path, images_dir)
    else:
        pages_text = _parse_pptx(input_path, images_dir)

    if not any(text.strip() for text in pages_text):
        raise RuntimeError("Parse result is empty (no parsable text at all)")

    # Assemble the final linear text stream (--- PAGE N --- on its own line,
    # blank line between pages)
    parts: list[str] = []
    for page_no, text in enumerate(pages_text, start=1):
        parts.append(f"--- PAGE {page_no} ---")
        if text.strip():
            parts.append(text)
        parts.append("")  # blank line between pages so placeholders and markers each stay on their own line
    full_text = "\n".join(parts).rstrip() + "\n"

    # Write the parsed file in one shot (after all dedup, §5.1)
    parsed_text_path = output_dir / parsed_name
    try:
        with open(parsed_text_path, "w", encoding="utf-8") as f:
            f.write(full_text)
        logger.info("%s written (%d chars, %d pages)",
                    parsed_name, len(full_text), len(pages_text))
    except Exception as exc:
        raise RuntimeError(f"Failed to write {parsed_name}: {exc}") from exc
    return full_text
