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
  <a href="#real-english-parsing-results-100-verbatim">Real English results</a> ·
  <a href="#benchmarks-verified-against-other-parsers">Benchmarks</a> ·
  <a href="#quickstart-30-seconds">Quickstart</a> ·
  <a href="#how-it-works">Architecture</a> ·
  <a href="#cli--supported-formats">CLI</a>
</p>

---

**Parse Everything** is a self-verifying document parsing pipeline that turns PDFs, scans, and Office files into clean Markdown and coordinate-grounded 2D JSON (`DocumentIR`). Instead of silently shipping corrupted tables, merged rows, or misread numbers into RAG indexes, it verifies every parse with deterministic structural and numeric invariants and routes uncertain documents to targeted repair or `human_review`.

---

## Real English Parsing Results (100% Verbatim)

Every example below is an **actual unedited output** from a real public English document run offline (`keyless`, zero API keys), showing exact bounding boxes (`bbox`), cell-level `TableIR` structure, review decisions, and side-by-side differences against standard parsers.

### Case 01 · *Attention Is All You Need* (`arXiv:1706.03762`, 15 pages)

Source: [arxiv.org/pdf/1706.03762](https://arxiv.org/pdf/1706.03762) (Vaswani et al., booktabs tables with no vertical borders)

<p align="center">
  <img src="docs/images/showcase/card_attention_paper.png" alt="Attention Is All You Need Table 4 parsed verbatim into 12 clean rows with cell bboxes in 0.71s vs PyMuPDF4LLM, opendataloader-pdf, and MarkItDown" width="100%">
</p>

- **What broke in other parsers on Table 4 (`p. 10`)**:
  - **`PyMuPDF4LLM 1.27.2.3`** (`3.04s`, 4.3× slower): jammed 4 consecutive rows into 1 `<br>`-delimited cell, dropped spaces (`WSJ only,discriminative`), and triggered unnecessary Tesseract OCR on vector diagrams on pages 3–4.
  - **`opendataloader-pdf 2.7.0`** (`1.91s`, 2.7× slower): flattened 4 rows into 1 space-joined string, left HTML-escaped `&amp;` inside cells, and collapsed **Table 1 (`p. 6`)** into a single paragraph.
  - **`MarkItDown 0.1.10`** (`0.86s`, 1.2× slower): split the 3-column table into 7 misaligned sparse columns (`Vinyals&Kaiserelal.` split from `(2014)[37]`), stripped spaces, and lost Table 1 (`p. 6`).
- **How Parse Everything parsed it (`0.71s`, `auto_accept`)**: Extracted all **12/12 individual rows** cleanly with exact cell-level `bbox`, `row_path` bindings, `169/169` grounded document elements, `99.63%` numeric retention, and `jev_decision.score = 0.9961`.

<details>
<summary>Inspect verbatim Table 4 Markdown &amp; grounded <code>DocumentIR</code> JSON (<code>p10-t1</code>)</summary>

```markdown
| Parser | Training | WSJ 23 F1 |
| --- | --- | --- |
| Vinyals & Kaiser el al. (2014) [37] | WSJ only, discriminative | 88.3 |
| Petrov et al. (2006) [29] | WSJ only, discriminative | 90.4 |
| Zhu et al. (2013) [40] | WSJ only, discriminative | 90.4 |
| Dyer et al. (2016) [8] | WSJ only, discriminative | 91.7 |
| Transformer (4 layers) | WSJ only, discriminative | 91.3 |
| Zhu et al. (2013) [40] | semi-supervised | 91.3 |
| Huang & Harper (2009) [14] | semi-supervised | 91.3 |
| McClosky et al. (2006) [26] | semi-supervised | 92.1 |
| Vinyals & Kaiser el al. (2014) [37] | semi-supervised | 92.1 |
| Transformer (4 layers) | semi-supervised | 92.7 |
| Luong et al. (2015) [23] | multi-task | 93.0 |
| Dyer et al. (2016) [8] | generative | 93.3 |
```

*(Also preserves Table 1 on p. 6 as a 2D Markdown table: `Self-Attention | O(n2 · d) | O(1) | O(1)`, `Convolutional | O(k · n · d2) | O(1) | O(logk(n))`, etc. Source typo `el al.` is preserved verbatim.)*

```json
{
  "table_id": "p10-t1",
  "pages": [10],
  "bbox": [145.05, 93.95, 466.95, 236.56],
  "provenance": "vector_ruled",
  "headers": ["Parser", "Training", "WSJ 23 F1"],
  "row_count": 13,
  "col_count": 3,
  "cells_2d": [
    { "row": 0, "col": 0, "rowspan": 1, "colspan": 1, "role": "stub_header", "text": "Parser", "bbox": [145.05, 93.95, 296.58, 104.82] },
    { "row": 1, "col": 2, "rowspan": 1, "colspan": 1, "role": "data", "text": "88.3", "bbox": [415.77, 104.82, 466.95, 115.97] }
  ],
  "header_numeric_pairs": [
    {
      "header": "WSJ 23 F1",
      "row_label": "Vinyals & Kaiser el al. (2014) [37] / WSJ only, discriminative",
      "value": "88.3",
      "row_path": ["Vinyals & Kaiser el al. (2014) [37]", "WSJ only, discriminative"]
    }
  ],
  "jev_decision": { "provider": "calibrated-local", "score": 0.9961, "action": "auto_accept", "blocked_hard_reasons": [] }
}
```

</details>

---

### Case 02 · US Bureau of Labor Statistics (`Table A-1` · Official HTML Oracle)

Source: [US Bureau of Labor Statistics, Employment Situation Table A-1 · p. 14](https://www.bls.gov/news.release/archives/empsit_01052024.pdf#page=14) ([excerpt JSON](docs/examples/outputs.json) · [benchmark details](benchmarks/english/README.md))

<p align="center">
  <img src="docs/images/showcase/card_bls_table.png" alt="US BLS Table A-1 disambiguating duplicate Dec. 2023 merged headers with 4,293 out of 4,293 exact matches against official HTML" width="100%">
</p>

- **The challenge**: Two different columns are both titled `Dec. 2023` — one under *Not seasonally adjusted* (`166,661`) and one under *Seasonally adjusted* (`167,451`). Flattening the top header row silently merges or misattributes labor statistics.
- **Verified result**: Across 3 archived BLS releases (Tables A-1 through A-4, 12 tables total), full hierarchy key recovery lifted exact matches from **`0 / 4,293`** (baseline `a5673c6`, 4 wrong auto-accepts) to **`4,293 / 4,293` (100.0%)** in both Markdown and `DocumentIR`, with **`60 / 60`** mutated-table traps (swapped values, swapped headers, dropped/duplicated rows) routed to `human_review`.

<details>
<summary>Inspect verbatim BLS Markdown excerpt &amp; <code>human_review_decision</code></summary>

```markdown
| Employment status, sex, and age | Not seasonally adjusted / Dec. 2023 | Seasonally adjusted / Dec. 2023 |
| --- | ---: | ---: |
| TOTAL / Civilian noninstitutional population | 267,991 | 267,991 |
| TOTAL / Civilian labor force | 166,661 | 167,451 |
| TOTAL / Participation rate | 62.2 | 62.5 |
```

*(Three of ten parsed columns shown; full 10-column output is in [docs/examples/outputs.json](docs/examples/outputs.json).)*

```json
{
  "decision": "auto_accept",
  "auto_processable": true,
  "confidence": 0.9005,
  "review_priority": "none",
  "review_reasons": []
}
```

</details>

---

### Case 03 · NOAA CO-OPS 12-Page Engineering Specification (Multi-Page Stitching)

<p align="center">
  <img src="docs/images/showcase/card_coops_table.png" alt="NOAA CO-OPS 12-page spec: 2-level merged header flattened and 5 split pages stitched into 1 table in 0.56s" width="100%">
</p>

- **What happened**: A 16-row sensor specification table spans 5 consecutive PDF pages under a `colspan=5` 2-level merged header. Single-pass PyMuPDF BFS recovers the exact 2D cell grid per page, strips repeated footers (`Updated 12/2025`), stitches all 5 pages into **1 unified table** in **`0.56s`**, and extracts **298 `header_numeric_pairs`** (`header_numeric_binding = 1.000`).
- **Honest quality gate**: Because `teds_lite` cell comparison scored `0.691` on the complex multi-line prose cells, Parse Everything surfaced `human_review` (`low_table_cell_similarity`, priority `medium`) instead of blindly auto-accepting.

---

### Case 04 · Real Crumpled Handwritten Prescription Photo (Wikimedia)

<p align="center">
  <img src="docs/images/showcase/card_real_rx_photo.png" alt="Real Wikimedia crumpled handwritten prescription photo: verbatim Tesseract vs Apple M5 Vision output, both safely routed to human_review" width="100%">
</p>

- **What happened**: On a real crumpled, handwritten camera photo, Tesseract ran in `5.06s` (`54.0%` mean confidence) and Apple Vision ran in `1.92s` (`2.6×` faster, `85.1%` confidence with `28.6%` low-confidence words). Naive self-comparison scored `1.000` — **yet the OCR confidence guard blocked both parses and routed them to `human_review (high)`** instead of silently indexing misread patient names or dosages.

---

<details>
<summary><strong>More Real Public English Documents</strong> · EPA (<code>.docx</code>), NASA PACE (<code>.pptx</code>), NOAA (<code>.xlsx</code>, <code>.xml</code>, <code>.csv</code>)</summary>

All excerpts below are unedited runs from [docs/EXAMPLES.md](docs/EXAMPLES.md) (no LibreOffice or external APIs required):

| Format | Real Public Document | Score | Verbatim Output Excerpt |
|---|---|---:|---|
| **DOCX** | US EPA Emergency Response Plan Template | `0.912` | Facility metadata table (`PWSID \| 123456`, `Population Served \| 7,500`, `Prepared by \| April Smith`) |
| **PPTX** | NASA PACE Ocean Color Instrument (82 slides, NTRS 20230002553) | `0.962` | `<!-- slide 2 -->` `## Overview` + verbatim presenter bullets |
| **XLSX** | NOAA Fisheries Marine Mammal Monitoring Template | `0.931` | `## Agency Contact Information` multi-row contact table |
| **XML** | NOAA NDBC Active Stations Catalog (`1,359` entries) | `1.000` | Repeated `<station ...>` XML elements auto-rendered as a 12-column Markdown table |
| **CSV** | NOAA CO-OPS Water Level Observations (`1,682` rows) | `1.000` | Clean 8-column time-series table (`Date Time`, `Water Level`, `Sigma`, `Quality`) |

<p align="center">
  <img src="docs/images/formats/docx_original.jpg" width="31%" alt="US EPA Emergency Response Plan DOCX template page 1">
  <img src="docs/images/formats/pptx_original.jpg" width="31%" alt="NASA PACE Ocean Color Instrument PPTX slide 1">
  <img src="docs/images/formats/xlsx_original.jpg" width="35%" alt="NOAA Fisheries Monitoring XLSX sheet 1">
</p>

</details>

---

## Benchmarks: Verified Against Other Parsers

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/showcase/benchmark_chart.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/images/showcase/benchmark_chart_light.svg">
    <img alt="Parse Everything latency and True TEDS table accuracy benchmark chart vs pymupdf4llm, markitdown, and opendataloader-pdf" src="docs/images/showcase/benchmark_chart_light.svg" width="100%">
  </picture>
</p>

All comparison numbers below are measured using **decoupled external evaluators** ([`benchmarks/independent_metrics.py`](benchmarks/independent_metrics.py), [`benchmarks/english/bls.py`](benchmarks/english/bls.py), [`benchmarks/independent_pages.py`](benchmarks/independent_pages.py)) or live side-by-side CLI runs — never self-graded workflow scores alone.

### 1. Live Head-to-Head: *Attention Is All You Need* (`arXiv:1706.03762`, 15 pages)

Same PDF, offline keyless mode, measured directly on macOS (Apple Silicon):

| Parser Engine | 15p Latency ↓ | Table 1 (`p. 6`) | Table 4 (`p. 10`, 12 rows × 3 cols) | Notes |
|---|---:|---|---|---|
| **Parse-Everything (`fast-pdf`)** | **`709 ms`** | **2D Markdown table** | **12/12 clean rows, 3 cols** | `169/169` grounded `bbox`, `220` KV pairs, `auto_accept` |
| MarkItDown `0.1.10` | `864 ms` | Flattened text (lost) | 7 misaligned sparse columns | Stripped spaces (`Vinyals&Kaiserelal.`, `WSJonly,discriminative`) |
| opendataloader-pdf `2.7.0` | `1,905 ms` | Flattened prose (lost) | 4 rows collapsed into 1 string | HTML-escaped `&amp;` inside table cells |
| PyMuPDF4LLM `1.27.2.3` | `3,040 ms` | 2D Markdown table | 4 rows jammed into `<br>` cell | Ran unnecessary Tesseract OCR on vector diagrams (`p. 3–4`) |

### 2. Independent Ground-Truth PDFs (`6` Docs · Exact Levenshtein & True TEDS)

Scored with exact **CER / WER** (lower is better), Zhang-Shasha tree edit distance **TEDS** on the 4 table PDFs (higher is better), and ordered **Heading Tree F1** ([per-document breakdown](benchmarks/results/independent_gt_results.md) · [current `main` JSON](benchmarks/results/four_criteria_results.json)):

| Parser Engine | Mean CER ↓ | Mean WER ↓ | Mean TEDS (4 tables) ↑ | Mean Heading F1 ↑ | Median Time ↓ |
|---|---:|---:|---:|---:|---:|
| **Parse-Everything (`fast-pdf`, keyless)** | **0.0000** | **0.0000** | **1.0000** | **0.9333** | **16.6 ms** |
| PyMuPDF4LLM | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 150 ms |
| MarkItDown | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 90 ms |
| opendataloader-pdf | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 280 ms |

| Ground-Truth English Table PDF | Parse-Everything | PyMuPDF4LLM | MarkItDown | opendataloader-pdf |
|---|---:|---:|---:|---:|
| `03_bordered_table.pdf` (Ruled financial grid) | **1.0000** | 1.0000 | 0.8769 | 1.0000 |
| `04_borderless_table.pdf` (Whitespace-aligned) | **1.0000** | 0.8600 | 0.8214 | 0.0000 |
| `05_multipage_split_table.pdf` (Split across 2 pages) | **1.0000** | 0.3525 | 0.2342 | 0.3525 |
| `06_mixed_report.pdf` (Prose + headings + table) | **1.0000** | 1.0000 | 0.8621 | 1.0000 |

### 3. Official US BLS HTML Oracle (`3` Releases · `12` Tables · `4,293` Numeric Cells)

Evaluated strictly against official published BLS HTML `<th id>` / `<td headers>` attributes ([reproduce](benchmarks/english/README.md)):

| Run | Exact Full-Path Markdown Matches | Exact `DocumentIR` Matches | Wrong Auto-Accepts |
|---|---:|---:|---:|
| Baseline commit (`a5673c6`) | `0 / 4,293` (0.0%) | `0 / 4,293` (0.0%) | `4 / 12` |
| **Current 2D header-path recovery** | **`4,293 / 4,293` (100.0%)** | **`4,293 / 4,293` (100.0%)** | **`0 / 12`** |

*(A separate challenge mutating values, headers, or rows caught **60 / 60** tampered extracts.)*

### 4. Large-Scale Public PDF Corpus (`1,000` Pages · `allenai/olmOCR-bench`)

Same 1,000 deduplicated public PDF pages (539 scorable pages, 2,106 exact normalized checks; OCR disabled to isolate native PDF extraction) ([methodology](benchmarks/results/independent.md)):

| Check (Exact Normalized Match) | Parse-Everything (`Fast PDF`) | PyMuPDF4LLM | Poppler (`pdftotext -layout`) |
|---|---:|---:|---:|
| Non-empty output (`/ 1,000`) | **890 (89.0%)** | 878 (87.8%) | **890 (89.0%)** |
| Table cell strings preserved (`/ 853`) | **674 (79.0%)** | 564 (66.1%) | 667 (78.2%) |
| Multi-column reading order (`/ 448`) | **98** *(115 w/ `reading_text`, 129 w/ Eng OCR)* | 93 | 24 |

### 5. Real Public English PDF Sweep (`8` Docs, `153` Pages) & Robustness Summary

Unedited offline keyless results from [`EXPANDED_VALIDATION.md`](benchmarks/results/EXPANDED_VALIDATION.md) (plus a separate **123-PDF / 1,925-page** ACL Anthology, arXiv, and IRS Form sweep in [`PUBLIC_PDF_COMPARISON.md`](benchmarks/results/PUBLIC_PDF_COMPARISON.md)):

| Real Public English Document | Pages | Cold (s) | Warm `--cache` | Coverage | Numeric | IR Tables / KV Pairs | Decision |
|---|---:|---:|---:|---:|---:|---:|---|
| `Attention_1706.03762.pdf` (*Transformer*) | 15 | `0.972` | `6.05 ms` | `98.1%` | `99.6%` | `10 / 195` | `auto_accept` |
| `ndbc_web_data_guide.pdf` (NOAA Guide) | 15 | `0.424` | `3.63 ms` | `97.6%` | `94.8%` | `4 / 15` | `auto_accept` |
| `NIST_SP_800_218_SSDF.pdf` (Cybersecurity) | 36 | `12.359` | `25.87 ms` | `98.4%` | `94.7%` | `6 / 1,716` | `auto_accept` |
| `CO-OPS_Measurement_Spec.pdf` (NOAA Spec) | 12 | `0.562` | `4.71 ms` | `98.9%` | `93.0%` | `5 / 298` | `human_review` (`low_table_cell_similarity`) |
| `docling_tech_report_2408.09869.pdf` (2-col) | 9 | `0.949` | `13.28 ms` | `99.0%` | `99.9%` | `4 / 532` | `human_review` (`reading_order_error`) |
| `BERT_1810.04805.pdf` (2-col NLP) | 16 | `1.197` | `10.38 ms` | `94.8%` | `98.1%` | `15 / 158` | `human_review` (`broken_header_numeric_binding`) |
| `NIST_AI_RMF_100_1.pdf` (AI Risk Framework) | 48 | `2.017` | `7.84 ms` | `95.5%` | `72.8%` | `0 / 0` | `human_review` (`low_numeric_retention`) |
| `IRS_Form_1040.pdf` (Dense checkbox tax form) | 2 | `0.288` | `10.15 ms` | `88.5%` | `95.8%` | `2 / 10` | `human_review` (`high`, dense form) |

- **English & Multilingual Image Tables (`50` pages, TATR + Cell OCR)**: Development split improved from `92/139 (66.2%)` → **`137/139 (98.6%)`** cell text (`130/139`, **`93.5%`** cell + header/neighbor relations); unseen holdout improved from `82/116 (70.7%)` → **`90/116 (77.6%)`** cell text (`80/116`, **`69.0%`** relations) ([paired results](benchmarks/results/english_cells.json)).
- **Adversarial Verification Traps**: **`8 / 8` caught (`0.0%` false auto-accept)** across raster-only PDFs, broken header bindings, ragged columns, dropped metrics, inverted reading order, table sum mismatches, high-confidence OCR dosage corruptions, and OCR self-comparison traps.
- **100-Page Table-Heavy Stress PDF**: **`0.39 s`** cold (`26.9×` faster than `10.471 s` pre-optimization baseline), `270 / 270` sum invariants checked, score `0.943`.

<details>
<summary>More benchmark reports (123 ACL/arXiv/IRS PDFs, human-labeled pilot, multilingual notes)</summary>

- **123 Public English PDFs (1,925 pages — 94 ACL, 10 arXiv, 19 IRS forms)**: [benchmarks/results/PUBLIC_PDF_COMPARISON.md](benchmarks/results/PUBLIC_PDF_COMPARISON.md)
- **42-Case Expanded Validation (real PDFs, Office, Wikimedia photos, invariants)**: [benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)
- **Human-Labeled Pilot** (`ρ = +0.73` LLM judge, `ρ = +0.69` total score Spearman correlation): [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md)
- **Multilingual / Non-English Results**: [README.ko.md](README.ko.md) · [benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md)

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
# 1. Parse any PDF -> outputs .md, .ir.json, .json, and figures/
uv run parsing-agent path/to/paper.pdf --output-dir outputs/demo

# 2. Batch-parse a folder with 4 workers + SHA-256 content-hash cache (< 25 ms warm)
uv run parsing-agent docs/*.pdf --workers 4 --cache

# 3. Parse a scanned image or photo (OCR auto-enables on images)
uv run --extra mac-ocr parsing-agent scan.png --ocr-lang eng

# 4. Local Table Transformer (TATR) + English cell OCR for raster table images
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
result, artifacts = runner.run(Path("attention_1706.03762.pdf"), Path("outputs/attention"))

markdown = result.best_candidate.content
decision = result.report["human_review_decision"]  # {"decision": "auto_accept", "confidence": 0.9523, ...}
jev = result.report["jev_decision"]                # {"score": 0.9961, "action": "auto_accept", ...}
ir_path = artifacts["document_ir"]                 # outputs/attention/attention_1706.03762.ir.json
```

---

## How It Works

```mermaid
flowchart LR
    IN["PDF · Office · Data · Image"] --> ROUTE{"Native or Vision/OCR"}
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
- **`<doc>.json`** — quality metrics, all 13 verification/invariant checks, `human_review_decision`, `jev_decision`, repair/rollback history, and token usage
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
| `--cache` | Enable SHA-256 content-hash cache (`< 25 ms` repeat runs) |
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
uv run python benchmarks/run_four_criteria_eval.py    # GT + 100p stress + adversarial traps
uv run python benchmarks/run_production_benchmark.py  # GriTS_Top / GriTS_Con / 2D KV F1 / STP-FAR
```

</details>

## License

[MIT](LICENSE)
