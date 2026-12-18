<p align="center">
  <a href="README.md">English</a> · <a href="README.ko.md">한국어</a>
</p>

<h1 align="center">Parse Everything</h1>

<p align="center">
  <strong>Fast, self-verifying document parsing that knows when it is wrong.</strong><br/>
  Extract RAG-ready Markdown and bbox-grounded JSON IR from PDFs, Office files, and camera photos —<br/>
  verify numbers, tables, and OCR confidence automatically — and block silent errors before they reach production.
</p>

<p align="center">
  <a href="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml"><img src="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Tests-328%20passed-2ea44f.svg" alt="328 Tests Passed">
  <img src="https://img.shields.io/badge/Mode-Local%20Keyless%20%7C%20Optional%20VLM-1f2937.svg" alt="Local Keyless or Optional VLM">
</p>

<p align="center">
  <a href="#the-problem-every-rag-pipeline-hides">Why</a> ·
  <a href="#real-parse-showcase-the-hardest-parts">Showcase</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#how-it-works">Architecture</a> ·
  <a href="#supported-formats--cli">CLI &amp; Formats</a>
</p>

---

## The Problem Every RAG Pipeline Hides

Most document parsers succeed silently — even when the output is broken:

- A financial table drops a row so `100 + 200 + 300` sums to `900`, and your pipeline indexes it without a warning.
- A 2-column academic PDF scrambles reading order across columns or splits a multi-page table in half.
- Tesseract OCR misreads `Ambroxol 30mg Tablet` as `Ambroxol 30078 Tablet` while reporting **90.5% confidence**.
- A raster-only PDF returns only the cover title, scoring `0.95` text coverage against its own empty text layer.

**Parse Everything fixes both speed and trust.** It runs a single-pass native PDF engine (**15.1 ms** median, **640 pages/sec** on 100-page table PDFs), checks every output against **13 deterministic verification & domain invariant guards**, repairs or rolls back regressions automatically, and routes risky documents to `human_review` with exact reason codes.

```console
# Corrupted OCR prescription (90.5% OCR conf, "30mg" misread as "30078")
Decision: human_review (priority=high, reasons=clinical_dosage_invariant_violation)

# Same 270-degree rotated prescription with Apple Vision (0.57s, 0 character errors)
Decision: auto_accept  (confidence=1.000, priority=none)

# 15-page Transformer paper (0.97s, 10 tables, 195 header-numeric pairs, 2 figures)
Decision: auto_accept  (confidence=0.949, priority=none)
```

---

## Real Parse Showcase: The Hardest Parts

Real, unedited outputs on the exact edge cases where single-pass parsers break.

### 1. Multi-Level Merged Headers + 5-Page Stitched Engineering Table
**Input**: `CO-OPS_Measurement_Spec.pdf` (NOAA, 12 pages) — a 2-level merged header spanning 5 columns, bulleted multi-line cells, and one table broken across **pages 1–5** with repeating footers.
**Result**: `0.56 s` · `5 pages -> 1 stitched table` · `header_numeric_binding = 1.000` · `298 header-numeric pairs`

<table>
<tr>
<td width="44%" valign="top">
<strong>Original PDF (Page 1 of 5-page table)</strong><br/><br/>
<img src="docs/images/showcase/coops_p1.png" alt="NOAA CO-OPS Measurement Spec Page 1 with merged header table">
</td>
<td width="56%" valign="top">
<strong>Actual Parsed Output (excerpt)</strong>

```markdown
## Section 1: NWLON, PORTS and Short Term Water Level Sensors

| ... / Measurement Parameter | ... / Sensor Type | ... / Sensor Manufacturer & Model | ... / Estimated Accuracy |
| --- | --- | --- | --- |
| Water Level (Primary) | Air Acoustic Sensor Mounted in Protective Well | Aquatrak3003-XCR-4 Model 3000 Transducer with Model 4110 Controller | Relative to Datum ± 0.02 m (Individual) ± 0.005 m (monthly means) |
| Water Level (Primary) | Pressure - Dual Orifice Bubbler | Two (2) Paroscientific Digiquartz® Intelligent Transmitters - Model # 6000-30G | Relative to Datum ± 0.02 m (Individual) ± 0.005 m (monthly means) |
| ... (14 more rows stitched seamlessly across pages 2-5 with footers stripped) |
```

- Parent header preserved across all columns via BFS `colspan`/`rowspan` flattening.
- Repeating page footers (`Updated 12/2025`, `Page N`) stripped automatically.

</td>
</tr>
</table>

### 2. Korean HWP-to-PDF Report: Structured Table + Auto-Cropped Chart
**Input**: `coastal-hazard-report-sample.pdf` (24 pages) — Korean statistical tables alongside embedded vector/raster charts where standard parsers drop figures and split sentences mid-line.
**Result**: `0.315 s` · `TEDS-lite = 1.000` · `15 tables / 366 header-numeric pairs` · `7 figures cropped` · `Decision: auto_accept`

<table>
<tr>
<td width="44%" valign="top">
<strong>Original PDF (Page 11)</strong><br/><br/>
<img src="docs/images/showcase/kr_p11.png" alt="Korean coastal hazard report page 11 with table and chart">
</td>
<td width="56%" valign="top">
<strong>Actual Parsed Markdown + Auto-Cropped Figure</strong>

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

## 4.2 고위험 지역 요인 프로파일
```

<strong>Auto-extracted <code>figures/p11_fig1.png</code>:</strong><br/>
<img src="docs/images/showcase/kr_p11_fig1.png" width="320" alt="Auto-cropped chart figure from page 11">

</td>
</tr>
</table>

### 3. 270-Degree Sideways Prescription Photo: OCR + Silent-Corruption Guard
**Input**: Sideways 270-degree bilingual Korean/English prescription photo with clinical drug dosages (`500mg`, `650mg`, `30mg`).

<table>
<tr>
<td width="38%" valign="top">
<strong>Original 270-deg Sideways Input</strong><br/><br/>
<img src="docs/images/showcase/rx_rotated.png" alt="270-degree rotated Korean and English prescription image">
</td>
<td width="62%" valign="top">
<strong>Tesseract (4.47 s · 90.5% conf — Silent Error Caught!)</strong>

```text
3. Ambroxol 30078 Tablet | 18/19 | 1 일 3 회 | 5 일 분
-> Decision: human_review (priority=high)
-> Reasons:  clinical_dosage_invariant_violation
```
Even at **90.5% OCR confidence**, the domain invariant catches `30mg -> 30078` and blocks auto-processing.

<strong>Apple M5 Vision (0.57 s · 100.0% conf — 0 Errors)</strong>

```text
처방전 (MEDICAL PRESCRIPTION)
발행기관: 서울중앙내과의원 (Seoul Central Clinic)
교부일자: 2026-05-12 | 환자성명: 홍길동 (Hong Gil Dong)
질병분류기호: J03.9 (Acute Tonsillitis)
1. Amoxicillin 500mg Capsule | 1회 1캡슐 | 1일 3회 | 7일분
2. Acetaminophen 650mg Tablet | 1회 1정 | 1일 3회 | 5일분
3. Ambroxol 30mg Tablet | 1회 1정 | 1일 3회 | 5일분
-> Decision: auto_accept (confidence=1.000, priority=none)
```

</td>
</tr>
</table>

---

## Benchmarks

<p align="center">
  <img src="docs/images/showcase/benchmark_chart.svg" alt="Parse Everything latency and True TEDS table accuracy comparison chart">
</p>

### Faster and More Accurate Than Single-Pass Parsers

Evaluated with decoupled external metrics ([benchmarks/independent_metrics.py](benchmarks/independent_metrics.py) — zero `src/` imports) on 6 deterministic ground-truth PDFs (nested headings, Korean+English prose, bordered table, borderless table, 2-page split table, mixed report):

| Engine | Mean CER (lower) | Mean WER (lower) | True TEDS (higher) | Heading F1 (higher) | Median Latency |
|---|---:|---:|---:|---:|---:|
| **Parse Everything (`fast-pdf`, offline)** | **0.0000** | **0.0000** | **1.0000** | **0.9333** | **15.1 ms** |
| [markitdown](https://github.com/microsoft/markitdown) | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 90 ms (`6.0x` slower) |
| [pymupdf4llm](https://github.com/pymupdf/pymupdf4llm) | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 150 ms (`9.9x` slower) |
| [opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf) | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 280 ms (`18.5x` slower) |

### Validated Across 42 Real-World Cases (6 Modalities)

Measured offline without API keys on Apple M5 — full per-document breakdown in **[benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)** ([JSON](benchmarks/results/expanded_validation_results.json)):

| Validation Suite | Cases | Speed / Throughput | Quality & Structure | Safety / HITL Outcome |
|---|---:|---|---|---|
| **Public Real-World PDFs** *(178 pages: KR EIA/Hazard, NOAA, arXiv Transformer/BERT/Docling, IRS 1040, NIST AI RMF & SP 800-218)* | 10 | `19.1 s` cold · `13.2 s` (`13.5 p/s`, 4w) · **`91.9 ms` warm `--cache` (208x; up to 478x)** | Mean score `0.859`, coverage **`97.1%`**, numeric **`94.7%`**, `62` IR tables, `3,292` header-numeric pairs, `20` cropped figures | `5` `auto_accept` / `5` `human_review` *(flags IRS 1040 checkbox grid & 2-col edge cases)* |
| **Office & Structured Data** *(`.docx`, `.xlsx`, `.pptx`, `.odt`, `.csv` cp949, `.html`, `.yaml`, `.xml`)* | 8 | **`2.89 ms`** mean | Mean score **`0.972`**, coverage **`100.0%`** | **`8 / 8` `auto_accept`** (`100%` STP) |
| **Camera Photos & Scans** *(6 Wikimedia photos: prescriptions, receipts, 1868 ledger, invoices + 3 rotated/sum-trap cases)* | 9 | Apple Vision **`0.17–2.06 s`** *(up to **7.8x** faster than Tesseract)* | 270-deg KR/EN Rx: **`0.63 s`**, `100%` conf, **0 errors**; Spanish invoice `100%`; 1868 ledger `98.0%` | Handwritten/thermal/gothic photos + Tesseract `30mg->30078` & broken-sum invoice (`91.3%` conf) blocked as `human_review (high)` |
| **Adversarial Traps** *(raster blindness, lost headers, scrambled order, broken table sums, dosage unit corruption, OCR self-eval)* | 8 | `< 5 ms` / check | Structural + domain invariant guards | **`8 / 8` caught (`0.0%` false positives)** |
| **External Ground-Truth PDFs** | 6 | **`97 ms`** total (`15.1 ms` median, **21.2x** faster) | CER/WER **`0.0000`**, TEDS **`1.0000`**, Heading F1 **`0.9333`** | `6 / 6` verified |
| **100-Page Table Stress PDF** | 1 | **`0.156 s` cold (`640.2 p/s`)** · **`18.1 ms` warm `--cache`** | **`270 / 270`** table total-sum invariants passed | `auto_accept` |

<details>
<summary>More benchmarks &amp; research logs (EIA head-to-head, LLM full-loop trade-offs, human-labeled pilot)</summary>

- **Per-document 42-case report**: [benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)
- **Keyless Fusion vs. Full LLM+Vision Loop** (NOAA, Hwaseong 31p EIA, KIOST 117p): [benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md) — TEDS `>= 0.8` vision gate cuts full-loop runtime `5.8x` on healthy tables while preserving `+0.098` recovery gain on damaged Korean EIA tables.
- **Human-Labeled Golden Pilot** (10 real documents): [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md) — `ρ=+0.73` (LLM judge) and `ρ=+0.69` (total score) human alignment; drove split-table merging, raster blindness guards, Apple Vision Korean OCR, and heading hierarchy checks.
- **Visual Gallery & 12 Unedited CLI Examples**: [docs/EXAMPLES.md](docs/EXAMPLES.md)

</details>

---

## Quickstart

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/). Works **100% offline without an API key**.

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev

# macOS: enable Apple Vision Neural Engine OCR for photos & scans
uv sync --extra dev --extra mac-ocr
```

### CLI

```bash
# Single PDF -> emits .md, .ir.json, .json, and figures/
uv run parsing-agent examples/dredging_plan.pdf --output-dir outputs/demo

# Batch folder with 4 workers + SHA-256 content-hash cache
uv run parsing-agent docs/*.pdf --workers 4 --cache

# Camera photo or prescription (OCR auto-enables on image inputs)
uv run --extra mac-ocr parsing-agent photo.jpg

# Optional 2-tier escalation to a local VLM (MLX-VLM / vLLM / Ollama) or OpenAI
uv run --extra mac-ocr parsing-agent photo.jpg --ocr-vlm-base-url http://localhost:8000/v1
# or: export OPENAI_API_KEY=sk-...
```

### Python API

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
<summary>Sample output: Markdown + bbox-grounded Document IR JSON</summary>

**`outputs/demo/dredging_plan.md`**
```markdown
# 제5장 저감방안

공사 시 발생하는 부유사 확산을 저감하기 위하여 오탁방지막을 설치한다. 설치 구간과 규격은 아래 표와 같다.

| 구간 | 연장(m) | 형식 |
| --- | --- | --- |
| 북측 호안 | 320 | 고정식 |
| 남측 개구부 | 180 | 이동식 |
```

**`outputs/demo/dredging_plan.ir.json`** *(excerpt)*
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

## Single-Pass Parsers vs. Parse Everything

| Failure Mode | Typical Single-Pass Parser | Parse Everything |
|---|---|---|
| **Merged headers & multi-page tables** | Drops parent headers; splits tables across page breaks | BFS vector merged-cell flattening + cross-page table stitching |
| **Financial / statistical sum errors** | Never checks arithmetic | Verifies `Total` / `Subtotal` (`합계`/`소계`) rows against body sums |
| **Corrupted medical dosages in OCR** | Passes silently if mean OCR confidence looks high | Domain invariant catches unitless/corrupted dosages (`30mg -> 30078`) |
| **Sideways or handwritten photos** | Crashes or emits garbled text as `1.0` score | Auto-rotates (0/90/180/270 deg), scores word confidence, escalates to VLM or `human_review` |
| **Bad repair / hallucinated patch** | Overwrites output blindly | Re-evaluates every patch and **rolls back automatically** on any regression |
| **Citation-backed RAG** | Plain Markdown only | Emits `<doc>.ir.json` with `(page, bbox, parent_heading_id)` + `header_numeric_pairs` + `figures/` |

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

Every run writes four artifacts:
1. **`<doc>.md`** — clean Markdown with stitched multi-page tables and linked figure captions
2. **`<doc>.ir.json`** — structured Document IR with `(page, bbox, parent_heading_id)` and table `header_numeric_pairs`
3. **`<doc>.json`** — scores, all 13 verification/invariant checks, `human_review_decision`, repair/rollback history, and token usage
4. **`figures/`** — cropped PDF charts and figures (when present)

---

## Supported Formats & CLI

| Category | Formats | Default Path |
|---|---|---|
| **PDF** | `.pdf` (digital, multi-column, merged tables, scanned) | `fast-pdf` -> optional `opendataloader-pdf` / `layout-first-pdf` / `docling` fusion & page re-parse |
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
<summary>Preview: real-document parsing gallery (Korean EIA PDF &amp; NOAA XLSX)</summary>

**PDF — Hwaseong EIA summary**

<img src="docs/images/formats/pdf_original.jpg" width="460" alt="EIA summary page with site map and photo grid">

**XLSX — NOAA fisheries monitoring**

<img src="docs/images/formats/xlsx_original.jpg" width="680" alt="NOAA monitoring spreadsheet first sheet">

See all 12 unedited CLI runs and visual comparisons in **[docs/EXAMPLES.md](docs/EXAMPLES.md)**.

</details>

---

## Project Layout & Tests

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
benchmarks/   golden/   tests/ (328 tests)   docs/EXAMPLES.md
```

```bash
uv run --extra dev pytest -q                         # 328 tests, offline, ~3s
uv run python benchmarks/run_four_criteria_eval.py   # GT + 100p stress + traps
uv run python benchmarks/run_expanded_validation.py --mode core
```

## License

[MIT](LICENSE)
