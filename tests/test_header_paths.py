from parsing_agent.fast_vector_tables import _implicit_rules
from parsing_agent.parsers import _flatten_merged_table_rows


def test_four_header_levels_keep_numeric_body():
    rows = [
        ["Region", "Sales", None],
        [None, "Retail", None],
        [None, "Online", None],
        [None, "2024", "2025"],
        ["East", "7", "8"],
    ]
    cells = [(c, r, c + 1, r + 1) for r in range(5) for c in range(3)]
    for r in range(4):
        cells[r * 3] = (0, 0, 1, 4)
        if r < 3:
            cells[r * 3 + 1 : r * 3 + 3] = [(1, r, 3, r + 1)] * 2
    paths = []
    flat = _flatten_merged_table_rows(rows, cells, 5, 3, header_paths=paths)
    assert paths == [
        ["Region"],
        ["Sales", "Retail", "Online", "2024"],
        ["Sales", "Retail", "Online", "2025"],
    ]
    assert flat == [[" / ".join(path) for path in paths], rows[-1]]


def test_small_gaps_only_between_repeated_walls():
    def rules(gap):
        bands = [(0, 20), (20 + gap, 40), (40 + gap, 60)]
        walls = [(x, a, b) for a, b in bands for x in (0, 50, 100, 150)]
        return _implicit_rules([(0, 0, 150)], walls)

    assert len(rules(0.28)) == 2
    assert rules(1.1) == []


def test_pdf_renders_merged_anchor_once_and_keeps_paths(tmp_path):
    import pytest

    from parsing_agent.config import WorkflowConfig
    from parsing_agent.parsers import DocumentSource, FastPdfParserAdapter

    fitz = pytest.importorskip("fitz")
    path = tmp_path / "merged.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        for x in (40, 140, 240, 340):
            page.draw_line((x, 90 if x == 240 else 60), (x, 150))
        for y in (60, 90, 120, 150):
            page.draw_line((140 if y == 90 else 40, y), (340, y))
        for y, row in [(80, ("Region", "Sales")), (110, ("", "2024", "2025")),
                       (140, ("East", "7", "8"))]:
            for i, value in enumerate(row):
                if value:
                    page.insert_text((50 + i * 100, y), value)
        doc.save(path)

    source = DocumentSource(path, "application/pdf", path.stat().st_size, path.stem)
    parsed = FastPdfParserAdapter().parse(source, WorkflowConfig(ocr_enabled=False))[0]
    assert parsed.content.count("Sales") == 1
    table = next(e for e in parsed.metadata["ir_elements"] if e["kind"] == "table")
    assert table["header_paths"] == [["Region"], ["Sales", "2024"], ["Sales", "2025"]]
    assert table["rows"][-1] == ["East", "7", "8"]
