<p align="center">
  <a href="README.md">English</a> · <a href="README.ko.md">한국어</a>
</p>

<h1 align="center">Parse Everything</h1>

<p align="center">
  <strong>Fast, self-verifying document parsing for PDFs, Office files, and camera photos.</strong><br/>
  Parse into RAG-ready Markdown &amp; grounded JSON IR — verify numbers, tables, and OCR confidence — auto-accept clean outputs and route risky ones to human review.
</p>

<p align="center">
  <a href="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml"><img src="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Tests-328%20passed-2ea44f.svg" alt="328 Tests Passed">
  <img src="https://img.shields.io/badge/Mode-Offline%20%7C%20Optional%20VLM-6f42c1.svg" alt="Offline or VLM">
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#why-parse-everything">Why</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#supported-formats--cli">CLI &amp; Formats</a> ·
  <a href="#how-it-works">Architecture</a>
</p>

---

**At a glance (offline keyless mode, Apple M5):**
- ⚡ **15.1 ms** median on benchmark PDFs (**21–35× faster** than legacy multi-pass parsers; **640 pages/sec** on 100p table PDFs; up to **477×** with `--cache`)
- 🎯 **0.0000 CER / WER**, **1.0000 TEDS**, **0.9333 Heading F1** on independent ground-truth PDFs
- 🛡️ **0.0% false positives** across **8/8** adversarial traps — catches broken table sums (`100+200+300≠900`), dropped numbers, raster-only PDFs, and corrupted medical dosages (`30mg→30078`)
- 👁️ **Multi-backend OCR**: Apple Vision (`ocrmac`, **0.57s / 0 errors** on 270°-rotated KR/EN prescriptions) → Tesseract (auto-rotate) → Surya → Cloud or local VLM (`MLX-VLM` / `vLLM` / `Ollama`)
- 📦 **Zero API key required**: runs 100% locally by default; optionally escalates hard tables/handwriting to OpenAI or a local VLM server

---

## Quickstart

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev

# macOS only — unlock Apple Vision Neural Engine OCR for photos & scans:
uv sync --extra dev --extra mac-ocr
```

### Run from the CLI

```bash
# 1. Parse a PDF (keyless offline mode — emits .md, .ir.json, .json, and figures/)
uv run parsing-agent examples/dredging_plan.pdf --output-dir outputs/demo

# 2. Batch parse a folder with 4 workers + SHA-256 content-hash cache
uv run parsing-agent docs/*.pdf --workers 4 --cache

# 3. Parse a camera photo / prescription (OCR auto-enables for images)
uv run --extra mac-ocr parsing-agent photo.jpg

# 4. Escalate low-confidence handwriting to a local VLM (MLX-VLM / vLLM / Ollama) or OpenAI
uv run --extra mac-ocr parsing-agent photo.jpg --ocr-vlm-base-url http://localhost:8000/v1
# or: export OPENAI_API_KEY=sk-...
```

```console
$ uv run parsing-agent examples/dredging_plan.pdf
Best score: 1.000
Decision: auto_accept (confidence=1.000, priority=none)
Document: dredging_plan.pdf
Stats: 137 chars, 24 words, 10 lines
Output: outputs/dredging_plan.md
Report: outputs/dredging_plan.json
```

### Use from Python

```python
from pathlib import Path
from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner

runner = WorkflowRunner(WorkflowConfig(result_cache_enabled=True))
result, artifacts = runner.run(Path("examples/dredging_plan.pdf"), Path("outputs/demo"))

markdown = result.best_candidate.content
decision = result.report["human_review_decision"]  # {"decision": "auto_accept", "confidence": 1.0, ...}
ir_path = artifacts["document_ir"]                 # outputs/demo/dredging_plan.ir.json
```

<details>
<summary>Sample outputs: clean Markdown + grounded Document IR JSON</summary>

**`outputs/demo/dredging_plan.md`**
```markdown
# 제5장 저감방안

공사 시 발생하는 부유사 확산을 저감하기 위하여 오탁방지막을 설치한다. 설치 구간과 규격은 아래 표와 같다.

| 구간 | 연장(m) | 형식 |
| --- | --- | --- |
| 북측 호안 | 320 | 고정식 |
| 남측 개구부 | 180 | 이동식 |
```

**`outputs/demo/dredging_plan.ir.json`** *(excerpt — ready for citation-backed RAG & structured pipelines)*
```json
{
  "schema_version": "1.0",
  "stats": { "table_count": 1, "header_numeric_pairs": 2, "grounded_bbox_elements": 4 },
  "tables": [
    {
      "table_id": "p1_t1",
      "page": 1,
      "headers": ["구간", "연장(m)", "형식"],
      "header_numeric_pairs": [
        { "header": "연장(m)", "value": "320" },
        { "header": "연장(m)", "value": "180" }
      ]
    }
  ]
}
```

</details>

---

## Why Parse Everything?

Single-pass parsers look great on clean text PDFs — until a real document breaks a merged header, scrambles two columns, drops numbers from a financial table, or hallucinates a prescription dosage at "90% confidence".

| Pain Point | How Parse Everything Solves It |
|---|---|
| **Slow multi-pass pipelines** | `fast-pdf` extracts text, vector rulings, BFS merged cells (`rowspan`/`colspan`), multi-column order, and cross-page stitched tables in **one PyMuPDF pass** — plus `--workers` concurrency & SHA-256 `--cache`. |
| **Silent extraction failures** | A **13-check verification & HITL gate** checks numeric retention, header-to-numeric binding, reading-order LIS, TEDS-lite cell grounding, raster blindness, OCR word confidence, and **domain invariants** (table total arithmetic & clinical dosage units). |
| **Bad repairs making things worse** | Every heuristic, page-targeted re-parse, LLM text patch, or vision table patch is **re-scored and rolled back automatically** if quality or consistency drops. |
| **Brittle OCR on real photos** | `auto` OCR chains **Apple Vision (`ocrmac`) → Tesseract (parallel 0/90/180/270° auto-rotation + TSV confidence) → Surya → VLM**. Low-confidence handwriting is never silently auto-accepted. |
| **Markdown isn't enough for RAG** | Emits Markdown **plus** bbox-grounded `<doc>.ir.json` (`page`, `bbox`, `parent_heading_id`, `header_numeric_pairs`) and cropped charts under `figures/`. |

---

## How It Works

```mermaid
flowchart LR
    IN["PDF · Office · Data · Image"] --> ROUTE{"Fast Native or OCR"}
    ROUTE -->|"PDF / Office"| FAST["fast-pdf / Format Adapter<br/>(single-pass + BFS tables)"]
    ROUTE -->|"Image / Scan"| OCR["Multi-Backend OCR<br/>Vision → Tesseract → Surya → VLM"]
    FAST --> VER["13-Check Verification<br/>Metrics · Consistency · Domain Invariants"]
    OCR --> VER
    VER -->|"All Checks Pass"| ACC["auto_accept<br/>MD + Grounded IR + Figures"]
    VER -->|"Fixable Issue"| REP["Targeted Repair / Page Re-Parse<br/>(auto-rollback on regression)"]
    REP --> VER
    VER -->|"Uncertain / High-Risk"| HITL["human_review<br/>(priority + exact reasons)"]
```

Every run writes four predictable artifacts:
1. `<doc>.md` — clean Markdown with stitched multi-page tables and linked figure captions
2. `<doc>.ir.json` — structured Document IR with `(page, bbox, parent_heading_id)` and table `header_numeric_pairs`
3. `<doc>.json` — score breakdown, all 13 verification/invariant checks, `human_review_decision`, repair trace, rollback events, and token usage
4. `figures/` — cropped PDF charts and figures (when present)

---

## Benchmarks

### 1. Ground-Truth Accuracy & Speed vs. Open-Source Parsers

Evaluated with decoupled external metrics ([benchmarks/independent_metrics.py](benchmarks/independent_metrics.py) — zero `src/` imports) across 6 deterministic ground-truth PDFs (nested headings, Korean+English prose, bordered table, borderless table, 2-page split table, mixed report):

| Engine | Mean CER ↓ | Mean WER ↓ | Mean TEDS ↑ | Heading F1 ↑ | Median Time |
|---|---:|---:|---:|---:|---:|
| **Parse Everything (`fast-pdf`, keyless)** | **0.0000** | **0.0000** | **1.0000** | **0.9333** | **15.1 ms** |
| [opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf) | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 280 ms |
| [pymupdf4llm](https://github.com/pymupdf/pymupdf4llm) | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 150 ms |
| [markitdown](https://github.com/microsoft/markitdown) | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 90 ms |

### 2. Real-World Validation Across 42 Cases (6 Modalities)

Offline keyless run on Apple M5 — full per-document tables in **[benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)** ([raw JSON](benchmarks/results/expanded_validation_results.json)):

| Suite | Cases | Speed / Throughput | Extraction Quality | HITL / Safety |
|---|---:|---|---|---|
| **Public PDFs** *(178 pages across KR EIA/Hazard, NOAA, arXiv Transformer/BERT/Docling, IRS 1040, NIST AI RMF & SP 800-218)* | 10 | `19.1s` cold · `13.2s` (`13.5 p/s`, 4w) · **`91.9 ms` warm `--cache` (208×; max 478×)** | Mean score `0.859`, coverage **`97.1%`**, numeric **`94.7%`**, `62` IR tables, `3,292` header-numeric pairs, `20` figures | `5` `auto_accept` / `5` `human_review` *(honestly flags IRS 1040 checkboxes & 2-col edge cases)* |
| **Office & Data** *(`.docx`, `.xlsx`, `.pptx`, `.odt`, `.csv` cp949, `.html`, `.yaml`, `.xml`)* | 8 | **`2.89 ms`** mean | Mean score **`0.972`**, coverage **`100.0%`** | **`8 / 8` `auto_accept`** (`100%` STP) |
| **Images & Camera Photos** *(6 Wikimedia photos: prescriptions, receipts, 1868 ledger, invoices + 3 rotated/sum-trap cases)* | 9 | Apple Vision **`0.17–2.06 s`** *(up to **7.8×** faster than Tesseract)* | 270°-rotated KR/EN Rx: **`0.63 s`**, `100%` conf, **0 errors**; real Spanish invoice `100%`; 1868 ledger `98.0%` | Handwritten/thermal/gothic photos + Tesseract `30mg→30078` & corrupted-sum invoice (`91.3%` conf) blocked as `human_review (high)` |
| **Adversarial Traps** *(raster blindness, header loss, reading order, sum mismatch, dosage corruption, OCR self-eval)* | 8 | `< 5 ms` / check | Structural + domain invariant checks | **`8 / 8` caught (`0.0%` false positives)** |
| **Ground-Truth PDFs** *(independent CER/WER/TEDS/Heading F1)* | 6 | **`97 ms`** total (`15.1 ms` median, **21.2×** faster) | CER/WER **`0.0000`**, TEDS **`1.0000`**, Heading F1 **`0.9333`** | `6 / 6` verified |
| **100-Page Table Stress PDF** | 1 | **`0.156 s` cold (`640.2 p/s`)** · **`18.1 ms` warm `--cache`** | **`270 / 270`** table total-sum invariants passed | `auto_accept` |

Reproduce locally:
```bash
uv run python benchmarks/run_four_criteria_eval.py
uv run python benchmarks/run_expanded_validation.py --mode core
```

<details>
<summary>Deep-dive benchmarks &amp; historical studies (EIA head-to-head, LLM full-loop trade-offs, human-labeled golden pilot)</summary>

- **Full 42-case breakdown** (per-document PDF, Office, Image, and Trap tables): [benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)
- **Keyless Fusion vs. Full LLM+Vision Loop** (NOAA, Hwaseong 31p EIA, KIOST 117p): [benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md) — TEDS `>= 0.8` vision gate cuts full-loop runtime `5.8×` on clean grids while keeping `+0.098` gain on damaged Korean EIA tables.
- **Human-Labeled Golden Pilot** (10 real docs, Spearman `ρ=+0.73` for LLM judge, `ρ=+0.69` for total score): [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md) — drove split-table merging, raster blindness guards, Apple Vision Korean OCR, and heading order/hierarchy penalties.
- **Real-Document Examples & Visual Gallery** (12 CLI runs across PDF, DOCX, PPTX, XLSX, CSV, HTML, YAML, XML, ODT): [docs/EXAMPLES.md](docs/EXAMPLES.md)

</details>

---

## Supported Formats & CLI

| Category | Formats | Default Path |
|---|---|---|
| **PDF** | `.pdf` (digital, multi-column, merged tables, scanned) | `fast-pdf` → optional `opendataloader-pdf` / `layout-first-pdf` / `docling` fusion & page re-parse |
| **Office** | `.docx`, `.xlsx`, `.pptx`, `.odt` | Native XML/OOXML/SpreadsheetML adapters (no LibreOffice needed) |
| **Web & Data** | `.csv` (UTF-8 / CP949), `.html`, `.json`, `.yaml`, `.xml` | Structured content-preserving adapters |
| **Images** | `.jpg`, `.jpeg`, `.png`, `.tiff`, `.webp` | Auto-enabled OCR: `apple-vision` → `tesseract` → `surya` → `vlm` |

### Useful CLI Flags

| Flag | Description |
|---|---|
| `--output-dir DIR` | Output directory for `.md`, `.ir.json`, `.json`, and `figures/` |
| `--workers N` | Concurrent worker count for multi-file batch parsing |
| `--cache` | Enable SHA-256 content-hash cache (instant `< 20 ms` repeat runs) |
| `--ocr` / `--no-ocr` | Force-enable or disable OCR (images auto-enable OCR by default) |
| `--ocr-provider NAME` | `auto` (default), `apple-vision`, `tesseract`, `surya`, `vlm` |
| `--ocr-languages LANGS` | Tesseract language packs (default: `kor+eng`) |
| `--ocr-vlm-base-url URL` | OpenAI-compatible local VLM server (e.g. `http://localhost:8000/v1` for MLX-VLM / vLLM / Ollama) |
| `--judge-model MODEL` | Enable optional LLM judge & visual table recovery (requires `OPENAI_API_KEY`) |

<details>
<summary>Preview: real-document parsing gallery (Korean EIA PDF &amp; NOAA XLSX)</summary>

**PDF — Hwaseong EIA summary**

<img src="docs/images/formats/pdf_original.jpg" width="460" alt="EIA summary page with site map and photo grid">

**XLSX — NOAA fisheries monitoring**

<img src="docs/images/formats/xlsx_original.jpg" width="680" alt="NOAA monitoring spreadsheet first sheet">

See all 12 unedited CLI runs and visual comparisons in **[docs/EXAMPLES.md](docs/EXAMPLES.md)**.

</details>

---

## Project Layout

```text
src/parsing_agent/
├── cli.py / config.py / cache.py             # CLI, PARSING_AGENT_* config, SHA-256 cache
├── pdf_context.py / fast_vector_tables.py    # Single-pass PyMuPDF & BFS merged-cell tables
├── parsers.py / borderless_tables.py / fusion.py / page_reparse.py / docling_parser.py
├── format_parsers.py / ocr.py                # Office/data adapters & multi-backend OCR (Vision/Tesseract/Surya/VLM)
├── evaluation.py / verification.py / invariants.py / table_metrics.py / toc.py / judge.py
├── document_ir.py / figures.py               # Grounded Document IR (<doc>.ir.json) & figure crops
├── workflow.py / workflow_state.py           # LangGraph repair loop & rollback guard
└── repair.py / llm_repair.py / visual_repair.py / reporting.py / tracing.py / llm_usage.py
benchmarks/   golden/   tests/ (328 tests)   docs/EXAMPLES.md
```

## Development & Tests

```bash
uv sync --extra dev
uv run --extra dev pytest -q   # 328 tests, offline, ~3s
```

## License

[MIT](LICENSE)
