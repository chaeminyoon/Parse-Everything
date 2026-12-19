import json

import fitz
import pytest

from parsing_agent import image_tables as engine
from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner


def tracks():
    return [("table column", 0.96, [i, 0, i + 20, 80]) for i in range(0, 60, 20)] + [
        ("table row", 0.95, [0, i, 60, i + 20]) for i in range(0, 80, 20)
    ]


def test_merged_cells_own_each_token_once():
    items = tracks() + [
        ("table column", 0.5, [0, 0, 19, 80]),
        ("table column header", 0.95, [0, 0, 60, 20]),
        ("table spanning cell", 0.96, [0, 0, 40, 20]),
        ("table spanning cell", 0.92, [40, 0, 60, 40]),
        ("table spanning cell", 0.51, [0, 0, 60, 40]),
    ]
    table = engine.grid(
        items, [(10, 10, "A"), (30, 10, "<B>"), (50, 30, "C"), (90, 12, "outside")]
    )
    assert (table["rows"], table["columns"]) == (4, 3)
    assert len(table["cells"]) == 10
    assert sum(c["rowspan"] * c["colspan"] for c in table["cells"]) == 12
    rendered = engine.as_html(table)
    assert '<th colspan="2">A &lt;B&gt;</th>' in rendered
    assert '<th rowspan="2">C</th>' in rendered
    assert "outside" not in rendered
    assert engine.grid(items[:3]) is None


def test_unit_requires_empty_column():
    words = [
        (10, 10, "Interval"),
        (30, 10, "(d)"),
        (50, 10, "Name"),
        (30, 30, "1"),
        (30, 50, "2"),
        (30, 70, "3"),
    ]
    t = engine.grid(tracks(), words)
    engine._join_unit_header(t)
    assert t["columns"] == 2 and t["cells"][0]["text"] == "Interval (d)"
    t = engine.grid(tracks(), [*words, (10, 50, "preserve")])
    engine._join_unit_header(t)
    assert t["columns"] == 3


def test_pixels_and_broken_header():
    np = pytest.importorskip("numpy")
    image = pytest.importorskip("PIL.Image")
    pixels = np.full((81, 61), 255, dtype=np.uint8)
    pixels[::20, :] = 0
    pixels[:, ::20] = 0
    pixels[1:20, 20] = 255
    items, flags = engine.refine(image.fromarray(pixels), tracks())
    assert all(flags.values())
    table = engine.grid(items)
    assert table["cells"][0]["colspan"] == 2
    assert len(table["cells"]) == 11


@pytest.mark.parametrize("fails", [False, True])
def test_workflow_keeps_image_predictions_separate(tmp_path, monkeypatch, fails):
    pdf = tmp_path / "sample.pdf"
    with fitz.open() as doc:
        doc.new_page().insert_text((72, 72), "Keep original text in the document.")
        doc.save(pdf)

    def analyze(*args, **kwargs):
        if fails:
            raise ImportError("optional backend")
        return {
            "tables": [{"text": "unverified"}],
            "warnings": [],
            "review_required": True,
        }

    monkeypatch.setattr(engine, "analyze", analyze)
    cfg = WorkflowConfig(
        image_table_models="local",
        emit_document_ir=True,
        ocr_enabled=False,
        judge_api_key=None,
        layout_first_image_captioning_enabled=False,
        langsmith_tracing=False,
        judge_feedback_log_path=str(tmp_path / "events"),
    )
    result, paths = WorkflowRunner(cfg).run(pdf, tmp_path / "out")
    assert "unverified" not in result.best_candidate.content
    assert "Keep original" in result.best_candidate.content
    ir = json.loads(paths["document_ir"].read_text())
    if fails:
        assert result.report["image_tables"]["status"] == "error"
        assert "image_tables" not in paths and "image_tables" not in ir
    else:
        assert (
            ir["image_tables"]
            == json.loads(paths["image_tables"].read_text())
            == analyze()
        )
