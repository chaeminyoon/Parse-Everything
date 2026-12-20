from types import SimpleNamespace

import fitz
import pytest

from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource
from parsing_agent.page_layout import gutters, margin_notes, order_bands
from parsing_agent.parsers import FastPdfParserAdapter


def line(x, y, right, text="A sufficiently long sentence", size=10):
    return SimpleNamespace(
        bbox=(x, y, right, y + size), text=text, max_font_size=size, is_bold=False
    )


@pytest.mark.parametrize("columns", [2, 3])
def test_columns_and_spanning_table(columns):
    step = 600 // columns
    lines = [
        line(x + 16, y, x + step - 12, f"Paragraph number {x} at {y}")
        for y in range(80, 240, 16)
        for x in range(0, 600, step)
    ]
    cuts = gutters(lines, 600)
    assert len(cuts) == columns - 1
    elements = [
        (y, x, b, r, "text", lne.text) for lne in lines for x, y, r, b in [lne.bbox]
    ]
    table = (155, 20, 159, 580, "table", "shared")
    result = order_bands([table, *reversed(elements)], cuts)
    assert result == sorted(elements[: 5 * columns], key=lambda item: item[1]) + [
        table
    ] + sorted(elements[5 * columns :], key=lambda item: item[1])


def test_single_column_or_nonoverlapping_blocks():
    assert not gutters([line(20, y, 580) for y in range(80, 500, 12)], 600)
    assert not gutters(
        [line(x, y + x, x + 260) for x in (20, 320) for y in range(80, 240, 16)], 600
    )
    assert not gutters(
        [line(x, y, x + 240, "USD 12") for x in (20, 320) for y in range(80, 240, 16)],
        600,
    )


def test_margin_notes_protect_headings_and_numbers():
    body = [line(20, y, 580) for y in range(120, 400, 16)]
    note = line(20, 20, 180, "Journal of Testing", 9)
    number = line(540, 20, 565, "42", 9)
    assert margin_notes([note, number, *body], 800, 10) == {id(note)}
    for title in [
        line(20, 20, 180, "2. Results"),
        line(20, 20, 180, "Sales $80"),
        line(20, 20, 180, "Project", 14),
        line(20, 34, 180, "Overview"),
    ]:
        assert not margin_notes([title, number, *body], 800, 10)


def test_native_pdf(tmp_path):
    path = tmp_path / "paper.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((20, 30), "Journal of Examples", fontsize=9)
        page.insert_text((558, 30), "17", fontsize=9)
        for i in range(10):
            for x, word in [(30, "First"), (322, "Second")]:
                page.insert_text(
                    (x, 130 + i * 17),
                    f"{word} paragraph on reading order and layout line {i}.",
                    fontsize=11,
                )
        doc.save(path)
    candidate = FastPdfParserAdapter().parse(
        DocumentSource(path, "application/pdf", path.stat().st_size, path.stem),
        WorkflowConfig(ocr_enabled=False),
    )[0]
    assert candidate.content.index("line 9.") < candidate.content.index(
        "Second paragraph"
    )
    assert candidate.content.count("paragraph") == 20
    assert candidate.metadata["margin_notes"][0]["text"] == "Journal of Examples"
    assert "Journal of Examples" not in candidate.content
