"""Tests for IR-First 2D TableIR, bbox preservation across repairs, Booktabs & 2-stage
borderless table extraction, span-level table deduplication, Tier 2 raster table promotion,
page-scoped fusion, multi-tier TEDS-lite alignment, and local VLM visual table recovery.
"""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import fitz

from parsing_agent import image_tables as img_engine
from parsing_agent.borderless_tables import detect_borderless_tables
from parsing_agent.config import WorkflowConfig
from parsing_agent.fusion import _parse_alternate_subset
from parsing_agent.models import DocumentSource
from parsing_agent.pdf_context import clear_pdf_context_cache
from parsing_agent.table_ir import build_2d_table_structure, html_table_to_2d_structure
from parsing_agent.table_metrics import (
    calculate_2d_relational_binding_f1,
    teds_lite_best_offset,
)
from parsing_agent.visual_repair import (
    _extract_response_text,
    build_default_visual_table_recoverer,
)
from parsing_agent.workflow import WorkflowRunner


def _offline_cfg(tmp_path: Path, **overrides) -> WorkflowConfig:
    base = dict(
        parser_names=["fast-pdf"],
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        ocr_enabled=False,
        judge_feedback_log_path=str(tmp_path / "jf.jsonl"),
    )
    base.update(overrides)
    return WorkflowConfig(**base)


def test_corner_stub_2d_table_ir_prevents_repeated_headers_and_disambiguates_row_paths() -> None:
    # Mimics Korean seafood export table: 2x3 corner stub "구분" over [품목, 구분, 지표]
    # and 2-tier metric group "실적" -> ["2025년", "2026년"]
    rows = [
        ["구분", None, None, "실적", None],
        [None, None, None, "2025년", "2026년"],
        ["전체", "구분", "물량", "61.0", "64.4"],
        ["전체", "구분", "금액", "27.1", "30.3"],
    ]
    cells = [
        # Row 0 & Row 1 cols 0..2 share (0, 0, 180, 40); cols 3..4 share (180, 0, 340, 20) in row 0
        (0, 0, 180, 40), (0, 0, 180, 40), (0, 0, 180, 40), (180, 0, 340, 20), (180, 0, 340, 20),
        (0, 0, 180, 40), (0, 0, 180, 40), (0, 0, 180, 40), (180, 20, 260, 40), (260, 20, 340, 40),
        (0, 40, 60, 60), (60, 40, 120, 60), (120, 40, 180, 60), (180, 40, 260, 60), (260, 40, 340, 60),
        (0, 60, 60, 80), (60, 60, 120, 80), (120, 60, 180, 80), (180, 60, 260, 80), (260, 60, 340, 80),
    ]
    from parsing_agent.document_ir import _extract_header_numeric_pairs
    from parsing_agent.parsers import _flatten_merged_table_rows

    flat = _flatten_merged_table_rows(rows, cells, row_count=4, col_count=5)
    # Must NOT duplicate "구분" 3 times across cols 0..2!
    assert flat[0] == ["구분", "", "", "실적 / 2025년", "실적 / 2026년"]

    structure = build_2d_table_structure(rows, cells, 4, 5)
    assert structure["headers"] == ["구분", "", "", "실적 / 2025년", "실적 / 2026년"]
    assert structure["row_paths"] == [["전체", "물량"], ["전체", "금액"]]
    stub_cell = next(c for c in structure["cells_2d"] if c["row"] == 0 and c["col"] == 0)
    assert (stub_cell["rowspan"], stub_cell["colspan"], stub_cell["role"]) == (2, 3, "stub_header")

    pairs = _extract_header_numeric_pairs(
        structure["headers"],
        structure["rows"],
        row_paths=structure["row_paths"],
        column_paths=structure["column_paths"],
    )
    by_label_and_col = {(p["row_label"], p["header"]): p["value"] for p in pairs}
    assert by_label_and_col[("전체 / 물량", "실적 / 2025년")] == "61.0"
    assert by_label_and_col[("전체 / 금액", "실적 / 2025년")] == "27.1"


def test_bbox_preserved_in_document_ir_after_post_loop_table_normalization(tmp_path: Path) -> None:
    pdf_path = tmp_path / "multipage_bbox.pdf"
    doc = fitz.open()
    for pg_no, rows_data in enumerate(
        [
            [("Station", "SS", "DO"), ("ST-1", "12.4", "7.8"), ("ST-2", "14.0", "8.1")],
            [("Station", "SS", "DO"), ("ST-3", "11.2", "7.9"), ("ST-4", "13.5", "8.0")],
        ],
        start=1,
    ):
        page = doc.new_page(width=600, height=800)
        if pg_no == 1:
            page.insert_text((50, 50), "1. Multi-Page Survey Section", fontsize=16)
            page.insert_text((50, 80), "Introductory paragraph before split table.", fontsize=10)
            y_base = 660
        else:
            y_base = 45
        cols = [50, 200, 350, 500]
        ys = [y_base + 25 * i for i in range(4)]
        for ry in ys:
            page.draw_line((cols[0], ry), (cols[-1], ry))
        for cx in cols:
            page.draw_line((cx, ys[0]), (cx, ys[-1]))
        for r_i, r_vals in enumerate(rows_data):
            for c_i, val in enumerate(r_vals):
                page.insert_text((cols[c_i] + 6, ys[r_i] + 17), val, fontsize=9)
    doc.save(pdf_path)
    doc.close()

    clear_pdf_context_cache(pdf_path)
    runner = WorkflowRunner(_offline_cfg(tmp_path))
    result, artifacts = runner.run(pdf_path, tmp_path / "out")

    # Even if post-loop normalization or figure injection mutates Markdown, bbox must survive!
    ir_data = json.loads(artifacts["document_ir"].read_text(encoding="utf-8"))
    assert ir_data["stats"]["grounded_bbox_elements"] >= 3
    assert len(ir_data["tables"]) == 1
    tbl = ir_data["tables"][0]
    assert tbl["bbox"] is not None
    assert tbl["pages"] == [1, 2]
    assert "1" in tbl["page_bboxes"] and "2" in tbl["page_bboxes"]
    assert result.report["human_review_decision"]["decision"] == "auto_accept"


def test_booktabs_horizontal_only_table_with_cmidrule_extracts_cleanly(tmp_path: Path) -> None:
    pdf_path = tmp_path / "booktabs_bert.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 55), "1. Experimental Benchmark Results", fontsize=15)
    page.insert_text((50, 85), "Table 1 compares Dev and Test metrics across models.", fontsize=10)

    # Pure booktabs table: NO vertical lines at all!
    # toprule (y=110), cmidrules (y=132), midrule (y=154), bottomrule (y=205)
    page.draw_line((50, 110), (520, 110))
    page.draw_line((195, 132), (345, 132))  # cmidrule under "Dev Set"
    page.draw_line((365, 132), (515, 132))  # cmidrule under "Test Set"
    page.draw_line((50, 154), (520, 154))
    page.draw_line((50, 205), (520, 205))

    # Tier 0 header
    page.insert_text((240, 126), "Dev Set", fontsize=9)
    page.insert_text((410, 126), "Test Set", fontsize=9)
    # Tier 1 header
    page.insert_text((60, 147), "Model", fontsize=9)
    page.insert_text((210, 147), "F1", fontsize=9)
    page.insert_text((295, 147), "EM", fontsize=9)
    page.insert_text((380, 147), "F1", fontsize=9)
    page.insert_text((465, 147), "EM", fontsize=9)
    # Body rows
    page.insert_text((60, 173), "BERT-Base", fontsize=9)
    page.insert_text((208, 173), "88.5", fontsize=9)
    page.insert_text((293, 173), "80.8", fontsize=9)
    page.insert_text((378, 173), "89.1", fontsize=9)
    page.insert_text((463, 173), "82.1", fontsize=9)

    page.insert_text((60, 195), "BERT-Large", fontsize=9)
    page.insert_text((208, 195), "90.9", fontsize=9)
    page.insert_text((293, 195), "84.1", fontsize=9)
    page.insert_text((378, 195), "91.8", fontsize=9)
    page.insert_text((463, 195), "85.4", fontsize=9)

    doc.save(pdf_path)
    doc.close()

    clear_pdf_context_cache(pdf_path)
    result, artifacts = WorkflowRunner(_offline_cfg(tmp_path)).run(pdf_path, tmp_path / "out")
    md = result.best_candidate.content
    ir_data = json.loads(artifacts["document_ir"].read_text(encoding="utf-8"))

    assert "Dev Set / F1" in md
    assert "Dev Set / EM" in md
    assert "Test Set / F1" in md
    assert "Test Set / EM" in md
    assert result.report["verification"]["header_numeric_binding"] == 1.0
    assert result.metrics.table_cell_similarity == 1.0
    assert result.report["human_review_decision"]["decision"] == "auto_accept"
    assert ir_data["tables"][0]["cells_2d"]


def test_borderless_two_stage_projection_preserves_subcolumns_under_spanning_header(tmp_path: Path) -> None:
    pdf_path = tmp_path / "borderless_span.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    # Spanning parent header line with 2 groups over 3 columns
    page.insert_text((230, 100), "Seasonal Output", fontsize=10)
    # Child header + 3 body rows (3 well-separated columns)
    rows = [
        ("Region", "Winter", "Summer"),
        ("North", "120.5", "240.8"),
        ("Central", "98.2", "185.0"),
        ("South", "145.1", "310.4"),
    ]
    for idx, (c0, c1, c2) in enumerate(rows):
        y = 118 + idx * 18
        page.insert_text((60, y), c0, fontsize=10)
        page.insert_text((210, y), c1, fontsize=10)
        page.insert_text((320, y), c2, fontsize=10)
    doc.save(pdf_path)
    doc.close()

    with fitz.open(pdf_path) as d:
        tables = detect_borderless_tables(d[0])
    assert len(tables) == 1
    assert tables[0].has_spanning_cells is True
    assert tables[0].rows[0] == ["Region", "Seasonal Output / Winter", "Seasonal Output / Summer"]


def test_right_column_prose_touching_half_width_table_and_merged_2col_block_survive(tmp_path: Path) -> None:
    pdf_path = tmp_path / "half_table_2col.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    # Half-width ruled table in left column (x=40..280, y=100..180)
    for ry in (100, 125, 150, 175):
        page.draw_line((40, ry), (280, ry))
    for cx in (40, 160, 280):
        page.draw_line((cx, 100), (cx, 175))
    page.insert_text((48, 117), "Metric", fontsize=9)
    page.insert_text((168, 117), "Score", fontsize=9)
    page.insert_text((48, 142), "Alpha", fontsize=9)
    page.insert_text((168, 142), "91.2", fontsize=9)
    page.insert_text((48, 167), "Beta", fontsize=9)
    page.insert_text((168, 167), "88.7", fontsize=9)

    # Right-column prose whose left edge slightly touches x=279.5 at exact same y=140!
    page.insert_text((279.5, 142), "Critical threshold 99.4 remained stable.", fontsize=9)
    doc.save(pdf_path)
    doc.close()

    clear_pdf_context_cache(pdf_path)
    res, _ = WorkflowRunner(_offline_cfg(tmp_path)).run(pdf_path, tmp_path / "out")
    assert "99.4" in res.best_candidate.content
    assert res.report["verification"]["numeric_retention"] == 1.0


def test_tier2_raster_page_promotes_verified_2d_image_table_into_mainline(tmp_path: Path, monkeypatch) -> None:
    pdf_path = tmp_path / "hybrid_raster_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 60), "1. Consolidated Financial Summary", fontsize=15)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 320, 220), 0)
    pix.clear_with(240)
    page.insert_image(fitz.Rect(50, 110, 520, 420), pixmap=pix)
    doc.save(pdf_path)
    doc.close()

    def fake_analyze(*args, **kwargs):
        return {
            "page_count": 1,
            "warnings": [],
            "review_required": True,
            "tables": [
                {
                    "page": 1,
                    "rows": 3,
                    "columns": 3,
                    "bbox": [50.0, 110.0, 520.0, 420.0],
                    "text_source": "tesseract+ppocr",
                    "cells": [
                        {"row": 0, "column": 0, "rowspan": 1, "colspan": 1, "header": True, "bbox": [50, 110, 200, 150], "text": "과목"},
                        {"row": 0, "column": 1, "rowspan": 1, "colspan": 1, "header": True, "bbox": [200, 110, 360, 150], "text": "당기"},
                        {"row": 0, "column": 2, "rowspan": 1, "colspan": 1, "header": True, "bbox": [360, 110, 520, 150], "text": "전기"},
                        {"row": 1, "column": 0, "rowspan": 1, "colspan": 1, "header": False, "bbox": [50, 150, 200, 200], "text": "영업이익"},
                        {"row": 1, "column": 1, "rowspan": 1, "colspan": 1, "header": False, "bbox": [200, 150, 360, 200], "text": "32,725"},
                        {"row": 1, "column": 2, "rowspan": 1, "colspan": 1, "header": False, "bbox": [360, 150, 520, 200], "text": "6,566"},
                        {"row": 2, "column": 0, "rowspan": 1, "colspan": 1, "header": False, "bbox": [50, 200, 200, 250], "text": "순이익"},
                        {"row": 2, "column": 1, "rowspan": 1, "colspan": 1, "header": False, "bbox": [200, 200, 360, 250], "text": "34,451"},
                        {"row": 2, "column": 2, "rowspan": 1, "colspan": 1, "header": False, "bbox": [360, 200, 520, 250], "text": "15,487"},
                    ],
                }
            ],
        }

    monkeypatch.setattr(img_engine, "analyze", fake_analyze)
    clear_pdf_context_cache(pdf_path)
    cfg = _offline_cfg(tmp_path, image_table_models="local", page_reparse_enabled=False)
    res, paths = WorkflowRunner(cfg).run(pdf_path, tmp_path / "out")

    assert "| 과목 | 당기 | 전기 |" in res.best_candidate.content
    assert "32,725" in res.best_candidate.content
    ir_data = json.loads(paths["document_ir"].read_text(encoding="utf-8"))
    assert len(ir_data["tables"]) == 1
    assert ir_data["tables"][0]["provenance"] == "image_table:tesseract+ppocr"
    assert len(ir_data["tables"][0]["cells_2d"]) == 9


def test_multitier_teds_lite_and_html_2d_and_page_scoped_fusion_and_local_vlm(tmp_path: Path) -> None:
    # 1. Multi-tier TEDS-lite alignment
    raw_ref = [
        ["station", "water quality", "", "status"],
        ["", "ss", "do", ""],
        ["st-1", "12.4", "7.8", "ok"],
    ]
    cand_flat = [
        ["station", "water quality / ss", "water quality / do", "status"],
        ["st-1", "12.4", "7.8", "ok"],
    ]
    assert teds_lite_best_offset(raw_ref, cand_flat) == 1.0
    cand_corrupted = [
        ["station", "water quality / ss", "water quality / do", "status"],
        ["st-1", "99.9", "0.0", "bad"],
    ]
    assert teds_lite_best_offset(raw_ref, cand_corrupted) < 0.75
    assert calculate_2d_relational_binding_f1(cand_flat, cand_flat) == 1.0

    # 2. HTML <table> -> 2D TableIR structure
    html_tbl = (
        "<table>"
        '<tr><th rowspan="2">Site</th><th colspan="2">Concentration</th></tr>'
        "<tr><th>Min</th><th>Max</th></tr>"
        "<tr><td>A</td><td>1.2</td><td>3.4</td></tr>"
        "</table>"
    )
    parsed_2d = html_table_to_2d_structure(html_tbl, provenance="vlm")
    assert parsed_2d is not None
    assert parsed_2d["headers"] == ["Site", "Concentration / Min", "Concentration / Max"]
    assert parsed_2d["rows"] == [["A", "1.2", "3.4"]]

    # 3. Page-scoped Docling subset fusion forwards page_numbers and emits page markers
    asked_pages: list[list[int]] = []

    class _FakeDocling:
        def parse(self, source, config, *, page_numbers=None):
            asked_pages.append(list(page_numbers or []))
            return [SimpleNamespace(content="| a | b |\n| --- | --- |\n| 1 | 2 |")]

    src = DocumentSource(tmp_path / "dummy.pdf", "application/pdf", 0, "r1")
    out_md = _parse_alternate_subset(_FakeDocling(), "docling-pdf", src, WorkflowConfig(), (4, 9))
    assert asked_pages == [[4], [9]]
    assert "<!-- page 4 -->" in out_md and "<!-- page 9 -->" in out_md

    # 4. Local VLM recoverer activates on ocr_vlm_base_url without OPENAI_API_KEY
    vlm_cfg = WorkflowConfig(
        judge_api_key=None,
        ocr_vlm_base_url="http://localhost:8000/v1",
        ocr_vlm_model="qwen2.5-vl-7b",
    )
    rec = build_default_visual_table_recoverer(vlm_cfg)
    assert rec is not None
    assert getattr(rec, "_use_chat_completions", False) is True
    assert (
        _extract_response_text({"choices": [{"message": {"content": '{"markdown":"| a |\\n|---|\\n| 1 |"}'}}]})
        == '{"markdown":"| a |\\n|---|\\n| 1 |"}'
    )


def test_four_header_levels_and_implicit_subpoint_rules(tmp_path: Path) -> None:
    from parsing_agent.fast_vector_tables import _implicit_rules
    from parsing_agent.parsers import FastPdfParserAdapter, _flatten_merged_table_rows

    rows = [
        ["Region", "Sales", None],
        [None, "Retail", None],
        [None, "Online", None],
        [None, "2024", "2025"],
        ["East", "7", "8"],
    ]
    cells = [(c, r, c + 1, r + 1) for r in range(5) for c in range(3)]
    for r in range(4):
        cells[r * 3] = (0, 0, 1, 4)
        if r < 3:
            cells[r * 3 + 1 : r * 3 + 3] = [(1, r, 3, r + 1)] * 2
    paths: list[list[str]] = []
    flat = _flatten_merged_table_rows(rows, cells, 5, 3, header_paths=paths)
    assert paths == [
        ["Region"],
        ["Sales", "Retail", "Online", "2024"],
        ["Sales", "Retail", "Online", "2025"],
    ]
    assert flat == [[" / ".join(path) for path in paths], rows[-1]]

    def rules(gap: float):
        bands = [(0, 20), (20 + gap, 40), (40 + gap, 60)]
        walls = [(x, a, b) for a, b in bands for x in (0, 50, 100, 150)]
        return _implicit_rules([(0, 0, 150)], walls)

    assert len(rules(0.28)) == 2
    assert rules(1.1) == []

    # Merged header PDF preserves both lossless source_cells/header_paths AND full Markdown header-numeric binding
    path = tmp_path / "merged_hdr.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        for x in (40, 140, 240, 340):
            page.draw_line((x, 90 if x == 240 else 60), (x, 150))
        for y in (60, 90, 120, 150):
            page.draw_line((140 if y == 90 else 40, y), (340, y))
        for y, row in [(80, ("Region", "Sales")), (110, ("", "2024", "2025")), (140, ("East", "7", "8"))]:
            for i, value in enumerate(row):
                if value:
                    page.insert_text((50 + i * 100, y), value)
        doc.save(path)

    clear_pdf_context_cache(path)
    source = DocumentSource(path, "application/pdf", path.stat().st_size, path.stem)
    parsed = FastPdfParserAdapter().parse(source, WorkflowConfig(ocr_enabled=False))[0]
    assert "| Region | Sales / 2024 | Sales / 2025 |" in parsed.content
    table = next(e for e in parsed.metadata["ir_elements"] if e["kind"] == "table")
    assert table["header_paths"] == [["Region"], ["Sales", "2024"], ["Sales", "2025"]]
    assert table["column_paths"] == [["Region"], ["Sales", "2024"], ["Sales", "2025"]]
    assert any(c["text"] == "Sales" and c["col_span"] == 2 for c in table["source_cells"])


def test_vector_outlined_page_with_ruled_table_grid_still_schedules_ocr_and_korean_scan_retry(tmp_path: Path) -> None:
    from parsing_agent.pdf_ocr import plan
    from parsing_agent.scan_recognition import apply_predictions

    # 1. Vector-outlined glyph page that ALSO has empty vector table borders must schedule 'outlines' OCR
    pdf_path = tmp_path / "outlined_form.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        for x in (40, 200, 380):
            page.draw_line((x, 80), (x, 200))
        for y in (80, 120, 160, 200):
            page.draw_line((40, y), (380, y))
        for i in range(28):
            page.draw_circle((55 + (i % 10) * 14, 98 + (i // 10) * 38), 4, fill=(0, 0, 0))
        doc.save(pdf_path)

    clear_pdf_context_cache(pdf_path)
    targets = plan(pdf_path, WorkflowConfig(ocr_enabled=True, ocr_provider="tesseract"))
    assert [t.reason for t in targets] == ["outlines"]

    # 2. Korean low-confidence word retry accepts high-confidence Hangul correction while protecting numbers
    stats = {
        "words": [
            {"text": "연안정비기븐계획", "conf": 0.41},
            {"text": "2026", "conf": 0.45},
        ],
        "text": "연안정비기븐계획 2026",
    }
    updated = apply_predictions(
        stats,
        {0: ("연안정비기본계획", 0.97), 1: ("2028", 0.99)},
        language="kor+eng",
    )
    assert updated["text"] == "연안정비기본계획 2026"
    assert updated["word_changes"] == 1

    # 3. Captioned figures (Figure 1 / <그림 1>) are skipped by pdf_ocr while captioned raster tables (Table 1 / <표 1>) are scheduled
    fig_vs_tbl = tmp_path / "captioned_fig_vs_tbl.pdf"
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 120), 0)
    pix.clear_with(220)
    kr_font = Path("/System/Library/Fonts/AppleSDGothicNeo.ttc")
    font_kw = {"fontname": "kr", "fontfile": str(kr_font)} if kr_font.exists() else {}
    fig_cap = "<그림 1> 연안재해 위험성 분포도" if kr_font.exists() else "Figure 1. Coastal Risk Distribution"
    tbl_cap = "<표 1> 연안재해 등급별 면적" if kr_font.exists() else "Table 1. Coastal Risk Area"
    body_line = ("본문 분석 결과 요약 " if kr_font.exists() else "Coastal analysis summary ") * 8
    with fitz.open() as doc:
        p1 = doc.new_page(width=600, height=800)
        p1.insert_text((50, 80), body_line, fontsize=11, **font_kw)
        p1.insert_image(fitz.Rect(60, 140, 480, 245), pixmap=pix)
        p1.insert_image(fitz.Rect(60, 255, 480, 360), pixmap=pix)
        p1.insert_text((120, 382), fig_cap, fontsize=10, **font_kw)

        p2 = doc.new_page(width=600, height=800)
        p2.insert_text((50, 80), body_line, fontsize=11, **font_kw)
        p2.insert_text((60, 128), tbl_cap, fontsize=10, **font_kw)
        p2.insert_image(fitz.Rect(60, 140, 480, 360), pixmap=pix)
        doc.save(fig_vs_tbl)

    clear_pdf_context_cache(fig_vs_tbl)
    planned = plan(fig_vs_tbl, WorkflowConfig(ocr_enabled=True, ocr_provider="tesseract"))
    assert [(t.page, t.reason) for t in planned] == [(2, "uncovered_image")]


