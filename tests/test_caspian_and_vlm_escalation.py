"""Unit tests for opt-in Caspian OCR Mini backend and wild-scan VLM escalation."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import fitz
import pytest

from parsing_agent import caspian_ocr, cli, image_tables, ocr, page_reparse
from parsing_agent.config import WorkflowConfig


def _make_blank_pdf(path: Path, text: str = "") -> Path:
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    if text:
        page.insert_text((36, 72), text, fontsize=12)
    doc.save(path)
    doc.close()
    return path


def _make_png(path: Path) -> Path:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 240, 120), False)
    pix.clear_with(255)
    pix.save(str(path))
    return path


def test_caspian_normalize_and_table_word_centers() -> None:
    raw = {
        "pages": [
            {
                "text": "Hello world",
                "words": [
                    {"text": "Hello", "bbox": [10, 20, 50, 40], "confidence": 0.92},
                    {"text": "world", "bbox": [60, 20, 100, 40], "confidence": 0.50},
                ],
            }
        ]
    }
    norm = caspian_ocr._normalize_caspian_output(raw)
    assert norm["text"] == "Hello world"
    assert norm["word_count"] == 2
    assert norm["mean_confidence"] == 0.71
    assert norm["low_confidence_word_ratio"] == 0.5

    with patch.object(caspian_ocr, "read_image_with_caspian", return_value=norm):
        centers = caspian_ocr.read_table_words_with_caspian(object())
    assert centers == [(30.0, 30.0, "Hello"), (80.0, 30.0, "world")]


def test_caspian_ocr_fail_open_when_not_installed(tmp_path: Path) -> None:
    img = _make_png(tmp_path / "sample.png")
    cfg = WorkflowConfig(ocr_enabled=True, ocr_provider="caspian", ocr_fail_open=True)
    with patch.object(caspian_ocr, "is_caspian_available", return_value=False):
        res = ocr.run_ocr(input_path=img, output_dir=tmp_path / "out", config=cfg)
    assert not res.applied
    assert res.provider == "caspian"
    assert res.metadata["reason"] == "caspian_not_installed"


def test_caspian_ocr_stays_local_when_confidence_high(tmp_path: Path) -> None:
    img = _make_png(tmp_path / "printed.png")
    cfg = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="caspian",
        ocr_min_confidence=0.80,
        ocr_vlm_base_url="http://127.0.0.1:11434/v1",
        ocr_vlm_model="qwen3-vl:8b-instruct",
    )
    high_conf = {
        "text": "Clean printed invoice 123.45",
        "words": [
            {"text": "Clean", "bbox": [0, 0, 20, 10], "confidence": 0.95},
            {"text": "123.45", "bbox": [25, 0, 60, 10], "confidence": 0.91},
        ],
        "word_count": 2,
        "mean_confidence": 0.93,
        "low_confidence_word_ratio": 0.0,
        "pages": [],
    }
    with (
        patch.object(caspian_ocr, "is_caspian_available", return_value=True),
        patch.object(caspian_ocr, "read_path_with_caspian", return_value=high_conf),
        patch.object(ocr, "run_vlm_ocr") as mock_vlm,
    ):
        res = ocr.run_ocr(input_path=img, output_dir=tmp_path / "out", config=cfg)
    assert res.applied
    assert res.provider == "caspian"
    assert "123.45" in (res.text or "")
    mock_vlm.assert_not_called()


def test_caspian_ocr_escalates_to_vlm_on_low_confidence(tmp_path: Path) -> None:
    pdf = _make_blank_pdf(tmp_path / "wild_scan.pdf")
    cfg = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="caspian",
        ocr_min_confidence=0.80,
        ocr_vlm_base_url="http://127.0.0.1:11434/v1",
        ocr_vlm_model="qwen3-vl:8b-instruct",
    )
    low_conf = {
        "text": "garbled hw",
        "words": [{"text": "garbled", "bbox": [0, 0, 20, 10], "confidence": 0.41}],
        "word_count": 1,
        "mean_confidence": 0.41,
        "low_confidence_word_ratio": 1.0,
        "pages": [],
    }
    vlm_resp = {
        "choices": [
            {
                "message": {
                    "content": "<think>internal thought</think>\n"
                    + json.dumps(
                        {
                            "markdown": "Transcribed historical letter 1898.",
                            "confidence": 0.94,
                            "illegible_count": 0,
                            "notes": [],
                        }
                    )
                }
            }
        ]
    }
    with (
        patch.object(caspian_ocr, "is_caspian_available", return_value=True),
        patch.object(caspian_ocr, "read_path_with_caspian", return_value=low_conf),
        patch.object(ocr, "_post_vlm_response", return_value=vlm_resp) as mock_post,
    ):
        res = ocr.run_ocr(input_path=pdf, output_dir=tmp_path / "out", config=cfg)

    assert res.applied
    assert res.provider == "vlm"
    assert res.metadata["escalated_from"] == "caspian"
    assert res.metadata["local_ocr_mean_confidence"] == 0.41
    assert "Transcribed historical letter 1898." in (res.text or "")
    assert "<think>" not in (res.text or "")
    sent_payload = mock_post.call_args.kwargs["payload"]
    assert sent_payload["model"] == "qwen3-vl:8b-instruct"
    assert sent_payload["max_tokens"] == 4096


def test_vlm_ocr_glm_ocr_prompt_and_html_table_conversion(tmp_path: Path) -> None:
    img = _make_png(tmp_path / "table.png")
    cfg = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="vlm",
        ocr_vlm_base_url="http://127.0.0.1:11434/v1",
        ocr_vlm_model="glm-ocr",
    )
    glm_resp = {
        "choices": [
            {
                "message": {
                    "content": "<table><tr><th>Item</th><th>Qty</th></tr><tr><td>Apples</td><td>42</td></tr></table>"
                }
            }
        ]
    }
    with patch.object(ocr, "_post_vlm_response", return_value=glm_resp) as mock_post:
        res = ocr.run_vlm_ocr(input_path=img, output_dir=tmp_path / "out", config=cfg)

    assert res.applied
    assert res.metadata["ocr_mean_confidence"] == 0.85
    assert "| Item | Qty |" in (res.text or "")
    assert "| Apples | 42 |" in (res.text or "")
    sent_msgs = mock_post.call_args.kwargs["payload"]["messages"]
    assert len(sent_msgs) == 1
    assert sent_msgs[0]["role"] == "user"
    assert sent_msgs[0]["content"][0]["text"] == "Text Recognition:"


def test_vision_retry_accepts_scanned_pdf_with_numbers_but_guards_native(tmp_path: Path) -> None:
    pdf = _make_blank_pdf(tmp_path / "scanned.pdf")
    cfg = WorkflowConfig(
        vision_page_retry=True,
        ocr_vlm_base_url="http://127.0.0.1:11434/v1",
        ocr_vlm_model="qwen3-vl:8b-instruct",
        ocr_min_confidence=0.80,
    )
    fake_vlm = ocr.OcrResult(
        applied=True,
        provider="vlm",
        text="Revenue 2025: 1,250.50 USD",
        metadata={"ocr_mean_confidence": 0.86, "ocr_illegible_count": 0},
    )
    with patch.object(ocr, "run_vlm_ocr", return_value=fake_vlm):
        # Pure scanned page (empty native source_text) MUST accept numeric VLM output.
        scanned_out = page_reparse.vision_retry(pdf, 1, cfg, "")
        assert scanned_out == "Revenue 2025: 1,250.50 USD"

        # Native-text page with conflicting numbers MUST still be rejected.
        native_out = page_reparse.vision_retry(pdf, 1, cfg, "Revenue 2025: 9,999.00 USD")
        assert native_out is None


def test_image_tables_caspian_backend_and_fallback(tmp_path: Path) -> None:
    pytest.importorskip("PIL")
    img_path = _make_png(tmp_path / "tbl.png")
    fake_det = [("table", 0.95, [10.0, 10.0, 220.0, 110.0])]
    fake_struct = [
        ("table row", 0.95, [0.0, 0.0, 210.0, 50.0]),
        ("table row", 0.95, [0.0, 50.0, 210.0, 100.0]),
        ("table column", 0.95, [0.0, 0.0, 105.0, 100.0]),
        ("table column", 0.95, [105.0, 0.0, 210.0, 100.0]),
    ]

    def fake_predict(_img, _root, kind):
        return fake_det if kind == "detector" else fake_struct

    with (
        patch.object(image_tables, "_predict", side_effect=fake_predict),
        patch.object(caspian_ocr, "is_caspian_available", return_value=True),
        patch.object(
            caspian_ocr,
            "read_table_words_with_caspian",
            return_value=[
                (40.0, 25.0, "Metric"),
                (150.0, 25.0, "Value"),
                (40.0, 75.0, "Score"),
                (150.0, 75.0, "99.1"),
            ],
        ),
    ):
        report = image_tables.analyze(
            img_path, tmp_path / "models", ocr_lang="eng", ocr_backend="caspian"
        )
    assert len(report["tables"]) == 1
    assert report["tables"][0]["text_source"] == "caspian"
    cell_texts = {c["text"] for c in report["tables"][0]["cells"]}
    assert {"Metric", "Value", "Score", "99.1"} <= cell_texts

    # Graceful fallback warning when Caspian is unavailable
    with (
        patch.object(image_tables, "_predict", side_effect=fake_predict),
        patch.object(caspian_ocr, "is_caspian_available", return_value=False),
        patch.object(image_tables, "_ocr", return_value=[(40.0, 25.0, "Fallback")]),
    ):
        fallback = image_tables.analyze(
            img_path, tmp_path / "models", ocr_lang="eng", ocr_backend="caspian"
        )
    assert any("caspian OCR unavailable" in w for w in fallback["warnings"])
    assert fallback["tables"][0]["text_source"].startswith("tesseract")


def test_cli_parses_caspian_and_vlm_model_flags() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(
        [
            "sample.pdf",
            "--ocr-provider",
            "caspian",
            "--ocr-vlm-base-url",
            "http://127.0.0.1:11434/v1",
            "--ocr-vlm-model",
            "qwen3-vl:8b-instruct",
            "--image-table-ocr-backend",
            "caspian",
        ]
    )
    assert args.ocr_provider == "caspian"
    assert args.ocr_vlm_base_url == "http://127.0.0.1:11434/v1"
    assert args.ocr_vlm_model == "qwen3-vl:8b-instruct"
    assert args.image_table_ocr_backend == "caspian"

    vlm_args = parser.parse_args(
        [
            "sample.pdf",
            "--image-table-ocr-backend",
            "vlm",
            "--ocr-vlm-base-url",
            "http://127.0.0.1:18000/v1",
            "--ocr-vlm-model",
            "lightonai/LightOnOCR-2-1B",
        ]
    )
    assert vlm_args.image_table_ocr_backend == "vlm"
    assert vlm_args.ocr_vlm_model == "lightonai/LightOnOCR-2-1B"


def test_vlm_ocr_model_routing_lighton_paddle_otsl_and_chandra(tmp_path: Path) -> None:
    img = _make_png(tmp_path / "doc.png")

    # 1. LightOnOCR-2-1B: direct markdown prompt + HTML table conversion
    cfg_lo = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="vlm",
        ocr_vlm_base_url="http://127.0.0.1:18000/v1",
        ocr_vlm_model="lightonai/LightOnOCR-2-1B",
    )
    lo_resp = {
        "choices": [
            {
                "message": {
                    "content": "<table><tr><th>Year</th><th>Rev</th></tr><tr><td>2026</td><td>100</td></tr></table>"
                }
            }
        ]
    }
    with patch.object(ocr, "_post_vlm_response", return_value=lo_resp) as mock_post:
        res_lo = ocr.run_vlm_ocr(input_path=img, output_dir=tmp_path / "lo", config=cfg_lo)
    assert res_lo.applied
    assert res_lo.metadata["ocr_mean_confidence"] == 0.9
    assert "| Year | Rev |" in (res_lo.text or "")
    assert mock_post.call_args.kwargs["payload"]["messages"][0]["content"][1]["text"] == (
        "Convert this document into markdown text."
    )

    # 2. PaddleOCR-VL-1.5: OCR: prompt + OTSL table conversion
    cfg_pv = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="vlm",
        ocr_vlm_base_url="http://127.0.0.1:18000/v1",
        ocr_vlm_model="PaddlePaddle/PaddleOCR-VL-1.5",
    )
    pv_resp = {
        "choices": [
            {
                "message": {
                    "content": "<fcel>Authors<fcel>Pipe TB<nl><fcel>Year<fcel>2008<nl>"
                }
            }
        ]
    }
    with patch.object(ocr, "_post_vlm_response", return_value=pv_resp) as mock_post:
        res_pv = ocr.run_vlm_ocr(input_path=img, output_dir=tmp_path / "pv", config=cfg_pv)
    assert res_pv.applied
    assert res_pv.metadata["ocr_mean_confidence"] == 0.88
    assert "| Authors | Pipe TB |" in (res_pv.text or "")
    assert "| Year | 2008 |" in (res_pv.text or "")
    assert mock_post.call_args.kwargs["payload"]["messages"][0]["content"][1]["text"] == "OCR:"

    # 3. chandra-ocr-2: HTML block unwrapping + HTML table conversion
    cfg_ch = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="vlm",
        ocr_vlm_base_url="http://127.0.0.1:18000/v1",
        ocr_vlm_model="datalab-to/chandra-ocr-2",
    )
    ch_resp = {
        "choices": [
            {
                "message": {
                    "content": (
                        '<div data-bbox="0 0 100 50" data-label="Section-Header"><h2>Summary</h2></div>'
                        '<div data-bbox="0 60 100 100" data-label="Text"><p>Oyster Bay, N.Y.</p></div>'
                    )
                }
            }
        ]
    }
    with patch.object(ocr, "_post_vlm_response", return_value=ch_resp):
        res_ch = ocr.run_vlm_ocr(input_path=img, output_dir=tmp_path / "ch", config=cfg_ch)
    assert res_ch.applied
    assert res_ch.metadata["ocr_mean_confidence"] == 0.9
    assert "## Summary" in (res_ch.text or "")
    assert "Oyster Bay, N.Y." in (res_ch.text or "")
    assert "<div" not in (res_ch.text or "")


def test_image_tables_vlm_backend_otsl_html_markdown_and_fallback(tmp_path: Path) -> None:
    img_path = _make_png(tmp_path / "tbl_vlm.png")
    fake_det = [("table", 0.96, [10.0, 10.0, 220.0, 110.0])]
    fake_struct = [
        ("table row", 0.95, [0.0, 0.0, 210.0, 50.0]),
        ("table row", 0.95, [0.0, 50.0, 210.0, 100.0]),
        ("table column", 0.95, [0.0, 0.0, 105.0, 100.0]),
        ("table column", 0.95, [105.0, 0.0, 210.0, 100.0]),
    ]

    # Unit-test OTSL, HTML rowspan/colspan, and Markdown parsers directly
    otsl_tbl = image_tables._parse_vlm_table_cells(
        "<fcel>Header<lcel><nl><fcel>A<fcel>10<nl>", 200.0, 100.0
    )
    assert otsl_tbl is not None and otsl_tbl["rows"] == 2 and otsl_tbl["columns"] == 2
    assert otsl_tbl["cells"][0]["colspan"] == 2 and otsl_tbl["cells"][0]["text"] == "Header"

    html_tbl = image_tables._parse_vlm_table_cells(
        '<table><tr><th rowspan="2">Metric</th><th>2026</th></tr><tr><td>93.1</td></tr></table>',
        200.0,
        100.0,
    )
    assert html_tbl is not None and html_tbl["rows"] == 2 and html_tbl["columns"] == 2
    assert html_tbl["cells"][0]["rowspan"] == 2 and html_tbl["cells"][2]["text"] == "93.1"

    md_tbl = image_tables._parse_vlm_table_cells(
        "| Model | Cell |\n| --- | --- |\n| LightOnOCR | 93.1% |", 200.0, 100.0
    )
    assert md_tbl is not None and md_tbl["rows"] == 2 and md_tbl["columns"] == 2
    assert md_tbl["cells"][3]["text"] == "93.1%"

    # Integrated analyze(..., ocr_backend="vlm") with mocked VLM crop call
    pytest.importorskip("PIL")
    with (
        patch.object(image_tables, "_predict", return_value=fake_det),
        patch.object(image_tables, "_ocr_table_crop_with_vlm", return_value=html_tbl),
    ):
        rep = image_tables.analyze(
            img_path,
            tmp_path / "models",
            ocr_lang="eng",
            ocr_backend="vlm",
            vlm_base_url="http://127.0.0.1:18000/v1",
            vlm_model="lightonai/LightOnOCR-2-1B",
        )
    assert len(rep["tables"]) == 1
    assert rep["tables"][0]["text_source"] == "vlm:LightOnOCR-2-1B"
    assert any(c["text"] == "93.1" for c in rep["tables"][0]["cells"])

    # Graceful fallback when vlm_base_url is omitted
    def fake_predict(_img, _root, kind):
        return fake_det if kind == "detector" else fake_struct

    with (
        patch.object(image_tables, "_predict", side_effect=fake_predict),
        patch.object(image_tables, "_ocr", return_value=[(40.0, 25.0, "LocalFallback")]),
    ):
        fb = image_tables.analyze(
            img_path, tmp_path / "models", ocr_lang="eng", ocr_backend="vlm"
        )
    assert any("requires ocr_vlm_base_url" in w for w in fb["warnings"])
    assert fb["tables"][0]["text_source"].startswith("tesseract")
