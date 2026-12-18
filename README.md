<p align="center">
  <a href="README.md">English</a> | <a href="README.ko.md">한국어</a>
</p>

<h1 align="center">Parse Everything</h1>

<p align="center">Self-healing document parsing that evaluates outputs, routes targeted repairs, and rolls back regressions.</p>

<p align="center">
  <a href="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml"><img src="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue.svg" alt="Python 3.11+">
</p>

Parse Everything is an agentic parsing workflow for long, table-heavy PDFs and structured office documents. Built around Korean environmental impact assessment (EIA) reports (50 to 200 pages with multi-page tables, merged cells, and broken headings), it runs a score-and-repair loop instead of relying on a single-pass parser.

## Key Capabilities

- **Fast single-pass native PDF engine (`fast-pdf`)**: Extracts text and vector drawings in one PyMuPDF pass (`pdf_context.py`, `fast_vector_tables.py`) with BFS merged-cell (`rowspan`/`colspan`) flattening, multi-column reading order, running header/footer stripping, and cross-page table stitching (**21–35× faster** than the legacy multi-pass pipeline).
- **Consistency verification & HITL auto-processing gate**: Runs 13 deterministic checks (`verification.py`, `invariants.py`)—numeric retention, table header-to-numeric binding, reading-order LIS, TEDS-lite cell grounding, raster blindness guard, OCR confidence guard, and **domain invariants** (table total arithmetic verification + clinical dosage/unit corruption detection)—to route documents into `auto_accept` vs. `human_review` with priority and reason codes.
- **Multi-backend OCR & 2-Tier VLM escalation**: Supports `auto` fallback across macOS Apple Vision (`ocrmac`), Tesseract (with parallel 0/90/180/270° auto-rotation and TSV word-confidence scoring), Surya OCR, and OpenAI / local OpenAI-compatible VLM escalation (`--ocr-vlm-base-url` for MLX-VLM, vLLM, or Ollama).
- **Iterative quality loop & targeted page re-parsing**: Runs `parse -> evaluate -> inspect -> route -> repair` with rollback protection, plus 2-stage page-targeted re-parsing (`page_reparse.py`) that re-processes only defective pages and rejects regressions.
- **Structured Document IR, figure cropping, & content-hash caching**: Emits `<doc>.ir.json` (`document_ir.py`) with `(page, bbox, parent_heading_id)` grounding and table `header_numeric_pairs`, crops PDF figures/charts into `figures/` (`figures.py`), and supports `--workers` multi-file concurrency + SHA-256 `--cache` (`cache.py`, **73–128× faster** on repeated documents).
- **Cross-parser fusion & TOC structure floor**: Pools `fast-pdf`, `opendataloader-pdf`, layout-first PyMuPDF, and optional `docling`, restoring PDF bookmark headings and adopting alternate table blocks only when verified.
- **Unified multi-format & keyless mode**: Handles PDF, `.docx`, `.pptx`, `.xlsx`, `.odt`, `.csv`, `.html`, `.json`, `.yaml`, `.xml`, and images offline without an API key, with optional LLM/VLM repair escalation when configured.

## Workflow & Repair Strategy

```mermaid
graph LR
    A[parse] --> B[evaluate]
    B -->|gate failed| C[inspect]
    B -->|passed| F[finalize]
    C --> D[route]
    D -->|repair plan| E[repair]
    D -->|nothing worth fixing| F
    E -->|re-score| B
```

Node-to-node contracts stay typed (`TypedDict` / dataclasses) so free-form judge prose never drives routing:

| Node | Emits |
|---|---|
| `parse` | `candidate`, `parse_errors` |
| `evaluate` | `metrics`, `table_issues` (enum), `table_cell_similarity`, `rollback_events` |
| `inspect` | `repair_targets` (`issue_type`, `route_name`, `severity`, `confidence`) |
| `route` | `repair_plan` (`strategy`, `expected_gain`, `estimated_cost`, `skip_reason`) |
| `repair` | `repairs`, `attempted_repair_routes`, `visual_repair_rejections` |

### Repair Escalation Tiers

| Issue | Strategy | Cost |
|---|---|---|
| Duplicate lines, blank lines, truncated sentences | Heuristic normalization | Free |
| Stalled issues after heuristic pass | LLM text repair (line window + source evidence) | 1 LLM call / issue |
| Low body coverage (`< 0.72`) | Direct LLM text repair | 1 LLM call / issue |
| Broken tables, merged cells, missing headers | Vision table reconstruction (cropped page + next page top) | 1 vision call / table |

Vision patching includes three guards built from human-labeled golden-set failures: page re-lookup when a label is missing on the target page, skipping crops when no anchor exists, and rejecting reconstructions (`content_mismatch`) unless at least half of the cells appear in the underlying PDF text layer.

## Architecture

```mermaid
graph TB
    subgraph Orchestration
        LG[LangGraph StateGraph<br/>conditional repair loop]
    end
    subgraph LLM
        HTTP[OpenAI-compatible REST<br/>retry and usage tracking]
        HTTP --> J[judge]
        HTTP --> T[text repair]
        HTTP --> V[table reconstruction]
    end
    subgraph DocumentProcessing["Document Processing"]
        ODL[parser pool<br/>opendataloader · layout-first · docling]
        FITZ[PyMuPDF]
        OCR[Surya OCR]
    end
    subgraph Observability
        LS[LangSmith traces]
        USE[LLM usage accounting]
    end
    LG --> HTTP
    LG --> ODL
    LG --> FITZ
    LG --> OCR
    LG -.-> LS
    HTTP -.-> USE
```

| Layer | Choice | Role |
|---|---|---|
| Orchestration | LangGraph | Six-node state machine with conditional edges, rollback guard, and typed state |
| LLM / VLM calls | OpenAI-compatible REST (`urllib`) | Single retry & usage-accounting path across judge, text repair, table vision, and VLM OCR (cloud or local `--ocr-vlm-base-url`) |
| PDF handling | PyMuPDF single-pass context (`pdf_context.py`) | Shared text/drawing extraction, vector BFS merged-cell tables, TEDS-lite grids, figure cropping, page crops |
| Parser pool | `fast-pdf`, `opendataloader-pdf`, `layout-first-pdf`, `docling` (optional) | Swappable adapter registry with verified block fusion & page-targeted re-parsing |
| Verification & IR | `verification.py`, `invariants.py`, `document_ir.py`, `cache.py` | 13 consistency/invariant checks, HITL `auto_accept`/`human_review` gate, bbox-grounded IR, SHA-256 cache |
| OCR | `auto` (`apple-vision` / `tesseract` / `surya` / `vlm`) | Auto-orientation (0/90/180/270°), word-level confidence scoring, low-confidence VLM escalation |
| Tracing | LangSmith | Structured node summaries only (document bodies excluded) |
| Tests | `pytest` (328 tests), `uv`, GitHub Actions | Offline test suite running without API keys |

## Benchmarks

### 1. Repair Loop on Controlled Damage

Round 1 reflects the plain base-parser output before repair:

| Scenario | Base parser | Final loop output |
|---|---:|---:|
| Noisy document with broken headings and tables | 0.862 | 0.981 |
| Half-missing body text | 0.406 | 0.930 |
| Injected bad repair | 0.862 | 0.862 (rolled back) |

### 2. Head-to-Head vs. Open-Source Parsers (3 Korean EIA PDFs, 2026-07-02)

All engines are scored with the same deterministic metric prior to the 2026-07-13 fusion and TOC additions:

| Engine | Average | Consultation doc | Project overview doc | Target-area doc | Time / doc |
|---|---:|---:|---:|---:|---:|
| **Parse-Everything** | **0.732** | **0.812** | 0.630 | 0.755 | 186–260s |
| [markitdown](https://github.com/microsoft/markitdown) | 0.666 | 0.785 | **0.680** | 0.531 | 0.1–1.4s |
| [docling](https://github.com/docling-project/docling) | 0.657 | 0.783 | 0.426 | **0.761** | 5–77s |
| [opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf) | 0.655 | 0.744 | 0.583 | 0.638 | 1.1–5.3s |
| [pymupdf4llm](https://github.com/pymupdf/pymupdf4llm) | 0.358 | 0.405 | 0.000 | 0.669 | 0.7–16.5s |

No single engine wins every document, and single-pass parsers can collapse to `0.000` on structural failures. Parse-Everything leads on average (`0.732`) by raising the minimum floor (`0.630`). The `186–260s` runtime reflects the full LLM + vision repair loop intended for offline batch EIA ingestion where table fidelity outweighs per-document latency.

### 3. Latency vs. Quality Trade-Off (Keyless Fusion + TOC vs. Full Loop, 2026-07-13)

After cross-parser fusion, TOC restoration, and a **TEDS ≥ 0.8 vision gate** (skipping vision calls when extracted grids are already healthy), deterministic keyless execution runs in seconds on standard documents while full LLM+vision recovery remains available for damaged Korean PDFs (see [benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md)):

| Document | Keyless score (time) | Full loop score (time) | Takeaway |
|---|---:|---:|---|
| NOAA NDBC Guide (19 TOC entries) | **0.856** (`3.2s`) | 0.855 (`273s`) | Keyless fusion + TOC hits upper bound without LLM calls |
| NOAA CO-OPS Spec (8p) | **0.765** (`2.8s`) | 0.761 (`126s` after gate, down from `731s`) | TEDS gate cuts full-loop runtime `5.8x` with zero score loss |
| Hwaseong EIA Summary (31p, Korean) | 0.719 (`4.0s`) | **0.817** (`389s`) | Full LLM/vision loop adds `+0.098` on complex domain tables |
| KIOST Marine Report (117p, Korean) | 0.714 (`27s`) | — | Completes cleanly without repair |

Reproduce head-to-head runs with `uv sync --extra bench --extra bench-docling && uv run python benchmarks/run_head_to_head.py data/*.pdf`.

### 4. External Ground-Truth Benchmark (CER / WER / True TEDS / Heading Tree F1)

To evaluate without self-metric bias, [benchmarks/independent_metrics.py](benchmarks/independent_metrics.py) implements decoupled metrics (zero `src/parsing_agent` imports): exact Levenshtein CER/WER, Zhang-Shasha Tree Edit Distance Similarity (`TEDS`, `table -> tr -> td`), and ordered `(level, text)` Heading Tree F1 across 6 deterministic Ground-Truth PDFs generated by [benchmarks/build_gt_pdfs.py](benchmarks/build_gt_pdfs.py) (nested headings, bilingual Korean+English prose, bordered table, borderless whitespace table, 2-page split table with repeated header, and a mixed 2-table report).

| Engine | Mean CER ↓ | Mean WER ↓ | Mean TEDS (4 table docs) ↑ | Mean Heading F1 ↑ | Median Time (s) |
|---|---:|---:|---:|---:|---:|
| **Parse-Everything (keyless)** | **0.0016** | **0.0061** | **1.0000** | **0.7694** | 0.71 |
| [opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf) | 0.0137 | 0.0184 | 0.5881 | **0.7694** | 0.28 |
| [pymupdf4llm](https://github.com/pymupdf/pymupdf4llm) | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 0.15 |
| [markitdown](https://github.com/microsoft/markitdown) | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 0.09 |

Key takeaways from [benchmarks/results/independent_gt_results.md](benchmarks/results/independent_gt_results.md):
- **Lowest text error & tied-best heading tree**: `Parse-Everything (keyless)` achieves the lowest Mean CER (`0.0016`) and WER (`0.0061`) and ties `opendataloader-pdf` on Heading Tree F1 (`0.7694`), while `markitdown` emits plain text (`0.0000` Heading F1).
- **Multi-page split table recovery**: On `05_multipage_split_table.pdf`, `merge_split_tables` scores `1.0000` TEDS and `0.0000` CER/WER, whereas `opendataloader-pdf` (`0.3525`), `pymupdf4llm` (`0.3525`), and `markitdown` (`0.2342`) leave the table split with duplicate headers.
- **Keyless borderless table recovery**: On `04_borderless_table.pdf`, geometric 1D whitespace-projection recovery (`borderless_tables.py`) scores `1.0000` TEDS (`0.0000` CER/WER) without `docling`, outperforming `pymupdf4llm` (`0.8600`), `markitdown` (`0.8214`), and `opendataloader-pdf` (`0.0000`) and lifting Mean TEDS to `1.0000`.

Reproduce with `uv sync --extra bench && uv run python benchmarks/run_independent_eval.py`.

### 5. Human-Labeled Golden Pilot ([golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md))

In a 10-document human-labeled pilot (single rater; directional validation), `llm_judge_score` (`ρ=+0.73, p=0.018`) and `total_score` (`ρ=+0.69, p=0.027`) correlated positively with overall human quality ratings, while two blind spots were exposed: `text_coverage` (`ρ=+0.09`, because the `pypdf` baseline missed text inside images) and `structure_retention` (`ρ=−0.33`, saturated at `0.85+` even when heading order broke).

Those findings drove six concrete fixes documented in [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md), plus an updated `structure_retention` scorer that penalizes heading order inversions, hierarchy skips (`H1 -> H4`), level flattening, and duplicate headings:
1. `merge_split_tables`: merges cross-page split tables and demotes repeated continuation headers.
2. Low-confidence raster flag: warns when raster area is `>= 20%` or image blocks are `>= 5`/page.
3. `docling` TableFormer fallback: supplies visual reference grids (`extract_reference_grids`) when ruled grids are absent.
4. `remove_plain_table_remnants`: strips duplicate plain-text table lines left beside Markdown tables.
5. Korean OCR fallback (`mac-ocr`): uses Apple Vision (`ocrmac`) on macOS instead of Chinese-biased RapidOCR defaults.
6. Vector diagram verdict: confirmed flowcharts (`Figure`) should not be forced into Markdown tables.

### 6. Expanded 42-Case Real-World Validation (Fast Engine, Verification, Multi-Format, OCR & Cache)

Measured offline on Apple M5 (keyless mode) using [benchmarks/run_expanded_validation.py](benchmarks/run_expanded_validation.py) and [benchmarks/run_four_criteria_eval.py](benchmarks/run_four_criteria_eval.py) — full breakdown in **[benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)** ([JSON](benchmarks/results/expanded_validation_results.json)):

| Validation Suite | Cases | Speed / Throughput | Accuracy / Quality | HITL / Safety Outcome |
|---|---:|---|---|---|
| **Real Public PDFs** (7 domains, 178 pages: KR EIA/Hazard, NOAA, arXiv *Transformer*/*BERT*/*Docling*, IRS 1040, NIST AI RMF & SP 800-218) | 10 | `19.10s` cold · `13.22s` (`13.5 p/s`, 4w) · **`91.9ms` warm `--cache` (207.8×; up to 477.7×)** | Mean score `0.859`, coverage **`97.1%`**, numeric **`94.7%`**, `62` IR tables, `3,292` header-numeric pairs, `20` cropped figures | `5` `auto_accept` / `5` `human_review` (flags IRS 1040 checkbox grid & complex 2-col edge cases) |
| **Office & Structured Data** (`.docx`, `.xlsx`, `.pptx`, `.odt`, `.csv` cp949, `.html`, `.yaml`, `.xml`) | 8 | **`2.89ms`** mean latency | Mean score **`0.972`**, coverage **`100.0%`** | **`8 / 8` `auto_accept`** (`100%` STP) |
| **Images & Camera Photos** (6 Wikimedia photos: Rx, receipts, invoices, 1868 ledger + 3 rotated/sum-trap cases) | 9 | Apple Vision **`0.17–2.06s`** (up to **7.8×** faster than Tesseract) | 270°-rotated KR/EN Rx: **`0.63s`**, `100%` conf, **0 errors**; Spanish invoice `100%` conf; 1868 ledger `98.0%` conf | Handwritten/thermal/1902 gothic photos + Tesseract `30mg→30078` & corrupted-sum invoice (`91.3%` conf) blocked as `human_review (high)` |
| **Adversarial False-Positive & Invariant Traps** | 8 | `< 5ms` per check | Structural, raster blindness, table sum arithmetic, clinical dosage unit, OCR self-comparison traps | **`8 / 8` caught (`0.0%` false-positive rate)** |
| **External Ground-Truth PDFs** (`independent_metrics.py`) | 6 | **`0.097s`** total (median **`15.1ms`**, **21.2×** faster vs legacy `2.052s`) | CER **`0.0000`**, WER **`0.0000`**, True TEDS **`1.0000`**, Heading F1 **`0.9333`** (`0.7694 → 0.9333`) | `6 / 6` verified |
| **100-Page Table-Heavy Stress PDF** | 1 | **`0.156s` cold (`640.2 p/s`)** · **`18.15ms` warm `--cache`** | **`270 / 270`** table total-sum arithmetic invariants passed | `auto_accept` |

Reproduce with `uv run python benchmarks/run_four_criteria_eval.py` and `uv run python benchmarks/run_expanded_validation.py --mode core`.

## Quick Example & Multi-Format Output

```console
$ uv run parsing-agent examples/dredging_plan.pdf
Best score: 0.901
Document: dredging_plan.pdf
Stats: 137 chars, 24 words, 10 lines
Output: outputs/dredging_plan.md
Report: outputs/dredging_plan.json
```

`outputs/dredging_plan.md` *(Korean environmental mitigation table extracted from a ruled PDF)*:

```markdown
# 제5장 저감방안

공사 시 발생하는 부유사 확산을 저감하기 위하여 오탁방지막을 설치한다. 설치 구간과 규격은 아래 표와 같다.

|구간|연장(m)|형식|
|---|---|---|
|북측 호안|320|고정식|
|남측 개구부|180|이동식|
```

<details>
<summary>Preview: real-document parsing (Hwaseong EIA PDF · NOAA XLSX) — see all 12 examples & gallery in docs/EXAMPLES.md</summary>

**PDF — Hwaseong EIA summary (0.719 keyless / 0.817 full loop)**

<img src="docs/images/formats/pdf_original.jpg" width="460" alt="EIA summary page with a site map and photo grid">

**XLSX — NOAA fisheries monitoring (0.931)**

<img src="docs/images/formats/xlsx_original.jpg" width="680" alt="NOAA monitoring spreadsheet first sheet">

Full unedited CLI runs (`PDF`, `CSV cp949`, `DOCX`, `HTML`, `YAML`, `XLSX`, `XML`, `ODT`) and all 6 real-document comparisons (`PDF`, `DOCX`, `PPTX`, `XLSX`, `XML`, `CSV`): **[docs/EXAMPLES.md](docs/EXAMPLES.md)**

</details>

## Installation & Usage

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev
# On macOS, enable Apple Vision Neural Engine OCR:
uv sync --extra dev --extra mac-ocr

export OPENAI_API_KEY=sk-...   # optional; runs keyless deterministic mode if unset
uv run parsing-agent document.pdf --output-dir outputs/run-1
# Batch concurrency + SHA-256 content-hash cache:
uv run parsing-agent docs/*.pdf --workers 4 --cache
# Image / prescription OCR (auto-enables OCR for image files; optional local VLM server):
uv run --extra mac-ocr parsing-agent photo.jpg --ocr-vlm-base-url http://localhost:8000/v1

uv run --extra dev pytest
```

Each run writes `<doc>.md`, `<doc>.ir.json` (bbox-grounded Document IR with table `header_numeric_pairs`), `<doc>.json` (score trajectory, consistency/invariant verification, `human_review_decision`, repair plan, rollback events, and token usage), and cropped PDF charts under `figures/`. Structured non-PDF formats are scored on normalized plain content (`PARSING_AGENT_STRUCTURED_CONTENT_EVALUATION_ENABLED`, default on) so adding Markdown headings or tables does not penalize string similarity.

## Limitations

- **Self-metric bias & baseline coverage**: `run_head_to_head.py` scores engines under Parse-Everything's internal rubric. Independent validation lives in [benchmarks/independent_metrics.py](benchmarks/independent_metrics.py) and [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md). While `structure_retention` now penalizes heading order inversions, hierarchy skips (`H1 -> H4`), flattening, and duplication, `text_coverage` still compares against `pypdf` extracted text (mitigated by the low-confidence raster warning).
- **Borderless tables scope**: Keyless geometric recovery (`borderless_tables.py`) handles whitespace-aligned `>= 3`-column tables (`1.0000` TEDS on `04_borderless_table.pdf`), whereas 2-column or multi-line wrapped borderless tables and raster tables still benefit from `--extra bench-docling` or the vision repair loop.
- **Post-loop cleanup**: A lossless pass after the scoring loop removes table remnants, fills merged-cell category blanks, and merges split tables outside the loop so the internal scorer does not penalize those normalizations.
- **Large unbookmarked PDFs**: Documents over 100 pages without embedded PDF bookmarks (such as `kiost_2030` at `260p`) remain structure bottlenecks (`0.348`).

## Project Layout & Roadmap

```text
src/parsing_agent/
├── cli.py / config.py / cache.py  # CLI entry point, PARSING_AGENT_* settings & SHA-256 cache
├── workflow.py / workflow_state.py # LangGraph state machine, rollback, batch & typed contracts
├── pdf_context.py / fast_vector_tables.py # Single-pass PyMuPDF context & BFS vector tables
├── parsers.py / borderless_tables.py / docling_parser.py / fusion.py / page_reparse.py
├── format_parsers.py / ocr.py     # Office/web/data adapters & multi-backend OCR (Vision/Tesseract/Surya/VLM)
├── evaluation.py / verification.py / invariants.py / judge.py / table_metrics.py / toc.py
├── document_ir.py / figures.py    # Grounded Document IR (<doc>.ir.json) & PDF figure cropping
├── repair.py / llm_repair.py / visual_repair.py / visual_tasks.py / visual_tables.py
└── reporting.py / tracing.py / llm_usage.py / monitoring.py / filetype.py / textutil.py
benchmarks/   golden/   tests/   docs/EXAMPLES.md
```

- [x] Fast native PDF engine (`fast-pdf`), multi-format office/web/data, and multi-backend OCR (`apple-vision`, `tesseract`, `surya`, `vlm`)
- [x] Deterministic consistency verification, domain invariants (table arithmetic & clinical dosage), HITL gate, Document IR, and content-hash cache

## License

[MIT](LICENSE)
