"""Tests for PdfDocumentContext, FastPdfParserAdapter, merged cells, reading order,
parallel fanout/batch execution, and Consistency Verification / HITL decision gate.
"""
from __future__ import annotations

from pathlib import Path
import time

import fitz

from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource, EvaluationMetrics, ParseCandidate
from parsing_agent.parsers import (
    FastPdfParserAdapter,
    _flatten_merged_table_rows,
    _order_page_elements,
)
from parsing_agent.pdf_context import clear_pdf_context_cache, get_pdf_context
from parsing_agent.verification import (
    calculate_header_numeric_binding,
    calculate_numeric_retention,
    calculate_reading_order_consistency,
    evaluate_verification_and_hitl_decision,
)
from parsing_agent.workflow import WorkflowRunner


def _make_multicolumn_pdf(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 50), "1. Two Column Environmental Report", fontsize=16)
    # Left column blocks
    page.insert_text((50, 110), "Left Alpha: first paragraph in left column.", fontsize=10)
    page.insert_text((50, 150), "Left Beta: second paragraph in left column.", fontsize=10)
    page.insert_text((50, 190), "Left Gamma: third paragraph in left column.", fontsize=10)
    # Right column blocks (same y-coordinates as left column!)
    page.insert_text((330, 110), "Right Delta: first paragraph in right column.", fontsize=10)
    page.insert_text((330, 150), "Right Epsilon: second paragraph in right column.", fontsize=10)
    page.insert_text((330, 190), "Right Zeta: third paragraph in right column.", fontsize=10)
    doc.save(path)
    doc.close()


def _make_raster_trap_pdf(path: Path) -> None:
    """Create a PDF with minimal clean text and a huge raster image covering >40% of the page."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 60), "1. Summary of Marine Survey", fontsize=15)
    page.insert_text((50, 95), "See the scanned data table embedded in the image below.", fontsize=10)
    # Create a real raster image Pixmap covering a large portion of the page
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 400, 450), 0)
    pix.clear_with(230)
    page.insert_image(fitz.Rect(50, 140, 550, 720), pixmap=pix)
    doc.save(path)
    doc.close()


def test_pdf_context_caches_single_pass_metadata(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sample.pdf"
    _make_multicolumn_pdf(pdf_path)
    clear_pdf_context_cache(pdf_path)

    ctx1 = get_pdf_context(pdf_path)
    ctx2 = get_pdf_context(pdf_path)
    assert ctx1 is ctx2
    assert ctx1.page_count == 1
    assert ctx1.page_profiles[0].is_multicolumn is True
    assert ctx1.page_profiles[0].complexity == "heavy"
    assert "multicolumn_layout" in ctx1.page_profiles[0].heavy_reasons


def test_fast_pdf_preserves_multicolumn_reading_order(tmp_path: Path) -> None:
    pdf_path = tmp_path / "two_col.pdf"
    _make_multicolumn_pdf(pdf_path)
    clear_pdf_context_cache(pdf_path)

    config = WorkflowConfig(
        parser_names=["fast-pdf"],
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        ocr_enabled=False,
        judge_feedback_log_path=str(tmp_path / "jf.jsonl"),
    )
    result, _ = WorkflowRunner(config=config).run(pdf_path, tmp_path / "out")
    md = result.best_candidate.content

    # Left column must finish before right column begins (no interleaved Left/Right lines)
    assert md.index("Left Alpha") < md.index("Left Beta") < md.index("Left Gamma")
    assert md.index("Left Gamma") < md.index("Right Delta") < md.index("Right Epsilon") < md.index("Right Zeta")
    assert result.best_candidate.metadata["multicolumn_pages"] == [1]


def test_flatten_merged_table_rows_handles_colspan_and_rowspan() -> None:
    # 2-level header (colspan on "Water Quality") + vertical rowspan on "North"
    rows = [
        ["Station", "Water Quality", None, "Status"],
        [None, "SS (mg/L)", "DO (mg/L)", None],
        ["North", "12.4", "7.8", "Normal"],
        [None, "11.9", "8.1", "Normal"],
    ]
    # Simulate PyMuPDF cell bboxes where (0,1)&(0,2) share bbox and (2,0)&(3,0) share bbox
    cells = [
        (0, 0, 100, 20), (100, 0, 300, 20), (100, 0, 300, 20), (300, 0, 400, 20),
        (0, 20, 100, 40), (100, 20, 200, 40), (200, 20, 300, 40), (300, 20, 400, 40),
        (0, 40, 100, 80), (100, 40, 200, 60), (200, 40, 300, 60), (300, 40, 400, 60),
        (0, 40, 100, 80), (100, 60, 200, 80), (200, 60, 300, 80), (300, 60, 400, 80),
    ]
    flattened = _flatten_merged_table_rows(rows, cells, row_count=4, col_count=4)
    assert flattened[0] == ["Station", "Water Quality / SS (mg/L)", "Water Quality / DO (mg/L)", "Status"]
    assert flattened[1] == ["North", "12.4", "7.8", "Normal"]
    assert flattened[2] == ["North", "11.9", "8.1", "Normal"]


def test_verification_catches_broken_header_numeric_binding_and_reading_order() -> None:
    broken_md = (
        "| Station | | 12.4 |\n"
        "| --- | --- | --- |\n"
        "| ST-1 | 15.2 | 7.9 |\n"
    )
    binding = calculate_header_numeric_binding(broken_md)
    assert binding["score"] < 0.75
    assert binding["unbound_numeric_cells"] >= 2

    src = "Section 1 intro alpha\nSection 2 method beta\nSection 3 results gamma\nSection 4 conclusion delta\n"
    scrambled = "Section 4 conclusion delta\nSection 2 method beta\nSection 1 intro alpha\nSection 3 results gamma\n"
    order_score = calculate_reading_order_consistency(src, scrambled)
    assert order_score < 0.80

    assert calculate_numeric_retention("SS 12.5 mg/L, DO 7.8 mg/L, pH 8.1", "SS 12.5 mg/L") < 0.5


def test_hitl_decision_prevents_false_auto_accept_on_raster_trap_pdf(tmp_path: Path) -> None:
    pdf_path = tmp_path / "raster_trap.pdf"
    _make_raster_trap_pdf(pdf_path)
    clear_pdf_context_cache(pdf_path)

    config = WorkflowConfig(
        parser_names=["fast-pdf"],
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        ocr_enabled=False,
        judge_feedback_log_path=str(tmp_path / "jf.jsonl"),
    )
    result, _ = WorkflowRunner(config=config).run(pdf_path, tmp_path / "out")

    # Old naive gate can wrongly pass because extracted text coverage is 1.0!
    assert result.metrics.text_coverage == 1.0
    # New HITL gate MUST catch the silent raster omission risk and escalate to human_review!
    hitl = result.report["human_review_decision"]
    assert hitl["decision"] == "human_review"
    assert hitl["auto_processable"] is False
    assert "high_raster_image_content" in hitl["review_reasons"]
    assert hitl["review_priority"] == "high"


def test_run_batch_processes_multiple_documents_concurrently(tmp_path: Path) -> None:
    files = []
    for idx in range(4):
        p = tmp_path / f"doc_{idx}.md"
        p.write_text(f"# Report {idx}\n\nMeasured value is {10 + idx}.5 mg/L for station {idx}.\n", encoding="utf-8")
        files.append(p)

    config = WorkflowConfig(
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        ocr_enabled=False,
        judge_feedback_log_path=str(tmp_path / "jf.jsonl"),
    )
    runner = WorkflowRunner(config=config)
    runs = runner.run_batch(files, tmp_path / "batch_out", max_workers=4)
    assert len(runs) == 4
    for idx, (res, artifacts) in enumerate(runs):
        assert res.source.path.name == f"doc_{idx}.md"
        assert res.report["human_review_decision"]["decision"] == "auto_accept"
        assert artifacts["parsed_output"].exists()


def test_fast_vector_tables_extracts_merged_headers_and_spans(tmp_path: Path) -> None:
    from parsing_agent.fast_vector_tables import extract_fast_vector_tables

    pdf_path = tmp_path / "merged_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    x = [50, 160, 290, 420, 540]
    y = [100, 125, 150, 175, 200]
    page.draw_line((x[0], y[0]), (x[4], y[0]))
    page.draw_line((x[1], y[1]), (x[3], y[1]))
    for ry in y[2:]:
        page.draw_line((x[0], ry), (x[4], ry))
    page.draw_line((x[0], y[0]), (x[0], y[4]))
    page.draw_line((x[1], y[0]), (x[1], y[4]))
    page.draw_line((x[2], y[1]), (x[2], y[4]))
    page.draw_line((x[3], y[0]), (x[3], y[4]))
    page.draw_line((x[4], y[0]), (x[4], y[4]))
    page.insert_text((x[0] + 8, y[0] + 28), "Station", fontsize=9)
    page.insert_text((x[1] + 70, y[0] + 17), "Water Quality", fontsize=9)
    page.insert_text((x[1] + 10, y[1] + 17), "SS (mg/L)", fontsize=9)
    page.insert_text((x[2] + 10, y[1] + 17), "DO (mg/L)", fontsize=9)
    page.insert_text((x[3] + 8, y[0] + 28), "Status", fontsize=9)
    page.insert_text((x[0] + 8, y[2] + 17), "ST-1", fontsize=9)
    page.insert_text((x[1] + 8, y[2] + 17), "12.4", fontsize=9)
    page.insert_text((x[2] + 8, y[2] + 17), "7.8", fontsize=9)
    page.insert_text((x[3] + 8, y[2] + 17), "OK", fontsize=9)
    page.insert_text((x[0] + 8, y[3] + 17), "ST-2", fontsize=9)
    page.insert_text((x[1] + 8, y[3] + 17), "15.1", fontsize=9)
    page.insert_text((x[2] + 8, y[3] + 17), "7.4", fontsize=9)
    page.insert_text((x[3] + 8, y[3] + 17), "Check", fontsize=9)
    doc.save(pdf_path)
    doc.close()

    with fitz.open(pdf_path) as d:
        p = d[0]
        tables, reliable = extract_fast_vector_tables(p.get_text("dict"), p.get_drawings(), page=p)
    assert reliable is True
    assert len(tables) == 1
    assert tables[0].has_spanning_cells is True
    assert tables[0].rows[0] == ["Station", "Water Quality", None, "Status"]
    assert tables[0].rows[1] == [None, "SS (mg/L)", "DO (mg/L)", None]
    assert tables[0].rows[2] == ["ST-1", "12.4", "7.8", "OK"]


def test_multicore_and_singlecore_produce_identical_context(tmp_path: Path, monkeypatch) -> None:
    pdf_path = tmp_path / "multi_page.pdf"
    doc = fitz.open()
    for i in range(1, 9):
        pg = doc.new_page()
        pg.insert_text((50, 60), f"{i}. Section Title {i}", fontsize=14)
        pg.insert_text((50, 95), f"Body paragraph on page {i} with measurement {10.5 + i:.1f} mg/L.", fontsize=10)
    doc.save(pdf_path)
    doc.close()

    monkeypatch.setenv("PARSING_AGENT_MULTICORE_MIN_PAGES", "4")
    monkeypatch.setenv("PARSING_AGENT_MULTICORE_WORKERS", "1")
    clear_pdf_context_cache(pdf_path)
    ctx_single = get_pdf_context(pdf_path)

    monkeypatch.setenv("PARSING_AGENT_MULTICORE_WORKERS", "2")
    clear_pdf_context_cache(pdf_path)
    ctx_multi = get_pdf_context(pdf_path)

    assert ctx_single.page_texts == ctx_multi.page_texts
    assert ctx_single.body_font_size == ctx_multi.body_font_size
    assert ctx_single.heading_size_ranks == ctx_multi.heading_size_ranks


def test_document_ir_emits_bbox_grounded_elements_and_header_numeric_pairs(tmp_path: Path) -> None:
    pdf_path = tmp_path / "ir_test.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 50), "1. Water Quality Assessment", fontsize=16)
    page.insert_text((50, 85), "Suspended solids remained within regulatory thresholds.", fontsize=10)
    cols = [50, 200, 350, 500]
    ys = [110, 135, 160, 185]
    for ry in ys:
        page.draw_line((cols[0], ry), (cols[-1], ry))
    for cx in cols:
        page.draw_line((cx, ys[0]), (cx, ys[-1]))
    for c, h in enumerate(["Station", "SS (mg/L)", "DO (mg/L)"]):
        page.insert_text((cols[c] + 6, ys[0] + 17), h, fontsize=9)
    for r_idx, row_vals in enumerate([("ST-1", "12.4", "7.8"), ("ST-2", "15.1", "7.4")], start=1):
        for c, v in enumerate(row_vals):
            page.insert_text((cols[c] + 6, ys[r_idx] + 17), v, fontsize=9)
    doc.save(pdf_path)
    doc.close()

    clear_pdf_context_cache(pdf_path)
    cfg = WorkflowConfig(
        parser_names=["fast-pdf"],
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        ocr_enabled=False,
        judge_feedback_log_path=str(tmp_path / "jf.jsonl"),
    )
    res, artifacts = WorkflowRunner(config=cfg).run(pdf_path, tmp_path / "out")
    assert "document_ir" in artifacts
    assert artifacts["document_ir"].exists()
    import json

    ir_data = json.loads(artifacts["document_ir"].read_text(encoding="utf-8"))
    assert ir_data["stats"]["table_count"] == 1
    assert ir_data["stats"]["grounded_bbox_elements"] >= 3
    pairs = ir_data["tables"][0]["header_numeric_pairs"]
    assert any(p["header"] == "SS (mg/L)" and p["value"] == "12.4" for p in pairs)
    assert any(p["header"] == "DO (mg/L)" and p["value"] == "7.4" for p in pairs)


def test_figure_extraction_saves_cropped_png_and_links_markdown(tmp_path: Path) -> None:
    pdf_path = tmp_path / "fig_doc.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 50), "1. Coastal Chart Overview", fontsize=15)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 140), 0)
    pix.clear_with(210)
    page.insert_image(fitz.Rect(80, 100, 420, 280), pixmap=pix)
    page.insert_text((140, 305), "Figure 1: Coastal Risk Distribution", fontsize=10)
    doc.save(pdf_path)
    doc.close()

    clear_pdf_context_cache(pdf_path)
    cfg = WorkflowConfig(
        parser_names=["fast-pdf"],
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        ocr_enabled=False,
        judge_feedback_log_path=str(tmp_path / "jf.jsonl"),
    )
    res, artifacts = WorkflowRunner(config=cfg).run(pdf_path, tmp_path / "fig_out")
    assert res.report["monitoring"]["extracted_figures"]["count"] == 1
    assert "figures/p1_fig1.png" in res.best_candidate.content
    assert (tmp_path / "fig_out" / "figures" / "p1_fig1.png").exists()


