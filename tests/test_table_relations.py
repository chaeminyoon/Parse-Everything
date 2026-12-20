from types import SimpleNamespace

import fitz
import pytest

from parsing_agent.config import WorkflowConfig
from parsing_agent.document_ir import build_document_ir
from parsing_agent.fast_vector_tables import _implicit_rules
from parsing_agent.models import DocumentSource
from parsing_agent.parsers import FastPdfParserAdapter
from parsing_agent.table_relations import physical_cells, project, repair_markdown


def test_unit_and_growth_are_projected_without_mutating_source():
    rows = [
        ["(단위: 톤, %)", "", ""],
        ["구분", "2023", "2024(e)"],
        ["수출", "700", "620"],
        ["(증감률)", "(3.5)", "(-11.4)"],
    ]
    view = project(rows)
    assert view.caption == "(단위: 톤, %)"
    assert view.rows == [rows[1], ["수출 (증감률)", "700 (3.5)", "620 (-11.4)"]]
    assert rows[2][1] == "700"
    assert not project(view.rows).operations
    rows[3][2] = ""
    assert project(rows).rows == rows[1:]


def test_years_in_data_and_idempotence():
    md = "|매출(누적)|21 300만원|23 400만원|\n|:---|---:|---:|\n|면적(누적)|21 1km²|23 3km²|"
    output, events = repair_markdown(md)
    assert events == ["inline_periods"]
    assert "| 항목 | ‘21 | ‘23 |" in output
    assert "| 면적(누적) | 1㎢ | 3㎢ |" in output
    assert repair_markdown(output) == (output, [])
    assert repair_markdown(md.replace("23 3", "24 3"))[1] == []
    assert repair_markdown("~~~\n" + md + "\n~~~")[1] == []
    assert repair_markdown(md.replace("누적", "수량"))[1] == []


@pytest.mark.parametrize("label", ["Expenses", "Volume"])
def test_english_units(label):
    view = project([[label, "2021 17kg", "2022 20kg"], ["Mass", "2021 8kg", "2022 9kg"]])
    assert view.rows == [["Item", "2021", "2022"], [label, "17kg", "20kg"], ["Mass", "8kg", "9kg"]]


def test_physical_anchors_require_rectangular_ordered_geometry():
    a, b = (0, 0, 20, 10), (0, 10, 20, 20)
    table = SimpleNamespace(page_number=3, row_major=True, rows=[["A", None], ["B", None]],
                            cells=[a, a, b, b], col_count=2)
    cells = physical_cells(table)
    assert len(cells) == 2
    assert cells[0]["col_span"] == 2 and cells[1]["page"] == 3
    table.row_major = False
    assert not physical_cells(table)
    table.row_major = True
    table.cells[2] = a
    assert not physical_cells(table)


def test_missing_rules_need_repeated_evidence():
    walls = [(x, y, y+20) for x in (0, 50, 100, 150) for y in (0, 20, 40)]
    assert _implicit_rules([(0, 0, 150)], walls) == [(20, 0, 150), (40, 0, 150)]
    assert not _implicit_rules([(0, 0, 150), (20, 50, 100)], walls)
    assert not _implicit_rules([(0, 0, 50), (0, 100, 150)], walls)
    assert not _implicit_rules([], walls[:9])


def test_source_coordinates_survive_pdf_to_ir(tmp_path):
    path = tmp_path / "sample.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        for y in (60, 90, 120, 150):
            page.draw_line((40, y), (340, y))
        for x in (40, 140, 240, 340):
            page.draw_line((x, 60), (x, 150))
        for i, row in enumerate([["Item", "2023", "2024"], ["Volume", "4", "5"], ["Mass", "3", "8"]]):
            for j, value in enumerate(row):
                page.insert_text((45 + 100*j, 80 + 30*i), value)
        pdf.save(path)
    src = DocumentSource(path, "application/pdf", path.stat().st_size, path.stem)
    candidate = FastPdfParserAdapter().parse(src, WorkflowConfig(ocr_enabled=False))[0]
    table = build_document_ir(src, candidate).to_dict()["tables"][0]
    cell = table["source_cells"][-1]
    assert cell["text"] == "8" and cell["bbox"] == [240, 120, 340, 150]
    assert (cell["row"], cell["column"], cell["page"]) == (2, 2, 1)


def test_fragmented_grid_keeps_existing_numbers_and_restores_rows():
    from parsing_agent.fast_vector_tables import extract_fast_vector_tables

    with fitz.open() as doc:
        p = doc.new_page()
        for y in (40, 60, 80, 160):
            p.draw_line((40, y), (340, y))
        for x in (40, 140, 240, 340):
            for y in range(40, 160, 20):
                p.draw_line((x, y), (x, y+20))
        for i in range(6):
            for j, v in enumerate([f"Item {i}", str(i+1), str(20+i)]):
                p.insert_text((45 + j*100, 54 + i*20), v, fontsize=9)
        tables, _ = extract_fast_vector_tables(p.get_text("dict"), p.get_drawings(), page=p)
        assert len(tables) == 1
        assert tables[0].rows[-1] == ["Item 5", "6", "25"]
        assert tables[0].row_count == 6


def test_guard_keeps_duplicates_and_negative_sign():
    from parsing_agent.fast_vector_tables import _numeric_cells

    old = _numeric_cells([SimpleNamespace(rows=[["item", "25", "25", "-12"]])])
    alt = _numeric_cells([SimpleNamespace(rows=[["item", "25", "50", "12", "1"]])])
    assert not old < alt
