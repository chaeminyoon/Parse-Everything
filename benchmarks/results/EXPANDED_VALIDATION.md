# Expanded 42-Case Real-World Validation Report

All measurements below were run offline (keyless mode, Apple M5) using `benchmarks/run_expanded_validation.py` and `benchmarks/run_four_criteria_eval.py`. Raw JSON outputs live in [expanded_validation_results.json](expanded_validation_results.json) and [four_criteria_results.json](four_criteria_results.json).

## Summary Across 6 Modalities (42 End-to-End Cases + 328 Unit Tests)

| Suite | Cases | Key Speed Result | Key Quality / Accuracy Result | HITL / Safety Result |
|---|---:|---|---|---|
| **1. Real Public PDFs** (7 domains, 178 pages) | 10 | `19.10s` cold · `13.22s` (`13.5 p/s`, 4 workers) · **`91.9ms` warm `--cache` (207.8×)** | Mean score `0.859`, coverage **`97.1%`**, numeric **`94.7%`**, `62` IR tables, `3,292` header-numeric pairs, `20` figures | `5` `auto_accept` / `5` `human_review` (complex forms/2-col) |
| **2. Office & Structured Data** (`.docx/.xlsx/.pptx/.odt/.csv/.html/.yaml/.xml`) | 8 | **`2.89ms`** mean latency | Mean score **`0.972`**, coverage **`100.0%`** | **`8 / 8` `auto_accept`** (`100%` STP) |
| **3. Images & Camera Photos** (6 Wikimedia photos + 3 Rx/invoice cases) | 9 | Apple Vision **`0.17–2.06s`** (vs Tesseract `0.61–4.98s`) | 270°-rotated KR/EN Rx: **`0.63s`**, `100%` conf, **0 errors**; real invoices `98–100%` conf | Handwritten/thermal/corrupted-sum cases safely routed to `human_review (high)` |
| **4. Adversarial False-Positive & Invariant Traps** | 8 | `< 5ms` per check | Structural + table arithmetic + clinical dosage + OCR self-comparison traps | **`8 / 8` caught (`0.0%` false-positive rate)** |
| **5. External Ground-Truth PDFs** (`independent_metrics.py`) | 6 | **`0.097s`** total (median **`15.1ms`**, **21.2×** faster) | CER **`0.0000`**, WER **`0.0000`**, True TEDS **`1.0000`**, Heading F1 **`0.9333`** | `6 / 6` verified |
| **6. 100-Page Table-Heavy Stress PDF** | 1 | **`0.156s` cold (`640.2 p/s`)** · **`18.15ms` warm `--cache`** | **`270 / 270`** table total-sum arithmetic invariants passed | `auto_accept` |

---

## 1. Real Public PDFs (10 Documents, 178 Pages)

| Document | Domain | Pages | Cold (s) | Warm `--cache` (ms) | Cache Speedup | Score | Cov | Num | Bind | TEDS-lite | IR Tables / Pairs | Figs | HITL Decision |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `coastal-hazard-report-sample.pdf` | KR Hazard Report (HWP→PDF) | 24 | 0.315 | 7.25 | 43.5× | **0.917** | 1.000 | 0.987 | 0.961 | **1.000** | 15 / 366 | 7 | `auto_accept` |
| `dredging_plan.pdf` | KR EIA Report | 1 | 0.012 | 2.76 | 4.5× | **1.000** | 1.000 | 1.000 | 1.000 | **1.000** | 1 / 2 | 0 | `auto_accept` |
| `CO-OPS_Measurement_Spec.pdf` | NOAA Engineering Spec | 12 | 0.562 | 4.71 | 119.4× | **0.907** | 0.989 | 0.930 | 1.000 | 0.691 | 5 / 298 | 0 | `human_review` (`low_table_cell_similarity`) |
| `ndbc_web_data_guide.pdf` | NOAA Technical Guide (TOC) | 15 | 0.424 | 3.63 | 116.9× | **0.942** | 0.976 | 0.948 | 1.000 | **1.000** | 4 / 15 | 1 | `auto_accept` |
| `docling_tech_report_2408.09869.pdf` | arXiv 2-Col ML Paper | 9 | 0.949 | 13.28 | 71.5× | **0.904** | 0.990 | 0.999 | 0.808 | **0.908** | 4 / 532 | 2 | `human_review` (`reading_order_error`) |
| `Attention_1706.03762.pdf` | arXiv ML Paper (*Transformer*) | 15 | 0.972 | 6.05 | 160.8× | **0.935** | 0.981 | 0.996 | 0.930 | **0.911** | 10 / 195 | 2 | `auto_accept` |
| `BERT_1810.04805.pdf` | arXiv 2-Col NLP Paper | 16 | 1.197 | 10.38 | 115.2× | **0.860** | 0.948 | 0.981 | 0.661 | **0.882** | 15 / 158 | 0 | `human_review` (`broken_header_numeric_binding`) |
| `IRS_Form_1040.pdf` | US Federal Tax Form | 2 | 0.288 | 10.15 | 28.4× | 0.608 | 0.885 | 0.958 | 0.600 | — | 2 / 10 | 0 | `human_review` (`high`, dense checkbox form) |
| `NIST_AI_RMF_100_1.pdf` | NIST AI Risk Framework | 48 | 2.017 | 7.84 | 257.3× | 0.769 | 0.955 | 0.728 | 1.000 | — | 0 / 0 | 8 | `human_review` (`low_numeric_retention`) |
| `NIST_SP_800_218_SSDF.pdf` | NIST Cybersecurity Spec | 36 | 12.359 | 25.87 | **477.7×** | 0.744 | 0.984 | 0.947 | 1.000 | **0.828** | 6 / 1,716 | 0 | `auto_accept` |
| **Total / Mean** | **7 Domains** | **178** | **19.10s** (`13.22s` 4w) | **91.9ms** | **207.8×** | **0.859** | **0.971** | **0.947** | **0.896** | **0.902** | **62 / 3,292** | **20** | **5 auto / 5 review** |

---

## 2. Multi-Format Office & Structured Data (8 Formats)

| Format | File | Latency (ms) | Score | Coverage | HITL Decision |
|---|---|---:|---:|---:|---|
| DOCX | `eia_summary.docx` | 3.60 | **1.000** | 1.000 | `auto_accept` |
| XLSX | `cost_estimate.xlsx` | 3.27 | **1.000** | 1.000 | `auto_accept` |
| PPTX | `kpi_review.pptx` | 2.41 | **1.000** | 1.000 | `auto_accept` |
| ODT | `minutes.odt` | 2.53 | **1.000** | 1.000 | `auto_accept` |
| CSV (cp949) | `kmst_stats.csv` | 2.92 | **1.000** | 1.000 | `auto_accept` |
| HTML | `notice.html` | 2.89 | **1.000** | 1.000 | `auto_accept` |
| YAML | `pipeline.yaml` | 3.19 | **0.869** | 1.000 | `auto_accept` |
| XML | `stations.xml` | 2.34 | **0.910** | 1.000 | `auto_accept` |
| **Mean** | **8 Formats** | **2.89 ms** | **0.972** | **1.000** | **8 / 8 `auto_accept` (100%)** |

---

## 3. Images & Camera Photos (9 Cases: Apple M5 Vision vs. Tesseract)

| Case | Source | Apple Vision (time / conf / decision) | Tesseract (time / conf / decision) | Key Finding |
|---|---|---|---|---|
| Real Rx Photo 1 (Crumpled + Handwriting) | Wikimedia | `2.06s` / `85.1%` (`28.6%` low) / **`human_review` (high)** | `4.98s` / `54.0%` / **`human_review` (high)** | Vision recovered handwritten clinic/ID; both safely escalated |
| Real Rx Photo 2 (Rotated + Doctor Cursive) | Wikimedia | `1.80s` / `84.2%` (`31.6%` low) / **`human_review` (high)** | `3.34s` / `73.8%` / **`human_review` (high)** | Cursive Rx safely blocked from silent `auto_accept` |
| Real Thermal Receipt (`EFTPOS`) | Wikimedia | `0.38s` / `84.6%` (`29.2%` low) / **`human_review` (high)** | `2.04s` / `41.9%` / **`human_review` (high)** | Dot-matrix `V→U` noise caught by low-conf guard |
| Real Historical Ledger Table (1868–1872) | Wikimedia | **`1.80s` / `98.0%` (`4.1%` low) / `auto_accept`** | `3.20s` / `30.8%` / `human_review` (high) | Apple Vision cleanly read dense 178-word archival table |
| Real 1902 Gothic Letterhead | Wikimedia | `0.17s` / `50.0%` / **`human_review` (high)** | `0.70s` / low / **`human_review` (high)** | Ornate Fraktur script safely escalated |
| Real Spanish Invoice (`Facturas`) | Wikimedia | **`0.51s` / `100.0%` (`0.0%` low) / `auto_accept`** | `1.10s` / lower / `human_review` | Clean printed invoice numbers extracted accurately |
| Printed KR/EN Rx (270° Rotated) | Synthetic | **`0.63s` / `100.0%` / `auto_accept` (0 errors)** | `4.47s` / `90.5%` / **`human_review` (`clinical_dosage_invariant_violation`)** | Invariant caught Tesseract's `30mg→30078` even at 90.5% conf! |
| Printed KR/EN Invoice (Valid Sum `600,000`) | Synthetic | `0.30s` / `84.6%` / `human_review` | **`0.62s` / `91.5%` / `auto_accept`** | Valid arithmetic sum passed |
| Printed KR/EN Invoice (Corrupted Sum `900,000`) | Synthetic | `0.28s` / `84.6%` / **`human_review` (high)** | `0.61s` / `91.3%` / **`human_review` (`table_arithmetic_invariant_violation`)** | Arithmetic invariant caught broken sum on OCR'd invoice at 91.3% conf! |

---

## 4. Adversarial False-Positive & Invariant Traps (8 / 8 Caught — 0.0% FP)

| # | Trap | Expected Guard Reason | Outcome |
|---:|---|---|---|
| 1 | Raster-heavy PDF (`72%` image area, `total_score=0.95`) | `high_raster_image_content` | **Caught (`human_review`, high)** |
| 2 | Numeric-only table header (lost multi-level header) | `broken_header_numeric_binding` | **Caught (`human_review`, medium)** |
| 3 | Inverted 4-section reading order | `reading_order_error` | **Caught (`human_review`, low)** |
| 4 | Dropped financial metrics (`total_score=0.90`) | `low_numeric_retention` | **Caught (`human_review`, high)** |
| 5 | Ragged Markdown table column counts | `inconsistent_table_columns` | **Caught (`human_review`, medium)** |
| 6 | Table total sum mismatch (`100+200+300 != 900`, `score=1.0`) | `table_arithmetic_invariant_violation` | **Caught (`human_review`, high)** |
| 7 | High-conf OCR clinical unit corruption (`30078 Tablet`, `conf=91%`) | `clinical_dosage_invariant_violation` | **Caught (`human_review`, high)** |
| 8 | Low-conf OCR self-comparison (`candidate==source`, `score=1.0`) | `low_ocr_confidence` | **Caught (`human_review`, high)** |
