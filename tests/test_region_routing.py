import fitz
import pytest

from benchmarks.independent_images import score
from benchmarks.independent_pages import check, failure_kind
from parsing_agent import image_tables, region_routing
from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource
from parsing_agent.parsers import FastPdfParserAdapter


def test_order_diagnostics_respect_matching():
    test = {"type": "order", "before": "One", "after": "Two", "case_sensitive": False}
    for text, reason in [
        ("", "empty_output"),
        ("x", "neither_phrase"),
        ("one", "one_phrase"),
        ("TWO ONE", "both_present_wrong_order"),
    ]:
        assert check(text, test) is False
        assert failure_kind(text, test) == reason
    assert check("one two", test)
    assert check("one two", {**test, "first_n": 1}) is None


def test_missing_text_vs_relation():
    def table(*words):
        return {
            "cells": [
                {"column": 0, "row": i, "colspan": 1, "rowspan": 1, "text": t}
                for i, t in enumerate(words)
            ]
        }

    result = score(
        {"tables": [table("A", "B", "C"), table("D")], "warnings": []},
        [
            {"cell": t, "up": u}
            for t, u in [("B", "A"), ("C", "A"), ("D", "A"), ("A", "Z"), ("Z", "A")]
        ],
    )
    assert (result["checks"], result["cell"], result["linked"]) == (5, 4, 1)
    assert (
        result["failed_relation_or_occurrence"]
        == result["failed_different_tables"]
        == 1
    )
    assert result["failed_target_missing"] == result["failed_related_text_missing"] == 1


def mixed(path):
    with fitz.open() as doc:
        page = doc.new_page(width=400, height=500)
        page.insert_text((20, 30), "Native heading")
        pix = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 300, 100), False)
        pix.clear_with(255)
        for y in (80, 200, 320):
            page.insert_image(fitz.Rect(20, y, 320, y + 100), pixmap=pix)
        page.insert_text((30, 120), "Existing overlay")
        doc.save(path)
    return DocumentSource(path, "application/pdf", path.stat().st_size, path.stem)


def test_region_ocr_budget_preservation_and_ir(tmp_path, monkeypatch):
    doc = mixed(tmp_path / "test.pdf")
    calls = []

    def run(path, page, box, config):
        calls.append(box.y0)
        return {
            "text": "Recovered phrase",
            "mean_confidence": 0.96,
            "low_confidence_word_ratio": 0,
        }, 3

    monkeypatch.setattr(region_routing, "read_crop", run)
    parser = FastPdfParserAdapter()
    assert "Recovered" not in parser.parse(doc, WorkflowConfig())[0].content
    result = parser.parse(doc, WorkflowConfig(region_ocr=True, region_ocr_limit=1))[0]
    assert calls == [200]
    assert result.content.count("Existing overlay") == 1
    assert result.content.count("Recovered phrase") == 1
    assert [e["status"] for e in result.metadata["region_routes"]] == [
        "skipped",
        "accepted",
        "budget_exhausted",
    ]
    assert any(
        e["bbox"] == [20, 200, 320, 300] and e["text"] == "Recovered phrase"
        for e in result.metadata["ir_elements"]
    )


def test_reject_low_confidence_and_fail_open(tmp_path, monkeypatch):
    doc = mixed(tmp_path / "test.pdf")

    def run(path, page, box, config):
        if box.y0 == 200:
            raise OSError()
        return {
            "text": "unsafe",
            "mean_confidence": 0.2,
            "low_confidence_word_ratio": 0.8,
        }, 6

    monkeypatch.setattr(region_routing, "read_crop", run)
    result = FastPdfParserAdapter().parse(doc, WorkflowConfig(region_ocr=True))[0]
    assert "unsafe" not in result.content
    assert [e["status"] for e in result.metadata["region_routes"]] == [
        "skipped",
        "error",
        "rejected",
    ]


def test_two_tables_on_same_page_choose_different_backends(tmp_path, monkeypatch):
    pytest.importorskip("PIL")
    from parsing_agent import english_cells

    path = tmp_path / "test.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=400, height=500)
        page.insert_text((30, 65), "Native")
        page.insert_text((210, 101), "Caption")
        doc.save(path)

    def predict(image, root, stage):
        if stage == "detector":
            return [
                ("table", 0.99, [30, 90, 480, 300]),
                ("table", 0.99, [600, 310, 1050, 530]),
            ]
        return [("table row", 1, [0, y, 450, y + 110]) for y in (0, 110)] + [
            ("table column", 1, [x, 0, x + 225, 220]) for x in (0, 225)
        ]

    model = tmp_path / "languages/english/rec.onnx"
    model.parent.mkdir(parents=True)
    model.touch()
    monkeypatch.setattr(image_tables, "_predict", predict)
    monkeypatch.setattr(
        image_tables, "refine", lambda crop, p: (p, {"rows": True, "columns": True})
    )
    monkeypatch.setattr(image_tables, "_ocr", lambda *args: [(40, 40, "Image")])
    monkeypatch.setattr(english_cells, "enrich", lambda *args: None)
    a, b = image_tables.analyze(path, tmp_path, ocr_lang="eng")["tables"]
    assert [t["route"]["backend"] for t in (a, b)] == ["pdf", "english_cells"]
    assert [t["cells"][0]["text"] for t in (a, b)] == ["Native", "Image"]


def test_workflow_region_reaches_markdown_and_ir(tmp_path, monkeypatch):
    from parsing_agent.workflow import WorkflowRunner

    path = tmp_path / "report.pdf"
    mixed(path)

    def run(*args):
        return {
            "text": "Approved volume 128 units",
            "mean_confidence": 0.96,
            "low_confidence_word_ratio": 0,
        }, 3

    monkeypatch.setattr(region_routing, "read_crop", run)
    config = WorkflowConfig(
        region_ocr=True,
        region_ocr_limit=1,
        parser_names=["fast-pdf"],
        emit_document_ir=True,
        langsmith_tracing=False,
        judge_api_key=None,
        layout_first_image_captioning_enabled=False,
    )
    result, artifacts = WorkflowRunner(config).run(path, tmp_path / "out")
    assert result.best_candidate.content.count("Approved volume 128 units") == 1
    assert "Approved volume 128 units" in artifacts["document_ir"].read_text()
    assert result.report["region_routes"][1]["status"] == "accepted"


def test_caption_outside_raster(tmp_path):
    from benchmarks.independent_images import captioned_pdf

    png = tmp_path / "test.png"
    pix = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 400, 160), False)
    pix.clear_with(255)
    pix.save(str(png))
    with fitz.open(captioned_pdf(png)) as doc:
        page = doc[0]
        image = fitz.Rect(page.get_image_info()[0]["bbox"])
        words = page.get_text("words")
        assert words and all(w[3] < image.y0 for w in words)
