from pathlib import Path
import shutil

import fitz
import pytest

from parsing_agent.config import WorkflowConfig
from parsing_agent.ingestion import build_document_source
from parsing_agent.ocr import (
    OcrResult,
    extract_text_from_surya_result,
    parse_tesseract_tsv,
    run_ocr,
    should_run_ocr,
)
from parsing_agent.workflow import WorkflowRunner


def test_should_run_ocr_for_pdf_with_too_little_text(tmp_path: Path) -> None:
    pdf_path = tmp_path / "scan.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")

    config = WorkflowConfig(ocr_enabled=True, ocr_min_text_characters=50)

    assert should_run_ocr(
        media_type="application/pdf",
        path=pdf_path,
        extracted_text="",
        config=config,
    )


def test_should_not_run_ocr_when_disabled(tmp_path: Path) -> None:
    pdf_path = tmp_path / "scan.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")

    config = WorkflowConfig(ocr_enabled=False, ocr_min_text_characters=50)

    assert not should_run_ocr(
        media_type="application/pdf",
        path=pdf_path,
        extracted_text="",
        config=config,
    )


def test_should_run_ocr_for_image_inputs(tmp_path: Path) -> None:
    config = WorkflowConfig(ocr_enabled=True, ocr_min_text_characters=50)

    for file_name, media_type in [
        ("scan.png", "image/png"),
        ("photo.jpg", "image/jpeg"),
        ("page.jpeg", "image/jpeg"),
        ("fax.tiff", "image/tiff"),
    ]:
        image_path = tmp_path / file_name
        image_path.write_bytes(b"\x89PNG-fake")

        assert should_run_ocr(
            media_type=media_type,
            path=image_path,
            extracted_text=None,
            config=config,
        ), file_name


def test_should_not_run_ocr_for_image_when_disabled(tmp_path: Path) -> None:
    image_path = tmp_path / "scan.png"
    image_path.write_bytes(b"\x89PNG-fake")

    config = WorkflowConfig(ocr_enabled=False)

    assert not should_run_ocr(
        media_type="image/png",
        path=image_path,
        extracted_text=None,
        config=config,
    )


def test_build_document_source_applies_ocr_for_image(tmp_path: Path, monkeypatch) -> None:
    image_path = tmp_path / "scan.png"
    image_path.write_bytes(b"\x89PNG-fake")
    ocr_dir = tmp_path / "ocr"

    monkeypatch.setattr(
        "parsing_agent.ingestion.run_ocr",
        lambda **kwargs: OcrResult(
            applied=True,
            provider="surya",
            text="이미지에서 추출된 본문",
            metadata={"applied": True, "provider": "surya", "ocr_block_count": 4},
            artifacts={"ocr_text": ocr_dir / "ocr_text.md"},
        ),
    )

    source = build_document_source(
        image_path,
        run_id="image-ocr-test",
        config=WorkflowConfig(ocr_enabled=True),
        artifact_dir=ocr_dir,
    )

    assert source.extracted_text == "이미지에서 추출된 본문"
    assert source.ocr_metadata["applied"] is True
    assert source.page_count is None


def test_extract_text_from_surya_result_handles_html_blocks() -> None:
    result = {
        "pages": [
            {
                "text_lines": [
                    {"html": "<h1>제1장 요약문</h1>"},
                    {"html": "<table><tr><th>항목</th><th>값</th></tr><tr><td>대기질</td><td>양호</td></tr></table>"},
                ]
            }
        ]
    }

    text = extract_text_from_surya_result(result)

    assert "<!-- page 1 -->" in text
    assert "제1장 요약문" in text
    assert "대기질" in text
    assert "| 항목 | 값 |" in text
    assert "| --- | --- |" in text
    assert "| 대기질 | 양호 |" in text


def test_build_document_source_applies_ocr_when_pdf_text_is_empty(tmp_path: Path, monkeypatch) -> None:
    pdf_path = tmp_path / "scan.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    ocr_dir = tmp_path / "ocr"

    monkeypatch.setattr(
        "parsing_agent.ingestion.extract_source_text",
        lambda path, media_type: ("", 3),
    )
    monkeypatch.setattr(
        "parsing_agent.ingestion.run_ocr",
        lambda **kwargs: OcrResult(
            applied=True,
            provider="surya",
            text="OCR body",
            metadata={
                "applied": True,
                "provider": "surya",
                "ocr_page_count": 3,
                "ocr_block_count": 12,
            },
            artifacts={"ocr_text": ocr_dir / "ocr_text.md"},
        ),
    )

    source = build_document_source(
        pdf_path,
        run_id="ocr-test",
        config=WorkflowConfig(ocr_enabled=True, ocr_min_text_characters=50),
        artifact_dir=ocr_dir,
    )

    assert source.extracted_text == "OCR body"
    assert source.ocr_metadata["applied"] is True
    assert source.ocr_metadata["provider"] == "surya"
    assert source.ocr_metadata["ocr_block_count"] == 12
    assert source.ocr_artifacts["ocr_text"].endswith("ocr_text.md")


def test_parse_tesseract_tsv_computes_confidence_and_layout() -> None:
    tsv = "\n".join(
        [
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
            "5\t1\t1\t1\t1\t1\t10\t10\t80\t20\t95.0\tPrescription",
            "5\t1\t1\t1\t1\t2\t100\t10\t50\t20\t92.0\tForm",
            "5\t1\t2\t1\t1\t1\t10\t50\t90\t20\t45.0\tAmoxicillin",
            "5\t1\t2\t1\t1\t2\t110\t50\t50\t20\t88.0\t500mg",
        ]
    )
    parsed = parse_tesseract_tsv(tsv)
    assert parsed["text"] == "Prescription Form\n\nAmoxicillin 500mg"
    assert parsed["word_count"] == 4
    assert parsed["block_count"] == 2
    assert parsed["mean_confidence"] == pytest.approx(0.80, abs=0.01)
    assert parsed["low_confidence_word_ratio"] == pytest.approx(0.25, abs=0.01)


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract binary not installed")
def test_tesseract_ocr_auto_rotates_and_auto_accepts_clean_prescription(tmp_path: Path) -> None:
    # Render a crisp printed prescription PNG rotated 270 deg (sideways photo)
    doc = fitz.open()
    page = doc.new_page(width=560, height=400)
    lines = [
        "MEDICAL PRESCRIPTION",
        "Clinic: Seoul Central Hospital",
        "Date: 2026-05-12",
        "Patient: Hong Gil Dong",
        "Medication: Amoxicillin 500mg",
        "Dosage: Take 1 capsule 3 times daily for 7 days",
        "Refills: 0",
    ]
    y = 55
    for line in lines:
        page.insert_text((40, y), line, fontsize=18)
        y += 42
    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2).prerotate(270), alpha=False)
    img_path = tmp_path / "rotated_rx.png"
    pix.save(str(img_path))
    doc.close()

    config = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="auto",
        ocr_languages="eng",
        ocr_auto_rotate=True,
        judge_api_key=None,
    )
    runner = WorkflowRunner(config=config)
    result, _ = runner.run(img_path, output_dir=tmp_path / "out")

    assert result.source.ocr_metadata["applied"] is True
    assert result.source.ocr_metadata["ocr_rotation_degrees"] == 90
    assert result.source.ocr_metadata["ocr_mean_confidence"] >= 0.85
    assert "Amoxicillin" in result.best_candidate.content
    assert "500mg" in result.best_candidate.content

    hitl = result.report["human_review_decision"]
    assert hitl["decision"] == "auto_accept"
    assert hitl["auto_processable"] is True


def test_low_ocr_confidence_triggers_high_priority_human_review(tmp_path: Path, monkeypatch) -> None:
    img_path = tmp_path / "handwritten_rx.jpg"
    img_path.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

    monkeypatch.setattr(
        "parsing_agent.ingestion.run_ocr",
        lambda **kwargs: OcrResult(
            applied=True,
            provider="tesseract",
            text="Garbled Rx text 10/04/07 G. Azopt ???",
            metadata={
                "applied": True,
                "provider": "tesseract",
                "ocr_word_count": 8,
                "ocr_block_count": 1,
                "ocr_mean_confidence": 0.58,
                "ocr_low_confidence_word_ratio": 0.45,
            },
        ),
    )

    runner = WorkflowRunner(config=WorkflowConfig(ocr_enabled=True, judge_api_key=None))
    result, _ = runner.run(img_path, output_dir=tmp_path / "out")

    hitl = result.report["human_review_decision"]
    assert hitl["decision"] == "human_review"
    assert hitl["auto_processable"] is False
    assert hitl["review_priority"] == "high"
    assert "low_ocr_confidence" in hitl["review_reasons"]
    assert hitl["confidence"] <= 0.58


def test_auto_ocr_escalates_to_vlm_when_local_confidence_is_low(tmp_path: Path, monkeypatch) -> None:
    # Create a tiny valid PNG so _render_image_variant works cleanly
    doc = fitz.open()
    page = doc.new_page(width=200, height=100)
    page.insert_text((20, 50), "Rx", fontsize=16)
    img_path = tmp_path / "rx.png"
    page.get_pixmap(alpha=False).save(str(img_path))
    doc.close()

    monkeypatch.setattr("parsing_agent.ocr._is_ocrmac_available", lambda: False)
    monkeypatch.setattr("parsing_agent.ocr.shutil.which", lambda cmd: "/usr/bin/tesseract" if "tesseract" in cmd else None)
    monkeypatch.setattr(
        "parsing_agent.ocr.run_tesseract_ocr",
        lambda **kwargs: OcrResult(
            applied=True,
            provider="tesseract",
            text="noisy local text",
            metadata={
                "applied": True,
                "provider": "tesseract",
                "ocr_mean_confidence": 0.52,
                "ocr_low_confidence_word_ratio": 0.50,
                "ocr_rotation_degrees": 90,
                "ocr_word_count": 10,
            },
        ),
    )
    monkeypatch.setattr(
        "parsing_agent.ocr._post_vlm_response",
        lambda **kwargs: {
            "output_text": '{"markdown": "Rx: Azopt 8hly\\nCombigan 12hly", "confidence": 0.91, "illegible_count": 0, "notes": []}'
        },
    )

    config = WorkflowConfig(
        ocr_enabled=True,
        ocr_provider="auto",
        ocr_vlm_escalation_enabled=True,
        judge_api_key="sk-test-key",
    )
    res = run_ocr(input_path=img_path, output_dir=tmp_path / "ocr_out", config=config)

    assert res.applied is True
    assert res.provider == "vlm"
    assert res.metadata["escalated_from"] == "tesseract"
    assert res.metadata["ocr_mean_confidence"] == pytest.approx(0.91)
    assert "Azopt 8hly" in (res.text or "")


def test_vlm_illegible_span_still_routes_to_human_review(tmp_path: Path, monkeypatch) -> None:
    img_path = tmp_path / "rx_partial.jpg"
    img_path.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

    monkeypatch.setattr(
        "parsing_agent.ingestion.run_ocr",
        lambda **kwargs: OcrResult(
            applied=True,
            provider="vlm",
            text="Patient: Jane Doe\nMedication: [illegible] 500mg daily",
            metadata={
                "applied": True,
                "provider": "vlm",
                "ocr_word_count": 7,
                "ocr_block_count": 1,
                "ocr_mean_confidence": 0.86,
                "ocr_low_confidence_word_ratio": 0.14,
                "ocr_illegible_count": 1,
            },
        ),
    )

    runner = WorkflowRunner(config=WorkflowConfig(ocr_enabled=True, judge_api_key=None))
    result, _ = runner.run(img_path, output_dir=tmp_path / "out")

    hitl = result.report["human_review_decision"]
    assert hitl["decision"] == "human_review"
    assert hitl["review_priority"] == "high"
    assert "low_ocr_confidence" in hitl["review_reasons"]


def test_oversized_scanned_pdf(tmp_path, monkeypatch):
    from parsing_agent import ocr

    source = tmp_path / "oversized.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=1200, height=1800)
        pix = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 40, 60), False)
        pix.clear_with(255)
        page.insert_image(page.rect, pixmap=pix)
        scale, mode = ocr._scan_render_settings(page)
        assert scale == 1 and mode == 3
        pdf.save(source)
        page.insert_text((50, 100), "A searchable caption")
        assert ocr._scan_render_settings(page) == (200 / 72, 6)
        assert ocr._scan_render_settings(pdf.new_page()) == (200 / 72, 6)
    attempts = []

    def fake(path, *, page_segmentation=6, timeout_seconds, **kwargs):
        attempts.append((page_segmentation, timeout_seconds))
        assert fitz.Pixmap(str(path)).height == 1800
        if page_segmentation == 3:
            return ocr.parse_tesseract_tsv("")
        return ocr.parse_tesseract_tsv(
            "level\tblock_num\tpar_num\tline_num\tconf\ttext\n5\t1\t1\t1\t96\tExample"
        )

    monkeypatch.setattr(ocr.shutil, "which", lambda _: "tesseract")
    monkeypatch.setattr(ocr, "_resolve_tesseract_languages", lambda *_: "eng")
    monkeypatch.setattr(ocr, "_run_tesseract_tsv", fake)
    result = ocr.run_tesseract_ocr(
        input_path=source,
        output_dir=tmp_path / "out",
        config=WorkflowConfig(ocr_fail_open=False, ocr_timeout_seconds=30),
    )
    assert result.applied and "Example" in result.text
    assert result.metadata["ocr_segmentation_modes"] == [6]
    assert [n for n, _ in attempts] == [3, 6]
    assert 0 < attempts[1][1] <= 30


def test_scan_retry_keeps_first_result_on_timeout(monkeypatch):
    from parsing_agent import ocr

    stats = {"text": "Sparse text", "word_count": 2, "mean_confidence": 0.8}

    def run(*args, **kwargs):
        if kwargs.get("page_segmentation") == 3:
            return stats
        raise ocr.subprocess.TimeoutExpired("tesseract", 1)

    monkeypatch.setattr(ocr, "_run_tesseract_tsv", run)
    assert ocr._read_scan(None, 3, "tesseract", "eng", 15) == (stats, 3)
