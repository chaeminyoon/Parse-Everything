from dataclasses import replace

import fitz
import pytest

from parsing_agent.config import WorkflowConfig
from parsing_agent.ingestion import build_document_source
from parsing_agent.ocr import OcrResult, should_run_ocr
from parsing_agent.parsers import FastPdfParserAdapter
from parsing_agent.pdf_ocr import damaged, plan

CFG = WorkflowConfig(ocr_enabled=True, ocr_provider="vlm", judge_api_key=None)


def raster():
    with fitz.open() as doc:
        page = doc.new_page(width=180, height=60)
        page.insert_text((10, 40), "129", fontsize=29)
        return page.get_pixmap().tobytes()


def make(tmp_path, kinds):
    path = tmp_path / "fixture.pdf"
    with fitz.open() as doc:
        for kind in kinds:
            p = doc.new_page()
            if kind in "rm":
                p.insert_image(p.rect, stream=raster(), keep_proportion=False)
            if kind == "m":
                p.insert_text((100, 350), "Existing text layer")
            if kind == "h":
                p.insert_text((50, 70), "Title")
            if kind in "nt":
                p.insert_text((50, 80), "Existing native text. " * 4)
            if kind == "t":
                p.insert_image((50, 120, 500, 330), stream=raster())
                p.insert_text((50, 410), "Below")
            if kind == "c":
                for x in (40, 190, 340, 490):
                    p.draw_line((x, 100), (x, 280))
                for y in (100, 160, 220, 280):
                    p.draw_line((40, y), (490, y))
                for i, row in enumerate([["A", "B", "C"], ["One", "", "3"], ["Two", "4", ""]]):
                    for j, value in enumerate(row):
                        p.insert_text((50+j*150, 135+i*60), value)
                p.insert_image((195, 165, 330, 215), stream=raster())
        doc.save(path)
    return path


def result(value="129", confidence=0.98):
    return OcrResult(True, "vlm", value, {"ocr_mean_confidence": confidence, "ocr_word_count": 1})


def parse(src, cfg=CFG):
    return FastPdfParserAdapter().parse(src, cfg)[0].content


def test_mixed_pdf_once_in_place(monkeypatch, tmp_path):
    path = make(tmp_path, "nhr")
    calls = []

    def read(**kw):
        calls.append(kw["page_count"])
        return result("<!-- page 1 -->\nShipment total 129")

    monkeypatch.setattr("parsing_agent.ingestion.run_ocr", read)
    src = build_document_source(path, "mixed", CFG)
    assert calls == [1] and src.ocr_metadata["ocr_pages"] == [3]
    for text in (src.extracted_text, parse(src)):
        assert text.index("Existing") < text.index("Title") < text.index("Shipment")
        assert text.count("Shipment") == text.count("<!-- page 1 -->") == 1
        assert "<!-- page 3 -->" in text


def test_no_ocr_for_title_blank_or_existing_layer(tmp_path):
    path = make(tmp_path, "hbm")
    assert not should_run_ocr(media_type="application/pdf", path=path, extracted_text="Title", config=CFG)
    assert not plan(path, replace(CFG, ocr_enabled=False))


def test_partial_image_order_and_double_ocr(monkeypatch, tmp_path):
    path = make(tmp_path, "t")
    monkeypatch.setattr("parsing_agent.ingestion.run_ocr", lambda **kw: result())
    monkeypatch.setattr("parsing_agent.region_routing.read_crop", lambda *a: pytest.fail("second OCR"))
    src = build_document_source(path, "crop", CFG)
    for text in [src.extracted_text, parse(src, replace(CFG, region_ocr=True))]:
        assert text.index("Existing") < text.index("129") < text.index("Below")
        assert text.count("129") == 1


@pytest.mark.parametrize("confidence,expected", [(0.97, True), (0.3, False)])
def test_cell_requires_image_confidence_and_keeps_source_grid(monkeypatch, tmp_path, confidence, expected):
    path = make(tmp_path, "c")
    assert [t.cell for t in plan(path, CFG)] == [(1, 1, 1)]
    monkeypatch.setattr("parsing_agent.ingestion.run_ocr", lambda **kw: result(confidence=confidence))
    src = build_document_source(path, "cell", CFG)
    assert ("| One | 129 | 3 |" in parse(src)) is expected
    assert src.ocr_metadata["ocr_incomplete"] is not expected
    untouched = build_document_source(path, "raw", replace(CFG, ocr_enabled=False))
    assert "129" not in parse(untouched)


def test_failure_isolated_and_strict_mode(monkeypatch, tmp_path):
    path = make(tmp_path, "rnr")
    def read(**kw):
        if "page-1-" in kw["output_dir"].name:
            raise TimeoutError
        return result()

    monkeypatch.setattr("parsing_agent.ingestion.run_ocr", read)
    src = build_document_source(path, "partial", CFG)
    assert src.ocr_metadata["ocr_incomplete"] and src.ocr_metadata["ocr_pages"] == [3]
    assert "Existing" in parse(src) and "129" in parse(src)
    with pytest.raises(TimeoutError):
        build_document_source(path, "strict", replace(CFG, ocr_fail_open=False))


def test_damage():
    assert damaged("A\ufffd\ufffd") and damaged("\ue001\ue002\ue003")
    assert not damaged("대한민국 통계 연보 2026")


def test_late_scan_uses_target_budget_not_page_index(tmp_path, monkeypatch):
    path = make(tmp_path, "b"*40 + "r")
    monkeypatch.setattr("parsing_agent.ingestion.run_ocr", lambda **kw: result())
    src = build_document_source(path, "late", CFG)
    assert src.ocr_metadata["ocr_pages"] == [41]
    assert "<!-- page 41 -->" in parse(src)


def test_auto_does_not_forward_judge_key(tmp_path, monkeypatch):
    path = make(tmp_path, "t")
    def read(**kw):
        assert kw["config"].judge_api_key is None
        return result()
    monkeypatch.setattr("parsing_agent.ingestion.run_ocr", read)
    cfg = replace(CFG, ocr_provider="auto", judge_api_key="unused", ocr_fail_open=False)
    assert "129" in parse(build_document_source(path, "local", cfg))


def test_header_and_vector_outline_route(tmp_path):
    path = tmp_path / "shapes.pdf"
    with fitz.open() as pdf:
        p = pdf.new_page()
        p.insert_image(p.rect, stream=raster(), keep_proportion=False)
        p.insert_text((35, 40), "Header")
        p = pdf.new_page()
        for i in range(25):
            p.draw_circle((45 + 12*i, 110), 4, fill=(0, 0, 0))
        pdf.save(path)
    targets = plan(path, CFG)
    assert targets[0].box[1] > 40
    assert [t.reason for t in targets] == ["sparse_image", "outlines"]
