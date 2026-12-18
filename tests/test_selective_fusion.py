from types import SimpleNamespace

import fitz
import pytest

from parsing_agent import fusion, pdf_context
from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource
from parsing_agent.parsers import LayoutFirstPdfParserAdapter
from parsing_agent.revisions import Revision

TABLE = "| city | count |\n|---|---|\n| Seoul | 100 |"
REFERENCE = [["city", "count"], ["Seoul", "100"]]


def test_native_empty_results_are_shared_and_failures_retry(tmp_path, monkeypatch):
    path = tmp_path / "test.pdf"
    with fitz.open() as doc:
        for i in range(3):
            doc.new_page().insert_text((80, 80), f"Page number {i + 1} in a test PDF.")
        doc.save(path)
    ctx = pdf_context.get_pdf_context(path)
    calls = []

    def detect(page):
        calls.append(page.number)
        if len(calls) == 1:
            raise RuntimeError("transient")
        return SimpleNamespace(tables=[])

    monkeypatch.setattr(fitz.Page, "find_tables", detect)
    with fitz.open(path) as doc:
        with pytest.raises(RuntimeError):
            ctx.native_tables(doc[1])
        assert ctx.native_tables(doc[1]) == ()
    src = DocumentSource(path, "application/pdf", path.stat().st_size, "test")
    result = LayoutFirstPdfParserAdapter().parse(src, WorkflowConfig(), pages=(2, 3))
    assert calls == [1, 1, 2]
    assert (
        "Page number 1" not in result[0].content
        and "Page number 2" in result[0].content
    )


def test_perfect_table_never_starts_alternates(monkeypatch):
    monkeypatch.setattr(
        fusion,
        "_alternate_candidate_contents",
        lambda *args: pytest.fail("unneeded alternate"),
    )
    assert (
        fusion.fuse_tables_from_alternate(
            None, TABLE, current_parser="fast-pdf", reference_grids=[REFERENCE]
        )
        == TABLE
    )


def test_only_weak_reference_pages_requested(tmp_path, monkeypatch):
    good = [["area", "weight"], ["north", "50"]]
    refs = [good, REFERENCE]
    tables = [
        SimpleNamespace(page_number=n, normalized_grid=g)
        for n, g in zip([2, 9], refs, strict=True)
    ]
    ctx = SimpleNamespace(get_ruled_tables=lambda **kw: tables)
    monkeypatch.setattr(pdf_context, "cached_pdf_context", lambda path: ctx)
    monkeypatch.setattr(fusion, "extract_reference_grids", lambda path: refs)
    requested = []

    def alternate(source, parser, pages):
        requested.extend(pages)
        return [TABLE]

    monkeypatch.setattr(fusion, "_alternate_candidate_contents", alternate)
    text = (
        "| area | weight |\n|---|---|\n| north | 50 |\n\n"
        + TABLE.replace("100", "999")
        + "\n"
    )
    src = SimpleNamespace(path=tmp_path / "fake.pdf")
    output = fusion.fuse_tables_from_alternate(
        src, text, current_parser="fast-pdf", revision=Revision.build(text)
    )
    assert requested == [9]
    assert output == text.replace("999", "100")


def test_native_snapshot_cannot_be_mutated_by_consumers():
    rows = [["abc"]]
    table = SimpleNamespace(bbox=(0, 0, 1, 1), extract=lambda: rows)
    page = SimpleNamespace(find_tables=lambda: SimpleNamespace(tables=[table]))
    snapshot = pdf_context._native_tables(page)[0]
    rows[0][0] = "changed"
    snapshot.extract()[0][0] = "changed again"
    assert snapshot.extract() == [["abc"]]
