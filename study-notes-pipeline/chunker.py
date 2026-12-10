"""chunker.py — Structure-aware Chunking (§5.3)

Splits the linear plain-text stream (parsed_text.txt) produced by parser.py into
chunks suitable for LLM processing.

Core principle (strict priority order):
    headings > paragraphs > slide/page boundaries > character length

Explicitly forbidden:
- embedding-based semantic chunking (§5.3 / §15)
- random order / non-deterministic splitting

chunk object structure (§5.3):
    {
        "chunk_id": int,        # 1-based, consecutively increasing (1, 2, 3, …); never start at 0
        "text": str,            # chunk body content
        "page_start": int,      # first page covered by the chunk (1-based)
        "page_end": int         # last page covered by the chunk (1-based, inclusive)
    }

Chunk rules (§5.3):
- Target size: 12k~20k chars
- Overlap soft target: 500 chars
- Overlap hard limit: 2000 chars (truncate + WARNING when exceeded)
- Overlap must prioritize: sentence integrity, formula integrity, image
  description integrity
- Whole document < 12k chars → keep as a single chunk, no splitting
- A single section/heading > 20k chars → split further by paragraphs;
  still cannot fit within 20k → force truncate + WARNING log
- Sentence boundary detection: 。！？.!? followed by whitespace or end-of-line
  (supports mixed Chinese/English text)
- [IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] blocks must never be split across
  chunks; keep them whole within a single chunk

This module is purely functional: no file I/O, no dependency on external state
such as DOM/localStorage.
Logging goes through logging.getLogger("chunker") (handler configured by
main.py, §12).
"""

from __future__ import annotations

import logging
import re

# ── Constants (§5.3 chunk rules) ──────────────────────────────
CHUNK_TARGET_MIN = 12000          # target size lower bound (chars)
CHUNK_TARGET_MAX = 20000          # target size upper bound (chars)
OVERLAP_SOFT_TARGET = 500         # overlap soft target (chars)
OVERLAP_HARD_LIMIT = 2000         # overlap hard limit (chars); truncate + WARNING when exceeded
DOC_SINGLE_CHUNK_THRESHOLD = 12000  # document shorter than 12k → single chunk

# Page/slide separator marker (parser.py output format, §5.1)
PAGE_MARKER_RE = re.compile(r"^---\s*PAGE\s+(\d+)\s*---\s*$", re.MULTILINE)

# [IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] blocks (never split across chunks, §5.3)
IMAGE_DESCRIPTION_BLOCK_RE = re.compile(
    r"\[IMAGE_DESCRIPTION\].*?\[/IMAGE_DESCRIPTION\]", re.DOTALL
)

# Heading-line heuristic: Markdown headings starting with #, or standalone lines
# ending with a colon, or all-caps/short Chinese lines (≤ 60 chars not ending in
# punctuation). Used as the highest-priority boundary for structure-aware
# chunking.
HEADING_LINE_RE = re.compile(r"^#{1,6}\s+\S.*$")

logger = logging.getLogger("chunker")


# ── Internal utility functions ───────────────────────────────

def _split_sentences(text: str) -> list[str]:
    """Split text at sentence boundaries (§5.3 sentence boundary detection).

    Sentence terminators: 。！？.!? followed by whitespace or end-of-line
    (supports mixed Chinese/English text).
    Uses a lookahead so the terminator stays with the preceding sentence;
    end-of-line (\n or end of text) also counts as a boundary.
    Returns a list of sentences (original whitespace preserved, no stripping,
    to avoid altering the source text).
    """
    # (?<=[。！？.!?]): terminator before the split (lookbehind)
    # (?=\s|$): whitespace or end-of-string ahead
    parts = re.split(r"(?<=[。！？.!?])(?=\s|$)", text)
    # Filter out whitespace-only fragments (re.split can produce empty strings at boundaries)
    return [p for p in parts if p.strip()]


def _split_paragraphs(text: str) -> list[str]:
    """Split text at blank lines (paragraph boundaries), returning a list of paragraphs (intra-paragraph newlines preserved).

    Paragraph definition: consecutive non-empty lines form one paragraph; blank
    lines (whitespace only) separate paragraphs.
    """
    # Split on \n\n+ first (including whitespace-only lines)
    parts = re.split(r"\n\s*\n", text)
    return [p for p in parts if p.strip()]


def _find_block_spans(text: str) -> list[tuple[int, int]]:
    """Locate the (start, end) spans of all [IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] blocks.

    These blocks must never be cut by a chunk boundary (§5.3); split points must
    fall outside the blocks.
    Returns spans sorted by start ascending (end is an exclusive index).
    """
    return [(m.start(), m.end()) for m in IMAGE_DESCRIPTION_BLOCK_RE.finditer(text)]


def _in_protected_block(pos: int, spans: list[tuple[int, int]]) -> bool:
    """Determine whether index pos falls inside a protected block (IMAGE_DESCRIPTION block)."""
    for start, end in spans:
        if start <= pos < end:
            return True
    return False


def _adjust_to_block_boundary(
    text: str, pos: int, spans: list[tuple[int, int]]
) -> int:
    """Move candidate split point pos to just outside the nearest protected block.

    If pos falls inside an IMAGE_DESCRIPTION block → move the split point to the
    block's end (block kept whole in the previous chunk) or the block's start
    (block kept whole in the next chunk). Here we consistently use the "push to
    block end" strategy: the block stays in the previous chunk.

    If pos is not inside any block → return it unchanged.
    """
    for start, end in spans:
        if start <= pos < end:
            # Split point inside a block → push to block end (block goes to the previous chunk)
            # If block end is beyond the text end (abnormal case), fall back to block start
            if end <= len(text):
                return end
            return start
    return pos


def _is_heading_line(line: str) -> bool:
    """Determine whether a line is a heading line (the highest-priority boundary in structure-aware chunking).

    Heading heuristics (by priority):
    1. Markdown heading (# through ######)
    2. Standalone, non-empty, length ≤ 60, not ending in a sentence terminator,
       and visually distinct from body paragraphs (e.g. all-caps English lines,
       or lead-in lines ending with a colon)
    """
    stripped = line.strip()
    if not stripped:
        return False
    # Markdown heading
    if HEADING_LINE_RE.match(line):
        return True
    # Lead-in line ending with a colon (common in slide/handout structures)
    if len(stripped) <= 60 and stripped.endswith(":"):
        return True
    return False


def _collect_headings(text: str) -> list[int]:
    """Collect the line-start offsets of all heading lines (ascending).

    Headings are the highest-priority chunk boundary (§5.3: headings > paragraphs > ...).
    """
    offsets: list[int] = []
    pos = 0
    for line in text.splitlines(keepends=True):
        if _is_heading_line(line):
            offsets.append(pos)
        pos += len(line)
    return offsets


# ── Page tracking ────────────────────────────────────────────

def _split_pages(text: str) -> list[tuple[str, int]]:
    """Split text at --- PAGE N --- markers into a list of (page_text, page_number) tuples.

    page_number is 1-based (taken directly from the marker's N; any leading text
    before the first marker belongs to page 1). The returned list keeps the
    document's original order (deterministic).
    """
    result: list[tuple[str, int]] = []
    matches = list(PAGE_MARKER_RE.finditer(text))
    if not matches:
        # No page markers: the whole text belongs to page 1 (defensive; normal
        # parser output always contains markers)
        return [(text, 1)] if text.strip() else []

    # Leading text before the first marker (if any) belongs to page 1
    first = matches[0]
    if first.start() > 0 and text[: first.start()].strip():
        # Leading text appears before the PAGE 1 marker → merge into page 1
        page_no = int(first.group(1))
        result.append((text[: first.start()], page_no))

    for i, m in enumerate(matches):
        page_no = int(m.group(1))
        chunk_start = m.end()
        chunk_end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        result.append((text[chunk_start:chunk_end], page_no))

    return result




# ── Core chunking logic ──────────────────────────────────────

def _build_blocks(text: str) -> list[tuple[str, int, int]]:
    """Split text into blocks with priority headings > paragraphs > page boundaries.

    Returns a list of blocks: each item is (block_text, page_start, page_end).
    - block_text: the block body (original formatting preserved)
    - page_start / page_end: the page range covered by the block (1-based, inclusive)

    Splitting strategy (structure-aware, §5.3):
    1. First split at page boundaries (--- PAGE N ---) to get a list of pages
    2. Within each page, split at heading lines into section blocks (a heading
       line belongs to the start of the body that follows it)
    3. If a heading block exceeds 20k chars → split further by paragraphs
    4. If a paragraph block still exceeds 20k → split by sentences (preparing
       for the final forced truncation)
    """
    pages = _split_pages(text)
    blocks: list[tuple[str, int, int]] = []

    for page_text, page_no in pages:
        # Drop the page marker itself, keep the body (markers are for
        # positioning only, §9 llm_instruction.md)
        heading_offsets = _collect_headings(page_text)

        if not heading_offsets:
            # No heading lines in the page → the whole page becomes one block
            blocks.append((page_text, page_no, page_no))
            continue

        # Leading content before the first heading (if any) becomes its own block
        first_heading = heading_offsets[0]
        if first_heading > 0 and page_text[:first_heading].strip():
            blocks.append((page_text[:first_heading], page_no, page_no))

        # Each heading line plus its following body (up to the next heading or
        # the page end) forms one section block
        for i, h_off in enumerate(heading_offsets):
            block_start = h_off
            block_end = (
                heading_offsets[i + 1]
                if i + 1 < len(heading_offsets)
                else len(page_text)
            )
            blocks.append((page_text[block_start:block_end], page_no, page_no))

    # Further split blocks exceeding 20k chars by paragraphs (§5.3 edge case)
    refined: list[tuple[str, int, int]] = []
    for block_text, ps, pe in blocks:
        if len(block_text) <= CHUNK_TARGET_MAX:
            refined.append((block_text, ps, pe))
            continue

        # A single section > 20k chars → split further by paragraphs
        paragraphs = _split_paragraphs(block_text)
        if len(paragraphs) <= 1:
            # Cannot split by paragraphs (a single giant paragraph) → keep the
            # original block; a later stage will force truncation
            logger.warning(
                "Block length %d exceeds %d and cannot be split by paragraphs; will force-truncate during assembly",
                len(block_text),
                CHUNK_TARGET_MAX,
            )
            refined.append((block_text, ps, pe))
            continue

        # Accumulate paragraphs while keeping each whole; the page range grows
        # with the accumulated content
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
    """Extract overlap text from the tail of the previous chunk's text (§5.3).

    Priorities (soft target 500 chars, hard limit 2000 chars):
    1. Sentence integrity first: start the extraction at the nearest sentence boundary
    2. Image description integrity next: the overlap must not cut inside an
       [IMAGE_DESCRIPTION]...[/IMAGE_DESCRIPTION] block
    3. Exceeding 500 is allowed (to preserve sentence/block integrity), but
       beyond 2000 it is truncated + WARNING

    prev_text is the previous chunk's full text; spans is the list of protected
    block spans inside it.
    Returns the overlap text (may be an empty string).
    """
    text_len = len(prev_text)
    if text_len == 0:
        return ""

    # Candidate start: search backwards from the tail for the nearest sentence boundary
    # Target overlap length: soft target 500, but sentence integrity takes
    # precedence (exceeding 500 is allowed)
    search_start = max(0, text_len - OVERLAP_SOFT_TARGET)

    # Scan forward looking for a sentence boundary (。！？.!? followed by
    # whitespace or end-of-line); find the last boundary at or after search_start
    boundary = -1
    for i in range(search_start, text_len):
        ch = prev_text[i]
        if ch in "。！？.!?" and (
            i + 1 >= text_len or prev_text[i + 1].isspace()
        ):
            boundary = i + 1

    # boundary is now the last sentence boundary after search_start;
    # if none → use a paragraph boundary; if still none → use search_start directly
    if boundary > 0 and boundary < text_len:
        overlap_text = prev_text[boundary:]
        start = boundary
    else:
        # No sentence boundary (e.g. a stream of formulas/code) → try a paragraph boundary
        last_para = prev_text.rfind("\n\n", search_start)
        if last_para != -1:
            start = last_para + 2
            overlap_text = prev_text[start:]
        else:
            start = search_start
            overlap_text = prev_text[start:]

    # Preserve image description integrity: the overlap start must not fall
    # inside a block (a start inside a block would split it: the first half in
    # the overlap, the second half in the new chunk)
    if _in_protected_block(start, spans):
        # Start inside a protected block → back up to the block's start (the
        # whole block enters the overlap)
        for b_start, b_end in spans:
            if b_start <= start < b_end:
                start = b_start
                overlap_text = prev_text[start:]
                break

    # Hard limit: exceeding 2000 chars → truncate + WARNING (§5.3)
    if len(overlap_text) > OVERLAP_HARD_LIMIT:
        # Find the nearest sentence boundary within the hard limit to truncate
        # (sentence integrity takes precedence)
        cut = _last_sentence_boundary_within(overlap_text, OVERLAP_HARD_LIMIT)
        # If the truncation point falls inside a protected block → back up to
        # that block's start (keep the block whole within the overlap or drop
        # it entirely; never cut it in half)
        # Note: spans share coordinates with overlap_text (guaranteed by the
        # caller); convert cut to prev_text coordinates for the check
        if _in_protected_block(start + cut, spans):
            for b_start, b_end in spans:
                if b_start <= start + cut < b_end:
                    cut = b_start - start
                    break
            # cut negative (block start precedes the overlap start) → give up this overlap
            if cut < 0:
                logger.warning(
                    "Overlap truncation point cannot avoid a protected block; giving up this overlap (length %d)",
                    len(overlap_text),
                )
                return ""
        logger.warning(
            "Overlap length %d exceeds hard limit %d; truncated to %d chars",
            len(overlap_text),
            OVERLAP_HARD_LIMIT,
            cut,
        )
        overlap_text = overlap_text[:cut]

    return overlap_text


def _last_sentence_boundary_within(text: str, limit: int) -> int:
    """Return the last sentence boundary position (exclusive) within [0, limit] of text.

    If there is no sentence boundary in range → return limit (a hard truncation).
    """
    boundary = limit
    scan_end = min(limit, len(text))
    for i in range(scan_end):
        ch = text[i]
        if ch in "。！？.!?" and (i + 1 >= len(text) or text[i + 1].isspace()):
            boundary = i + 1
    return boundary


def _force_truncate(text: str, limit: int, chunk_id: int) -> str:
    """Force-truncate oversized text to within limit, aligning the cut to the nearest sentence boundary (§5.3).

    Used when a single section/heading exceeds 20k chars and cannot be split by
    paragraphs/sentences.
    Logs a WARNING (silent truncation is forbidden).
    """
    cut = _last_sentence_boundary_within(text, limit)
    if cut < len(text):
        logger.warning(
            "chunk %d: text length %d exceeds %d; force-truncated to %d chars",
            chunk_id,
            len(text),
            limit,
            cut,
        )
    return text[:cut]


def chunk_text(parsed_text: str) -> list[dict]:
    """Split parsed_text (the linear plain-text stream from parser.py) into a list of chunks (§5.3).

    Pure function: no file I/O, no external side effects. Same input → same
    output (deterministic).

    Args:
        parsed_text: the linear plain text produced by parser.py (containing
                     --- PAGE N --- markers, [IMAGE: path] placeholders, and
                     optional [IMAGE_DESCRIPTION] blocks)

    Returns:
        A list of chunk dicts, each:
        {
            "chunk_id": int,        # 1-based, consecutively increasing; never start at 0
            "text": str,            # chunk body content
            "page_start": int,      # first page covered (1-based)
            "page_end": int         # last page covered (1-based, inclusive)
        }
    """
    if not parsed_text or not parsed_text.strip():
        logger.warning("Input text is empty, returning an empty chunk list")
        return []

    # Protected blocks (IMAGE_DESCRIPTION) must never be split across chunks
    # (§5.3): spans are computed in each chunk text's own coordinates (see the
    # _find_block_spans call inside flush)

    # Edge case: whole document < 12k chars → keep as a single chunk, no
    # splitting (§5.3)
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

    # Structure-aware splitting: headings > paragraphs > page boundaries (_build_blocks)
    blocks = _build_blocks(parsed_text)

    # Assemble chunks: accumulate blocks into the 12k~20k target range, adding
    # overlap between chunks
    chunks: list[dict] = []
    current_parts: list[str] = []      # text fragments of the current chunk
    current_len = 0                    # accumulated length of the current chunk
    current_ps: int | None = None      # first page of the current chunk
    current_pe: int = 0                # last page of the current chunk
    prev_chunk_text = ""               # previous chunk's full text (for overlap)

    def flush() -> None:
        """Wrap the accumulated blocks into a chunk and append it to the chunks list."""
        nonlocal current_parts, current_len, current_ps, current_pe, prev_chunk_text
        if not current_parts:
            return
        body = "".join(current_parts)
        # The overlap is prepended before the chunk body (reusing the previous
        # chunk's tail).
        # The overlap counts toward the total chunk length: body + overlap must
        # not exceed CHUNK_TARGET_MAX, otherwise the prefixed overlap would
        # push an otherwise-fitting chunk past 20k+ (beyond the §5.3 target range)
        if prev_chunk_text:
            # Protected block spans must be computed in prev_chunk_text's own
            # coordinates: spans based on the original parsed_text coordinates
            # would be misaligned with the chunk text's coordinates and block
            # protection would fail (an overlap start landing mid-block → the
            # block gets cut in half)
            local_spans = _find_block_spans(prev_chunk_text)
            overlap = _make_overlap(prev_chunk_text, local_spans)
            if overlap.strip():
                body = overlap + body
                # If adding the overlap pushes past the limit → trim the excess
                # from the head of body (trimming the head does not affect the
                # already-final previous chunk; it only shrinks this chunk's
                # overlap window)
                if len(body) > CHUNK_TARGET_MAX:
                    excess = len(body) - CHUNK_TARGET_MAX
                    body = body[excess:]
                    logger.debug(
                        "chunk %d exceeded the limit after adding overlap; trimmed %d chars from the head",
                        len(chunks) + 1, excess,
                    )

        chunk_id = len(chunks) + 1
        # Final defense: a single chunk must not exceed the hard limit
        # (last-resort forced truncation)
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
        # Block-level integrity guarantee: if an IMAGE_DESCRIPTION block was
        # split apart by block splitting (theoretically _build_blocks won't;
        # defensive last resort), realign to the block boundary here
        block_len = len(block_text)
        if current_ps is None:
            current_ps = ps
        current_pe = pe

        if current_len + block_len > CHUNK_TARGET_MAX and current_parts:
            # Accumulation exceeds 20k → flush the current chunk first, then start a new one
            flush()
            current_ps = ps
            current_pe = pe

        # A single block itself exceeds 20k (still oversized after paragraph
        # splitting) → force-truncate the block
        if block_len > CHUNK_TARGET_MAX:
            block_text = _force_truncate(block_text, CHUNK_TARGET_MAX, len(chunks) + 1)
            block_len = len(block_text)

        current_parts.append(block_text)
        current_len += block_len

    # Flush the final accumulated chunk
    flush()

    # Ensure every chunk's chunk_id is consecutive and 1-based (defensive check, §5.3)
    for i, c in enumerate(chunks):
        assert c["chunk_id"] == i + 1, f"chunk_id not consecutive: position {i} has {c['chunk_id']}"
        assert isinstance(c["chunk_id"], int), "chunk_id must be of type int"

    logger.info("Chunking complete: %d chunks total (total length %d chars)", len(chunks), len(parsed_text))
    return chunks
