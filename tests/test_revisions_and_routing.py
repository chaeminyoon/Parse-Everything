from dataclasses import replace
from types import SimpleNamespace

from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource, ParseCandidate
from parsing_agent.revisions import Revision, synchronize
from parsing_agent.routing import route_document, train_policy
from parsing_agent.table_metrics import calculate_table_cell_similarity
from parsing_agent.workflow import WorkflowRunner


def test_revision_roundtrip_and_invalidation():
    original = "<!-- page 1 -->\r\n\r\n# Title\r\n\r\n| site | qty |\n|---|---|\n| X | 1 |\n\n<!-- page 2 -->\nother"
    a = Revision.build(original)
    assert a.render() == original
    i = next(i for i, r in enumerate(a.regions) if r.kind == "table")
    b = a.change(i, a.regions[i].raw.replace("1", "2"))
    assert b.changed == (i,) and b.removed == 1
    assert b.regions[-1] is a.regions[-1]
    assert b.grids()[0][-1][-1] == "2"
    assert b.render() == original.replace("X | 1", "X | 2")
    assert a.grids()[0][-1][-1] == "1"
    assert Revision.build("", b).removed == len(b.regions)


def test_pair_cache_reuses_unchanged_table(monkeypatch):
    from parsing_agent import table_metrics as tm

    raw = "| city | amount |\n|---|---|\n| A | 123 |\n\n| fruit | total |\n|---|---|\n| apple | 90 |"
    a = Revision.build(raw)
    cache = {}
    calls = []
    original = tm.teds_lite_best_offset

    def counted(ref, cand):
        calls.append(ref[0][0])
        return original(ref, cand)

    monkeypatch.setattr(tm, "teds_lite_best_offset", counted)
    assert calculate_table_cell_similarity(a.grids(), raw, pair_cache=cache) == 1
    calls.clear()
    edited = raw.replace("123", "124")
    score = calculate_table_cell_similarity(a.grids(), edited, pair_cache=cache)
    assert calls == ["city"]
    assert score == calculate_table_cell_similarity(a.grids(), edited)


def test_evidence_dedup_and_routing(tmp_path, monkeypatch):
    src = tmp_path / "test.pdf"
    src.touch()
    source = DocumentSource(
        path=src, run_id="test", media_type="application/pdf", size_bytes=0
    )
    profile = SimpleNamespace(
        is_multicolumn=True,
        has_ruled_drawings=False,
        image_area_ratio=0,
        text_length=1234,
    )
    monkeypatch.setattr(
        "parsing_agent.routing.get_pdf_context",
        lambda p: SimpleNamespace(page_profiles=[profile]),
    )
    rows = [
        (str(i), "columns", name, action)
        for i in range(5)
        for name, action in [("fast-pdf", "reject"), ("layout-first-pdf", "approve")]
    ]
    cfg = WorkflowConfig(routing_evidence=train_policy(rows * 2))
    assert cfg.routing_evidence["columns"]["fast-pdf"] == [0, 5]
    assert route_document(source, "fast-pdf", cfg).preferred == "layout-first-pdf"
    assert (
        route_document(
            source, "fast-pdf", replace(cfg, dynamic_routing=False)
        ).preferred
        == "fast-pdf"
    )
    assert (
        route_document(
            source, "fast-pdf", replace(cfg, routing_evidence=train_policy(rows[:-2]))
        ).preferred
        == "fast-pdf"
    )
    profile.has_ruled_drawings = True
    assert (
        route_document(source, "fast-pdf", WorkflowConfig()).reason
        == "short_ruled_compare"
    )


def test_revision_matches_persisted_output(tmp_path):
    import json
    from hashlib import sha256

    src = tmp_path / "doc.md"
    src.write_text("# Document\n\nThe first sentence.\n\nMore text.")
    cfg = WorkflowConfig(
        judge_api_key=None,
        judge_feedback_log_path=str(tmp_path / "events"),
        result_cache_enabled=True,
        result_cache_dir=str(tmp_path / "cache"),
    )
    runner = WorkflowRunner(cfg)
    for folder in ("first", "again"):
        result, art = runner.run(src, tmp_path / folder)
        md = art["parsed_output"].read_text()
        ir = json.loads(art["document_ir"].read_text())
        assert md == "".join(b["raw"] for b in ir["regions"])
        assert (
            sha256(md.encode()).hexdigest()
            == ir["revision"]["sha256"]
            == result.report["revision"]["sha256"]
        )


def test_rollback_keeps_ir():
    c = synchronize(ParseCandidate("test", "before", "md"))
    d = synchronize(replace(c, content="after"))
    assert c.revision.render() == "before" and d.revision.render() == "after"


def test_incremental_counts_equal_cold_evaluation():
    from parsing_agent.evaluation import calculate_text_coverage
    from parsing_agent.verification import calculate_numeric_retention

    original = "# 허가 42\n\n면적 1,000.75 42 42\n\n| 값 |\n|---|\n| 77% |\n"
    first = Revision.build(original)
    edited = original.replace("1,000.75 42", "300")
    second = Revision.build(edited, first)
    assert second.regions[-1] is first.regions[-1]
    for field, metric in [
        ("words", calculate_text_coverage),
        ("numbers", calculate_numeric_retention),
    ]:
        assert (
            metric(original, edited, counts=second.counts(field))
            == metric(original, edited)
            < 1
        )


def test_ocr_routing_requires_applied_ocr(tmp_path, monkeypatch):
    path = tmp_path / "scan.pdf"
    path.touch()
    source = DocumentSource(
        path=path,
        run_id="scan",
        media_type="application/pdf",
        size_bytes=0,
        extracted_text="recognized",
    )
    page = SimpleNamespace(
        is_multicolumn=False,
        has_ruled_drawings=False,
        image_area_ratio=0.95,
        text_length=0,
    )
    monkeypatch.setattr(
        "parsing_agent.routing.get_pdf_context",
        lambda p: SimpleNamespace(page_profiles=[page]),
    )
    assert route_document(source, "fast-pdf", WorkflowConfig()).preferred == "fast-pdf"
    source.ocr_metadata["applied"] = True
    assert (
        route_document(source, "fast-pdf", WorkflowConfig()).preferred == "source-text"
    )


def test_single_pipe_is_not_a_table_row():
    from parsing_agent.evaluation import calculate_table_structure_consistency

    raw = "|\n| a | b |\n|---|---|\n| 1 | 2 |\n"
    assert (
        Revision.build(raw).consistency()
        == calculate_table_structure_consistency(raw)
        == 1
    )
