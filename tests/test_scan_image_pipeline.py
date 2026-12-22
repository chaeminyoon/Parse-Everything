from __future__ import annotations

import json
from pathlib import Path

import fitz
import pytest

from parsing_agent import cell_ocr, image_tables, region_routing
from parsing_agent.cli import build_parser
from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner


def test_table_route_supports_multi_language_english_packs() -> None:
    assert region_routing.table_route([], "eng", True).backend == "english_cells"
    assert region_routing.table_route([], "eng+osd", True).backend == "english_cells"
    assert region_routing.table_route([], "kor+eng", True).backend == "tesseract"
    assert region_routing.table_route([], None, True).backend == "structure"


def test_cli_exposes_image_table_model_flags() -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "scan.pdf",
            "--ocr",
            "--image-table-models",
            "/tmp/tatr",
            "--image-table-ocr-lang",
            "eng",
        ]
    )
    assert args.image_table_models == "/tmp/tatr"
    assert args.image_table_ocr_lang == "eng"


def test_apple_vision_rescue_replaces_noisy_mixed_script_and_broken_english_cells(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pil_img = pytest.importorskip("PIL.Image")
    crop = pil_img.new("RGB", (400, 120), (255, 255, 255))
    table = {
        "rows": 3,
        "columns": 2,
        "cells": [
            {
                "row": 0,
                "column": 0,
                "rowspan": 1,
                "colspan": 1,
                "header": True,
                "bbox": [0, 0, 200, 40],
                "text": "c과n목lowb",
            },
            {
                "row": 0,
                "column": 1,
                "rowspan": 1,
                "colspan": 1,
                "header": True,
                "bbox": [200, 0, 400, 40],
                "text": "Not s 2asonally ad usted",
            },
            {
                "row": 1,
                "column": 0,
                "rowspan": 1,
                "colspan": 1,
                "header": False,
                "bbox": [0, 40, 200, 80],
                "text": "Vie 8 이의",
            },
            {
                "row": 1,
                "column": 1,
                "rowspan": 1,
                "colspan": 1,
                "header": False,
                "bbox": [200, 40, 400, 80],
                "text": "32,725,961",
            },
        ],
    }

    # Normalized bottom-left origin coordinates matching ocrmac.OCR:
    # row 0 (y_px 0..40 of 120) -> y_bot ~ 0.70, h ~ 0.20 (center y_px = 24)
    # row 1 (y_px 40..80 of 120) -> y_bot ~ 0.36, h ~ 0.20 (center y_px = 64.8)
    fake_annotations = [
        ("과", 0.5, [0.05, 0.70, 0.08, 0.20]),
        ("목", 0.5, [0.25, 0.70, 0.08, 0.20]),
        ("Not seasonally adjusted", 0.98, [0.55, 0.70, 0.40, 0.20]),
        ("IV. 영 업 이 익", 0.5, [0.05, 0.36, 0.40, 0.20]),
        ("99,999,999", 1.0, [0.55, 0.36, 0.40, 0.20]),  # must NOT overwrite clean numeric amount
    ]
    monkeypatch.setattr(cell_ocr, "_run_apple_vision_on_crop", lambda *a, **kw: fake_annotations)

    rescued = cell_ocr.apple_vision_rescue(table, crop, is_korean=True)
    assert rescued == 3
    assert table["cells"][0]["text"] == "과목"
    assert table["cells"][0]["ocr"]["selection"] == "apple_vision"
    assert table["cells"][1]["text"] == "Not seasonally adjusted"
    assert table["cells"][2]["text"] == "IV. 영업이익"
    # Clean numeric cell untouched
    assert table["cells"][3]["text"] == "32,725,961"


def test_workflow_scanned_pdf_promotes_tatr_table_in_place_without_duplicating_flat_ocr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from parsing_agent import ingestion as ingestion_mod
    from parsing_agent import ocr as ocr_mod
    from parsing_agent.ocr import OcrResult

    # Build a 1-page raster-only scanned PDF (zero embedded text)
    png_path = tmp_path / "scan_page.png"
    with fitz.open() as src:
        p = src.new_page(width=500, height=400)
        p.insert_text((40, 50), "Table 4: Constituency parsing on Section 23 of WSJ")
        p.insert_text((40, 100), "Parser Training WSJ 23 F1")
        p.insert_text((40, 130), "Dyer et al. (2016) WSJ only 91.7")
        p.insert_text((40, 160), "Transformer (4 layers) semi-supervised 92.7")
        p.insert_text((40, 260), "Our results in Table 4 show strong generalization.")
        p.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False).save(str(png_path))

    scan_pdf = tmp_path / "scanned_report.pdf"
    with fitz.open() as out_doc:
        page = out_doc.new_page(width=500, height=400)
        page.insert_image(fitz.Rect(0, 0, 500, 400), filename=str(png_path))
        out_doc.save(str(scan_pdf))

    flat_ocr_text = (
        "Table 4: Constituency parsing on Section 23 of WSJ\n"
        "Parser WSJ23 FI\n"
        "Dyer et al. (2016) WSJ only 91.7\n"
        "Transformer (4 layers) semi-supervised 92.7\n"
        "Our results in Table 4 show strong generalization."
    )

    ocr_calls: list[dict[str, object]] = []

    def fake_run_ocr(**kw):
        ocr_calls.append(kw)
        return OcrResult(
            applied=True,
            provider="tesseract",
            text=flat_ocr_text,
            metadata={
                "applied": True,
                "provider": "tesseract",
                "ocr_mean_confidence": 0.94,
                "ocr_low_confidence_word_ratio": 0.02,
                "ocr_word_count": 32,
            },
        )

    monkeypatch.setattr(ocr_mod, "run_ocr", fake_run_ocr)
    monkeypatch.setattr(ingestion_mod, "run_ocr", fake_run_ocr)

    captured_langs: list[str | None] = []

    def fake_analyze(path, root, **kwargs):
        captured_langs.append(kwargs.get("ocr_lang"))
        return {
            "page_count": 1,
            "warnings": [],
            "review_required": True,
            "tables": [
                {
                    "page": 1,
                    "rows": 3,
                    "columns": 3,
                    "bbox": [35.0, 85.0, 460.0, 190.0],
                    "text_source": "tesseract+ppocr",
                    "cells": [
                        {"row": 0, "column": 0, "rowspan": 1, "colspan": 1, "header": True, "bbox": [35, 85, 200, 115], "text": "Parser"},
                        {"row": 0, "column": 1, "rowspan": 1, "colspan": 1, "header": True, "bbox": [200, 85, 360, 115], "text": "Training"},
                        {"row": 0, "column": 2, "rowspan": 1, "colspan": 1, "header": True, "bbox": [360, 85, 460, 115], "text": "WSJ 23 F1"},
                        {"row": 1, "column": 0, "rowspan": 1, "colspan": 1, "header": False, "bbox": [35, 115, 200, 150], "text": "Dyer et al. (2016)"},
                        {"row": 1, "column": 1, "rowspan": 1, "colspan": 1, "header": False, "bbox": [200, 115, 360, 150], "text": "WSJ only"},
                        {"row": 1, "column": 2, "rowspan": 1, "colspan": 1, "header": False, "bbox": [360, 115, 460, 150], "text": "91.7"},
                        {"row": 2, "column": 0, "rowspan": 1, "colspan": 1, "header": False, "bbox": [35, 150, 200, 185], "text": "Transformer (4 layers)"},
                        {"row": 2, "column": 1, "rowspan": 1, "colspan": 1, "header": False, "bbox": [200, 150, 360, 185], "text": "semi-supervised"},
                        {"row": 2, "column": 2, "rowspan": 1, "colspan": 1, "header": False, "bbox": [360, 150, 460, 185], "text": "92.7"},
                    ],
                }
            ],
        }

    monkeypatch.setattr(image_tables, "analyze", fake_analyze)

    # Note: image_table_ocr_lang omitted -> must auto-inherit ocr_languages="eng"
    cfg = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="tesseract",
        ocr_languages="eng",
        image_table_models="local",
        emit_document_ir=True,
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        layout_first_image_captioning_enabled=False,
        judge_feedback_log_path=str(tmp_path / "fb.jsonl"),
    )
    res, artifacts = WorkflowRunner(cfg).run(scan_pdf, tmp_path / "out")

    assert len(ocr_calls) >= 1
    assert captured_langs == ["eng"]
    md = res.best_candidate.content
    # Caption above and prose below preserved in reading order
    assert "Table 4: Constituency parsing on Section 23 of WSJ" in md
    assert "Our results in Table 4 show strong generalization." in md
    # 2D Markdown table promoted in-place
    assert "| Parser | Training | WSJ 23 F1 |" in md
    assert "| Transformer (4 layers) | semi-supervised | 92.7 |" in md
    # Flat noisy OCR line replaced rather than duplicated!
    assert "Parser WSJ23 FI" not in md
    assert md.count("92.7") == 1
    assert md.index("Table 4:") < md.index("| Parser | Training | WSJ 23 F1 |") < md.index("Our results in Table 4")

    ir_data = json.loads(artifacts["document_ir"].read_text(encoding="utf-8"))
    assert len(ir_data["tables"]) == 1
    assert ir_data["tables"][0]["headers"] == ["Parser", "Training", "WSJ 23 F1"]
    assert res.report["verification"]["header_numeric_binding"] == 1.0


def test_reject_false_spans_drops_wide_populated_numeric_row_keeps_merged_header() -> None:
    from parsing_agent.english_cells import reject_false_spans

    items = [
        # 4 columns x 3 rows
        ("table column", 1.0, [0, 0, 100, 120]),
        ("table column", 1.0, [100, 0, 200, 120]),
        ("table column", 1.0, [200, 0, 300, 120]),
        ("table column", 1.0, [300, 0, 400, 120]),
        ("table row", 1.0, [0, 0, 400, 40]),
        ("table row", 1.0, [0, 40, 400, 80]),
        ("table row", 1.0, [0, 80, 400, 120]),
        ("table column header", 1.0, [0, 0, 400, 40]),
        # Valid merged header spanning cols 1..3 inside header band
        ("table spanning cell", 0.99, [100, 0, 400, 40]),
        # False spanning / projected row header merging banner+data row with 3 numeric columns
        ("table spanning cell", 0.97, [0, 40, 400, 80]),
        ("table projected row header", 0.96, [0, 40, 400, 80]),
    ]
    words = [
        (50, 60, "Population"),
        (150, 60, "264,844"),
        (250, 60, "267,822"),
        (350, 60, "267,991"),
    ]
    kept = reject_false_spans(items, words)
    spans = [b for k, _, b in kept if k in ("table spanning cell", "table projected row header")]
    assert spans == [[100, 0, 400, 40]]


def test_clean_scan_cell_text_strips_dot_leaders_and_unmatched_header_quotes() -> None:
    fn = cell_ocr.clean_scan_cell_text
    assert fn("Civilian labor force. ..........0.0.0.ecececeeeeeeeeseess") == "Civilian labor force"
    assert fn("Participation rate. .........0.0..0 cece ce eeeeeee sees") == "Participation rate"
    assert fn("TOTAL Civilian noninstitutional population................") == "TOTAL Civilian noninstitutional population"
    assert fn("Seasonally adjusted'", is_header=True) == "Seasonally adjusted"
    assert fn('Seasonally adjusted"', is_header=True) == "Seasonally adjusted"
    # Preserve plural possessive and numeric/unit values
    assert fn("Workers'", is_header=True) == "Workers'"
    assert fn("0.05 mg/L") == "0.05 mg/L"
    assert fn("Not seasonally adjusted", is_header=True) == "Not seasonally adjusted"


def test_replace_flat_ocr_preserves_alphanumeric_table_caption_and_unit_line() -> None:
    body = (
        "Table A-1. Employment status of the civilian population by sex and age\n"
        "[Numbers in thousands]\n"
        "Employment status, sex, and age Dec. 2023\n"
        "Civilian labor force 166,661 167,451\n"
        "Participation rate 62.2 62.5"
    )
    md_tbl = (
        "| Employment status, sex, and age | Dec. 2023 |\n"
        "| --- | --- |\n"
        "| Civilian labor force | 166,661 |\n"
        "| Participation rate | 62.2 |"
    )
    ir_tbl = {
        "headers": ["Employment status, sex, and age", "Dec. 2023"],
        "rows": [
            ["Civilian labor force", "166,661"],
            ["Participation rate", "62.2"],
        ],
    }
    out = WorkflowRunner._replace_flat_ocr_table_lines(body, [md_tbl], [ir_tbl])
    assert "Table A-1. Employment status of the civilian population by sex and age" in out
    assert "[Numbers in thousands]" in out
    assert "| Civilian labor force | 166,661 |" in out
    assert out.index("Table A-1.") < out.index("[Numbers in thousands]") < out.index("| Employment status")


def test_promoted_scan_table_avoids_evaluation_paradox(tmp_path: Path) -> None:
    from parsing_agent.evaluation import DeterministicEvaluator
    from parsing_agent.models import DocumentSource, ParseCandidate
    from parsing_agent.verification import evaluate_verification_and_hitl_decision

    # Simulate vertical column-ordered OCR source text
    vertical_ocr = (
        "Table A-1. Employment status\n"
        "[Numbers in thousands]\n"
        "Civilian labor force\n"
        "Participation rate\n"
        "Dec. 2022\n"
        "164,224\n"
        "62.0\n"
        "Dec. 2023\n"
        "166,661\n"
        "62.2\n"
    )
    img_path = tmp_path / "sample.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\n")
    source = DocumentSource(
        path=img_path,
        media_type="image/png",
        size_bytes=8,
        run_id="test-scan",
        extracted_text=vertical_ocr,
        ocr_metadata={
            "applied": True,
            "provider": "apple-vision",
            "ocr_mean_confidence": 0.96,
            "ocr_low_confidence_word_ratio": 0.0,
            "ocr_word_count": 18,
        },
    )
    md_candidate = (
        "Table A-1. Employment status\n"
        "[Numbers in thousands]\n\n"
        "| Indicator | Dec. 2022 | Dec. 2023 |\n"
        "| --- | --- | --- |\n"
        "| Civilian labor force | 164,224 | 166,661 |\n"
        "| Participation rate | 62.0 | 62.2 |"
    )
    cand = ParseCandidate(
        parser_name="source-text",
        format_name="md",
        content=md_candidate,
        metadata={"promoted_image_tables_count": 1},
    )
    cfg = WorkflowConfig(judge_api_key=None, judge_weight=0.0, langsmith_tracing=False)
    metrics = DeterministicEvaluator(cfg).evaluate(source, cand)
    hitl = evaluate_verification_and_hitl_decision(
        source, cand, metrics, cfg, quality_gate_failures=[]
    )

    assert metrics.table_preservation == 1.0
    assert metrics.total_score >= 0.75
    assert hitl.reading_order_consistency == 1.0
