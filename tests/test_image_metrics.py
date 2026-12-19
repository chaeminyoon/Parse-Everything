from benchmarks.independent_pages import check, source
from benchmarks.korean_images import score


def test_missing_table_keeps_denominator():
    assert score({"tables": []}, [2, 2], [(1, 1, "x", "y", "3")]) == {
        "shape": 0,
        "targets": 1,
        "anywhere": 0,
        "position": 0,
        "linked": 0,
    }


def test_period_mismatch():
    cells = [
        {"row": 0, "column": 1, "colspan": 2, "text": "wrong"},
        {"row": 1, "column": 0, "text": "name"},
        {"row": 1, "column": 2, "text": "3"},
    ]
    counts = score(
        {"tables": [{"rows": 2, "columns": 3, "cells": cells}]},
        [2, 3],
        [(1, 2, "name", "period", "3")],
    )
    assert counts["position"] == 1 and counts["linked"] == 0


def test_checks():
    assert not check("", {"type": "absent", "text": "x"})
    assert check("abc", {"type": "absent", "text": "x"})
    assert check("abc", {"type": "absent", "text": "x", "first_n": 2}) is None
    assert check("A\nB", {"type": "present", "text": "a b", "case_sensitive": False})
    assert not check("B A", {"type": "order", "before": "A", "after": "B"})
    assert source("a_pg2.pdf", [{}]) == source("a_pg3.pdf", [{}])


def test_image_neighbor_must_be_adjacent():
    from benchmarks.independent_images import score as diagnostic

    cells = [
        {"row": 0, "column": 0, "rowspan": 1, "colspan": 2, "text": "title"},
        {"row": 1, "column": 1, "rowspan": 1, "colspan": 1, "text": "mid"},
        {"row": 2, "column": 1, "rowspan": 1, "colspan": 1, "text": "42"},
    ]
    report = {"tables": [{"cells": cells}], "warnings": []}
    result = diagnostic(
        report,
        [
            {"cell": "42", "up": "title"},
            {"cell": "42", "top_heading": "title", "up": "mid"},
        ],
    )
    assert result["cell"] == 2 and result["linked"] == 1
