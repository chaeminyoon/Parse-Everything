from benchmarks.port_rows import score
from parsing_agent.fast_vector_tables import aligned_lines
from parsing_agent.numeric_cells import page_binding_metrics, quantity
from parsing_agent.parsers import _flatten_merged_table_rows


def test_synchronized_rows():
    buckets = [
        [(0, 0, a), (10, 0, b)] for a, b in [("어촌", "해운"), ("12", "△5"), ("0", "4")]
    ]
    lines = aligned_lines(buckets)
    assert _flatten_merged_table_rows([["사업", "금액", "건수"], lines], [], 2, 3)[
        1:
    ] == [["어촌", "12", "0"], ["해운", "△5", "4"]]
    buckets[-1][-1] = (14, 0, "4")
    assert aligned_lines(buckets) is None
    assert aligned_lines(buckets[:-1]) is None
    assert quantity("△1,025원") == quantity("-1025원") != quantity("1025원")


def test_nested_headers_with_years():
    rows = [
        ["지역", "생산", None, None, None],
        [None, "어류", None, "기타", None],
        [None, "2024", "2025", "2024", "2025"],
        ["부산", "2", "3", "4", "5"],
    ]
    cells = [(c, r, c + 1, r + 1) for r in range(4) for c in range(5)]
    cells[1:5] = [(1, 0, 5, 1)] * 4
    cells[6:10] = [(1, 1, 3, 2)] * 2 + [(3, 1, 5, 2)] * 2
    flat = _flatten_merged_table_rows(rows, cells, 4, 5)
    assert flat == [
        [
            "지역",
            "생산 / 어류 / 2024",
            "생산 / 어류 / 2025",
            "생산 / 기타 / 2024",
            "생산 / 기타 / 2025",
        ],
        rows[-1],
    ]
    rows[2][0] = "서울"
    assert _flatten_merged_table_rows(rows, cells, 4, 5)[1] == rows[2]


def test_repeated_tables_are_scoped_to_physical_page():
    grids = [[["항", "액"], ["부산", v]] for v in ("2", "3")]
    text = "".join(
        f"<!-- page {i} -->\n\n| 항 | 액 |\n| --- | --- |\n| 부산 | {v} |\n\n"
        for i, v in enumerate(("2", "3"), 1)
    )
    assert page_binding_metrics(grids, [1, 2], text)["correct"] == 2
    assert page_binding_metrics(grids, [2, 1], text)["mismatched"] == 2
    assert page_binding_metrics(grids, [1, 3], text)["missing"] == 1
    assert page_binding_metrics(grids, [1, 1], text)["ambiguous"] == 2
    assert page_binding_metrics(grids, [1, 2], "") is None
    assert score(text, 2, [("부산", "3"), ("부산", "3")]) == (1, 2, 1, 2)


def test_recorded_vision_crops():
    import json
    from pathlib import Path

    from benchmarks.budget_rows import evaluate

    outputs = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "benchmarks/results/budget_vision.json"
        ).read_text(encoding="utf-8")
    )
    assert evaluate(outputs["ocr"]) == (20, 4)
    assert evaluate(outputs["vlm"]) == (16, 0)
