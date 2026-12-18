# Paired public PDF evaluation

Compared [the integrity baseline](https://github.com/chaeminyoon/Parse-Everything/commit/c2d1b3e897ae62d8b736269d4fad6088c3301bdb) with [document revisions and routing](https://github.com/chaeminyoon/Parse-Everything/commit/8e9c81eb4c975536a93f7d064527a0a28e5ea0f0). The [manifest and measurements](public_pdf_comparison.csv) include source URLs, SHA-256 hashes, output hashes, decisions and per-document measurements. No source PDFs or user feedback are included.

## What changed

| Metric | Before | After |
| --- | ---: | ---: |
| Completed PDFs | 123 | 123 |
| Pages | 1,925 | 1,925 |
| Mean text coverage | 95.49% | 96.10% |
| Mean internal score | 0.78924 | 0.79083 |
| Documents with repair actions | 27 | 22 |
| Recorded repair actions | 80 | 70 |
| Auto-accepted | 40 | 40 |
| Referred for review | 83 | 83 |
| Observed median per PDF | 1.738 s | 2.204 s |
| Observed p95 per PDF | 7.795 s | 8.994 s |

The router selected fast-pdf 114 times and layout-first-pdf nine times. All nine changed Markdown hashes belong to IRS forms. Their text coverage increased. Six internal quality scores rose, while f1040sa, f1040sb and f1040s2 declined. The largest drop was f1040sa (0.77346 to 0.62866). Inspect those documents first when collecting human labels. No review decision changed.

Coverage measures token overlap with extracted source text. The score and decisions come from the parser itself. This corpus lacks independent transcriptions and human labels. We tuned the routing comparison on it after observing a regression on f941. Treat it as a development set. For a separate regression check on the six bundled reference PDFs, mean CER and WER were both zero, mean heading F1 was 0.9333 and mean TEDS was 1.0 on the four with tables. These results do not estimate public-corpus accuracy.

## Scope and reproduction

The 123 distinct downloadable inputs comprised 94 ACL Anthology papers, 10 arXiv papers and 19 IRS PDFs. We attempted 141 URLs, retaining files that downloaded and opened successfully. The sample is biased toward digital English papers. It does not cover scanned or Korean administrative documents. MuPDF emitted 91 structure-tree error messages on the final run. Processing completed, but successful completion cannot establish correct reading order.

Use Python 3.12, the same dependencies and the same input bytes for both checkouts. Save each PDF as its manifest ID with the .pdf extension. IRS URLs can change in place. Check input hashes before comparing. The runner writes to a new file and disables OCR, tracing, the external judge and the result cache. For the baseline, keep the runner from the new checkout and point PYTHONPATH at the older src directory.

```bash
uv sync --frozen --extra dev
export PARSING_AGENT_MULTICORE_WORKERS=1
PYTHONPATH="/path/to/baseline/src:$PWD" .venv/bin/python -m benchmarks.real_corpus /path/to/pdfs before.jsonl --workers 3
PYTHONPATH="$PWD/src:$PWD" .venv/bin/python -m benchmarks.real_corpus /path/to/pdfs after.jsonl --workers 3
```

Latency covers WorkflowRunner.run including artifacts. Document order and competing workloads differed. The baseline ran as downloads arrived and the revised run shared CPU with other checks. The observed latency increase warrants a controlled repeat before attributing it to the code.

A separate [single-worker form check](public_form_timings.csv) ran the same 14 forms in CSV order twice per version, in baseline, revised, revised, baseline order. Each pass used a fresh Python process and OMP_THREAD_LIMIT=1. Median time over 28 observations per version rose from 286.23 ms to 1,465.86 ms. Running two parsers for these forms is costly. Use `--fixed-parser` or `POST /documents?parser=fast-pdf` when latency is the priority. These measurements precede a follow-up fix for isolated pipe characters in Markdown table rows.
