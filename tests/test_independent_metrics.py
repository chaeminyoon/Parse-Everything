"""Unit tests for benchmarks/independent_metrics.py."""

from __future__ import annotations

from math import isclose
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.independent_metrics import (
    compute_cer,
    compute_heading_tree_f1,
    compute_teds,
    compute_wer,
    markdown_to_plain_text,
)


def test_cer_and_wer_exact_match_and_whitespace_normalization() -> None:
    ref = "환경영향평가   보고서\n제1장   개요"
    hyp = "환경영향평가 보고서 제1장 개요"
    assert compute_cer(ref, hyp) == 0.0
    assert compute_wer(ref, hyp) == 0.0
    assert compute_cer("", "") == 0.0
    assert compute_wer("", "") == 0.0


def test_cer_and_wer_detect_substitutions_and_deletions() -> None:
    assert isclose(compute_cer("abcd", "abxd"), 0.25)
    assert isclose(compute_wer("one two three four", "one two four"), 0.25)
    assert compute_cer("", "abc") == 1.0
    assert compute_wer("", "word") == 1.0


def test_markdown_to_plain_text_strips_markup_without_dropping_content() -> None:
    md = "# Title\n\n- **Item**: value\n\n| Col1 | Col2 |\n| --- | --- |\n| 10 | 20 |"
    assert markdown_to_plain_text(md) == "Title Item: value Col1 Col2 10 20"


def test_teds_exact_match_and_zero_table_handling() -> None:
    html = "<table><thead><tr><th>Metric</th><th>Value</th></tr></thead><tbody><tr><td>BOD</td><td>2.4</td></tr></tbody></table>"
    md = "| Metric | Value |\n| --- | --- |\n| BOD | 2.4 |"
    assert compute_teds([html], md) == 1.0
    assert compute_teds([html], html) == 1.0
    assert compute_teds([], md) is None
    assert compute_teds([html], "No table here.") == 0.0


def test_teds_penalizes_missing_columns_and_rows() -> None:
    ref = (
        "<table>"
        "<tr><th>A</th><th>B</th><th>C</th></tr>"
        "<tr><td>1</td><td>2</td><td>3</td></tr>"
        "<tr><td>4</td><td>5</td><td>6</td></tr>"
        "</table>"
    )
    missing_col = "| A | B |\n| --- | --- |\n| 1 | 2 |\n| 4 | 5 |"
    missing_row = "| A | B | C |\n| --- | --- | --- |\n| 1 | 2 | 3 |"

    score_col = compute_teds([ref], missing_col)
    score_row = compute_teds([ref], missing_row)
    assert score_col is not None and 0.0 < score_col < 1.0
    assert score_row is not None and 0.0 < score_row < 1.0
    # Structure-only ignores text changes but still catches missing rows/cols.
    assert compute_teds([ref], "| X | Y | Z |\n| --- | --- | --- |\n| 9 | 8 | 7 |\n| 6 | 5 | 4 |", structure_only=True) == 1.0
    assert compute_teds([ref], missing_col, structure_only=True) < 1.0


def test_teds_multi_table_matching_and_split_penalty() -> None:
    t1 = "<table><tr><th>Item</th><th>Val</th></tr><tr><td>X</td><td>10</td></tr></table>"
    t2 = "<table><tr><th>Site</th><th>Temp</th></tr><tr><td>Seoul</td><td>21.5</td></tr></table>"
    md_both = "| Item | Val |\n| --- | --- |\n| X | 10 |\n\n| Site | Temp |\n| --- | --- |\n| Seoul | 21.5 |"
    md_one = "| Item | Val |\n| --- | --- |\n| X | 10 |"
    md_split = (
        "| Item | Val |\n| --- | --- |\n| X | 10 |\n\n"
        "| Item | Val |\n| --- | --- |\n| Extra | 99 |\n\n"
        "| Site | Temp |\n| --- | --- |\n| Seoul | 21.5 |"
    )

    assert compute_teds([t1, t2], md_both) == 1.0
    one_score = compute_teds([t1, t2], md_one)
    split_score = compute_teds([t1, t2], md_split)
    assert one_score is not None and isclose(one_score, 0.5)
    assert split_score is not None and split_score < 1.0


def test_heading_tree_f1_exact_extra_and_level_mismatch() -> None:
    ref = [(1, "1. Overview"), (2, "1.1 Scope"), (3, "1.1.1 Limits")]
    md_exact = "# 1. Overview\nText\n## 1.1 Scope\n### 1.1.1 Limits\n```markdown\n# Ignored\n```"
    assert compute_heading_tree_f1(ref, md_exact) == {"precision": 1.0, "recall": 1.0, "f1": 1.0}

    md_extra = "# 1. Overview\n## 1.1 Scope\n## Extra Heading\n### 1.1.1 Limits"
    res_extra = compute_heading_tree_f1(ref, md_extra)
    assert isclose(res_extra["recall"], 1.0)
    assert isclose(res_extra["precision"], 0.75)
    assert res_extra["f1"] < 1.0

    md_level_mismatch = "## 1. Overview\n## 1.1 Scope\n#### 1.1.1 Limits"
    res_lvl = compute_heading_tree_f1(ref, md_level_mismatch)
    assert isclose(res_lvl["precision"], 1.0 / 3.0)
    assert isclose(res_lvl["recall"], 1.0 / 3.0)
    assert isclose(res_lvl["f1"], 1.0 / 3.0)

    md_inverted = "## 1.1 Scope\n# 1. Overview\n### 1.1.1 Limits"
    res_inv = compute_heading_tree_f1(ref, md_inverted)
    assert res_inv["f1"] < 1.0
