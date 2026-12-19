# English monthly table benchmark

The US Bureau of Labor Statistics published these Employment Situation releases in both PDF and HTML. The manifest pins both files by SHA-256. Only PDF pages enter the parser. HTML header IDs and row groups supply the evaluation keys. No source documents are bundled.

| Release | PDF pages (1-based) | Tables | Numeric cells |
|---|---|---|---:|
| [Jan 5, 2024](https://www.bls.gov/news.release/archives/empsit_01052024.htm) | 14–18 | A-1 through A-4 | 1,431 |
| [July 5, 2024](https://www.bls.gov/news.release/archives/empsit_07052024.htm) | 12–16 | A-1 through A-4 | 1,431 |
| [April 4, 2025](https://www.bls.gov/news.release/archives/empsit_04042025.htm) | 11–15 | A-1 through A-4 | 1,431 |

Each table is an isolated workflow run. A-2 retains its two physical pages and repeated headers. The April release was added after developing the first extraction rules. All releases share the same publisher and layout family. These are paired-source regression checks, not an independent estimate of general English document accuracy. OCR and image-based structure recognition are outside this test.

## Measurement

A match requires exactly one value for the full row path (population group, subgroup where applicable, indicator) and the full column path (adjustment, month, year). Hierarchy components use a spaced slash. The scorer normalizes case, whitespace and curly apostrophes. Footnote markers are excluded from the comparison. Number formatting is significant. A different but valid serialization may fail this deliberately strict test. The two triples printed per extract give matches, expected cells and emitted cells for final Markdown and IR numeric pairs respectively.

| Workflow | Markdown matches | IR matches | Automatically accepted extracts with a mismatch / all extracts |
|---|---:|---:|---:|
| a5673c6 | 0 / 4,293 | 0 / 4,293 | 4 / 12 |
| Monthly geometry recovery | 4,293 / 4,293 | 4,293 / 4,293 | 0 / 12 |

The previous parser retained many numbers but lost their full keys. All 12 new extracts passed automatic review. A separate challenge changed one value, swapped two amounts, swapped headers, removed a row or duplicated a row in each result. All 60 modified candidates went to review even with perfect upstream scores. This tests the gate after extraction. It cannot detect every error shared by the PDF extraction and verification code.

The runtime check compares the final ordered rows with cached PDF geometry. The table preservation score uses an exact match only when every page has one recovered monthly table and the number of Markdown grids agrees. Unresolved two-band headers with repeated year lines trigger review. Other document metrics, such as heading retention, are separate. Use the HTML comparison for accuracy.

## Reproduce

Run from the repository root with the project installed. The recorded run used PyMuPDF 1.27.2.3. Download each manifest URL with .htm and .pdf appended. Save each pair under its manifest key, for example bls.htm and bls.pdf. Upstream revisions that change the pinned hashes require a new review.

```sh
export PYTHONPATH="$PWD/src"
python benchmarks/english/bls.py prepare /tmp/sources /tmp/english-data
python benchmarks/english/bls.py run /tmp/english-data /tmp/english-output
python benchmarks/english/challenge.py /tmp/english-data /tmp/english-output
python benchmarks/english/bls.py score /tmp/english-data /tmp/english-output
```

For the baseline, point PYTHONPATH at the src directory of commit a5673c6 and run the same benchmark script with a different output directory. Keep the [Korean period benchmark](../periods/README.md) separate because its scoring rules differ.
