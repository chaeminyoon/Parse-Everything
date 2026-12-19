from types import SimpleNamespace

import fitz
import pytest

from parsing_agent.config import WorkflowConfig
from parsing_agent.numeric_cells import binding_metrics
from parsing_agent.page_reparse import vision_retry
from parsing_agent.panel_layout import recover_panel, split_unit
from parsing_agent.pdf_context import CachedPageLine, PdfDocumentContext
from benchmarks.fit_panel import fit
from benchmarks.korean_gold import score


def line(x, y, text):
    return CachedPageLine((x, y, x + 40, y + 10), text, 10, False)


def test_late_reference():
    table = SimpleNamespace(normalized_grid=[["site", "rate"], ["A", "12"]])
    ctx = PdfDocumentContext(
        None,
        50,
        [],
        [],
        {},
        [],
        _scanned_ruled_pages=set(range(1, 51)),
        _ruled_tables_by_page={49: [table]},
    )
    assert ctx.get_reference_grids() == [table.normalized_grid]
    assert ctx.get_reference_grids(max_pages=40) == []


def test_binding_keeps_sign_units_and_abstentions():
    ref = [
        ["항목", "값"],
        ["a", "3조원"],
        ["b", "-1%"],
        ["c", "2㎢"],
        ["d", "7"],
        ["d", "8"],
    ]
    actual = [ref[0], ["a", "3억원"], ["b", "-1%"]]
    m = binding_metrics([ref], [actual])
    assert (m["correct"], m["mismatched"], m["missing"], m["ambiguous"]) == (1, 1, 1, 2)


def test_panel_learning_and_abstention():
    lines = [
        line(0, 0, "누적금액"),
        line(60, 0, "‘22 4억원"),
        line(120, 0, "‘23 6억원"),
        line(0, 30, "총면적"),
        line(60, 33, "‘22 2㎢"),
        line(120, 30, "‘23 7㎢"),
    ]
    blocks = [SimpleNamespace(lines=lines)]
    assert not recover_panel(blocks, 1, 2)
    assert (
        fit([(blocks, {("총면적", "‘22"): "2㎢"})])["PARSING_AGENT_PANEL_TOLERANCE"]
        == 3
    )
    assert recover_panel(blocks, 1, 3)[0]["rows"][-1] == ["총면적", "2㎢", "7㎢"]
    lines.pop()
    assert recover_panel(blocks, 1) is None


def test_split_unit_needs_evidence():
    rows = [["구분", "2024", "2025", "(단위 백만 2026(e)"]]
    assert split_unit(rows, [], [0, 10, 180, 100]) is None
    result = split_unit(
        rows, [SimpleNamespace(lines=[line(80, 0, "(단위: 백만)")])], [0, 10, 180, 100]
    )
    assert result[1][0][-1] == "2026(e)"


def test_wrong_header_does_not_score():
    text = "<!-- page 11 -->\n| 구분 | 변경 | 기정 |\n| --- | --- | --- |\n| 총면적 | 3,315,607.8 | 3,327,015.8 |"
    assert score(text, ("38158-3", 11))["cells"] == [0, 3]


@pytest.mark.parametrize(
    "text,expected",
    [("금액 12", "금액 12"), ("금액 21", None), ("<!-- page 12 -->", None)],
)
def test_vision_guard(monkeypatch, tmp_path, text, expected):
    path = tmp_path / "crop.pdf"
    with fitz.open() as doc:
        doc.new_page()
        doc.save(path)

    def fake(**kwargs):
        assert kwargs["input_path"].read_bytes().startswith(b"\x89PNG")
        return SimpleNamespace(
            applied=True, text=text, metadata={"ocr_mean_confidence": 0.95}
        )

    monkeypatch.setattr("parsing_agent.ocr.run_vlm_ocr", fake)
    cfg = WorkflowConfig(judge_api_key=None, ocr_vlm_base_url="http://localhost")
    assert vision_retry(path, 1, cfg, "금액 12") is None
    cfg.vision_page_retry = True
    assert vision_retry(path, 1, cfg, "금액 12") == expected


def test_fusion_must_not_overwrite_another_page(monkeypatch, tmp_path):
    from parsing_agent import fusion, pdf_context

    ref = [["label", "value"], ["a", "100"]]
    ctx = SimpleNamespace(
        get_ruled_tables=lambda **kw: [
            SimpleNamespace(normalized_grid=ref, page_number=55)
        ]
    )
    monkeypatch.setattr(pdf_context, "cached_pdf_context", lambda path: ctx)
    monkeypatch.setattr(fusion, "extract_reference_grids", lambda path: [ref])
    table = "| label | value |\n|---|---|\n| a | 100 |"
    current = "<!-- page 55 -->\nmissing\n<!-- page 68 -->\n" + table.replace(
        "100", "900"
    )
    alternate = "<!-- page 55 -->\n" + table
    result = fusion.fuse_tables_from_alternate(
        SimpleNamespace(path=tmp_path / "x.pdf"),
        current,
        current_parser="fast-pdf",
        alternate_content=alternate,
    )
    first, second = result.split("<!-- page 68 -->")
    assert table in first
    assert second == current.split("<!-- page 68 -->")[1]
