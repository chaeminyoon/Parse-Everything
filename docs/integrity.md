# Document integrity and local review

## Regression checks

Run from the repository root on Python 3.12.

```bash
uv sync --frozen --extra dev
uv run --frozen --extra dev python -m pytest -q
uv run --frozen --extra dev python -m pytest -q tests/test_parse_everything_audit.py -s
```

The 100-page generated fixture must retain all 100 tables, including the first ten. The test compares each output row and 300 sums against the generator's expected values. A passing arithmetic check alone cannot detect an omitted table. Historical results in benchmarks/results predate this fix. The expanded benchmark accepts --corpus-root and looks for optional PDFs under real_pdfs and expanded_corpus/pdfs. The Korean coastal sample belongs in real_pdfs/coastal-hazard-report-sample.pdf. Missing external files are skipped. Use the per-run document count.

Numeric checks use reference grids from the PDF context. They compare unambiguous rows under matching headers, normalize valid thousands separators and retain sign and unit. A disagreement triggers numeric_cell_mismatch. See report.verification.invariants.numeric_conflicts in the JSON report. Corrected pages must contain evidence of the expected value. Repeated keys, undetected tables, OCR-only pages and units embedded in prose need separate verification. The default reference limit is 40 pages. Confidence is a score, not a calibrated probability.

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

The existing parser and repair interfaces still exchange Markdown. The workflow scans that string for region boundaries after each edit. It reuses regions by page, type and exact raw content, including their word and numeric counts, table grids and column consistency. Identical blocks may share results. Changed indices identify cache misses, so moving an identical block can reuse its measurements. The document digest still covers order. The evaluator keeps at most 512 grid-pair scores per run. Document-wide coverage, order, table matching, quality gates and any configured judge are evaluated again. Ambiguous pipe syntax uses a whole-text consistency check. Inspect revision summaries in evaluation snapshots to see reuse before final formatting.

## Adaptive PDF routing

Default routing records the profile, page statistics, reason, selected parser and candidate comparisons under `routing`. Short forms have up to four pages, ruling on at least 75% of pages and at least 1,000 extracted characters per page on average. The workflow compares layout-first-pdf and fast-pdf on these documents. Ranking uses initial auto-accept eligibility, passing numeric retention, total score and numeric retention, in that order. The preferred parser wins ties. Repairs happen after selection, so final scores can still regress. Scan routing uses source-text when OCR was applied successfully. Other profiles normally start with fast-pdf. The CLI accepts `--fixed-parser` or an explicit `--parsers` list to disable profile overrides.

## Review-based learning

For a controlled comparison, submit the same file to `POST /documents?parser=fast-pdf` and `POST /documents?parser=layout-first-pdf`. Review each output against the original and post its own decision. The API stores the actual parser used, PDF digest and profile. The authenticated `GET /policy` response lists [approvals, rejections] per profile and parser. Only the latest verdict for each unique digest, profile and parser counts. Earlier runs without features are excluded.

Automatic routing excludes the current PDF digest. Within a profile each parser needs five or more distinct reviewed PDFs. A difference of at least 0.15 in smoothed approval rates, (approvals + 1) / (reviews + 2), activates a preference. A layout preference triggers comparison and a fast preference starts with fast-pdf. Final verification remains mandatory. Set PARSE_LEARN=0 to disable feedback influence. The policy uses local decisions only. Notes, automatic decisions and benchmark scores are excluded. It does not fine-tune model weights. Thresholds are initial heuristics. Evaluate on held-out human reviews before relying on them.

See the [paired public PDF evaluation](../benchmarks/results/PUBLIC_PDF_COMPARISON.md).
