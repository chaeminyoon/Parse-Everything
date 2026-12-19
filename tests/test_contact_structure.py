import csv
from types import SimpleNamespace

import pytest

from benchmarks.contact_learning import ROOT, fit, score
from parsing_agent.config import WorkflowConfig
from parsing_agent.contact_structure import load_policy, predict, restore_links
from parsing_agent.models import DocumentSource
from parsing_agent.routing import route_document


def test_links_preserve_explicit_cells():
    links = load_policy(ROOT / "contact_policy.json")["links"]
    rows = [
        ["담당 부서", "항만국", "책임자", "과장"],
        [None, None, "담당자", "사무관"],
        [None, None, None, "주무관"],
        [None, None, "책임자", "팀장"],
        [None, "", "담당자", "직원"],
    ]
    result = restore_links(rows, links)
    assert result[1][1] == "항만국"
    assert result[2][1:3] == ["항만국", "담당자"]
    assert result[3:] == rows[3:]
    assert rows[1][1] is None
    assert restore_links(rows, None) == rows
    assert (
        restore_links([["구분", "금액", "증감", "항목"], *rows[1:]], links)[1][1]
        is None
    )


def test_role_score_detects_duplicates_and_wrong_page():
    truth = {"roles": "RD", "department": "연안과", "page": "1", "span": "2"}
    md = "<!-- page 1 -->\n| 부서 | 연안과 | 책임자 | 과장 |\n|---|---|---|---|\n| | 연안과 | 담당자 | 사무관 |\n"
    assert score(md, truth) == 1
    assert score(md + "| | 연안과 | 담당자 | 사무관 |\n", truth) < 1
    assert score(md.replace("page 1", "page 2"), truth) == 0
    assert score(md.replace("연안과", "타과"), truth) == 0.5


def test_contact_routing_requires_opt_in_and_keeps_fixed_parser(tmp_path, monkeypatch):
    p = tmp_path / "sample.pdf"
    p.touch()
    source = DocumentSource(p, "application/pdf", 0, "demo")
    profile = SimpleNamespace(
        is_multicolumn=False,
        has_ruled_drawings=True,
        image_area_ratio=0,
        text_length=1200,
    )
    context = SimpleNamespace(page_profiles=[profile], page_texts=["책임자 담당자"])
    monkeypatch.setattr("parsing_agent.routing.get_pdf_context", lambda _: context)
    cfg = WorkflowConfig()
    assert route_document(source, "fast-pdf", cfg).preferred == "layout-first-pdf"
    cfg.contact_policy = load_policy(ROOT / "contact_policy.json")
    assert route_document(source, "fast-pdf", cfg).reason == "contact_gold"
    context.page_texts = ["일반 문서"]
    assert route_document(source, "fast-pdf", cfg).reason == "short_ruled_compare"
    cfg.dynamic_routing = False
    assert route_document(source, "fast-pdf", cfg).reason == "configured"


def test_fit_and_invalid_policy(tmp_path):
    tree = fit([([0], -1), ([1], 1)] * 6)
    assert predict(tree, [0]) == -1
    assert predict(tree, [1]) == 1
    p = tmp_path / "model.json"
    for invalid in ['{"links":[6,0,0,1]}', '{"router":NaN}', '{"links":2}', "{}"]:
        p.write_text(invalid)
        with pytest.raises(ValueError):
            load_policy(p)


def test_gold_matches_frozen_splits():
    def read(name):
        with (ROOT / name).open(encoding="utf8") as f:
            return list(csv.DictReader(f))

    a, b = read("korean_100.csv"), read("korean_reserve.csv")
    assert not {r["sha256"] for r in a} & {r["sha256"] for r in b}
    labels = read("contact_gold.csv")
    assert len(labels) == len({r["id"] for r in a + b}) == 132
    for g, row in zip(labels, a + b, strict=True):
        assert g["id"] == row["id"]
        assert 0 <= int(g["span"]) <= len(g["roles"])
        if g["roles"]:
            assert set(g["roles"]) <= set("RrDd")
            assert 1 <= int(g["page"]) <= int(row["pages"])


def test_only_fill_a_unique_row_under_same_department():
    from parsing_agent.contact_structure import patch_roles

    tree = load_policy(ROOT / "contact_policy.json")["links"]
    text = "<!-- page 2 -->\n제목\n| 부서 | 항만과 | 책임자 | 과장 |\n| --- | --- | --- | --- |\n| 부서 | 항만과 | 담당자 | 직원1 |\n| 부서 | 항만과 |  | 직원2 |\n본문 300\n"
    repaired = text.replace("|  | 직원2", "| 담당자 | 직원2")
    assert patch_roles(text, repaired, tree) == repaired
    assert patch_roles(text, repaired.replace("page 2", "page 3"), tree) == text
    assert patch_roles(text, repaired.replace("직원2", "직원3"), tree) == text
    assert patch_roles(text, repaired + repaired, tree) == text
    assert patch_roles(text, repaired.replace("담당자", "책임자"), tree) == text
    assert patch_roles(text, repaired, 0.1) == text


def test_link_patch_keeps_original_department_blanks():
    from parsing_agent.contact_structure import patch_roles

    tree = load_policy(ROOT / "contact_policy.json")["links"]
    primary = "| 부서 | 항만과 | 책임자 | 1 |\n|  |  | 담당자 | 2 |\n|  |  |  | 3 |"
    alternate = "| 부서 | 항만과 | 담당자 | 3 |"
    assert patch_roles(primary, alternate, tree) == primary.replace(
        "  | 3 |", " 담당자 | 3 |"
    )
    assert patch_roles(primary, alternate.replace("항만과", "기타"), tree) == primary
