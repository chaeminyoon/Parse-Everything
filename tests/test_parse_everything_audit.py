"""Offline regression tests for document integrity, cache and parallel runs."""

import json
import re
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import fitz
import pytest
from parsing_agent.config import WorkflowConfig
from parsing_agent.evaluation import DeterministicEvaluator
from parsing_agent.llm_usage import record_llm_call
from parsing_agent.parsers import FastPdfParserAdapter
from parsing_agent.table_metrics import _extract_candidate_grids
from parsing_agent.workflow import WorkflowRunner


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return WorkflowConfig(
        judge_api_key=None,
        langsmith_tracing=False,
        ocr_enabled=False,
        result_cache_enabled=False,
        result_cache_dir=str(tmp_path / "cache"),
        judge_feedback_log_path=str(tmp_path / "feedback.jsonl"),
    )


def write_pdf(path, altered=False, picture=False):
    grid = [
        ["Station", "Depth (m)", "Change", "Share"],
        ["Alpha", "12.4", "-5", "12%"],
        ["Bravo", "7.8", "8", "28%"],
        ["Charlie", "10.5", "4", "26%"],
        ["Delta", "18.2", "6", "34%"],
    ]
    if altered:
        grid = [
            ["Site", "Height", "Width", "Slope"],
            ["London", "201", "301", "401"],
            ["Paris", "202", "302", "402"],
            ["Seoul", "203", "303", "403"],
            ["Tokyo", "204", "304", "404"],
        ]
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text(
            (50, 50),
            "Water quality monitoring report for coastal stations",
            fontsize=14,
        )
        for x in range(50, 531, 120):
            page.draw_line((x, 80), (x, 180))
        for y in range(80, 181, 20):
            page.draw_line((50, y), (530, y))
        for i, row in enumerate(grid):
            for j, cell in enumerate(row):
                page.insert_text((55 + 120 * j, 94 + 20 * i), cell, fontsize=10)
        if picture:
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 140, 100), False)
            pix.clear_with(80)
            page.insert_image(fitz.Rect(60, 250, 270, 400), pixmap=pix)
            page.insert_text((60, 425), "Figure 1. Test image")
        doc.save(path)


def test_preserve_100_tables(cfg):
    from benchmarks.run_expanded_validation import _build_100p_stress_pdf

    p = Path("stress.pdf")
    _build_100p_stress_pdf(p)
    result, art = WorkflowRunner(cfg).run(p, Path("out"))
    md = art["parsed_output"].read_text()
    tables = json.loads(art["document_ir"].read_text())["tables"]
    checks = result.report["verification"]["invariants"]
    expected = {str(i) for i in range(1, 101)}
    missing = sorted(expected - set(re.findall(r"North-(\d+)\b", md)), key=int)
    print(
        "100p",
        len(_extract_candidate_grids(md)),
        len(tables),
        checks["table_sums_passed"],
        checks["table_sums_checked"],
        result.report["human_review_decision"]["decision"],
        missing,
    )
    assert not missing
    assert len(_extract_candidate_grids(md)) == len(tables) == 100
    assert checks["table_sums_passed"] == checks["table_sums_checked"] == 300
    for p, grid in enumerate(_extract_candidate_grids(md), 1):
        assert grid[1:] == [
            [f"north-{p}", str(10 * p), str(10 * p - 1), "1"],
            [f"south-{p}", str(20 * p), str(20 * p - 2), "2"],
            [f"west-{p}", str(30 * p), str(30 * p - 3), "3"],
            ["total", str(60 * p), str(60 * p - 6), "6"],
        ]


@pytest.mark.parametrize(
    "case", ["clean", "swap", "sign", "percent", "decimal", "drop"]
)
def test_number_guard(cfg, case, monkeypatch):
    p = Path("water.pdf")
    write_pdf(p)
    parse = FastPdfParserAdapter.parse

    def inject(self, source, config):
        items = parse(self, source, config)
        text = items[0].content
        changed = {
            "clean": text,
            "swap": text.replace("12.4", "TEMP")
            .replace("7.8", "12.4")
            .replace("TEMP", "7.8"),
            "sign": text.replace("-5", "5"),
            "percent": text.replace("12%", "12"),
            "decimal": text.replace("12.4", "124"),
            "drop": text.split("| Station")[0],
        }[case]
        assert case == "clean" or text != changed
        return [replace(items[0], content=changed)]

    monkeypatch.setattr(FastPdfParserAdapter, "parse", inject)
    # Isolate the final approval policy from optional repair.
    runner = WorkflowRunner(
        replace(
            cfg,
            max_repair_rounds=0,
            page_reparse_enabled=False,
            post_loop_normalization_enabled=False,
        )
    )
    result, _ = runner.run(p, Path("out"))
    decision = result.report["human_review_decision"]
    print(
        case, decision["decision"], decision["confidence"], decision["review_reasons"]
    )
    assert decision["auto_processable"] == (case == "clean")


@pytest.mark.parametrize("workers", [1, 2])
def test_batch_names(cfg, workers):
    paths = [Path("A/report.txt"), Path("B/report.txt")]
    for i, path in enumerate(paths):
        path.parent.mkdir()
        path.write_text(f"Document with unique content number {i + 1}.")
    items = WorkflowRunner(cfg).run_batch(paths, Path("out"), max_workers=workers)
    outputs = [art["parsed_output"] for _, art in items]
    print("batch", workers, outputs)
    assert len(set(outputs)) == 2
    assert all(
        art["parsed_output"].read_text() == res.best_candidate.content
        for res, art in items
    )


def test_cached_images(cfg):
    p = Path("with_fig.pdf")
    write_pdf(p, picture=True)
    runner = WorkflowRunner(replace(cfg, result_cache_enabled=True))
    cold, _ = runner.run(p, Path("cold"))
    warm, art = runner.run(p, Path("warm"))
    images = re.findall(r"\]\((figures/[^)]+)\)", cold.best_candidate.content)
    assert images and all((Path("cold") / i).exists() for i in images)
    print("images", images, warm.report["monitoring"]["cache_hit"])
    assert all((art["parsed_output"].parent / i).exists() for i in images)


def test_cached_snapshots(cfg):
    p = Path("a.txt")
    p.write_text("Local control document with enough text for a snapshot.")
    runner = WorkflowRunner(replace(cfg, result_cache_enabled=True))
    first, _ = runner.run(p, Path("out"))
    s = Path(first.report["accuracy_snapshots"][0]["markdown_path"])
    before = s.read_text()
    runner.run(p, Path("out"))
    print("snapshot length", len(before), len(s.read_text()))
    assert before and s.read_text() == before


def test_cache_format(cfg):
    p = Path("x.csv")
    q = Path("x.txt")
    p.write_text("Region,Revenue\nNorth,100\nSouth,200\n")
    q.write_bytes(p.read_bytes())
    runner = WorkflowRunner(replace(cfg, result_cache_enabled=True))
    runner.run(p, Path("csv"))
    hit, _ = runner.run(q, Path("hit"))
    fresh, _ = WorkflowRunner(cfg).run(q, Path("fresh"))
    print("type", hit.best_candidate.parser_name, fresh.best_candidate.parser_name)
    assert hit.best_candidate.content == fresh.best_candidate.content
    assert hit.source.media_type == fresh.source.media_type


def test_reused_runner(cfg):
    p = Path("same.pdf")
    write_pdf(p)
    runner = WorkflowRunner(cfg)
    runner.run(p, Path("old"))
    write_pdf(p, altered=True)
    reused, _ = runner.run(p, Path("reused"))
    fresh, _ = WorkflowRunner(cfg).run(p, Path("fresh"))
    print(
        "reuse",
        [
            (
                r.metrics.table_cell_similarity,
                r.report["human_review_decision"]["decision"],
            )
            for r in [reused, fresh]
        ],
    )
    assert reused.best_candidate.content == fresh.best_candidate.content
    assert reused.metrics.table_cell_similarity == fresh.metrics.table_cell_similarity


def test_parallel_usage(cfg, monkeypatch):
    paths = [Path("red.txt"), Path("blue.txt")]
    for p in paths:
        p.write_text("Simple plain text in the " + p.stem + " document.")
    barrier = Barrier(2, timeout=15)
    parse = DeterministicEvaluator.evaluate

    def evaluate(self, source, candidate):
        result = parse(self, source, candidate)
        barrier.wait()
        record_llm_call(stage="offline", model=source.path.stem, duration_ms=1, ok=True)
        barrier.wait()
        return result

    monkeypatch.setattr(DeterministicEvaluator, "evaluate", evaluate)
    items = WorkflowRunner(replace(cfg, max_repair_rounds=0)).run_batch(
        paths, Path("out"), max_workers=2
    )
    counts = [r.report["monitoring"]["llm_usage"]["total_calls"] for r, _ in items]
    print("usage", counts)
    assert counts == [1, 1]


def test_formatted_numbers_and_reparse_evidence():
    from parsing_agent.numeric_cells import confirms_corrections, numeric_conflicts

    source = [[["site", "flow"], ["one", "-1,200.0"], ["two", "5%"]]]
    assert not numeric_conflicts(
        source, [[["site", "flow"], ["one", "−1200"], ["two", "5 %"]]]
    )
    errors = numeric_conflicts(
        source, [[["site", "flow"], ["one", "1200"], ["two", "5"]]]
    )
    assert len(errors) == 2
    assert not confirms_corrections(errors, "| site | flow |\n|---|---|\n|one|-1200|")
    assert confirms_corrections(
        errors, "| site | flow |\n|---|---|\n|one|-1200|\n|two|5%|"
    )


def test_cache_policy(cfg):
    from parsing_agent.cache import compute_document_cache_key

    p = Path("doc.txt")
    p.write_text("Report")
    assert compute_document_cache_key(p, cfg) != compute_document_cache_key(
        p, replace(cfg, table_cell_metric_max_pages=3)
    )


def test_offset_bound_matches_exhaustive_dense_windows():
    from parsing_agent.table_metrics import teds_lite, teds_lite_best_offset

    ref = [["same", str(n)] for n in range(40)]
    for prefix in (0, 1, 12):
        cand = [["same", "prefix"]] * prefix + [row.copy() for row in ref]
        cand[-1][1] = "typo"
        assert teds_lite_best_offset(ref, cand) == max(
            teds_lite(ref, cand[i : i + len(ref)]) for i in range(len(cand))
        )
