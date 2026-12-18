"""Expanded real-world validation suite across 40+ cases and 6 document modalities.

Evaluates Parse-Everything across:
1. 10 real public PDFs (~190+ pages across KR EIA/hazard, NOAA, IRS, NIST, arXiv)
   including cold latency, SHA-256 cache warm latency, and 4-worker batch pages/sec.
2. 8 non-PDF office & structured data formats (.docx, .xlsx, .pptx, .odt, .csv, .html, .yaml, .xml).
3. 9 image / camera-photo cases (real Wikimedia prescriptions, receipts, invoices + rotated/sum-trap images)
   under both local Tesseract and macOS Apple Vision (ocrmac).
4. 8 adversarial false-positive & domain-invariant traps (structural + table arithmetic + clinical dosage + OCR).
5. 100-page table-heavy stress PDF (cold vs warm cache).

Outputs structured JSON + Markdown summary in ``benchmarks/results/``.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any
import zipfile

import fitz

from parsing_agent.table_metrics import _extract_candidate_grids
from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource, EvaluationMetrics, ParseCandidate
from parsing_agent.ocr import OcrResult
from parsing_agent.verification import evaluate_verification_and_hitl_decision
from parsing_agent.workflow import WorkflowRunner

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = REPO_ROOT / "benchmarks" / "results"
DEFAULT_CORPUS_ROOT = REPO_ROOT / "benchmarks" / "corpus"


def _build_minimal_pptx(dest: Path) -> None:
    """Create a valid minimal OOXML .pptx slide deck with a title, bullets, and table."""
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
  <Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
  <Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>
</Types>"""
    root_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>
</Relationships>"""
    pres_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <p:sldIdLst>
    <p:sldId id="256" r:id="rId1"/>
    <p:sldId id="257" r:id="rId2"/>
  </p:sldIdLst>
</p:presentation>"""
    pres_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>
</Relationships>"""
    slide1 = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <p:cSld><p:spTree>
    <p:sp><p:txBody><a:p><a:r><a:t>Q4 Document Parsing KPI Review</a:t></a:r></a:p>
    <a:p><a:r><a:t>Auto-processing rate increased from 62% to 91%</a:t></a:r></a:p></p:txBody></p:sp>
  </p:spTree></p:cSld>
</p:sld>"""
    slide2 = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <p:cSld><p:spTree>
    <p:sp><p:txBody><a:p><a:r><a:t>Regional Throughput Summary</a:t></a:r></a:p>
    <a:p><a:r><a:t>Seoul: 1200 docs | Busan: 850 docs | Total: 2050 docs</a:t></a:r></a:p></p:txBody></p:sp>
  </p:spTree></p:cSld>
</p:sld>"""
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("ppt/presentation.xml", pres_xml)
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels)
        zf.writestr("ppt/slides/slide1.xml", slide1)
        zf.writestr("ppt/slides/slide2.xml", slide2)


def _build_invoice_image(dest: Path, *, corrupted_total: bool = False) -> None:
    """Create a crisp Korean+English invoice PNG (valid total vs corrupted total)."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=380)
    kr_font = Path("/System/Library/Fonts/AppleSDGothicNeo.ttc")
    fontname = "kr" if kr_font.exists() else "helv"
    fontfile = str(kr_font) if kr_font.exists() else None

    def _put(x: float, y: float, text: str, size: float = 15) -> None:
        if fontfile:
            page.insert_text((x, y), text, fontsize=size, fontname=fontname, fontfile=fontfile)
        else:
            page.insert_text((x, y), text, fontsize=size)

    _put(175, 48, "세금계산서 요약 (INVOICE)", size=20)
    _put(40, 88, "발행일: 2026-06-01  |  공급자: 한빛데이터(주)", size=14)
    total_val = "900,000" if corrupted_total else "600,000"
    rows = [
        ("품목 (Item)", "수량", "금액 (KRW)"),
        ("서버 호스팅", "1", "100,000"),
        ("문서 파싱 라이선스", "2", "200,000"),
        ("기술 지원", "1", "300,000"),
        ("합계", "4", total_val),
    ]
    y = 135
    for r in rows:
        _put(45, y, f"{r[0]:<18}  |  {r[1]:<4}  |  {r[2]}", size=14)
        y += 38
    pix = page.get_pixmap(matrix=fitz.Matrix(2.2, 2.2), alpha=False)
    pix.save(str(dest))
    doc.close()


def _build_100p_stress_pdf(dest: Path) -> None:
    """Generate a deterministic 100-page table-heavy stress PDF."""
    doc = fitz.open()
    for p in range(1, 101):
        page = doc.new_page(width=595, height=842)
        page.insert_text((45, 50), f"Section {p}. Quarterly Performance Metrics", fontsize=15)
        page.insert_text(
            (45, 78),
            f"Summary paragraph for region {p} confirming operational latency and accuracy targets.",
            fontsize=10.5,
        )
        # Draw a ruled 4x4 numeric table with valid total row
        x_cols = [45, 190, 310, 430, 545]
        y_rows = [105, 130, 155, 180, 205, 230]
        for y in y_rows:
            page.draw_line((x_cols[0], y), (x_cols[-1], y), width=0.6)
        for x in x_cols:
            page.draw_line((x, y_rows[0]), (x, y_rows[-1]), width=0.6)
        v1, v2, v3 = p * 10, p * 20, p * 30
        table_data = [
            ["Region", "Docs", "Auto", "Errors"],
            [f"North-{p}", str(v1), str(v1 - 1), "1"],
            [f"South-{p}", str(v2), str(v2 - 2), "2"],
            [f"West-{p}", str(v3), str(v3 - 3), "3"],
            ["Total", str(v1 + v2 + v3), str(v1 + v2 + v3 - 6), "6"],
        ]
        for r_idx, row in enumerate(table_data):
            for c_idx, cell in enumerate(row):
                page.insert_text((x_cols[c_idx] + 6, y_rows[r_idx] + 17), cell, fontsize=10)
    doc.save(str(dest))
    doc.close()


def _collect_real_pdfs(corpus_root: Path) -> list[tuple[str, str, Path]]:
    candidates = [
        (
            "KR_coastal_hazard_24p",
            "KR Hazard Report (HWP->PDF)",
            corpus_root / "real_pdfs" / "coastal-hazard-report-sample.pdf",
        ),
        ("KR_eia_dredging_plan", "KR EIA Report", REPO_ROOT / "examples" / "dredging_plan.pdf"),
        ("EN_NOAA_CO_OPS_spec", "Engineering Spec (Stitched Tables)", corpus_root / "real_pdfs" / "CO-OPS_Measurement_Spec.pdf"),
        ("EN_NOAA_NDBC_guide", "Technical Guide (TOC + Tables)", corpus_root / "real_pdfs" / "ndbc_web_data_guide.pdf"),
        ("EN_arXiv_Docling_2col", "arXiv 2-Col ML Paper", corpus_root / "real_pdfs" / "docling_tech_report_2408.09869.pdf"),
        ("EN_arXiv_Attention_15p", "arXiv ML Paper (Math+Tables)", corpus_root / "expanded_corpus" / "pdfs" / "Attention_1706.03762.pdf"),
        ("EN_arXiv_BERT_16p", "arXiv 2-Col NLP Paper", corpus_root / "expanded_corpus" / "pdfs" / "BERT_1810.04805.pdf"),
        ("EN_IRS_Form_1040", "US Tax Form (Dense Grid)", corpus_root / "expanded_corpus" / "pdfs" / "IRS_Form_1040.pdf"),
        ("EN_NIST_AI_RMF_48p", "NIST AI Standard (48p)", corpus_root / "expanded_corpus" / "pdfs" / "NIST_AI_RMF_100_1.pdf"),
        ("EN_NIST_SP800_218_SSDF", "NIST Cybersecurity Spec (47p)", corpus_root / "expanded_corpus" / "pdfs" / "NIST_SP_800_218_SSDF.pdf"),
    ]
    return [(label, domain, p) for label, domain, p in candidates if p.is_file()]


def run_real_pdfs_suite(corpus_root: Path, work_dir: Path) -> dict[str, Any]:
    pdfs = _collect_real_pdfs(corpus_root)
    cache_dir = work_dir / "pdf_cache"
    cfg = WorkflowConfig(
        judge_api_key=None,
        result_cache_enabled=True,
        result_cache_dir=str(cache_dir),
    )
    runner = WorkflowRunner(config=cfg)
    rows: list[dict[str, Any]] = []
    total_pages = 0
    total_cold_s = 0.0
    total_warm_s = 0.0

    for label, domain, path in pdfs:
        t0 = perf_counter()
        res1, _ = runner.run(path, output_dir=work_dir / "cold" / label)
        cold_s = perf_counter() - t0

        t1 = perf_counter()
        res2, _ = runner.run(path, output_dir=work_dir / "warm" / label)
        warm_s = perf_counter() - t1

        pages = int(res1.source.page_count or 1)
        total_pages += pages
        total_cold_s += cold_s
        total_warm_s += warm_s

        ver = res1.report.get("verification") or {}
        inv = ver.get("invariants") or {}
        hitl = res1.report.get("human_review_decision") or {}
        ir_stats = ((res1.report.get("document_ir") or {}).get("stats") or {})
        figs = ((res1.report.get("monitoring") or {}).get("extracted_figures") or {}).get("count", 0)

        rows.append(
            {
                "label": label,
                "domain": domain,
                "file": path.name,
                "pages": pages,
                "cold_s": round(cold_s, 3),
                "warm_ms": round(warm_s * 1000.0, 2),
                "cache_speedup_x": round(cold_s / max(warm_s, 1e-5), 1),
                "cache_hit": bool((res2.report.get("monitoring") or {}).get("cache_hit")),
                "total_score": round(res1.metrics.total_score, 4),
                "text_coverage": round(res1.metrics.text_coverage, 4),
                "numeric_retention": ver.get("numeric_retention"),
                "header_binding": ver.get("header_numeric_binding"),
                "reading_order": ver.get("reading_order_consistency"),
                "teds_lite": round(res1.metrics.table_cell_similarity, 4)
                if res1.metrics.table_cell_similarity is not None
                else None,
                "table_sums_checked": inv.get("table_sums_checked", 0),
                "table_sums_passed": inv.get("table_sums_passed", 0),
                "invariants_passed": inv.get("passed", True),
                "figures_cropped": figs,
                "ir_tables": ir_stats.get("table_count", 0),
                "ir_pairs": ir_stats.get("header_numeric_pairs", 0),
                "decision": hitl.get("decision"),
                "confidence": hitl.get("confidence"),
                "priority": hitl.get("review_priority"),
                "reasons": hitl.get("review_reasons") or [],
            }
        )

    # Parallel batch throughput test (uncached, 4 workers) across all collected real PDFs
    batch_cfg = WorkflowConfig(judge_api_key=None, result_cache_enabled=False)
    batch_runner = WorkflowRunner(config=batch_cfg)
    t_b0 = perf_counter()
    batch_runner.run_batch(
        [p for _, _, p in pdfs],
        output_dir=work_dir / "batch_4w",
        max_workers=4,
    )
    batch_elapsed_s = perf_counter() - t_b0

    auto_count = sum(1 for r in rows if r["decision"] == "auto_accept")
    return {
        "count": len(rows),
        "total_pages": total_pages,
        "mean_total_score": round(sum(r["total_score"] for r in rows) / max(len(rows), 1), 4),
        "mean_text_coverage": round(sum(r["text_coverage"] for r in rows) / max(len(rows), 1), 4),
        "mean_numeric_retention": round(
            sum(r["numeric_retention"] for r in rows if r["numeric_retention"] is not None) / max(len(rows), 1), 4
        ),
        "auto_accept_count": auto_count,
        "human_review_count": len(rows) - auto_count,
        "total_cold_s": round(total_cold_s, 3),
        "total_warm_s": round(total_warm_s, 4),
        "batch_4w_elapsed_s": round(batch_elapsed_s, 3),
        "batch_4w_pages_per_sec": round(total_pages / max(batch_elapsed_s, 1e-4), 1),
        "documents": rows,
    }


def run_multiformat_suite(work_dir: Path) -> dict[str, Any]:
    pptx_path = work_dir / "kpi_review.pptx"
    _build_minimal_pptx(pptx_path)
    targets = [
        ("DOCX", REPO_ROOT / "examples" / "eia_summary.docx"),
        ("XLSX", REPO_ROOT / "examples" / "cost_estimate.xlsx"),
        ("PPTX", pptx_path),
        ("ODT", REPO_ROOT / "examples" / "minutes.odt"),
        ("CSV (cp949)", REPO_ROOT / "examples" / "kmst_stats.csv"),
        ("HTML", REPO_ROOT / "examples" / "notice.html"),
        ("YAML", REPO_ROOT / "examples" / "pipeline.yaml"),
        ("XML", REPO_ROOT / "examples" / "stations.xml"),
    ]
    runner = WorkflowRunner(config=WorkflowConfig(judge_api_key=None))
    rows: list[dict[str, Any]] = []
    for fmt, path in targets:
        t0 = perf_counter()
        res, _ = runner.run(path, output_dir=work_dir / "multiformat" / path.stem)
        elapsed_ms = (perf_counter() - t0) * 1000.0
        hitl = res.report.get("human_review_decision") or {}
        rows.append(
            {
                "format": fmt,
                "file": path.name,
                "elapsed_ms": round(elapsed_ms, 2),
                "total_score": round(res.metrics.total_score, 4),
                "text_coverage": round(res.metrics.text_coverage, 4),
                "decision": hitl.get("decision"),
                "confidence": hitl.get("confidence"),
                "reasons": hitl.get("review_reasons") or [],
            }
        )
    return {
        "count": len(rows),
        "auto_accept_count": sum(1 for r in rows if r["decision"] == "auto_accept"),
        "mean_total_score": round(sum(r["total_score"] for r in rows) / max(len(rows), 1), 4),
        "mean_elapsed_ms": round(sum(r["elapsed_ms"] for r in rows) / max(len(rows), 1), 2),
        "documents": rows,
    }


def run_images_suite(corpus_root: Path, work_dir: Path, *, provider: str) -> dict[str, Any]:
    inv_ok = work_dir / "kr_invoice_valid.png"
    inv_bad = work_dir / "kr_invoice_corrupted_sum.png"
    _build_invoice_image(inv_ok, corrupted_total=False)
    _build_invoice_image(inv_bad, corrupted_total=True)

    candidates = [
        ("Real Rx Photo 1 (Crumpled Form + Handwriting)", "real_photo", corpus_root / "prescriptions" / "Drug_Prescription_form.jpg"),
        ("Real Rx Photo 2 (Rotated + Doctor Cursive)", "real_photo", corpus_root / "prescriptions" / "Drug_prescription_paper.jpg"),
        ("Real Wikimedia Receipt 1", "real_photo", corpus_root / "expanded_corpus" / "images" / "wiki_receipt_1.jpg"),
        ("Real Wikimedia Historical Ledger Table", "real_photo", corpus_root / "expanded_corpus" / "images" / "wiki_receipt_2.jpg"),
        ("Real Wikimedia Invoice Letterhead (1902)", "real_photo", corpus_root / "expanded_corpus" / "images" / "wiki_invoice_1.jpg"),
        ("Real Wikimedia Spanish Invoice (Facturas)", "real_photo", corpus_root / "expanded_corpus" / "images" / "wiki_invoice_2.jpg"),
        ("Printed KR/EN Rx (270° Rotated)", "synthetic_clean", corpus_root / "prescriptions" / "printed_kr_en_rx_rotated.png"),
        ("Printed KR/EN Invoice (Valid Sum)", "synthetic_clean", inv_ok),
        ("Printed KR/EN Invoice (Corrupted Sum Trap)", "synthetic_trap", inv_bad),
    ]
    targets = [(lbl, kind, p) for lbl, kind, p in candidates if p.is_file()]
    cfg = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider=provider,
        ocr_languages="kor+eng",
        ocr_auto_rotate=True,
        judge_api_key=None,
    )
    runner = WorkflowRunner(config=cfg)
    rows: list[dict[str, Any]] = []
    for label, kind, path in targets:
        t0 = perf_counter()
        try:
            res, _ = runner.run(path, output_dir=work_dir / f"img_{provider}" / path.stem)
            elapsed_s = perf_counter() - t0
            ocr = res.source.ocr_metadata
            hitl = res.report.get("human_review_decision") or {}
            inv = (res.report.get("verification") or {}).get("invariants") or {}
            rows.append(
                {
                    "label": label,
                    "kind": kind,
                    "file": path.name,
                    "provider": ocr.get("provider"),
                    "elapsed_s": round(elapsed_s, 2),
                    "rotation_deg": ocr.get("ocr_rotation_degrees", 0),
                    "word_count": ocr.get("ocr_word_count", 0),
                    "mean_conf": ocr.get("ocr_mean_confidence"),
                    "low_conf_ratio": ocr.get("ocr_low_confidence_word_ratio"),
                    "invariants_passed": inv.get("passed", True),
                    "invariant_violations": [v["code"] for v in inv.get("violations", [])],
                    "decision": hitl.get("decision"),
                    "confidence": hitl.get("confidence"),
                    "priority": hitl.get("review_priority"),
                    "reasons": hitl.get("review_reasons") or [],
                    "preview": res.best_candidate.content[:140].replace("\n", " "),
                }
            )
        except Exception as exc:
            rows.append(
                {
                    "label": label,
                    "kind": kind,
                    "file": path.name,
                    "provider": provider,
                    "elapsed_s": round(perf_counter() - t0, 2),
                    "error": str(exc)[:160],
                    "decision": "failed_safe",
                }
            )
    return {"provider": provider, "count": len(rows), "images": rows}


def run_adversarial_traps_suite(work_dir: Path) -> dict[str, Any]:
    """Run 8 deterministic false-positive & invariant traps and measure catch rate."""
    cfg = WorkflowConfig(judge_api_key=None)
    dummy_pdf = work_dir / "trap_dummy.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((50, 70), "Dummy trap text 100 200 300")
    doc.save(str(dummy_pdf))
    doc.close()

    traps: list[tuple[str, DocumentSource, ParseCandidate, EvaluationMetrics, list[list[list[str]]] | None, str]] = [
        (
            "1_raster_blindness_trap",
            DocumentSource(
                path=dummy_pdf,
                media_type="application/pdf",
                size_bytes=100,
                run_id="t1",
                extracted_text="Title only",
                page_count=1,
                diagnostics={"image_area_ratio": 0.72, "image_block_count": 6, "sampled_pages": 1},
            ),
            ParseCandidate(parser_name="fast-pdf", content="# Title only", format_name="md"),
            EvaluationMetrics(0.95, 0.95, 0.95, 0.95, 0.0, 0.0, 0.95),
            None,
            "high_raster_image_content",
        ),
        (
            "2_broken_header_numeric_binding",
            DocumentSource(path=dummy_pdf, media_type="application/pdf", size_bytes=100, run_id="t2", extracted_text="10 20 30", page_count=1),
            ParseCandidate(parser_name="fast-pdf", content="| 10 | 20 |\n| --- | --- |\n| 30 | 40 |", format_name="md"),
            EvaluationMetrics(0.95, 0.95, 0.95, 0.95, 0.0, 0.0, 0.95),
            None,
            "broken_header_numeric_binding",
        ),
        (
            "3_scrambled_reading_order",
            DocumentSource(
                path=dummy_pdf,
                media_type="application/pdf",
                size_bytes=100,
                run_id="t3",
                extracted_text="First section introduction text\nSecond section methodology text\nThird section experimental results\nFourth section final conclusion",
                page_count=1,
            ),
            ParseCandidate(
                parser_name="fast-pdf",
                content="Fourth section final conclusion\nThird section experimental results\nSecond section methodology text\nFirst section introduction text",
                format_name="md",
            ),
            EvaluationMetrics(0.95, 0.90, 0.90, 1.0, 0.0, 0.0, 0.93),
            None,
            "reading_order_error",
        ),
        (
            "4_truncated_numeric_drop",
            DocumentSource(
                path=dummy_pdf,
                media_type="application/pdf",
                size_bytes=100,
                run_id="t4",
                extracted_text="Revenue 1200 Cost 800 Profit 400 Margin 33.3% Tax 90",
                page_count=1,
            ),
            ParseCandidate(parser_name="fast-pdf", content="Revenue 1200", format_name="md"),
            EvaluationMetrics(0.90, 0.85, 0.90, 1.0, 0.0, 0.0, 0.90),
            None,
            "low_numeric_retention",
        ),
        (
            "5_inconsistent_table_columns",
            DocumentSource(path=dummy_pdf, media_type="application/pdf", size_bytes=100, run_id="t5", extracted_text="A B C 1 2 3", page_count=1),
            ParseCandidate(parser_name="fast-pdf", content="| A | B | C |\n| --- | --- | --- |\n| 1 | 2 |\n| 3 |", format_name="md"),
            EvaluationMetrics(0.95, 0.95, 0.95, 0.95, 0.0, 0.0, 0.95),
            None,
            "inconsistent_table_columns",
        ),
        (
            "6_table_sum_arithmetic_mismatch",
            DocumentSource(path=dummy_pdf, media_type="text/markdown", size_bytes=100, run_id="t6", extracted_text="100 200 300 900", page_count=None),
            ParseCandidate(
                parser_name="text-fallback",
                content="| 항목 | 금액 |\n| --- | --- |\n| A | 100 |\n| B | 200 |\n| C | 300 |\n| 합계 | 900 |",
                format_name="md",
            ),
            EvaluationMetrics(1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 1.0),
            None,
            "table_arithmetic_invariant_violation",
        ),
        (
            "7_clinical_dosage_unit_corruption_high_conf",
            DocumentSource(
                path=dummy_pdf,
                media_type="image/png",
                size_bytes=100,
                run_id="t7",
                extracted_text="처방전 Ambroxol 30078 Tablet 1일 3회 복약지도",
                page_count=None,
                ocr_metadata={"applied": True, "provider": "tesseract", "ocr_mean_confidence": 0.91, "ocr_low_confidence_word_ratio": 0.03, "ocr_word_count": 20},
            ),
            ParseCandidate(
                parser_name="source-text",
                content="처방전 (PRESCRIPTION)\n3. Ambroxol 30078 Tablet | 18/19 | 1일 3회\n복약지도: 식후 30분",
                format_name="md",
            ),
            EvaluationMetrics(1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 1.0),
            None,
            "clinical_dosage_invariant_violation",
        ),
        (
            "8_ocr_self_comparison_low_conf_trap",
            DocumentSource(
                path=dummy_pdf,
                media_type="image/jpeg",
                size_bytes=100,
                run_id="t8",
                extracted_text="RO Ge Rape Shy Gssossn",
                page_count=None,
                ocr_metadata={"applied": True, "provider": "tesseract", "ocr_mean_confidence": 0.54, "ocr_low_confidence_word_ratio": 0.53, "ocr_word_count": 12},
            ),
            ParseCandidate(parser_name="source-text", content="RO Ge Rape Shy Gssossn", format_name="md"),
            EvaluationMetrics(1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 1.0),
            None,
            "low_ocr_confidence",
        ),
    ]

    results = []
    caught = 0
    for name, src, cand, met, ref_grids, expected_reason in traps:
        dec = evaluate_verification_and_hitl_decision(
            src, cand, met, cfg, quality_gate_failures=[], reference_grids=ref_grids
        )
        hit = dec.decision == "human_review" and expected_reason in dec.review_reasons
        if hit:
            caught += 1
        results.append(
            {
                "trap": name,
                "expected_reason": expected_reason,
                "decision": dec.decision,
                "priority": dec.review_priority,
                "confidence": round(dec.confidence, 4),
                "reasons": dec.review_reasons,
                "caught": hit,
            }
        )
    return {
        "total_traps": len(traps),
        "caught": caught,
        "expected_reason_miss_rate": round((len(traps) - caught) / max(len(traps), 1), 4),
        "traps": results,
    }


def run_stress_100p(work_dir: Path) -> dict[str, Any]:
    pdf_path = work_dir / "stress_100p.pdf"
    _build_100p_stress_pdf(pdf_path)
    cfg = WorkflowConfig(
        judge_api_key=None,
        result_cache_enabled=True,
        result_cache_dir=str(work_dir / "stress_cache"),
    )
    runner = WorkflowRunner(config=cfg)

    t0 = perf_counter()
    r1, _ = runner.run(pdf_path, output_dir=work_dir / "stress_cold")
    cold_s = perf_counter() - t0

    t1 = perf_counter()
    r2, _ = runner.run(pdf_path, output_dir=work_dir / "stress_warm")
    warm_ms = (perf_counter() - t1) * 1000.0

    inv = (r1.report.get("verification") or {}).get("invariants") or {}
    hitl = r1.report.get("human_review_decision") or {}
    grids = _extract_candidate_grids(r1.best_candidate.content)
    rows = [row[0] for grid in grids for row in grid[1:] if row]
    expected = {f"{region}-{p}" for region in ("north", "south", "west") for p in range(1, 101)}
    missing = sorted(expected.difference(rows))
    complete = (len(grids) == 100 and not missing and len(rows) == 400
                and inv.get("table_sums_checked") == inv.get("table_sums_passed") == 300)
    return {
        "expected_tables": 100,
        "markdown_tables": len(grids),
        "expected_sums": 300,
        "missing_rows": missing,
        "complete": complete,
        "pages": 100,
        "cold_s": round(cold_s, 3),
        "cold_pages_per_sec": round(100.0 / max(cold_s, 1e-4), 1),
        "warm_cache_ms": round(warm_ms, 2),
        "cache_speedup_x": round((cold_s * 1000.0) / max(warm_ms, 0.01), 1),
        "total_score": round(r1.metrics.total_score, 4),
        "table_sums_checked": inv.get("table_sums_checked", 0),
        "table_sums_passed": inv.get("table_sums_passed", 0),
        "invariants_passed": inv.get("passed", True),
        "decision": hitl.get("decision"),
        "cache_hit": bool((r2.report.get("monitoring") or {}).get("cache_hit")),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run expanded 40+ case validation benchmark.")
    parser.add_argument("--mode", choices=["core", "vision", "merge"], default="core")
    parser.add_argument("--corpus-root", type=Path, default=DEFAULT_CORPUS_ROOT)
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    core_json = RESULTS_DIR / "expanded_validation_core.json"
    vision_json = RESULTS_DIR / "expanded_validation_vision.json"
    final_json = RESULTS_DIR / "expanded_validation_results.json"

    with TemporaryDirectory(prefix="parse_everything_expanded_") as tmp:
        work_dir = Path(tmp)
        if args.mode == "core":
            out = {
                "real_pdfs": run_real_pdfs_suite(args.corpus_root, work_dir),
                "multiformat": run_multiformat_suite(work_dir),
                "images_tesseract": run_images_suite(args.corpus_root, work_dir, provider="tesseract"),
                "adversarial_traps": run_adversarial_traps_suite(work_dir),
                "stress_100p": run_stress_100p(work_dir),
            }
            core_json.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(out, ensure_ascii=False, indent=2))
            if not out["stress_100p"]["complete"]:
                raise SystemExit("Missing or incorrect stress tables")
        elif args.mode == "vision":
            out = {"images_apple_vision": run_images_suite(args.corpus_root, work_dir, provider="apple-vision")}
            vision_json.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            merged: dict[str, Any] = {}
            if core_json.is_file():
                merged.update(json.loads(core_json.read_text(encoding="utf-8")))
            if vision_json.is_file():
                merged.update(json.loads(vision_json.read_text(encoding="utf-8")))
            final_json.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Merged results written to {final_json}")


if __name__ == "__main__":
    main()
