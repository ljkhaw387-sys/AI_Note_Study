"""merger.py — Deterministic Chunk Result Merging (§5.6 / §5.7 / §5.10)

Merges the per-chunk LLM outputs (ChunkOutputSchema-shaped dicts) into the
final data.json, and builds the inverted index for search_index.json.

Core constraints (§5.6):
- The merge must be deterministic; additional LLM calls are forbidden
- Semantic / embedding / fuzzy matching is forbidden (grouping only when
  normalized headings match exactly)
- Output size limits: bullets ≤ 8, examples ≤ 3, formulas ≤ 5 (keep the first
  N plus a WARNING when exceeded)
- Same input + same config → stable JSON structure (random ordering / unordered
  traversal forbidden)

Merge flow (§5.6 steps 1-8):
    1. normalize headings (normalize_text, imported from schemas.py; local
       redefinition forbidden)
    2. group identical normalized headings (in ascending chunk_id order, for
       determinism)
    3. deduplicate bullets / examples (exact string matching; keep
       first-appearance order)
    4. merge formulas (exact string matching; keep first-appearance order)
    5. synthesize the final section summary (deterministic merge logic,
       ≤ 200 chars; truncate at the nearest sentence boundary when too long,
       with a DEBUG log; LLM compression forbidden)
    6. assign section_index (sequential from 0 in output order)
    7. assign source_chunks (record the source chunk_ids, 1-based)
    8. assign page_range ([min(page_start), max(page_end)], 1-based, inclusive)

search_index (§5.10):
- Indexes only summary + bullets (joined) + examples (joined)
- Explicitly excluded: code_blocks, formulas, images.description, heading /
  raw_heading
- Tokenization: regex \\w+ extracts English and digits; Chinese is split per
  single character
- Values are 0-based section_index, ascending and deduplicated

Logging goes through logging.getLogger("merger") (main.py configures the
handler, §12).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from schemas import DataSchema, SectionSchema, normalize_text

logger = logging.getLogger("merger")

# ── Constants (§5.6 output size limits / §5.7 field conventions) ──────────
BULLETS_MAX = 8            # maximum number of bullets
EXAMPLES_MAX = 3           # maximum number of examples
FORMULAS_MAX = 5           # maximum number of formulas
SUMMARY_MAX_CHARS = 200    # maximum summary length (overlong text is truncated at a sentence boundary)
DOC_SUMMARY_MAX_CHARS = 1200  # document_summary limit (overall review summary)

# Sentence-ending characters (mixed Chinese/English, kept consistent with chunker.py)
_SENTENCE_END_CHARS = "。！？.!?"

# ── Top-level chapter derivation (deterministic, no LLM calls) ─────────
# Numbering prefix of raw_heading → top-level chapter name mapping:
#   "1.0"/"1.1"/"1.5.2" → "Task 1" (first top-level number)
#   "2.0"/"2.9"        → "Task 2"
# Sections without a numbering prefix (Introduction, etc.) go into
# "Document Overview"; numbers beyond the known top level extend dynamically
# (Task 3, Task 4…); determinism is guaranteed by input order.
# (_CHAPTER_DEFAULT holds the Chinese label "文档概览", i.e. "Document
# Overview", as the runtime value written into data.json.)
_CHAPTER_DEFAULT = "文档概览"


def _derive_chapter(raw_heading: str) -> str:
    """Deterministically derive the top-level chapter name from a raw_heading's numbering prefix.

    Rules (pure string processing; semantic / embedding forbidden):
    - Leading "N." or "N.M..." (N an integer, '.' must directly follow N) →
      f"Task {N}"
      Examples: "1.0 Data Generation" → Task 1; "2.9 Discussion" → Task 2
    - Otherwise (no numbering prefix: Introduction, Discussion, etc.) → Document Overview
    """
    m = re.match(r"^(\d+)\.", raw_heading.strip())
    if m:
        return f"Task {m.group(1)}"
    return _CHAPTER_DEFAULT


def _build_chapters(final_sections: list[dict]) -> list[dict]:
    """Aggregate section_index values by the chapter field, producing the top-level chapter list (deterministic).

    Returns: [{"name": "Task 1", "section_indices": [1, 2, ...]}, ...]
    Order: by the first appearance of each chapter's first section (input
    order guarantees determinism).
    """
    order: list[str] = []
    by_chapter: dict[str, list[int]] = {}
    for s in final_sections:
        ch = s["chapter"]
        if ch not in by_chapter:
            by_chapter[ch] = []
            order.append(ch)
        by_chapter[ch].append(s["section_index"])
    return [{"name": name, "section_indices": by_chapter[name]} for name in order]


def _build_document_summary(final_sections: list[dict]) -> str:
    """Deterministically build the whole-document review summary (LLM calls forbidden, in the spirit of §5.6).

    Structure: one "raw_heading: summary" entry per section, joined in order;
    when the joined text exceeds DOC_SUMMARY_MAX_CHARS it is truncated at the
    nearest sentence boundary (reusing _truncate_to_sentence_boundary, the
    same logic as for section summaries).
    """
    parts: list[str] = []
    for s in final_sections:
        heading = s["raw_heading"].strip() if s.get("raw_heading") else ""
        summary = (s.get("summary") or "").strip()
        if not summary:
            continue
        if heading:
            parts.append(f"{heading}：{summary}")
        else:
            parts.append(summary)
    if not parts:
        return ""
    joined = "\n".join(parts)
    if len(joined) <= DOC_SUMMARY_MAX_CHARS:
        return joined
    # Overlong → truncate at the nearest sentence boundary (same truncation strategy as section summaries, deterministic)
    return _truncate_summary_at_sentence(joined, DOC_SUMMARY_MAX_CHARS)


# ── Internal utility functions ─────────────────────────────────────────

def _dedup_preserve_order(items: list[str]) -> list[str]:
    """Exact string-match deduplication preserving first-appearance order (§5.6 steps 3/4).

    Uses a dict (insertion-ordered since Python 3.7) for O(n) dedup;
    determinism is guaranteed by input order.
    """
    return list(dict.fromkeys(items))


def _truncate_summary_at_sentence(summary: str, limit: int = SUMMARY_MAX_CHARS) -> str:
    """Truncate a summary to at most limit characters, aligning the cut to the nearest sentence boundary (§5.6 step 5).

    If the truncated result is empty (no sentence boundary) → fall back to a
    hard truncation.
    Logs a DEBUG record (LLM compression calls forbidden).
    The limit is customizable (document_summary reuses this logic with a
    larger cap).
    """
    if len(summary) <= limit:
        return summary

    # Find the last sentence boundary within [0, limit] (an end character followed by whitespace or end of string)
    cut = limit
    for i in range(limit):
        ch = summary[i]
        if ch in _SENTENCE_END_CHARS and (
            i + 1 >= len(summary) or summary[i + 1].isspace()
        ):
            cut = i + 1

    truncated = summary[:cut].rstrip()
    if not truncated:
        # No sentence boundary → hard truncation (defensive fallback)
        truncated = summary[:limit].rstrip()

    logger.debug(
        "summary length %d exceeds %d; truncated at a sentence boundary (%d chars)",
        len(summary),
        limit,
        len(truncated),
    )
    return truncated


def _merge_summary(summaries: list[str]) -> str:
    """Deterministic summary merge (§5.6 step 5).

    Strategy: deduplicate then join (one of the allowed strategies); when
    longer than 200 characters, truncate at the nearest sentence boundary.
    Forbidden: additional API calls / recursive summarization / semantic synthesis.
    """
    deduped = _dedup_preserve_order([s.strip() for s in summaries if s.strip()])
    if not deduped:
        return ""
    if len(deduped) == 1:
        return _truncate_summary_at_sentence(deduped[0])
    joined = " ".join(deduped)
    return _truncate_summary_at_sentence(joined)


def _merge_images(image_lists: list[list[dict]]) -> list[dict]:
    """Merge the images lists of multiple chunks: deduplicate by exact path match, keep first appearance.

    For images with the same path, the first non-empty description is kept
    (if a later chunk carries a more detailed description while the first one
    is empty, the first non-empty value wins; order determinism is guaranteed
    by input order).
    """
    merged: dict[str, dict] = {}
    for images in image_lists:
        for img in images:
            path = img.get("path", "")
            if not path:
                continue
            if path in merged:
                # Already present → backfill the description only if the existing one is empty and the new one is not
                if not merged[path].get("description") and img.get("description"):
                    merged[path]["description"] = img["description"]
            else:
                merged[path] = {
                    "path": path,
                    "description": img.get("description", ""),
                }
    return list(merged.values())


def _merge_code_blocks(block_lists: list[list[dict]]) -> list[dict]:
    """Merge the code_blocks of multiple chunks: deduplicate by exact (language, code) match, keep first appearance."""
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
    """Truncate a list to limit entries (keeping the first N); log a WARNING when exceeded (§5.6)."""
    if len(items) > limit:
        logger.warning(
            "section %r: %s count %d exceeds the cap of %d, keeping the first %d",
            section_heading,
            field_name,
            len(items),
            limit,
            limit,
        )
        return items[:limit]
    return items


# ── Main merge entry point ─────────────────────────────────────────────

def merge_chunk_results(
    chunk_results: list[dict],
    chunks: list[dict],
    title: str,
    source_file: str,
    file_meta: dict[int, str] | None = None,
) -> dict:
    """Merge all chunk LLM outputs into a DataSchema-validated data.json dict (§5.6 / §5.7).

    Parameters:
        chunk_results: list of ChunkOutputSchema-shaped dicts, each
            {"chunk_id": int, "sections": [ChunkSectionSchema-shaped dict]}
            (chunk_id is global and 1-based: in multi-file mode main.py offsets
            it by file order; in single-file mode it matches chunker.py output)
        chunks: chunk metadata list from chunker.py (already carrying global
            chunk_id), each {"chunk_id": int, "text": str, "page_start": int,
            "page_end": int}
        title: document title (obtained by main.py via parser.extract_title())
        source_file: relative path (always forward slashes, e.g.
            "library/<subject>/input/source.pdf")
        file_meta: mapping of chunk_id → input file relative path for
            multi-file incremental mode; when None (single-file mode) every
            section's source_file falls back to the source_file parameter

    Returns:
        The complete data.json dict, validated through DataSchema (Pydantic v2)
        and returned via model_dump.

    Raises:
        On merger.py failure (e.g. a completely invalid input structure) →
        raises an exception, mapped by main.py to exit(6).
    """
    # chunk_id → (page_start, page_end) mapping (from chunker.py metadata, §5.6 step 8)
    chunk_meta: dict[int, dict] = {
        int(c["chunk_id"]): c for c in chunks
    }

    # Deterministic input ordering: ascending chunk_id (§5.6 step 2; unordered traversal forbidden)
    sorted_results = sorted(chunk_results, key=lambda r: int(r.get("chunk_id", 0)))

    # ── Steps 1 + 2: normalize headings + group identical normalized headings ──
    # Grouping structure: normalized_heading → (chunk_id, source_file, section dict)
    # (ascending chunk_id; source_file = the input file the chunk belongs to,
    # used by multi-file incremental mode)
    # Order across groups: first-appearance order (determinism guaranteed
    # by input order)
    # The same normalized heading appearing across files → merged into one
    # section automatically (this is how the "already existing chapter" rule is
    # implemented: "1.2 Loss Function" in a new file merges into the same-named
    # section of the old file instead of opening a new section)
    groups: dict[str, list[tuple[int, str, dict]]] = {}
    group_order: list[str] = []  # records the first-appearance order of normalized headings

    for result in sorted_results:
        chunk_id = int(result.get("chunk_id", 0))
        chunk_source = (file_meta or {}).get(chunk_id, source_file) or source_file
        sections = result.get("sections", []) or []
        for section in sections:
            raw_heading = str(section.get("raw_heading", "") or "")
            # Step 1: normalize the heading (schemas.normalize_text, idempotent)
            heading = normalize_text(raw_heading)
            if heading not in groups:
                groups[heading] = []
                group_order.append(heading)
            # Step 2: append in ascending chunk_id order (sorted_results already guarantees global ordering)
            groups[heading].append((chunk_id, chunk_source, section))

    # ── Steps 3-8: merge each group into a final section ──
    final_sections: list[dict] = []

    for heading in group_order:
        entries = groups[heading]  # already ascending by chunk_id (step 2)
        # The input file this section first appeared in (used for the multi-file badge)
        section_source_file = entries[0][1] if entries else source_file

        # Extract the content fields of each source section (all traversed in ascending chunk_id order, deterministic)
        summaries: list[str] = []
        bullets: list[str] = []
        examples: list[str] = []
        formulas: list[str] = []
        image_lists: list[list[dict]] = []
        code_block_lists: list[list[dict]] = []
        raw_headings: list[str] = []

        for chunk_id, _chunk_source, section in entries:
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

        # Step 3: exact-match dedup of bullets / examples (first-appearance order preserved)
        merged_bullets = _dedup_preserve_order(bullets)
        merged_examples = _dedup_preserve_order(examples)

        # Step 4: exact-match dedup of formulas (first-appearance order preserved)
        merged_formulas = _dedup_preserve_order(formulas)

        # Step 5: deterministic summary merge (≤ 200 chars; truncate at a sentence boundary when overlong)
        merged_summary = _merge_summary(summaries)

        # Merge images / code_blocks (exact-match dedup, keep first appearance)
        merged_images = _merge_images(image_lists)
        merged_code_blocks = _merge_code_blocks(code_block_lists)

        # raw_heading: keep the first source's original heading (original case and punctuation preserved, §5.5)
        raw_heading = raw_headings[0] if raw_headings else ""

        # Top-level chapter assignment (deterministic derivation: numbering prefix "1.x" → Task 1; no numbering → Document Overview)
        chapter = _derive_chapter(raw_heading)

        # Step 7: source_chunks = list of source chunk_ids (1-based, deduplicated preserving order)
        source_chunks = _dedup_preserve_order(
            [str(cid) for cid, _, _ in entries]
        )
        source_chunks = [int(cid) for cid in source_chunks]

        # Step 8: page_range = [min(page_start), max(page_end)] (1-based, inclusive)
        page_starts: list[int] = []
        page_ends: list[int] = []
        for cid in source_chunks:
            meta = chunk_meta.get(cid)
            if meta is not None:
                page_starts.append(int(meta["page_start"]))
                page_ends.append(int(meta["page_end"]))
        # Defensive fallback: fall back to page 1 when chunk metadata is missing (never happens in the normal flow)
        page_range = [
            min(page_starts) if page_starts else 1,
            max(page_ends) if page_ends else 1,
        ]

        # Step 6: section_index is determined by output order and assigned uniformly after the assembly loop

        # Output size limits (§5.6): keep the first N plus a WARNING when exceeded
        merged_bullets = _cap_list(merged_bullets, BULLETS_MAX, "bullets", heading)
        merged_examples = _cap_list(merged_examples, EXAMPLES_MAX, "examples", heading)
        merged_formulas = _cap_list(merged_formulas, FORMULAS_MAX, "formulas", heading)

        final_sections.append(
            {
                "section_index": 0,  # placeholder; assigned uniformly outside the loop (step 6)
                "heading": heading,
                "raw_heading": raw_heading,
                "summary": merged_summary,
                "bullets": merged_bullets,
                "examples": merged_examples,
                "formulas": merged_formulas,
                "images": merged_images,
                "code_blocks": merged_code_blocks,
                "source_chunks": source_chunks,
                "source_file": section_source_file,
                "page_range": page_range,
                "chapter": chapter,
            }
        )

    # Step 6: assign section_index sequentially from 0 in output order (0, 1, 2, …)
    for i, section in enumerate(final_sections):
        section["section_index"] = i

    # Review enhancements (deterministic, no LLM calls):
    # - chapters: top-level chapter aggregation (Task 1 / Task 2 / Document Overview)
    # - document_summary: the whole-document review summary
    chapters = _build_chapters(final_sections)
    document_summary = _build_document_summary(final_sections)

    # Top-level fields (§5.7 field conventions)
    # generated_at: UTC ISO8601; datetime.utcnow() is forbidden (deprecated in Python 3.12+)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # source_file: relative path, always using forward slashes (defensive normalization)
    normalized_source = source_file.replace("\\", "/")

    data = {
        "title": title,
        "source_file": normalized_source,
        "generated_at": generated_at,
        "total_sections": len(final_sections),
        "sections": final_sections,
        "document_summary": document_summary,
        "chapters": chapters,
    }

    # DataSchema Pydantic v2 validation (§5.5: all LLM output must pass validation)
    # A validation failure raises ValidationError, mapped by main.py to exit(6)
    validated = DataSchema.model_validate(data)

    logger.info(
        "merge complete: %d chunk results → %d sections",
        len(chunk_results),
        len(final_sections),
    )
    return validated.model_dump()


# ── Search Index (§5.10) ─────────────────────────────────────

# Tokenization: \w+ extracts English and digits; Chinese is split per single character (§5.10 tokenization rules)
_ENGLISH_TOKEN_RE = re.compile(r"\w+")
# Chinese range: CJK Unified Ideographs (base block + Extension A, covering common Chinese text)
_CJK_RE = re.compile(r"[一-鿿㐀-䶿]")


def tokenize_text(text: str) -> list[str]:
    """§5.10 tokenization rules: regex \\w+ extracts English and digits; Chinese is split per single character.

    Deterministic: same input → same output (order is guaranteed by the regex
    scan order).
    Example: "TCP 拥塞控制 cwnd" (TCP congestion control) → ["tcp", "拥", "塞", "控", "制", "cwnd"]
    """
    tokens: list[str] = []
    # First split into contiguous word segments via \w+ (Chinese included: \w
    # matches Unicode letters in Python re)
    # Lowercase uniformly: inverted-index keys must match the lower() result of
    # the frontend query tokenization (case-insensitive matching)
    for segment in _ENGLISH_TOKEN_RE.findall(text.lower()):
        # Within each segment: contiguous Chinese is split per character; the rest (English/digits) is kept whole
        buffer: list[str] = []
        for ch in segment:
            if _CJK_RE.match(ch):
                # Hit a Chinese character → flush the buffered non-Chinese part first, then emit the single character
                if buffer:
                    tokens.append("".join(buffer))
                    buffer = []
                tokens.append(ch)
            else:
                buffer.append(ch)
        if buffer:
            tokens.append("".join(buffer))
    return tokens


# Section fields included in the search index (§5.10 revision: raw_heading
# added so that "the words in each chapter" — chapter headings themselves —
# are searchable; code text added on user request so that words inside
# code blocks are searchable too).
# formulas / images.path remain explicitly excluded.
SEARCH_INDEXED_FIELDS = ("raw_heading", "summary", "bullets", "examples")


def _code_block_text(code_blocks: object) -> str:
    """Flatten code_blocks (list of {language, code}) into one indexable string.

    Includes the language tags and the verbatim code text; corrupt entries
    (non-dict / missing fields) contribute nothing instead of raising.
    """
    if not isinstance(code_blocks, list):
        return ""
    parts: list[str] = []
    for cb in code_blocks:
        if not isinstance(cb, dict):
            continue
        lang = str(cb.get("language") or "")
        code = str(cb.get("code") or "")
        parts.append(lang + " " + code)
    return " ".join(parts)


def build_search_index_from_data(data: dict) -> dict:
    """Automatically build the inverted index search_index.json from data.json (§5.10).

    Indexed fields (SEARCH_INDEXED_FIELDS):
    - raw_heading (the section heading: a student searching "Introduction"
      gets a hit)
    - summary
    - bullets (all entries joined)
    - examples (all entries joined)
    - code_blocks (language + code text joined — user request: words inside
      code are searchable)

    Explicitly excluded: formulas, images.path

    Returned structure: {"token": [section_index, ...]}
    - values are 0-based section_index into data.sections
    - each token's section_index list is ascending and duplicate-free
      (deterministic)
    - tokens are emitted in Python dict insertion order (first-appearance
      order, deterministic)

    Invalid data (missing sections) → raises an exception, caught by main.py
    which then disables search only.
    """
    sections = data.get("sections", [])
    if sections is None:
        sections = []

    index: dict[str, set[int]] = {}

    for section in sections:
        # 0-based section_index (§5.7: matches the index of the search_index value lists)
        section_index = int(section.get("section_index", 0))

        # Take values field by field from SEARCH_INDEXED_FIELDS: list fields are joined, str fields taken directly
        indexed_parts: list[str] = []
        for field in SEARCH_INDEXED_FIELDS:
            value = section.get(field, "")
            if isinstance(value, list):
                indexed_parts.append(" ".join(str(v) for v in value))
            else:
                indexed_parts.append(str(value or ""))
        # code_blocks entries are dicts — flattened separately
        indexed_parts.append(_code_block_text(section.get("code_blocks")))
        tokens = tokenize_text(" ".join(indexed_parts))

        for token in tokens:
            index.setdefault(token, set()).add(section_index)

    # Output: values converted to ascending lists (deterministic sorting; unordered traversal forbidden)
    result: dict[str, list[int]] = {}
    for token in index:  # the dict keeps first-appearance order (Python 3.7+)
        result[token] = sorted(index[token])

    return result
