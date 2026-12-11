# AI Study Notes Pipeline

Turn PDF / PPTX course materials into AI-generated study notes — a Flask backend
with a React 18 CDN frontend (**no build tooling**: no npm/webpack, JSX is
compiled in the browser via Babel).

## Features

- **Multi-subject library** — organize materials by subject like a bookshelf.
  Every subject is a separate `library/<subject>/` workspace; the frontend
  `SubjectLibraryBar` switches between them with a full page reload.
- **Multi-file incremental generation** — drop files into a subject's `input/`
  over time. Unchanged files (SHA256 match in `files_state.json`) are reused
  with **zero LLM calls**; only new/changed files run the full pipeline.
  Sections with the same normalized heading are merged across files.
- **Chapter navigation** — the content area shows one chapter at a time with
  `‹ previous | chapter name (n/m) | next ›` navigation at the top and bottom.
  Clicking a sidebar item or a search hit jumps to the right chapter.
- **Search** — per-subject full-text search over headings, summaries, bullets,
  and examples (`raw_heading` is indexed too, so searching for a heading name
  works).
- **Multi-language code playground** — an IDE-style editor with syntax
  highlighting (Prism) and run buttons. Python and Java run in a server-side
  sandbox; JavaScript and HTML run in the browser (sandboxed iframe for HTML).
  Adding a language = adding one entry to `LANGUAGE_RUNNERS` in `server.py`.
- **UI internationalization** — Chinese/English UI via the `LANGUAGES`
  dictionary in `static/app.js`. Adding a language = adding one dictionary
  entry; every component picks strings through `t(key, params)`.
- **Code fidelity flags** — every code block is checked (deterministically,
  zero LLM cost) against the source text after merging. Blocks that are not a
  verbatim match — the LLM may have rewritten or hallucinated them — carry an
  `unverified: true` flag in `data.json` and show a "⚠ 未核对 / Unverified"
  badge in the UI so students know to cross-check the original document.

## Quick Start

```bash
pip install -r requirements.txt

# Configure your LLM (see ".env" below)
# Put PDF/PPTX files into library/<subject>/input/

python main.py                 # generate notes (LLM calls)
python server.py               # serve the UI
# open http://127.0.0.1:8080
```

The UI can also guide you through first-time setup: with no notes generated
yet, the page shows a setup panel that handles upload and generation.

## Project Structure

```
study-notes-pipeline/
├── main.py               # Pipeline orchestrator (15 steps, exit codes 0-7)
├── parser.py             # PDF/PPTX text + image extraction
├── chunker.py            # Splits parsed text into LLM-sized chunks
├── llm_engine.py         # Async concurrent LLM calls, checkpointing
├── merger.py             # Merges chunk results → data.json + search index
├── schemas.py            # Pydantic schemas (DataSchema, sections, source_file)
├── llm_instruction.md    # LLM tutor prompt (intentionally kept in Chinese)
├── server.py             # Flask app: /api/* endpoints + code execution sandbox
├── index.html            # Single page shell (React/Prism/KaTeX CDNs)
├── static/
│   ├── app.js            # All React components (browser-Babel compiled)
│   └── styles.css        # Full stylesheet
├── library/<subject>/
│   ├── input/            # PDF/PPTX sources
│   └── output/           # data.json, search_index.json, files_state.json,
│                         # images/, cache/, checkpoints/, logs
└── tests/                # pytest suite (59 tests)
```

## Configuration (.env)

`llm_engine.py` loads `.env` via python-dotenv before reading anything.

| Variable | Meaning |
| --- | --- |
| `LLM_PROVIDER` | `anthropic` / `openai` / `gemini` (required) |
| `LLM_API_KEY` (or provider-specific `*_API_KEY`) | API key |
| `LLM_MODEL` | Model name |
| `ANTHROPIC_BASE_URL` | Optional custom base URL (e.g. ILMU endpoint) |
| `VISION_ENABLED` | `true` to enable the vision pipeline (falls back on failure) |

The web setup panel writes the same configuration for you.

## CLI

```bash
python main.py --subject mysubject    # generate notes for one subject
python -X utf8 server.py              # always use -X utf8 on Windows
```

Exit codes: `0` success · `1` no/invalid input file · `2` bad provider ·
`3` missing API key · `4` parse failure · `5` all chunks failed · `6` merge
failure · `7` prompt template validation failure.

## Tests

```bash
python -X utf8 -m pytest tests/ -q    # 59 tests
```

## Notes & Gotchas

- **Windows**: always run Python with `-X utf8` (encoding issues otherwise).
- **Changing `llm_instruction.md`** does **not** auto-regenerate — delete
  `library/<subject>/output/cache/` first, otherwise results are reused.
- **Rebuilding a search index** without re-running the LLM: see
  `merger.build_search_index_from_data()` and write the result to
  `library/<subject>/output/search_index.json`.
- **Frontend syntax errors** = white screen (browser Babel compiles `app.js`
  live). Check the browser console for the error location; verify before
  committing with any Babel transform of `static/app.js`.
- `requirements-optional.txt` lists optional OCR tiers (EasyOCR, pix2tex,
  Mathpix) — install separately if needed.
