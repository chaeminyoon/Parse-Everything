# Independent Ground-Truth Benchmark Results

Scored strictly with `benchmarks/independent_metrics.py` (decoupled from `parsing_agent` internals):
- **CER / WER**: exact Levenshtein error rate against `reference_text` (lower is better).
- **TEDS**: exact Zhang-Shasha tree edit distance similarity over `table -> tr -> td` on the 4 table documents (higher is better).
- **Heading Tree F1**: ordered `(level, text)` F1 over `#..######` headings (higher is better).

## Summary Across 6 Ground-Truth PDFs

| Engine | Mean CER ↓ | Mean WER ↓ | Mean TEDS (4 table docs) ↑ | Mean Heading F1 ↑ | Median Time (s) |
|---|---:|---:|---:|---:|---:|
| Parse-Everything (keyless) | 0.0016 | 0.0061 | 0.7500 | 0.7694 | 0.68 |
| opendataloader-pdf | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 0.35 |
| pymupdf4llm | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 0.18 |
| markitdown | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 0.12 |

## Per-Document Breakdown

### 01_nested_technical_spec.pdf (`nested_headings`)

| Engine | CER ↓ | WER ↓ | TEDS ↑ | Heading F1 ↑ | Time (s) |
|---|---:|---:|---:|---:|---:|
| Parse-Everything (keyless) | 0.0094 | 0.0364 | — | 0.4000 | 0.69 |
| opendataloader-pdf | 0.0094 | 0.0364 | — | 0.4000 | 0.31 |
| pymupdf4llm | 0.0000 | 0.0000 | — | 0.3750 | 0.41 |
| markitdown | 0.0047 | 0.0121 | — | 0.0000 | 0.25 |

### 02_bilingual_report.pdf (`bilingual_prose`)

| Engine | CER ↓ | WER ↓ | TEDS ↑ | Heading F1 ↑ | Time (s) |
|---|---:|---:|---:|---:|---:|
| Parse-Everything (keyless) | 0.0000 | 0.0000 | — | 0.7500 | 0.62 |
| opendataloader-pdf | 0.0000 | 0.0000 | — | 0.7500 | 0.28 |
| pymupdf4llm | 0.0000 | 0.0000 | — | 0.6000 | 0.10 |
| markitdown | 0.0000 | 0.0000 | — | 0.0000 | 0.10 |

### 03_bordered_table.pdf (`bordered_table`)

| Engine | CER ↓ | WER ↓ | TEDS ↑ | Heading F1 ↑ | Time (s) |
|---|---:|---:|---:|---:|---:|
| Parse-Everything (keyless) | 0.0000 | 0.0000 | 1.0000 | 1.0000 | 0.65 |
| opendataloader-pdf | 0.0000 | 0.0000 | 1.0000 | 1.0000 | 0.38 |
| pymupdf4llm | 0.0000 | 0.0000 | 1.0000 | 0.5000 | 0.18 |
| markitdown | 0.0000 | 0.0000 | 0.8769 | 0.0000 | 0.12 |

### 04_borderless_table.pdf (`borderless_table`)

| Engine | CER ↓ | WER ↓ | TEDS ↑ | Heading F1 ↑ | Time (s) |
|---|---:|---:|---:|---:|---:|
| Parse-Everything (keyless) | 0.0000 | 0.0000 | 0.0000 | 0.6667 | 0.68 |
| opendataloader-pdf | 0.0000 | 0.0000 | 0.0000 | 0.6667 | 0.33 |
| pymupdf4llm | 0.0000 | 0.0000 | 0.8600 | 0.5000 | 0.15 |
| markitdown | 0.0000 | 0.0000 | 0.8214 | 0.0000 | 0.11 |

### 05_multipage_split_table.pdf (`multipage_split_table`)

| Engine | CER ↓ | WER ↓ | TEDS ↑ | Heading F1 ↑ | Time (s) |
|---|---:|---:|---:|---:|---:|
| Parse-Everything (keyless) | 0.0000 | 0.0000 | 1.0000 | 0.8000 | 1.05 |
| opendataloader-pdf | 0.0729 | 0.0741 | 0.3525 | 0.8000 | 0.40 |
| pymupdf4llm | 0.0729 | 0.0741 | 0.3525 | 0.5000 | 0.25 |
| markitdown | 0.0729 | 0.0741 | 0.2342 | 0.0000 | 0.14 |

### 06_mixed_report.pdf (`mixed_report`)

| Engine | CER ↓ | WER ↓ | TEDS ↑ | Heading F1 ↑ | Time (s) |
|---|---:|---:|---:|---:|---:|
| Parse-Everything (keyless) | 0.0000 | 0.0000 | 1.0000 | 1.0000 | 0.77 |
| opendataloader-pdf | 0.0000 | 0.0000 | 1.0000 | 1.0000 | 0.37 |
| pymupdf4llm | 0.0000 | 0.0000 | 1.0000 | 0.5000 | 0.19 |
| markitdown | 0.0000 | 0.0000 | 0.8621 | 0.0000 | 0.10 |
