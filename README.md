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
  <a href="#see-it-in-3-seconds">Showcase</a> ·
  <a href="#quickstart-30-seconds">Quickstart</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#hard-pdf-cases">Hard PDFs</a> ·
  <a href="#how-it-works">Architecture</a> ·
  <a href="#cli--supported-formats">CLI</a>
</p>

---

## See It in 3 Seconds

Most parsers return **silent success** even when a financial table drops a digit (`100 + 200 + 300 != 900`), a 2-column PDF scrambles reading order, or OCR misreads `Ambroxol 30mg` as `Ambroxol 30078` at **90.5% confidence**.

**Parse Everything catches its own mistakes before they enter your RAG index or database.**

<p align="center">
  <img src="docs/images/showcase/card_rx_hook.png" alt="270-degree rotated prescription: Tesseract 30mg to 30078 blocked by clinical dosage invariant vs Apple M5 Vision 0.57s verbatim output auto-accept" width="100%">
</p>

<p align="center">
  <img src="docs/images/showcase/card_real_rx_photo.png" alt="Real Wikimedia crumpled handwritten prescription photo: verbatim Tesseract vs Apple M5 Vision output, both safely routed to human_review" width="100%">
</p>

**Built for teams who cannot afford silent extraction errors:**
- **RAG & AI Engineers** tired of broken tables, scrambled 2-column papers, and hallucinated citations (emits bbox-grounded `<doc>.ir.json` + cropped `figures/`).
- **Finance, Healthcare & Legal Workflows** where one wrong number (`30mg -> 30078` or mismatched `Total` row) must trigger `human_review`, not silent auto-approval.
- **Local-First & Privacy Teams** who want `15.1 ms` offline PDF parsing and Apple Vision / local VLM OCR without per-page cloud bills.

---

## Quickstart (30 Seconds)

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/). **Runs 100% offline with zero API keys.**

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev
# macOS: enable Apple Vision Neural Engine OCR for photos & scans
uv sync --extra dev --extra mac-ocr
```

[Local image table recognition](docs/image-tables.md) · Optional Table Transformer models recover rows, columns and spans from PDFs and scans. The setup guide is in Korean.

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
