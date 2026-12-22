<p align="right">
  <a href="README.md">English</a> · <a href="README.ko.md">한국어</a>
</p>

# Parse Everything

[![CI](https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg)](https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)

Document parser that converts PDFs, scans, and Office files into Markdown and coordinate-grounded JSON (`DocumentIR`). After parsing, it runs deterministic checks on numeric retention, header bindings, table columns, and reading order, then marks each document `auto_accept` or `human_review`. Runs locally with no API key; optional LLM judge and VLM escalation are off by default.

## Examples

### Attention Is All You Need (Table 4, p. 10)

Source: [arXiv:1706.03762](https://arxiv.org/pdf/1706.03762) (15 pages).

![Table 4 from Attention Is All You Need](docs/examples/attention_table4.png)

Output from `fast-pdf` (709 ms for all 15 pages, `auto_accept`, `169/169` elements with bounding boxes):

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

The typo `el al.` comes from the source PDF. Same 15-page PDF run offline on the same machine:

| Parser | Time (15p) | Table 1 (p. 6) | Table 4 (p. 10) |
| --- | ---: | --- | --- |
| Parse Everything (`fast-pdf`) | 709 ms | Markdown table | 12 rows, 3 columns |
| `markitdown` 0.1.10 | 864 ms | Flattened text | 7 misaligned columns, spaces stripped |
| `opendataloader-pdf` 2.7.0 | 1,905 ms | Flattened text | 4 rows joined per cell, `&amp;` escaped |
| `pymupdf4llm` 1.27.2.3 | 3,040 ms | Markdown table | 4 rows joined with `<br>`, ran OCR on p. 3-4 diagrams |

<details>
<summary>IR excerpt for Table 4 (<code>p10-t1</code>)</summary>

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

### US Bureau of Labor Statistics (Table A-1, p. 14)

Source: [BLS Employment Situation, Jan 5, 2024](https://www.bls.gov/news.release/archives/empsit_01052024.pdf#page=14). Full excerpt in [`docs/examples/outputs.json`](docs/examples/outputs.json).

![Table A-1 from US Bureau of Labor Statistics showing two columns named Dec. 2023](docs/examples/employment.png)

Two columns share the sub-header `Dec. 2023`, one under `Not seasonally adjusted` and one under `Seasonally adjusted`. Each output column keeps its parent header (3 of 10 columns shown; `auto_accept`, confidence `0.9005`):

| Employment status, sex, and age | Not seasonally adjusted / Dec. 2023 | Seasonally adjusted / Dec. 2023 |
| --- | ---: | ---: |
| TOTAL / Civilian noninstitutional population | 267,991 | 267,991 |
| TOTAL / Civilian labor force | 166,661 | 167,451 |
| TOTAL / Participation rate | 62.2 | 62.5 |

Against the official published BLS HTML `<th id>` / `<td headers>` attributes across 3 releases (Tables A-1 through A-4, 12 tables, 4,293 numeric cells), full-path exact matches went from `0 / 4,293` at baseline commit `a5673c6` (4 wrong auto-accepts) to `4,293 / 4,293` in both Markdown and IR with 0 wrong auto-accepts. A mutation test swapping values, headers, or rows flagged `60 / 60` modified extracts for review. Details and reproduction steps are in [`benchmarks/english/README.md`](benchmarks/english/README.md).

### NOAA CO-OPS Sensor Specification (12 pages)

<img src="docs/images/showcase/coops_p1.png" width="75%" alt="NOAA CO-OPS Sensor Specifications page 1">

A 16-row specification table continues across pages 1 to 5 under a `colspan=5` banner row. The parser flattens the two-level header, strips the repeated `Updated 12/2025` footer, and stitches the 5 pages into one table in 0.56 s (298 header-numeric pairs, `header_binding = 1.0`). Two rows shown:

| CO-OPS Sensor Spec... / Measurement Parameter | CO-OPS Sensor Spec... / Sensor Type | CO-OPS Sensor Spec... / Sensor Manufacturer & Model | CO-OPS Sensor Spec... / Estimated Accuracy | CO-OPS Sensor Spec... / Measurement Specifications |
| --- | --- | --- | --- | --- |
| Water Level (Primary) | Air Acoustic Sensor Mounted in Protective Well | Aquatrak 3003-XCR-4 Model 3000 Transducer with Model 4110 Controller | Relative to Datum ± 0.02 m (Individual measurement) ± 0.005 m (monthly means) | Each individual measurement is the average of 181 one-second water level samples, centered on each tenth of an hour, with a three standard deviation outlier rejection test applied. The standard deviation and number of rejected outliers for this average are also reported. (3 minute water level average) |
| Water Level (Primary) | Pressure - Dual Orifice Bubbler | Two (2) Paroscientific Digiquartz® Intelligent Transmitters - Model # 6000-30G | Relative to Datum ± 0.02 m (Individual measurement) ± 0.005 m (monthly means) | Each individual measurement is the average of 36 five-second water level samples, centered on each tenth of an hour, with a three standard deviation outlier rejection test applied. The standard deviation and number of rejected outliers for this average are also reported. (3 minute water level average) |

The run still routed this file to `human_review` (`low_table_cell_similarity`, priority `medium`) because `teds_lite` scored `0.691` on the dense multi-line cells.

For real US EPA (`.docx`), NASA PACE (`.pptx`), and NOAA (`.xlsx`, `.xml`, `.csv`) outputs, see [`docs/EXAMPLES.md`](docs/EXAMPLES.md).

## Benchmarks

### Ground-truth PDFs (6 documents)

Scored with [`benchmarks/independent_metrics.py`](benchmarks/independent_metrics.py) using exact Levenshtein CER/WER, Zhang-Shasha tree edit distance TEDS on the 4 table PDFs, and ordered Heading Tree F1. Full per-document tables are in [`benchmarks/results/independent_gt_results.md`](benchmarks/results/independent_gt_results.md) and [`benchmarks/results/four_criteria_results.json`](benchmarks/results/four_criteria_results.json).

| Parser | Mean CER | Mean WER | Mean TEDS (4 tables) | Mean Heading F1 | Median time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Parse Everything (`fast-pdf`, keyless) | 0.0000 | 0.0000 | 1.0000 | 0.9333 | 16.6 ms |
| `pymupdf4llm` | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 150 ms |
| `markitdown` | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 90 ms |
| `opendataloader-pdf` | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 280 ms |

Most of the TEDS gap comes from `04_borderless_table.pdf` (1.000 vs 0.860 / 0.821 / 0.000) and `05_multipage_split_table.pdf` (1.000 vs 0.353 / 0.234 / 0.353). These 6 generated PDFs are regression checks, not an estimate of accuracy on arbitrary documents.

### Public PDF corpus (1,000 pages, `allenai/olmOCR-bench`)

Deduplicated sample of 1,000 single-page PDFs (539 scorable pages, 2,106 exact normalized checks, OCR disabled). Methodology and reproduction script are in [`benchmarks/results/independent.md`](benchmarks/results/independent.md).

| Check | `fast-pdf` | `pymupdf4llm` | Poppler (`pdftotext -layout`) |
| --- | ---: | ---: | ---: |
| Non-empty output (`/ 1,000`) | 890 | 878 | 890 |
| Table cell strings (`/ 853`) | 674 | 564 | 667 |
| Reading order (`/ 448`) | 98 | 93 | 24 |

With the separate `reading_text` extractor, reading order passes rose from 98 to 115 (and 129 with English OCR enabled on 68 scanned pages).

### Other recorded evaluations

- Real public English PDFs (`Attention`, `BERT`, `Docling`, `NOAA CO-OPS`, `NOAA NDBC`, `NIST AI RMF`, `NIST SP 800-218 SSDF`, `IRS 1040`, 153 pages total): [`benchmarks/results/EXPANDED_VALIDATION.md`](benchmarks/results/EXPANDED_VALIDATION.md). A separate 123-PDF (1,925-page) sweep of ACL Anthology, arXiv, and IRS forms is in [`benchmarks/results/PUBLIC_PDF_COMPARISON.md`](benchmarks/results/PUBLIC_PDF_COMPARISON.md).
- Image tables (Table Transformer + English cell OCR on 50 pages rendered at 2x PNG): `137 / 139` cell text (`130 / 139` with header/neighbor relations) on dev, and `90 / 116` (`80 / 116` with relations) on unseen holdout ([`benchmarks/results/english_cells.json`](benchmarks/results/english_cells.json)).
- Verification traps and throughput: `8 / 8` corrupted/trap cases routed to `human_review` (`0.0%` false auto-accept); 100-page table stress PDF parsed in `0.39 s` ([`benchmarks/results/four_criteria_results.json`](benchmarks/results/four_criteria_results.json)).
- Human-labeled pilot (Spearman `rho = +0.73` for LLM judge, `+0.69` for total score): [`golden/PILOT_FINDINGS.md`](golden/PILOT_FINDINGS.md). Korean examples and benchmarks are in [`README.ko.md`](README.ko.md).

## Install & Usage

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev

# Optional extras
uv sync --extra dev --extra mac-ocr                  # Apple Vision OCR (macOS)
uv sync --extra dev --extra image-tables --extra cell-ocr  # local TATR + PP-OCRv5
```

CLI:

```bash
uv run parsing-agent path/to/paper.pdf --output-dir outputs/demo
uv run parsing-agent docs/*.pdf --workers 4 --cache
uv run --extra mac-ocr parsing-agent scan.png --ocr-lang eng
uv run --extra mac-ocr parsing-agent scan.png --ocr-vlm-base-url http://localhost:8000/v1
```

Python:

```python
from pathlib import Path
from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner

runner = WorkflowRunner(WorkflowConfig(result_cache_enabled=True))
result, artifacts = runner.run(Path("paper.pdf"), Path("outputs/demo"))
markdown = result.best_candidate.content
decision = result.report["human_review_decision"]
```

## Outputs & Supported Formats

Each run writes:
- `<doc>.md`: Markdown with merged-header paths, stitched multi-page tables, and figure links.
- `<doc>.ir.json`: `DocumentIR` with page numbers, bounding boxes, `cells_2d` (`rowspan`, `colspan`, `role`), `column_paths`, and `header_numeric_pairs`.
- `<doc>.json`: verification checks, `human_review_decision`, `jev_decision`, repair/rollback history, and token usage.
- `figures/`: cropped PDF figures and charts, when present.

| Category | Formats | Path |
| --- | --- | --- |
| PDF | `.pdf` | `fast-pdf` (PyMuPDF + 2D `TableIR` + selective OCR), optional `opendataloader-pdf` / `layout-first-pdf` / `docling` |
| Office | `.docx`, `.xlsx`, `.pptx`, `.odt`, `.hwpx`, `.hwp` | Native XML/OOXML/SpreadsheetML/OWPML parsers (no LibreOffice) |
| Web & data | `.csv`, `.html`, `.json`, `.yaml`, `.xml` | Structured format adapters |
| Images | `.jpg`, `.jpeg`, `.png`, `.tiff`, `.webp` | Auto OCR (`apple-vision`, `tesseract`, `surya`, `vlm`), optional local TATR |

| Flag | Description |
| --- | --- |
| `--output-dir DIR` | Output directory for `.md`, `.ir.json`, `.json`, and `figures/` |
| `--workers N` | Parallel worker count for batch parsing |
| `--cache` | SHA-256 content-hash cache |
| `--ocr` / `--no-ocr` | Force-enable or disable OCR (on by default for images) |
| `--ocr-provider NAME` | `auto` (default), `apple-vision`, `tesseract`, `surya`, `vlm` |
| `--ocr-languages LANGS` | Tesseract language packs (e.g. `eng`, `kor+eng`) |
| `--ocr-vlm-base-url URL` | OpenAI-compatible local VLM endpoint |
| `--judge-model MODEL` | Optional LLM judge and visual table recovery (`OPENAI_API_KEY`) |

## Tests & License

```bash
uv run --extra dev pytest -q
uv run python benchmarks/run_four_criteria_eval.py
uv run python benchmarks/run_production_benchmark.py
```

[MIT](LICENSE)
