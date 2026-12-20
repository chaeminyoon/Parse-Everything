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
  <a href="#real-examples">Real examples</a> ·
  <a href="#quickstart-30-seconds">Quickstart</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#hard-pdf-cases">Hard PDFs</a> ·
  <a href="#how-it-works">Architecture</a> ·
  <a href="#cli--supported-formats">CLI</a>
</p>

---

**Parse Everything** turns PDFs, scans and Office files into Markdown and structured JSON. Inspect a cell’s coordinates, compare OCR readings and see which documents need review before indexing them.

## Real examples

[View all five output excerpts](docs/examples/outputs.json) · [12 more CLI examples](docs/EXAMPLES.md)

### US employment data · Two columns named Dec. 2023

[US Bureau of Labor Statistics, Table A-1 · p. 14](https://www.bls.gov/news.release/archives/empsit_01052024.pdf#page=14)

![Two Dec. 2023 headers in the original BLS table](docs/examples/employment.png)

The labor force for December 2023 appears twice. The Markdown combines each month with its parent header. Three of ten columns are shown. Counts are in thousands of people and the participation rate is a percentage.

| Employment status, sex, and age | Not seasonally adjusted / Dec. 2023 | Seasonally adjusted / Dec. 2023 |
| --- | --- | --- |
| TOTAL / Civilian noninstitutional population | 267,991 | 267,991 |
| TOTAL / Civilian labor force | 166,661 | 167,451 |
| TOTAL / Participation rate | 62.2 | 62.5 |

### Samsung Electronics · Recovering a row label from pixels

[Consolidated income statement · p. 22](https://images.samsung.com/kdp/ir/general-meeting/2025_SEC_Reference_Material_kor_03_00.pdf#page=22)

![Operating profit under two merged period headers, in KRW millions](docs/examples/income.png)

The input was a 2× PNG of the full page. The crop above shows the relevant rows. Each period spans two columns. The image parser keeps the first OCR reading alongside the selected value.

| Cell (zero-based) | Tesseract | Selected text | Selection |
|---|---|---|---|
| [5, 0] | `Vise 809` | `IV. 영 업 이 익` | `recognizer` |
| [5, 2] | `32,725,961` | `32,725,961` | `agreement` |
| [5, 4] | `6,566,976` | `6,566,976` | `agreement` |

Amounts are in millions of won. The image result retains `review_required: true`.

<details>
<summary>Inspect the row label, bounding box and both OCR candidates</summary>

```json
{
  "row": 5,
  "column": 0,
  "rowspan": 1,
  "colspan": 1,
  "header": false,
  "bbox": [
    74.61,
    404.16,
    299.6,
    431.14
  ],
  "text": "IV. 영 업 이 익",
  "ocr": {
    "original": "Vise 809",
    "alternatives": [
      [
        "IV. 영 업 이 익",
        0.9723
      ],
      [
        "IV. 영 업 이 익",
        0.9483
      ]
    ],
    "selection": "recognizer"
  }
}
```

</details>

### Korean port permits · When a table needs review

[Ministry of Oceans and Fisheries, 2024 · p. 2](https://www.mof.go.kr/jfile/readDownloadFile.do?fileType=MOF_ARTICLE&fileTypeSeq=60671&fileNum=1#page=2)

![Port construction permits split by authority](docs/examples/ports.png)

The second table on the page separates permit counts from amounts in millions of won. The excerpt keeps printed dashes. The page went to review because the cell comparison scored low.

| 구 분 | 합 계 / 건수 | 합 계 / 금액 | 지방청 / 건수 | 지방청 / 금액 | 지자체 / 건수 | 지자체 / 금액 |
| --- | --- | --- | --- | --- | --- | --- |
| 1. 외곽시설 | 1 | 537 | 1 | 537 | - | - |
| 2. 임항교통시설 | 2 | 3,544 | 1 | 3,466 | 1 | 78 |
| 3. 계류시설 | 11 | 225,299 | 8 | 207,057 | 3 | 18,242 |

```json
{
  "decision": "human_review",
  "auto_processable": false,
  "confidence": 0.8434,
  "review_priority": "medium",
  "review_reasons": [
    "low_table_cell_similarity"
  ]
}
```

<details>
<summary>Hyundai Glovis · Inspect a financial table in Document IR</summary>

[Hyundai Glovis, consolidated income statement · p. 13](https://www.glovis.net/upload/files/2025/06/c84ddc36-dcf5-4ee8-9007-f2ca63b863db.pdf#page=13)

The one-page extract is numbered 1 in the IR. Amounts are in won. The first five rows follow.

```json
{
  "table_id": "p1-t1",
  "pages": [
    1
  ],
  "bbox": [
    50.0,
    146.0,
    545.0,
    486.0
  ],
  "headers": [
    "과 목",
    "주석",
    "제 24 기",
    "제 23 기"
  ],
  "rows": [
    [
      "I. 매출액",
      "26,30,32",
      "28,407,374,301,315",
      "25,683,197,164,064"
    ],
    [
      "II. 매출원가",
      "23,26",
      "25,957,178,819,827",
      "23,591,728,438,829"
    ],
    [
      "III. 매출총이익",
      "",
      "2,450,195,481,488",
      "2,091,468,725,235"
    ],
    [
      "IV. 판매비와관리비",
      "22,23",
      "697,328,039,262",
      "537,436,215,148"
    ],
    [
      "V. 영업이익",
      "",
      "1,752,867,442,226",
      "1,554,032,510,087"
    ]
  ]
}
```

</details>

<details>
<summary>Seafood exports · Inspect repeated headers and the quality gate</summary>

[Ministry of Oceans and Fisheries, cumulative exports · p. 2](https://www.mof.go.kr/jfile/readDownloadFile.do?fileType=MOF_ARTICLE&fileTypeSeq=69487&fileNum=1#page=2)

The parser repeated `구분` across three columns. The excerpt preserves the output as returned.

| 구분 | 구분 | 구분 | 2025년 (1~10월) | 2026년 (1~10월) | 비중 | 증감 | 증감률 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 전체 | 구분 | 물량 | 61.0 | 64.4 | 100.0% | 3.4 | 5.5% |
| 전체 | 구분 | 금액 | 27.1 | 30.3 | 100.0% | 3.2 | 11.9% |
| 김 | 구분 | 물량 | 3.2 | 3.3 | 5.1% | 0.1 | 3.7% |
| 김 | 구분 | 금액 | 9.6 | 9.6 | 31.7% | 0.1 | 0.7% |

```json
{
  "decision": "human_review",
  "auto_processable": false,
  "confidence": 0.7867,
  "review_priority": "medium",
  "review_reasons": [
    "quality_gate_failed"
  ]
}
```

</details>

<details>
<summary>More OCR examples · Rotated and handwritten prescriptions</summary>

<p align="center">
  <img src="docs/images/showcase/card_rx_hook.png" alt="270-degree rotated prescription: Tesseract 30mg to 30078 blocked by clinical dosage invariant vs Apple M5 Vision 0.57s verbatim output auto-accept" width="100%">
</p>

<p align="center">
  <img src="docs/images/showcase/card_real_rx_photo.png" alt="Real Wikimedia crumpled handwritten prescription photo: verbatim Tesseract vs Apple M5 Vision output, both safely routed to human_review" width="100%">
</p>

</details>

---

## Quickstart (30 Seconds)

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/). After installation, the default parser runs locally without an API key.

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev
# macOS: enable Apple Vision Neural Engine OCR for photos & scans
uv sync --extra dev --extra mac-ocr
```

[Local image table recognition](docs/image-tables.md) · Optional Table Transformer models recover rows, columns and spans from PDFs and scans. The setup guide is in Korean.

### Try the image example

Install Tesseract with Korean and English language data. The first command downloads pinned weights. For the Samsung example, use the full page 22 rendered at 2× as `page.png`.

Save the [original PDF](https://images.samsung.com/kdp/ir/general-meeting/2025_SEC_Reference_Material_kor_03_00.pdf) as `samsung.pdf`.

```bash
uv run python -c "import fitz; doc=fitz.open('samsung.pdf'); doc[21].get_pixmap(matrix=fitz.Matrix(2,2)).save('page.png')"
uv run --extra image-tables --extra cell-ocr parsing-image-tables --models "$HOME/.cache/parse-everything/tatr" --download --download-korean
uv run --extra image-tables --extra cell-ocr parsing-image-tables --models "$HOME/.cache/parse-everything/tatr" --ocr-lang kor+eng page.png > cells.json
```

### Run from CLI

```bash
# 1. Parse a PDF -> outputs .md, .ir.json, .json, and figures/
uv run parsing-agent examples/dredging_plan.pdf --output-dir outputs/demo

# 2. Batch-parse a folder with 4 workers + SHA-256 content-hash cache
uv run parsing-agent docs/*.pdf --workers 4 --cache

# 3. Parse a camera photo or prescription (OCR auto-enables on images)
uv run --extra mac-ocr parsing-agent photo.jpg

# 4. Optional 2-tier escalation to a local VLM (MLX-VLM / vLLM / Ollama) or OpenAI
uv run --extra mac-ocr parsing-agent photo.jpg --ocr-vlm-base-url http://localhost:8000/v1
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

---

## Benchmarks

### Image tables on multilingual documents

The same English OCR configuration ran on two groups of 25 pages. A relationship check requires the target cell and its specified neighbors or headings to match.

| First evaluation | Cell text | Cell and relationships |
|---|---:|---:|
| Development | 137/139 (98.6%) | 130/139 (93.5%) |
| Held out until first evaluation | 90/116 (77.6%) | 80/116 (69.0%) |

After reviewing errors, we reran both groups. Relationship matches rose to 131/139 and 81/116. The first evaluation is the better guide to unseen pages.

[Paired results](benchmarks/results/english_cells.json) · [1,000 public PDF pages and reading order](benchmarks/results/independent.md) · [Korean financial tables](benchmarks/results/korean_images.json)

[PDF and image evaluation](benchmarks/results/generalization.md) · Reading-order checks rose from 99 to 126 of 448 on the existing sample. On 25 additional image-table pages, relationship matches rose from 81 to 82 of 145.

[Region routing and error analysis](benchmarks/results/region_routing.md) · On the same 25 images wrapped in PDFs with searchable captions, relationship matches increased from 64 to 79 of 145. Use `--region-ocr` for local OCR of uncovered images in fast-pdf.

[Model evaluation and commands](benchmarks/results/model_pipeline.md) · Optional layout analysis improved header and footer exclusion from 216 to 338 of 515 checks. A second table pass improved relationship matches from 87 to 89 of 171 on another 25 images.

### Reproducible checks

The six generated reference PDFs measure text and heading recovery. Four contain reference tables for TEDS. Results on these fixtures do not estimate field accuracy.

- The 100-page stress test now checks for 100 tables, 300 regional rows and 300 totals.
- Numeric mutation tests cover row swaps, signs, percentages and decimal points. The guard requires an unambiguous header and row match in reference tables (first 40 pages by default).
- The archived 42-case report includes synthetic fixtures. Its 270 passing sum checks excluded 10 missing tables.

[Local API and regression checks](docs/integrity.md)

<details>
<summary>Deep-dive benchmark logs &amp; human-labeled pilot (EIA head-to-head, LLM loop trade-offs, Spearman alignment)</summary>

- **Full 42-case per-document report**: [benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)
- **Keyless Fusion vs. Full LLM+Vision Loop** (NOAA, Hwaseong 31p EIA, KIOST 117p): [benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md) — TEDS `>= 0.8` vision gate cuts full-loop runtime `5.8x` on healthy tables while keeping `+0.098` gain on damaged Korean EIA tables.
- **Human-Labeled Golden Pilot** (10 real docs): [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md) — `ρ=+0.73` (LLM judge) and `ρ=+0.69` (total score) human alignment.
- **12 Unedited CLI Examples & Gallery**: [docs/EXAMPLES.md](docs/EXAMPLES.md)

</details>

---

## Hard PDF Cases

Real outputs on complex layouts where standard parsers lose merged headers, split multi-page tables, or silently drop embedded charts.

<p align="center">
  <img src="docs/images/showcase/card_coops_table.png" alt="NOAA CO-OPS 12-page spec: 2-level merged header flattened and 5 split pages stitched into 1 table in 0.56s" width="100%">
</p>

<p align="center">
  <img src="docs/images/showcase/card_kr_report.png" alt="Korean 24-page HWP-to-PDF report: TEDS 1.000 table extraction plus auto-cropped chart in 0.315s" width="100%">
</p>

<details>
<summary>Inspect raw verbatim Markdown &amp; Document IR JSON outputs</summary>

**Verbatim `<표 5>` + auto-linked figure (`coastal-hazard-report-sample.md`)**
```markdown
<표 5> 읍면동별 위험도 순위

| 순위 | 지역 | 격자 수 | 평균 등급 | 고위험 격자 수 | 고위험 비율(%) |
| --- | --- | --- | --- | --- | --- |
| 1 | 남천2동 | 56 | 3.25 | 12 | 21.4 |
| 2 | 민락동 | 172 | 3.13 | 28 | 16.3 |
| 3 | 광안2동 | 66 | 3.15 | 10 | 15.2 |
| 4 | 남천1동 | 70 | 3.1 | 6 | 8.6 |

<그림 4> 지역별 고위험 격자 비율 상위

![<그림 4> 지역별 고위험 격자 비율 상위](figures/p11_fig1.png)
```

**Grounded Document IR (`<doc>.ir.json` excerpt)**
```json
{
  "schema_version": "1.0",
  "stats": { "table_count": 15, "figure_count": 7, "header_numeric_pairs": 366 },
  "tables": [
    {
      "table_id": "p11_t1",
      "page": 11,
      "headers": ["순위", "지역", "격자 수", "평균 등급", "고위험 격자 수", "고위험 비율(%)"],
      "header_numeric_pairs": [
        { "header": "격자 수", "value": "56" },
        { "header": "고위험 비율(%)", "value": "21.4" }
      ]
    }
  ]
}
```

</details>

---

## How It Works

```mermaid
flowchart LR
    IN["PDF · Office · Data · Image"] --> ROUTE{"Fast Native or OCR"}
    ROUTE -->|"PDF / Office"| FAST["fast-pdf / Format Adapter<br/>(single-pass + BFS tables)"]
    ROUTE -->|"Image / Scan"| OCR["Multi-Backend OCR<br/>Vision -> Tesseract -> Surya -> VLM"]
    FAST --> VER["13-Check Verification<br/>Metrics · Consistency · Domain Invariants"]
    OCR --> VER
    VER -->|"All Checks Pass"| ACC["auto_accept<br/>MD + Grounded IR + Figures"]
    VER -->|"Fixable Issue"| REP["Targeted Repair / Page Re-Parse<br/>(auto-rollback on regression)"]
    REP --> VER
    VER -->|"Uncertain / High-Risk"| HITL["human_review<br/>(priority + exact reasons)"]
```

Every run writes four predictable artifacts:
- **`<doc>.md`** — clean Markdown with stitched multi-page tables and linked figure captions
- **`<doc>.ir.json`** — structured Document IR with `(page, bbox, parent_heading_id)` and table `header_numeric_pairs`
- **`<doc>.json`** — scores, all 13 verification/invariant checks, `human_review_decision`, repair/rollback history, and token usage
- **`figures/`** — cropped PDF charts and figures (when present)

---

## CLI & Supported Formats

| Category | Formats | Default Path |
|---|---|---|
| **PDF** | `.pdf` (digital, 2-column, merged tables, scanned) | `fast-pdf` -> optional `opendataloader-pdf` / `layout-first-pdf` / `docling` fusion & page re-parse |
| **Office** | `.docx`, `.xlsx`, `.pptx`, `.odt` | Native XML/OOXML/SpreadsheetML adapters (no LibreOffice needed) |
| **Web & Data** | `.csv` (UTF-8 / CP949), `.html`, `.json`, `.yaml`, `.xml` | Content-preserving structured adapters |
| **Images** | `.jpg`, `.jpeg`, `.png`, `.tiff`, `.webp` | Auto-enabled OCR: `apple-vision` -> `tesseract` -> `surya` -> `vlm` |

| CLI Flag | Description |
|---|---|
| `--output-dir DIR` | Output directory for `.md`, `.ir.json`, `.json`, and `figures/` |
| `--workers N` | Concurrent worker count for multi-file batch parsing |
| `--cache` | Enable SHA-256 content-hash cache (`< 20 ms` repeat runs) |
| `--ocr` / `--no-ocr` | Force-enable or disable OCR (images auto-enable OCR by default) |
| `--ocr-provider NAME` | `auto` (default), `apple-vision`, `tesseract`, `surya`, `vlm` |
| `--ocr-languages LANGS` | Tesseract language packs (default: `kor+eng`) |
| `--ocr-vlm-base-url URL` | Local OpenAI-compatible VLM server (e.g. `http://localhost:8000/v1` for MLX-VLM / vLLM / Ollama) |
| `--judge-model MODEL` | Enable optional LLM judge & visual table recovery (requires `OPENAI_API_KEY`) |

<details>
<summary>Project layout &amp; reproducing tests / benchmarks</summary>

```text
src/parsing_agent/
├── cli.py / config.py / cache.py             # CLI, PARSING_AGENT_* config, SHA-256 cache
├── pdf_context.py / fast_vector_tables.py    # Single-pass PyMuPDF & BFS merged-cell tables
├── parsers.py / borderless_tables.py / fusion.py / page_reparse.py / docling_parser.py
├── format_parsers.py / ocr.py                # Office/data adapters & multi-backend OCR
├── evaluation.py / verification.py / invariants.py / table_metrics.py / toc.py / judge.py
├── document_ir.py / figures.py               # Grounded Document IR (<doc>.ir.json) & figure crops
├── workflow.py / workflow_state.py           # LangGraph repair loop & rollback guard
└── repair.py / llm_repair.py / visual_repair.py / reporting.py / tracing.py / llm_usage.py
benchmarks/   golden/   tests/   docs/EXAMPLES.md
```

```bash
uv run --extra dev pytest -q
uv run python benchmarks/run_four_criteria_eval.py   # GT + 100p stress + traps
uv run python benchmarks/run_expanded_validation.py --mode core
```

</details>

## License

[MIT](LICENSE)
