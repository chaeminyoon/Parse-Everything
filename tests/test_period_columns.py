from types import SimpleNamespace

import pytest

from parsing_agent.fusion import _region_score
from parsing_agent.period_columns import period_header, resolve_periods, section_paths
from parsing_agent.repair import _fill_merged_leading_cells, _has_merged_leading_gaps
from parsing_agent.table_metrics import calculate_table_cell_similarity


def fixture():
    header = ["과 목", "제 56 (당) 기", "", "제 55 (전) 기", ""]
    rows = [
        header,
        ["매출액", "", "3,200", "", "2,000"],
        ["금융비용", "(150)", "", "-", ""],
        ["이익", "", "3,050", "", "2,000"],
    ]
    cells = [(0, 0, 1, 1)] + [(1, 0, 3, 1)] * 2 + [(3, 0, 5, 1)] * 2
    cells.extend((i, r, i + 1, r + 1) for r in range(1, 4) for i in range(5))
    table = SimpleNamespace(rows=rows, col_count=5, cells=cells)
    flat = [
        [header[0], header[1], header[1], header[3], header[3]],
        *[r[:] for r in rows[1:]],
    ]
    return table, flat


def test_period_blank_including_embedded_header():
    text = """| 과 목 | 제56(당)기 | 제56(당)기 | 제55(전)기 | 제55(전)기 |
| --- | --- | --- | --- | --- |
| 판매비 | 81,582,674 | | 71,979,938 | |
| 영업이익 | | 32,725,961 | | 6,566,976 |"""
    for prefix in ("", "| 회사 | | | | 단위 |\n|---|---|---|---|---|\n"):
        assert not _has_merged_leading_gaps(prefix + text)
        assert _fill_merged_leading_cells(prefix + text) == prefix + text
    assert period_header(["과목", "주석", "제 24 기말", "제23기말"])
    assert not period_header(["구분", "건수", "금액"])


def test_period_projection_and_sign():
    t, flat = fixture()
    rows, links = resolve_periods(t, flat)
    assert [l["columns"] for l in links] == [[1, 2], [3, 4]]
    assert rows[2] == ["금융비용", "(150)", "-"]
    assert t.rows[0][2] == "" and len(flat[0]) == 5

    def metric():
        return calculate_table_cell_similarity(
            [t.rows], "", grids=[rows], period_model=True
        )

    assert metric() == 1 and _region_score(t.rows, rows, alternate=True) == 1
    rows[2][1] = "150"
    assert metric() < 1
    assert _region_score(t.rows, rows, alternate=True) == 0


@pytest.mark.parametrize(
    "reason", ["collision", "bbox", "unit", "missing", "changed", "low"]
)
def test_ambiguous_grid_is_untouched(reason, monkeypatch):
    t, flat = fixture()
    if reason == "collision":
        t.rows[1][1] = flat[1][1] = "1"
    if reason == "bbox":
        t.cells[2] = (2, 0, 3, 1)
    if reason == "unit":
        t.rows[2][1] = flat[2][1] = "건수"
    if reason == "missing":
        t.cells.pop()
    if reason == "changed":
        flat[2][1] = "150"
    if reason == "low":
        monkeypatch.setattr("parsing_agent.period_columns.score", lambda x: 0.8)
    assert resolve_periods(t, flat) == (flat, [])


def test_repeated_account_has_two_paths():
    rows = [["과목"], ["Ⅰ. 유동자산"], ["충당자산"], ["II. 비유동자산"], ["충당자산"]]
    assert [(p["row"], p["section"]) for p in section_paths(rows)] == [
        (2, "Ⅰ. 유동자산"),
        (4, "II. 비유동자산"),
    ]


def test_ir_preserves_negative_and_scopes_repeated_amounts():
    from parsing_agent.document_ir import _extract_header_numeric_pairs

    pairs = _extract_header_numeric_pairs(
        ["과목", "주석", "제24기", "제23기"],
        [
            ["I. 유동자산"],
            ["충당자산", "18", "(100)", "△10"],
            ["II. 비유동자산"],
            ["충당자산", "18", "200", "20"],
        ],
    )
    assert [(p["value"], p["section"]) for p in pairs] == [
        ("(100)", "I. 유동자산"),
        ("△10", "I. 유동자산"),
        ("200", "II. 비유동자산"),
        ("20", "II. 비유동자산"),
    ]


def test_layout_grid_agreement():
    from parsing_agent.period_columns import matching_grid

    t, _ = fixture()
    t.bbox = (1, 2, 3, 4)
    assert matching_grid([t], t.bbox, t.rows) is t
    assert matching_grid([t, t], t.bbox, t.rows) is None
    assert matching_grid([t], (1, 20, 3, 40), t.rows) is None
    different = [row[:] for row in t.rows]
    different[1][2] = "3210"
    assert matching_grid([t], t.bbox, different) is None
