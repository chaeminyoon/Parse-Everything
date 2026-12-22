<p align="right">
  <a href="README.md">English</a> · <a href="README.ko.md">한국어</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/showcase/hero_dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/images/showcase/hero_light.svg">
    <img alt="Parse Everything — The document parser that catches its own mistakes" src="docs/images/showcase/hero_light.svg" width="100%">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml"><img src="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Mode-Offline%20Keyless%20%7C%20Optional%20VLM-1f2937.svg" alt="Offline Keyless or Optional VLM">
</p>

<p align="center">
  <a href="#what-gets-parsed--how">Real examples</a> ·
  <a href="#benchmarks-parser-comparison">Benchmarks</a> ·
  <a href="#quickstart-30-seconds">Quickstart</a> ·
  <a href="#how-it-works">Architecture</a> ·
  <a href="#cli--supported-formats">CLI</a>
</p>

---

**Parse Everything** is a self-verifying document parsing pipeline that converts PDFs, scans, and Office files into clean Markdown and coordinate-grounded 2D JSON (`DocumentIR`). Instead of silently shipping corrupted tables or misread numbers into RAG indexes, it verifies every parse with deterministic structural/numeric invariants and routes uncertain pages to targeted repair or `human_review`.

---

## What Gets Parsed & How

Every example below is produced directly by the local pipeline (`keyless`, no API key required), preserving exact page coordinates (`bbox`), 2D cell spans (`rowspan` / `colspan`), and machine-readable review decisions.

### 1. US Bureau of Labor Statistics · Disambiguating Duplicate Merged Headers

Source: [US Bureau of Labor Statistics, Table A-1 · p. 14](https://www.bls.gov/news.release/archives/empsit_01052024.pdf#page=14) ([excerpt JSON](docs/examples/outputs.json))

![Two Dec. 2023 headers in the original BLS table](docs/examples/employment.png)

- **The challenge**: Two separate columns are both labeled `Dec. 2023` — one under *Not seasonally adjusted* and one under *Seasonally adjusted*. Standard PDF-to-Markdown converters flatten the top row and lose which number belongs to which adjustment regime.
- **How Parse Everything handles it**: The 2D `TableIR` builder resolves multi-level header ancestry (`column_paths`) and row-group stubs (`row_paths`) before rendering Markdown, producing unambiguous column paths and passing verification (`auto_accept`, confidence `0.9005`).

| Employment status, sex, and age | Not seasonally adjusted / Dec. 2023 | Seasonally adjusted / Dec. 2023 |
| --- | ---: | ---: |
| TOTAL / Civilian noninstitutional population | 267,991 | 267,991 |
| TOTAL / Civilian labor force | 166,661 | 167,451 |
| TOTAL / Participation rate | 62.2 | 62.5 |

*(Three of ten parsed columns shown; counts in thousands, participation rate in percent.)*

---

### 2. NOAA CO-OPS 12-Page Specification · Multi-Page Table Stitching (`0.56s`)

<p align="center">
  <img src="docs/images/showcase/card_coops_table.png" alt="NOAA CO-OPS 12-page spec: 2-level merged header flattened and 5 split pages stitched into 1 table in 0.56s" width="100%">
</p>

- **The challenge**: A single specification table spans 5 consecutive pages with 2-level merged column headers. Standard parsers emit 5 disconnected fragments and drop the parent header hierarchy.
- **How Parse Everything handles it**: Single-pass PyMuPDF vector-line BFS constructs a 2D cell graph per page, flattens the 2-level merged header without duplicating corner stubs, and stitches cross-page continuations by schema and column-geometry alignment into one unified table in `0.56s`.

---

### 3. Whitespace-Aligned Borderless Tables · Grounded 2D `DocumentIR` + `bbox` (`16.6 ms` median)

Source: [benchmarks/gt_pdfs/04_borderless_table.pdf](benchmarks/gt_pdfs/04_borderless_table.pdf)

<p align="center">
  <img src="docs/examples/borderless_bbox.png" alt="Borderless English sensor calibration PDF with royal blue heading boxes and emerald green 2D table bbox grounding" width="90%">
</p>

- **The challenge**: Whitespace-aligned tables have zero vertical or horizontal ruling lines. On this exact PDF, `opendataloader-pdf` misses the table completely (`TEDS 0.0000`), while `pymupdf4llm` (`0.8600`) and `markitdown` (`0.8214`) lose cell boundaries.
- **How Parse Everything handles it**: A 2-stage whitespace-projection & column-cluster detector (`provenance: "borderless"`) recovers the exact 7×5 grid (`TEDS 1.0000`, `CER 0.0000`), records element-level `bbox` coordinates, binds every numeric cell to its header/row pair, and clears the calibrated `JevDecisionAdapter` (`score: 0.9922` → `auto_accept`).

| Station ID | Parameter | Sensor Model | Interval (d) | Drift Limit |
| --- | --- | --- | ---: | --- |
| ST-101 | Dissolved Oxygen | Optode-4835 | 30 | 0.05 mg/L |
| ST-102 | Turbidity | OBS-501 | 14 | 1.20 NTU |
| ST-103 | Salinity | CTD-SBE37 | 45 | 0.02 PSU |
| ST-104 | pH Value | ProDSS-pH | 14 | 0.04 pH |
| ST-105 | Current Speed | ADCP-600 | 90 | 0.50 cm/s |
| ST-106 | Wave Height | Waverider-D4 | 60 | 0.03 m |

<details>
<summary>Inspect actual Document IR (<code>.ir.json</code>) &amp; Jev decision output</summary>

```json
{
  "table_id": "p1-t1",
  "pages": [1],
  "bbox": [60.0, 156.35, 494.88, 300.66],
  "provenance": "borderless",
  "column_paths": [["Station ID"], ["Parameter"], ["Sensor Model"], ["Interval (d)"], ["Drift Limit"]],
  "cells_2d": [
    { "row": 0, "col": 0, "rowspan": 1, "colspan": 1, "role": "stub_header", "text": "Station ID" },
    { "row": 1, "col": 0, "rowspan": 1, "colspan": 1, "role": "row_header", "text": "ST-101" },
    { "row": 1, "col": 3, "rowspan": 1, "colspan": 1, "role": "data", "text": "30" }
  ],
  "jev_decision": {
    "provider": "calibrated-local",
    "score": 0.9922,
    "action": "auto_accept",
    "blocked_hard_reasons": []
  }
}
```

</details>

---

### 4. Rotated & Handwritten Clinical Prescriptions · Catching Silent OCR Failures

<p align="center">
  <img src="docs/images/showcase/card_rx_hook.png" alt="270-degree rotated prescription: Tesseract 30mg to 30078 blocked by clinical dosage invariant vs Apple M5 Vision 0.57s verbatim output auto-accept" width="100%">
</p>

- **What happened**: On a 270°-rotated English prescription, Tesseract misread `30mg` as `30078` — a catastrophic hallucination if indexed blindly. Parse Everything's clinical dosage invariant flagged and blocked the Tesseract parse (`human_review`), while auto-rotation + Apple Vision read the prescription verbatim in `0.57s` (`auto_accept`).
- **When no OCR engine is trustworthy**: On degraded handwritten photos, Parse Everything refuses to guess and escalates to `human_review` with exact reason codes.

<details>
<summary>Inspect real crumpled handwritten prescription photo (both engines safely routed to <code>human_review</code>)</summary>

<p align="center">
  <img src="docs/images/showcase/card_real_rx_photo.png" alt="Real Wikimedia crumpled handwritten prescription photo: verbatim Tesseract vs Apple M5 Vision output, both safely routed to human_review" width="100%">
</p>

</details>

---

## Benchmarks: Parser Comparison

All numbers below are measured using **decoupled external evaluators** (`benchmarks/independent_metrics.py`, `benchmarks/independent_pages.py`, `benchmarks/run_four_criteria_eval.py`) rather than internal workflow scores.

### 1. Head-to-Head on 6 Independent Ground-Truth PDFs

Evaluated with exact Levenshtein **CER / WER** (lower is better), Zhang-Shasha tree edit distance **TEDS** on the 4 table documents (higher is better), and ordered **Heading Tree F1** ([full per-document logs](benchmarks/results/independent_gt_results.md) · [current `main` run](benchmarks/results/four_criteria_results.json)):

| Parser Engine | Mean CER ↓ | Mean WER ↓ | Mean TEDS (4 tables) ↑ | Mean Heading F1 ↑ | Median Time ↓ |
|---|---:|---:|---:|---:|---:|
| **Parse-Everything (`fast-pdf`, keyless)** | **0.0000** | **0.0000** | **1.0000** | **0.9333** | **16.6 ms** |
| PyMuPDF4LLM | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 150 ms |
| MarkItDown | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 90 ms |
| opendataloader-pdf | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 280 ms |

#### Where Other Parsers Break (Per-Document TEDS Breakdown)

| Ground-Truth English PDF | Parse-Everything | PyMuPDF4LLM | MarkItDown | opendataloader-pdf |
|---|---:|---:|---:|---:|
| `03_bordered_table.pdf` (Ruled financial grid) | **1.0000** | 1.0000 | 0.8769 | 1.0000 |
| `04_borderless_table.pdf` (Whitespace-aligned table) | **1.0000** | 0.8600 | 0.8214 | 0.0000 |
| `05_multipage_split_table.pdf` (Split across 2 pages) | **1.0000** | 0.3525 | 0.2342 | 0.3525 |
| `06_mixed_report.pdf` (Prose + headings + table) | **1.0000** | 1.0000 | 0.8621 | 1.0000 |

---

### 2. Large-Scale Public PDF Corpus (`1,000` Pages · `allenai/olmOCR-bench`)

Same 1,000 deduplicated public PDF pages (539 scorable pages, 2,106 exact checks; OCR disabled to isolate native PDF extraction) ([methodology & script](benchmarks/results/independent.md)):

| Check (Exact Normalized Match) | Parse-Everything (`Fast PDF`) | PyMuPDF4LLM | Poppler (`pdftotext -layout`) |
|---|---:|---:|---:|
| Non-empty output (`/ 1,000`) | **890 (89.0%)** | 878 (87.8%) | **890 (89.0%)** |
| Table cell strings preserved (`/ 853`) | **674 (79.0%)** | 564 (66.1%) | 667 (78.2%) |
| Multi-column reading order (`/ 448`) | **98** *(115 w/ `reading_text`, 129 w/ Eng OCR)* | 93 | 24 |

---

### 3. English & Multilingual Image Table Recognition (50 Pages · TATR + Cell OCR)

Evaluated on 25 development pages (139 checks) and 25 unseen holdout pages (116 checks) rendered as 2× PNGs. A relationship match requires both the target cell text and its specified header/neighbor cells to match ([paired results](benchmarks/results/english_cells.json)):

| Evaluation Split | Baseline Cell Text | **Enhanced Cell Text** | Baseline Cell + Relations | **Enhanced Cell + Relations** |
|---|---:|---:|---:|---:|
| Development (25 pages, 139 checks) | 92/139 (66.2%) | **137/139 (98.6%)** *(+45)* | 88/139 (63.3%) | **130/139 (93.5%)** *(+42)* |
| Held-out Unseen (25 pages, 116 checks) | 82/116 (70.7%) | **90/116 (77.6%)** *(+8)* | 67/116 (57.8%) | **80/116 (69.0%)** *(+13)* |

---

### 4. Verification Guardrails & Throughput (`run_four_criteria_eval.py`)

| Benchmark Dimension | Without Guardrails / Pre-Opt | **Parse-Everything (`main`)** | Notes |
|---|---:|---:|---|
| **5 Adversarial Corruption Traps** *(false auto-accept rate ↓)* | 5/5 (100.0%) | **0/5 (0.0%)** | Catches raster-only tables, dropped digits, column drift, scrambled 2-column order, and broken header-numeric bindings |
| **100-Page Stress Test** *(100 tables, 300 rows, 300 totals)* | 10.471 s | **0.39 s** (`26.9×` faster) | Score `0.943`, single-pass PyMuPDF context + vectorized BFS |
| **Parallel Batch (7 PDFs)** | — | **0.21 s** (`7/7 auto_accept`) | Multi-worker execution with SHA-256 cache option |

<details>
<summary>Additional benchmark logs (NOAA/EPA/ESA cross-format sweep, human-labeled pilot, Korean public corpus)</summary>

- **Cross-format real-world sweep** (`DOCX` EPA emergency plan, `PPTX` ESA climate deck, `XLSX`/`CSV`/`JSON`/`XML` NOAA datasets): [benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md)
- **42-case validation & per-document logs**: [benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)
- **Human-labeled pilot** (Spearman rank correlation `ρ = +0.73` LLM judge, `ρ = +0.69` total score): [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md)
- **12 unedited CLI examples**: [docs/EXAMPLES.md](docs/EXAMPLES.md)

</details>

---

## Quickstart (30 Seconds)

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/). The default pipeline runs 100% locally with zero API keys.

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev

# macOS: enable Apple Vision Neural Engine OCR for photos & scans
uv sync --extra dev --extra mac-ocr
```

### Run from CLI

```bash
# 1. Parse a borderless English PDF -> outputs .md, .ir.json, .json, and figures/
uv run parsing-agent benchmarks/gt_pdfs/04_borderless_table.pdf --output-dir outputs/demo

# 2. Batch-parse a folder with 4 workers + SHA-256 content-hash cache
uv run parsing-agent docs/*.pdf --workers 4 --cache

# 3. Parse a scanned image or prescription photo (OCR auto-enables on images)
uv run --extra mac-ocr parsing-agent scan.png --ocr-lang eng

# 4. Local Table Transformer (TATR) + English cell OCR on image-based tables
uv run --extra image-tables --extra cell-ocr parsing-image-tables \
  --models "$HOME/.cache/parse-everything/tatr" --download --download-english
uv run --extra image-tables --extra cell-ocr parsing-image-tables \
  --models "$HOME/.cache/parse-everything/tatr" --ocr-lang eng table_page.png > cells.json

# 5. Optional 2-tier escalation to a local VLM (vLLM / MLX-VLM / Ollama) or OpenAI
uv run --extra mac-ocr parsing-agent scan.png --ocr-vlm-base-url http://localhost:8000/v1
```

### Use from Python

```python
from pathlib import Path
from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner

runner = WorkflowRunner(WorkflowConfig(result_cache_enabled=True))
result, artifacts = runner.run(
    Path("benchmarks/gt_pdfs/04_borderless_table.pdf"),
    Path("outputs/demo"),
)

markdown = result.best_candidate.content
decision = result.report["human_review_decision"]  # {"decision": "auto_accept", "confidence": 0.9335, ...}
jev = result.report["jev_decision"]                # {"score": 0.9922, "action": "auto_accept", ...}
ir_path = artifacts["document_ir"]                 # outputs/demo/04_borderless_table.ir.json
```

---

## How It Works

```mermaid
flowchart LR
    IN["PDF · Office · HWPX · Image"] --> ROUTE{"Native or Vision/OCR"}
    ROUTE -->|"Digital PDF / Office"| FAST["fast-pdf / Native XML<br/>(2D TableIR + BFS spans + Borderless)"]
    ROUTE -->|"Scan / Raster Table"| OCR["Selective OCR & TATR<br/>Deskew -> Vision / Tesseract / PP-OCRv5 -> VLM"]
    FAST --> VER["Deterministic Verification<br/>13 Checks · Numeric & Header Invariants"]
    OCR --> VER
    VER --> JEV{"JevDecisionAdapter<br/>(Hard-Invariant Safety Lock)"}
    JEV -->|"Pass"| ACC["auto_accept<br/>MD + 2D DocumentIR + Figures"]
    JEV -->|"Fixable Regression"| REP["Targeted Repair / Page Re-Parse<br/>(Auto-Rollback on Regression)"]
    REP --> VER
    JEV -->|"Hard Lock / Uncertain"| HITL["human_review<br/>(Priority + Exact Reason Codes)"]
```

Every run writes four predictable, auditable artifacts:
- **`<doc>.md`** — clean Markdown with disambiguated merged headers, stitched multi-page tables, and linked figure captions
- **`<doc>.ir.json`** — lossless 2D `DocumentIR` with `(page, bbox, parent_heading_id)`, `cells_2d` (`rowspan`/`colspan`/`role`), `column_paths`, and `header_numeric_pairs`
- **`<doc>.json`** — full quality scores, all 13 verification/invariant checks, `human_review_decision`, `jev_decision`, repair/rollback history, and token usage
- **`figures/`** — auto-cropped PDF charts and figures (skipping redundant chart OCR)

---

## CLI & Supported Formats

| Category | Formats | Default Path |
|---|---|---|
| **PDF** | `.pdf` (digital, 2/3-column, merged & borderless tables, scanned) | `fast-pdf` (single-pass PyMuPDF + 2D `TableIR` + selective OCR) -> optional `opendataloader-pdf` / `layout-first-pdf` / `docling` fusion |
| **Office** | `.docx`, `.xlsx`, `.pptx`, `.odt`, `.hwpx`, `.hwp` | Native XML/OOXML/SpreadsheetML/OWPML parsers preserving `gridSpan`, `vMerge`, and `mergeCells` (no LibreOffice needed) |
| **Web & Data** | `.csv`, `.html`, `.json`, `.yaml`, `.xml` | Content-preserving structured adapters |
| **Images** | `.jpg`, `.jpeg`, `.png`, `.tiff`, `.webp` | Auto-enabled OCR (`apple-vision` -> `tesseract` -> `surya` -> `vlm`) + optional local TATR 2D cell recognition |

| CLI Flag | Description |
|---|---|
| `--output-dir DIR` | Output directory for `.md`, `.ir.json`, `.json`, and `figures/` |
| `--workers N` | Concurrent worker count for multi-file batch parsing |
| `--cache` | Enable SHA-256 content-hash cache (`< 20 ms` repeat runs) |
| `--ocr` / `--no-ocr` | Force-enable or disable OCR (images auto-enable OCR by default) |
| `--ocr-provider NAME` | `auto` (default), `apple-vision`, `tesseract`, `surya`, `vlm` |
| `--ocr-languages LANGS` | Tesseract language packs (e.g., `eng`, `kor+eng`) |
| `--ocr-vlm-base-url URL` | Local OpenAI-compatible VLM server (`http://localhost:8000/v1` for vLLM / MLX-VLM / Ollama) |
| `--judge-model MODEL` | Enable optional LLM judge & visual table recovery (requires `OPENAI_API_KEY`) |

<details>
<summary>Project layout &amp; reproducing tests / benchmarks</summary>

```text
src/parsing_agent/
├── cli.py / config.py / cache.py             # CLI, PARSING_AGENT_* config, SHA-256 cache
├── pdf_context.py / fast_vector_tables.py    # Single-pass PyMuPDF & BFS merged-cell tables
├── table_ir.py / borderless_tables.py        # Lossless 2D TableIR (cells_2d) & borderless recovery
├── parsers.py / page_layout.py / fusion.py   # Multi-column layout, cross-parser fusion & stitching
├── format_parsers.py / hwp_parser.py         # Native Office (DOCX/XLSX/PPTX) & HWPX/HWP 2D parsers
├── image_tables.py / vision_preprocess.py    # Local TATR, deskew, stamp suppression & cell OCR
├── pdf_ocr.py / ocr.py / region_routing.py   # Selective page/region OCR & multi-backend routing
├── evaluation.py / verification.py / invariants.py / jev_router.py
├── document_ir.py / figures.py               # Grounded Document IR (<doc>.ir.json) & figure crops
└── workflow.py / repair.py / visual_repair.py
benchmarks/   golden/   tests/   docs/EXAMPLES.md
```

```bash
uv run --extra dev pytest -q
uv run python benchmarks/run_four_criteria_eval.py   # GT + 100p stress + adversarial traps
uv run python benchmarks/run_production_benchmark.py # GriTS_Top / GriTS_Con / 2D KV F1 / STP-FAR
```

</details>

## License

[MIT](LICENSE)
