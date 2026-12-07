"""Unit tests for keyless borderless table detection and Markdown recovery."""

from __future__ import annotations

from pathlib import Path

import fitz

from parsing_agent.borderless_tables import (
    detect_borderless_tables,
    has_ruled_table_drawings,
    recover_borderless_tables_in_markdown,
)
from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource, EvaluationMetrics, ParseCandidate
from parsing_agent.parsers import LayoutFirstPdfParserAdapter
from parsing_agent.workflow import WorkflowRunner


def _draw_whitespace_table(
    page: fitz.Page,
    *,
    y_start: float,
    headers: list[str],
    rows: list[list[str]],
    col_x: list[float],
    right_align_cols: set[int] | None = None,
    row_step: float = 20.0,
) -> float:
    right_cols = right_align_cols or set()
    y = y_start
    for row_idx, cells in enumerate([headers, *rows]):
        for col_idx, text in enumerate(cells):
            if col_idx in right_cols and row_idx > 0:
                text_w = fitz.get_text_length(text, fontname="helv", fontsize=10)
                tx = col_x[col_idx] + 55.0 - text_w
            else:
                tx = col_x[col_idx]
            page.insert_text((tx, y), text, fontname="helv", fontsize=10)
        y += row_step
    return y


def test_detect_borderless_table_mixed_left_right_alignment(tmp_path: Path) -> None:
    pdf_path = tmp_path / "borderless.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 60), "Quarterly Sensor Summary", fontname="helv", fontsize=14)

    headers = ["Station", "Metric", "Interval (d)", "Threshold"]
    rows = [
        ["ST-01", "Dissolved Oxygen", "30", "0.05 mg/L"],
        ["ST-02", "Turbidity", "14", "1.20 NTU"],
        ["ST-03", "Salinity", "45", "0.02 PSU"],
        ["ST-04", "Current Speed", "90", "0.50 cm/s"],
    ]
    _draw_whitespace_table(
        page,
        y_start=100,
        headers=headers,
        rows=rows,
        col_x=[55, 145, 295, 415],
        right_align_cols={2},
    )
    page.insert_text((50, 230), "All stations passed baseline verification.", fontname="helv", fontsize=10)
    doc.save(str(pdf_path))
    doc.close()

    with fitz.open(pdf_path) as opened:
        detected = detect_borderless_tables(opened[0])

    assert len(detected) == 1
    assert detected[0].page_number == 1
    assert detected[0].rows == [headers, *rows]

    source = DocumentSource(
        path=pdf_path,
        media_type="application/pdf",
        size_bytes=pdf_path.stat().st_size,
        run_id="run-borderless",
        page_count=1,
    )
    candidates = LayoutFirstPdfParserAdapter().parse(
        source,
        WorkflowConfig(layout_first_image_captioning_enabled=False),
    )
    assert len(candidates) == 1
    md = candidates[0].content
    assert "| Station | Metric | Interval (d) | Threshold |" in md
    assert "| ST-01 | Dissolved Oxygen | 30 | 0.05 mg/L |" in md
    assert "| ST-04 | Current Speed | 90 | 0.50 cm/s |" in md
    assert candidates[0].metadata["table_count"] == 1
    assert candidates[0].metadata["table_regions"][0]["extraction_mode"] == "borderless"


def test_prose_and_bullets_produce_zero_borderless_tables(tmp_path: Path) -> None:
    pdf_path = tmp_path / "prose_bullets.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    lines = [
        "1. System Overview",
        "The parsing pipeline converts technical documents into clean Markdown while preserving",
        "section hierarchy, paragraph order, and deterministic evaluation contracts across pages.",
        "- Normalize Unicode whitespace and strip control bytes from every input page.",
        "- Preserve page boundary markers for multi-page traceability during review.",
        "- Reject malformed patches that omit numeric values present in the source PDF.",
        "1.1 Installation ............... 12",
        "1.2 Configuration .............. 18",
        "1.3 Verification ............... 24",
    ]
    y = 70.0
    for line in lines:
        page.insert_text((54, y), line, fontname="helv", fontsize=10.5)
        y += 18.0
    doc.save(str(pdf_path))
    doc.close()

    with fitz.open(pdf_path) as opened:
        detected = detect_borderless_tables(opened[0])

    assert detected == []


def test_ruled_table_is_excluded_without_duplicate_extraction(tmp_path: Path) -> None:
    pdf_path = tmp_path / "ruled_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    x0, y0 = 60.0, 90.0
    col_widths = [110.0, 120.0, 110.0]
    row_h = 24.0
    table_rows = [
        ["Zone", "BOD", "COD"],
        ["North", "1.4", "1.9"],
        ["Center", "1.7", "2.1"],
        ["South", "1.2", "1.6"],
    ]
    total_w = sum(col_widths)
    for r_idx, row in enumerate(table_rows):
        ry0 = y0 + r_idx * row_h
        ry1 = ry0 + row_h
        page.draw_rect(fitz.Rect(x0, ry0, x0 + total_w, ry1), color=(0, 0, 0), width=0.8)
        cx = x0
        for c_idx, cell in enumerate(row):
            if c_idx > 0:
                page.draw_line((cx, ry0), (cx, ry1), color=(0, 0, 0), width=0.8)
            page.insert_text((cx + 6, ry0 + 16), cell, fontname="helv", fontsize=10)
            cx += col_widths[c_idx]
    doc.save(str(pdf_path))
    doc.close()

    with fitz.open(pdf_path) as opened:
        p = opened[0]
        ruled_rects = [fitz.Rect(t.bbox) for t in p.find_tables().tables if t.bbox]
        assert len(ruled_rects) == 1
        assert detect_borderless_tables(p, exclude_rects=ruled_rects) == []

    source = DocumentSource(
        path=pdf_path,
        media_type="application/pdf",
        size_bytes=pdf_path.stat().st_size,
        run_id="run-ruled",
        page_count=1,
    )
    candidates = LayoutFirstPdfParserAdapter().parse(
        source,
        WorkflowConfig(layout_first_image_captioning_enabled=False),
    )
    assert candidates[0].metadata["table_count"] == 1
    assert candidates[0].content.count("| Zone | BOD | COD |") == 1


def test_recover_borderless_tables_in_markdown_replaces_plain_block_idempotently(tmp_path: Path) -> None:
    pdf_path = tmp_path / "recover.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    headers = ["Code", "Parameter", "Unit", "Limit"]
    rows = [
        ["W-01", "Dissolved Oxygen", "mg/L", "5.0"],
        ["W-02", "Suspended Solids", "mg/L", "15.0"],
        ["W-03", "Turbidity", "NTU", "10.0"],
    ]
    _draw_whitespace_table(
        page,
        y_start=110,
        headers=headers,
        rows=rows,
        col_x=[55, 130, 290, 390],
        right_align_cols={3},
    )
    doc.save(str(pdf_path))
    doc.close()

    plain_md = "\n".join(
        [
            "# Water Quality Baseline",
            "",
            "The monitoring criteria below govern coastal sampling stations.",
            "",
            "Code Parameter Unit Limit",
            "",
            "- W-01 Dissolved Oxygen mg/L 5.0",
            "- W-02 Suspended Solids mg/L 15.0",
            "- W-03 Turbidity NTU 10.0",
            "",
            "Exceedances trigger immediate field re-sampling.",
        ]
    )

    updated, recovered_count = recover_borderless_tables_in_markdown(pdf_path, plain_md)

    assert recovered_count == 1
    assert "# Water Quality Baseline" in updated
    assert "The monitoring criteria below govern coastal sampling stations." in updated
    assert "Exceedances trigger immediate field re-sampling." in updated
    assert "| Code | Parameter | Unit | Limit |" in updated
    assert "| W-01 | Dissolved Oxygen | mg/L | 5.0 |" in updated
    assert "- W-01 Dissolved Oxygen" not in updated

    second_pass, second_count = recover_borderless_tables_in_markdown(pdf_path, updated)
    assert second_count == 0
    assert second_pass == updated


def test_finalize_node_recovers_borderless_tables_for_pdf(tmp_path: Path) -> None:
    pdf_path = tmp_path / "finalize_borderless.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    headers = ["Code", "Parameter", "Unit", "Limit"]
    rows = [
        ["W-01", "Dissolved Oxygen", "mg/L", "5.0"],
        ["W-02", "Suspended Solids", "mg/L", "15.0"],
        ["W-03", "Turbidity", "NTU", "10.0"],
    ]
    _draw_whitespace_table(
        page,
        y_start=110,
        headers=headers,
        rows=rows,
        col_x=[55, 130, 290, 390],
        right_align_cols={3},
    )
    doc.save(str(pdf_path))
    doc.close()

    runner = WorkflowRunner(config=WorkflowConfig(judge_weight=0, langsmith_tracing=False))
    source = DocumentSource(
        path=pdf_path,
        media_type="application/pdf",
        size_bytes=pdf_path.stat().st_size,
        run_id="finalize-borderless",
        extracted_text="Code Parameter Unit Limit",
        page_count=1,
    )
    plain_md = "\n".join(
        [
            "# Water Quality Baseline",
            "",
            "Code Parameter Unit Limit",
            "- W-01 Dissolved Oxygen mg/L 5.0",
            "- W-02 Suspended Solids mg/L 15.0",
            "- W-03 Turbidity NTU 10.0",
        ]
    )
    candidate = ParseCandidate(parser_name="opendataloader-pdf", content=plain_md, format_name="md")
    metrics = EvaluationMetrics(
        text_coverage=0.95,
        normalized_similarity=0.95,
        structure_retention=0.95,
        table_preservation=0.95,
        empty_block_penalty=0.0,
        repetition_penalty=0.0,
        total_score=0.95,
    )

    result = runner._finalize_output_node(
        {"source": source, "candidate": candidate, "metrics": metrics}
    )["result"]

    assert "| Code | Parameter | Unit | Limit |" in result.best_candidate.content
    assert "recover_borderless_tables" in result.report["monitoring"]["post_loop_normalizations"]


def test_has_ruled_table_drawings_distinguishes_bordered_from_borderless(tmp_path: Path) -> None:
    bordered_pdf = tmp_path / "bordered.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=400)
    page.draw_rect(fitz.Rect(40, 40, 260, 120), color=(0, 0, 0), width=0.8)
    page.draw_line((150, 40), (150, 120), color=(0, 0, 0), width=0.8)
    doc.save(str(bordered_pdf))
    doc.close()

    borderless_pdf = tmp_path / "plain.pdf"
    doc2 = fitz.open()
    page2 = doc2.new_page(width=400, height=400)
    page2.insert_text((45, 60), "A    B    C", fontname="helv", fontsize=10)
    doc2.save(str(borderless_pdf))
    doc2.close()

    with fitz.open(bordered_pdf) as d1:
        assert has_ruled_table_drawings(d1[0], fitz.Rect(40, 40, 260, 120)) is True
    with fitz.open(borderless_pdf) as d2:
        assert has_ruled_table_drawings(d2[0], fitz.Rect(40, 40, 260, 120)) is False
