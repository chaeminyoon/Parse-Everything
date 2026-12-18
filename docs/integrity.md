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

Use the same token in the client shell. POST /documents returns a run ID, Markdown, IR, verification and decision. GET /metrics reports completed runs, review counts and mean processing time. The feedback endpoint records human decisions separately and does not modify the document or train a model.

```bash
curl -fsS -H "Authorization: Bearer $PARSE_LOCAL_TOKEN" -H "Content-Type: application/pdf" --data-binary @benchmarks/gt_pdfs/03_bordered_table.pdf http://127.0.0.1:8000/documents
curl -fsS -H "Authorization: Bearer $PARSE_LOCAL_TOKEN" http://127.0.0.1:8000/metrics
```

After checking the output, set RUN_ID to its ID. Choose approve or reject.

```bash
curl -fsS -H "Authorization: Bearer $PARSE_LOCAL_TOKEN" -H "Content-Type: application/json" -d '{"decision":"approve","note":"Checked against the source"}' "http://127.0.0.1:8000/documents/$RUN_ID/feedback"
```

Keep the server on loopback. External deployment requires isolation for untrusted inputs, access controls, quotas and retention management.
