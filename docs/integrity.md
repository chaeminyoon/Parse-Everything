# Document integrity and local review

## Regression checks

Run from the repository root on Python 3.12.

```bash
uv sync --frozen --extra dev
uv run --frozen --extra dev python -m pytest -q
uv run --frozen --extra dev python -m pytest -q tests/test_parse_everything_audit.py -s
```

The 100-page generated fixture must retain all 100 tables, including the first ten. The test compares each output row and 300 sums against the generator's expected values. A passing arithmetic check alone cannot detect an omitted table. Historical results in benchmarks/results predate this fix. The expanded benchmark accepts --corpus-root and looks for optional PDFs under real_pdfs and expanded_corpus/pdfs. The Korean coastal sample belongs in real_pdfs/coastal-hazard-report-sample.pdf. Missing external files are skipped. Use the per-run document count.

Numeric checks use reference grids from the PDF context. They compare unambiguous rows under matching headers, normalize valid thousands separators and retain sign and unit. A disagreement triggers numeric_cell_mismatch. See report.verification.invariants.numeric_conflicts in the JSON report. Corrected pages must contain evidence of the expected value. Repeated keys, undetected tables, OCR-only pages and units embedded in prose need separate verification. Ruled-table verification now covers all pages by default. Confidence is a score, not a calibrated probability.

## Operational changes

- Batch output folders with conflicting stems receive a numeric suffix in input order. Use a fresh output root for each batch. An existing output root is still writable.
- Cache v2 ignores older entries. Regenerate old outputs from their sources. Cached runs restore snapshots and regenerate figure files from the input. OCR jobs with side files bypass result caching.
- Changes to parsed content invalidate stale geometry. Regenerated Markdown-based IR can lack bounding boxes. Keep the original PDF for manual review.
- Previously generated documents and historical benchmark records are unchanged.

## Optional local PDF service

Use trusted PDFs on a private workstation. The service accepts one request at a time and returns 429 if the parser is busy. PDF input is limited to 20 MiB. OCR and the external judge are disabled. The process removes the uploaded PDF after parsing. Extracted text, figures, diagnostic files and SQLite reviews remain under PARSE_LOCAL_DIR (default ~/.parse-everything). Choose a private directory outside the repository and set a retention policy.

```bash
export PARSE_LOCAL_TOKEN="$(python -c 'import secrets; print(secrets.token_hex(32))')"
uv run --frozen --extra dev --with-requirements service/requirements.txt python -m pytest -q service/check_api.py
uv run --frozen --extra dev --with-requirements service/requirements.txt uvicorn service.api:create_app --factory --host 127.0.0.1 --workers 1
```

Use the same token in the client shell. POST /documents returns a run ID, Markdown, IR, verification and decision. GET /metrics reports completed runs, review counts and mean processing time. The feedback endpoint stores human decisions. They inform future parser selection as described below. They never edit the submitted document.

```bash
curl -fsS -H "Authorization: Bearer $PARSE_LOCAL_TOKEN" -H "Content-Type: application/pdf" --data-binary @benchmarks/gt_pdfs/03_bordered_table.pdf http://127.0.0.1:8000/documents
curl -fsS -H "Authorization: Bearer $PARSE_LOCAL_TOKEN" http://127.0.0.1:8000/metrics
```

After checking the output, set RUN_ID to its ID. Choose approve or reject.

```bash
curl -fsS -H "Authorization: Bearer $PARSE_LOCAL_TOKEN" -H "Content-Type: application/json" -d '{"decision":"approve","note":"Checked against the source"}' "http://127.0.0.1:8000/documents/$RUN_ID/feedback"
```

Keep the server on loopback. External deployment requires isolation for untrusted inputs, access controls, quotas and retention management.

## Document revisions

Every accepted parser or repair output enters the workflow as an immutable revision. Its ordered regions preserve page markers, text, headings, tables and whitespace. Joining all raw strings reproduces the Markdown, including line endings. The IR JSON exposes both these regions and structured elements. The native parser can attach bounding boxes. Link-only figure enrichment retains that geometry. Content changes invalidate stale coordinates.

The existing parser and repair interfaces still exchange Markdown. Table layout cleanup, inline image cleanup, fused table splits and merged leading cell repairs use region patches. Same-kind edits preserve unaffected objects. Changes to boundaries or page markers trigger resegmentation. Cross-page merging, document-wide transforms and visual recovery still use Markdown adapters. It reuses regions by page, type and exact raw content, including their word and numeric counts, table grids and column consistency. Identical blocks may share results. Changed indices identify cache misses, so moving an identical block can reuse its measurements. The document digest still covers order. The evaluator keeps at most 512 grid-pair scores per run. Document-wide coverage, order, table matching, quality gates and any configured judge are evaluated again. Ambiguous pipe syntax uses a whole-text consistency check. Inspect revision summaries in evaluation snapshots to see reuse before final formatting.

## Adaptive PDF routing

Default routing records the profile, page statistics, reason, selected parser and candidate comparisons under `routing`. Short forms have up to four pages, ruling on at least 75% of pages and at least 1,000 extracted characters per page on average. Short forms try fast-pdf first. Layout comparison is skipped on auto-accept or when coverage and numeric retention both reach 0.95, either a table was detected or the score reaches 0.70, and neither header binding nor cell similarity raises a warning. This shortcut never bypasses final verification. The first attempted parser wins exact ties. Ranking uses initial auto-accept eligibility, passing numeric retention, total score and numeric retention, in that order. Repairs happen after selection, so final scores can still regress. Scan routing uses source-text when OCR was applied successfully. Other profiles normally start with fast-pdf. The CLI accepts `--fixed-parser` or an explicit `--parsers` list to disable profile overrides.

## Review-based learning

For a controlled comparison, submit the same file to `POST /documents?parser=fast-pdf` and `POST /documents?parser=layout-first-pdf`. Review each output against the original and post its own decision. The API stores the actual parser used, PDF digest and profile. The authenticated `GET /policy` response lists [approvals, rejections] per profile and parser. Only the latest verdict for each unique digest, profile and parser counts. Earlier runs without features are excluded.

Automatic routing excludes the current PDF digest. Within a profile each parser needs five or more distinct reviewed PDFs. A difference of at least 0.15 in smoothed approval rates, (approvals + 1) / (reviews + 2), activates a preference. A layout preference triggers comparison and a fast preference starts with fast-pdf. Final verification remains mandatory. Set PARSE_LEARN=0 to disable feedback influence. The policy uses local decisions only. Notes, automatic decisions and benchmark scores are excluded. It does not fine-tune model weights. Thresholds are initial heuristics. Evaluate on held-out human reviews before relying on them.

See the [paired public PDF evaluation](../benchmarks/results/PUBLIC_PDF_COMPARISON.md).

### Paired reviews

The service stores page count, mean text length, image fraction and proportions of ruled and multicolumn pages for new runs. With at least 20 distinct documents in a profile reviewed on both engines with opposite verdicts and matching features, a nearest-neighbor classifier can override the aggregate preference. It compares the relative differences in length and page count and absolute differences in the other three fractions using squared Euclidean distance. Seven of nine nearest neighbors must agree, with all nine within squared distance 0.5. Otherwise the aggregate policy applies. GET /policy includes paired counts. Earlier reviews without vectors still contribute to aggregate policy. This implementation was tested with synthetic votes. Real-world lift is unknown.

### Follow-up measurements

Baseline a013c3b and adaptive routing f1c9045 were compared on the [14 form inputs](../benchmarks/results/adaptive_forms.csv) identified in the [public manifest](../benchmarks/results/public_pdf_comparison.csv). Use the CSV order and call benchmarks.real_corpus.measure sequentially in one fresh process per pass. Pass order was baseline, revised, revised, baseline with one worker and OMP_THREAD_LIMIT=1. All 14 Markdown hashes, scores and review decisions matched across runs. Four inputs skipped layout comparison. Median elapsed time across 28 measurements per version fell from 1485.85 to 946.39 ms. Total measured time fell from 42.88 to 32.45 seconds. These forms informed threshold tuning. Machine load varied. This is a development measurement.

The [Korean manifest](../benchmarks/results/mof_ko.csv) contains three distinct Ministry of Oceans and Fisheries PDFs with 327 pages, including the port redevelopment notice, its annex and the revised national port plan. One run per version produced identical Markdown hashes, table counts, scores, coverage and decisions. Only the 65-page notice was auto-accepted. Treat the other two as manual review priorities. No independent transcriptions were available. Exact hash checks detect drift and require human interpretation.

Save the three originals under their manifest IDs with a .pdf extension. Use a fresh output path. The checker rejects duplicate, changed or missing inputs, changed Markdown or decisions, table/page count changes and score or coverage drops.

```bash
export OMP_THREAD_LIMIT=1 PARSING_AGENT_MULTICORE_WORKERS=1
uv run --frozen --extra dev python -m benchmarks.real_corpus /path/to/mof mof.jsonl --workers 2
uv run --frozen --extra dev python -m benchmarks.check_mof mof.jsonl
```

### Selective table recovery

The [paired measurements](../benchmarks/results/mof_selective.csv) compare f6c1cea with c3c6c0f on the three PDFs in the Korean manifest. Native PyMuPDF detections are detached from the page and cached in the document context. A completed empty detection is reusable. Exceptions leave the page eligible for retry. Vector-derived tables are kept separate from native detections. Long PDFs use smaller work units so free workers can pick up later pages. Results are assembled in page order.

Cross-parser fusion ranks current tables first. If the best possible score of 1 cannot beat a current match by the required margin, it skips alternate work for that reference. For mapped references the layout parser visits only pages containing unresolved grids. Ambiguous repeated grids with page markers are skipped. References now cover all pages. Unmapped references and engines without page selection retain whole-document fallback. Direct table swaps can patch IR regions. Insertions and mixed edits retain the text adapter.

To reproduce single-worker measurements, use the new benchmark module in both runs, setting PYTHONPATH to the desired checkout's src directory followed by the current repository root. Use a fresh process and output file per run.

```bash
export OMP_THREAD_LIMIT=1
PYTHONPATH="$PWD/src:$PWD" .venv/bin/python -m benchmarks.profile_tables /path/to/mof results.jsonl
.venv/bin/python -m benchmarks.check_mof results.jsonl
```

The single-worker harness counts calls to Page.find_tables and repeat visits to the same PDF page. Two runs per version preserved all three output hashes, scores, table counts, coverage and decisions. The 70-page plan fell from 112 calls to 45 with zero repeat visits. Mean elapsed time fell from 20.11 to 15.17 seconds on that input. Aggregate elapsed time fell 13.5%. The 65-page and 192-page inputs took 6.4% and 0.3% longer respectively. Background work overlapped some timings. These few runs establish the call reduction more reliably than the latency change.

Four-worker checks used PARSING_AGENT_MULTICORE_WORKERS=4 and benchmarks.real_corpus.measure sequentially on 67503-2, 38158-2 and 38158-3 in fresh processes. The original version took 18.27 seconds total in one pass. Revised passes took 17.97 and 15.60 seconds. Hashes and decisions matched. Worker counts are independent of the single-worker call instrumentation.

### Korean accuracy development set

The [new regression manifest](../benchmarks/results/mof_accuracy.csv) supersedes the historical output hashes in mof_ko.csv. Retain the original source URLs and input hashes. The coverage and internal scores are diagnostics. The change in reference scope affects score comparisons. Set PARSING_AGENT_TABLE_CELL_METRIC_MAX_PAGES to a positive number to cap deterministic evaluation and verification. Fusion and page recovery can still consult all pages.

The development labels were transcribed by the coding assistant from rendered PDF pages. They cover selected cells and groups, with no independent human adjudication. Physical page numbers include covers. The order check requires all group items in sequence after the correct heading without intervening items or headings from other groups. Numeric cells require a unique exact row, column and value after whitespace and quote normalization.

| Source and page | Before f11df66 | Current |
| --- | ---: | ---: |
| 38158-2 p29, year and metric bindings | 0/6 | 6/6 |
| 38158-2 p29, numbered groups | 0/3 | 3/3 |
| 38158-3 p11, area change | 3/3 | 3/3 |
| 67503-2 p29, growth and container traffic | 14/16 | 16/16 |

Run the following on a directory containing the three PDF inputs and a flat directory of parsed Markdown files named by manifest ID.

```bash
uv run --frozen --extra dev python -m benchmarks.korean_gold /path/to/markdown
uv run --frozen --extra dev python -m benchmarks.fit_panel /path/to/mof
```

The offline fitter searches vertical tolerances from 1 to 12 PDF points. Each correct labeled value adds one point and each wrong binding costs two. The six training cells from 38158-2 select 6 points, tied with 7 through 12. The default remains 7. Set PARSING_AGENT_PANEL_TOLERANCE for a separate trial. This fits one geometry parameter on a single development page. It does not establish performance on unseen layouts.

The numeric_binding report compares extracted reference grids with Markdown tables. It counts unique matches, mismatches, ambiguous joins and missing keys. Grid extraction itself can be wrong. The 192-page annex had 106 ambiguous quantities and the 70-page plan had 115 unmatched quantities. Both still require review. The plan also triggered low table similarity with all pages included. The 65-page document retained auto-accept, with token overlap changing from 88.39% to 87.97%.

Use --vision-page-retry only when the configured Vision endpoint is authorized to receive rendered flagged pages. It is off by default. --no-ocr disables this retry. The retry requires confidence of at least 0.90, no illegible spans, no injected page markers and matching numeric tokens from the source text layer. This conservative guard can reject raster-only pages with numbers. The workflow then re-evaluates and can roll back the proposal. Only simulated VLM responses were exercised.
