"""Run an independent ground-truth evaluation across open-source PDF parsers.

Evaluates ``pymupdf4llm``, ``markitdown``, ``opendataloader`` (when JVM is
available), and ``Parse-Everything`` (keyless deterministic mode) on the 6
ground-truth PDFs in ``benchmarks/gt_pdfs/`` using ``benchmarks/independent_metrics.py``
(CER, WER, true Zhang-Shasha TEDS, and Heading Tree F1).

Usage:
    python benchmarks/run_independent_eval.py
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import statistics
import sys
import tempfile
import time
from typing import Any, Callable

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from benchmarks.build_gt_pdfs import DEFAULT_OUTPUT_DIR as DEFAULT_GT_DIR, build_all
from benchmarks.independent_metrics import (
    compute_cer,
    compute_heading_tree_f1,
    compute_teds,
    compute_wer,
    markdown_to_plain_text,
)


def _run_pymupdf4llm(pdf_path: Path, workdir: Path) -> str:
    del workdir
    import pymupdf4llm

    return pymupdf4llm.to_markdown(str(pdf_path), show_progress=False)


def _run_markitdown(pdf_path: Path, workdir: Path) -> str:
    del workdir
    from markitdown import MarkItDown

    return MarkItDown(enable_plugins=False).convert(str(pdf_path)).text_content


def _run_opendataloader(pdf_path: Path, workdir: Path) -> str:
    if not shutil.which("java"):
        raise RuntimeError("java executable not found on PATH")
    import opendataloader_pdf

    out_dir = workdir / f"odl-{pdf_path.stem}"
    out_dir.mkdir(parents=True, exist_ok=True)
    opendataloader_pdf.convert(
        input_path=[str(pdf_path)],
        output_dir=str(out_dir),
        format="markdown",
        quiet=True,
    )
    md_path = out_dir / f"{pdf_path.stem}.md"
    if not md_path.exists():
        md_files = sorted(out_dir.glob("*.md"))
        if not md_files:
            raise RuntimeError(f"opendataloader produced no markdown output for {pdf_path.name}")
        md_path = md_files[0]
    return md_path.read_text(encoding="utf-8")


def _run_parse_everything_keyless(pdf_path: Path, workdir: Path) -> str:
    from parsing_agent.config import WorkflowConfig
    from parsing_agent.workflow import WorkflowRunner

    run_dir = workdir / f"pe-{pdf_path.stem}"
    config = WorkflowConfig(
        judge_api_key=None,
        judge_weight=0.0,
        langsmith_tracing=False,
        ocr_enabled=False,
        judge_feedback_log_path=str(workdir / "judge_feedback.jsonl"),
    )
    runner = WorkflowRunner(config=config)
    result, _ = runner.run(pdf_path, run_dir)
    return result.best_candidate.content


ENGINES: dict[str, Callable[[Path, Path], str]] = {
    "Parse-Everything (keyless)": _run_parse_everything_keyless,
    "opendataloader-pdf": _run_opendataloader,
    "pymupdf4llm": _run_pymupdf4llm,
    "markitdown": _run_markitdown,
}


def _load_gt_spec(gt_dir: Path) -> dict[str, Any]:
    spec_path = gt_dir / "gt_spec.json"
    if not spec_path.exists():
        return build_all(gt_dir)
    return json.loads(spec_path.read_text(encoding="utf-8"))


def _summarize_engine(per_doc_rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok_rows = [row for row in per_doc_rows if "error" not in row]
    if not ok_rows:
        return {"status": "failed", "docs_completed": 0}
    teds_values = [row["teds"] for row in ok_rows if row["teds"] is not None]
    return {
        "status": "ok",
        "docs_completed": len(ok_rows),
        "mean_cer": round(statistics.mean(row["cer"] for row in ok_rows), 4),
        "mean_wer": round(statistics.mean(row["wer"] for row in ok_rows), 4),
        "mean_teds": round(statistics.mean(teds_values), 4) if teds_values else None,
        "mean_heading_f1": round(statistics.mean(row["heading_f1"] for row in ok_rows), 4),
        "median_seconds": round(statistics.median(row["seconds"] for row in ok_rows), 2),
    }


def _fmt(value: float | None, *, fmt: str = ".4f") -> str:
    if value is None:
        return "—"
    return format(value, fmt)


def render_markdown_report(payload: dict[str, Any]) -> str:
    lines = [
        "# Independent Ground-Truth Benchmark Results",
        "",
        "Scored strictly with `benchmarks/independent_metrics.py` (decoupled from `parsing_agent` internals):",
        "- **CER / WER**: exact Levenshtein error rate against `reference_text` (lower is better).",
        "- **TEDS**: exact Zhang-Shasha tree edit distance similarity over `table -> tr -> td` on the 4 table documents (higher is better).",
        "- **Heading Tree F1**: ordered `(level, text)` F1 over `#..######` headings (higher is better).",
        "",
        "## Summary Across 6 Ground-Truth PDFs",
        "",
        "| Engine | Mean CER ↓ | Mean WER ↓ | Mean TEDS (4 table docs) ↑ | Mean Heading F1 ↑ | Median Time (s) |",
        "|---|---:|---:|---:|---:|---:|",
    ]

    summary = payload["summary"]
    for engine, stats in summary.items():
        if stats.get("status") != "ok":
            lines.append(f"| {engine} | failed | failed | failed | failed | — |")
            continue
        lines.append(
            f"| {engine} | {_fmt(stats['mean_cer'])} | {_fmt(stats['mean_wer'])} | "
            f"{_fmt(stats['mean_teds'])} | {_fmt(stats['mean_heading_f1'])} | {_fmt(stats['median_seconds'], fmt='.2f')} |"
        )

    lines.extend(["", "## Per-Document Breakdown", ""])
    for doc in payload["documents"]:
        lines.append(f"### {doc['filename']} (`{doc['category']}`)")
        lines.append("")
        lines.append("| Engine | CER ↓ | WER ↓ | TEDS ↑ | Heading F1 ↑ | Time (s) |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for engine, row in doc["engines"].items():
            if "error" in row:
                lines.append(f"| {engine} | error: {row['error']} | | | | {row['seconds']:.2f} |")
                continue
            lines.append(
                f"| {engine} | {_fmt(row['cer'])} | {_fmt(row['wer'])} | "
                f"{_fmt(row['teds'])} | {_fmt(row['heading_f1'])} | {row['seconds']:.2f} |"
            )
        lines.append("")

    return "\n".join(lines)


def run_evaluation(gt_dir: Path, results_dir: Path, engines_filter: list[str] | None = None) -> dict[str, Any]:
    spec = _load_gt_spec(gt_dir)
    selected_engines = (
        {name: ENGINES[name] for name in engines_filter}
        if engines_filter
        else dict(ENGINES)
    )

    doc_results: list[dict[str, Any]] = []
    engine_rows: dict[str, list[dict[str, Any]]] = {name: [] for name in selected_engines}

    with tempfile.TemporaryDirectory(prefix="pe-indep-eval-") as tmp_dir:
        workdir = Path(tmp_dir)
        for doc_spec in spec["documents"]:
            pdf_path = gt_dir / doc_spec["filename"]
            ref_text = doc_spec["reference_text"]
            tables_html = doc_spec["tables_html"]
            ref_headings = [(int(lvl), str(txt)) for lvl, txt in doc_spec["headings"]]

            per_engine: dict[str, Any] = {}
            for engine_name, runner in selected_engines.items():
                started = time.monotonic()
                try:
                    pred_md = runner(pdf_path, workdir)
                    elapsed = round(time.monotonic() - started, 3)
                    pred_plain = markdown_to_plain_text(pred_md)
                    cer = round(compute_cer(ref_text, pred_plain), 4)
                    wer = round(compute_wer(ref_text, pred_plain), 4)
                    teds_raw = compute_teds(tables_html, pred_md)
                    teds = round(teds_raw, 4) if teds_raw is not None else None
                    heading_scores = compute_heading_tree_f1(ref_headings, pred_md)
                    row = {
                        "cer": cer,
                        "wer": wer,
                        "teds": teds,
                        "heading_precision": round(heading_scores["precision"], 4),
                        "heading_recall": round(heading_scores["recall"], 4),
                        "heading_f1": round(heading_scores["f1"], 4),
                        "seconds": elapsed,
                        "chars": len(pred_md),
                    }
                except Exception as exc:  # noqa: BLE001
                    row = {
                        "error": f"{type(exc).__name__}: {exc}",
                        "seconds": round(time.monotonic() - started, 3),
                    }
                per_engine[engine_name] = row
                engine_rows[engine_name].append(row)
                print(f"{doc_spec['filename']} | {engine_name}: {row}")

            doc_results.append(
                {
                    "filename": doc_spec["filename"],
                    "category": doc_spec["category"],
                    "has_tables": bool(tables_html),
                    "heading_count": len(ref_headings),
                    "engines": per_engine,
                }
            )

    summary = {name: _summarize_engine(rows) for name, rows in engine_rows.items()}
    payload = {
        "suite": spec["suite"],
        "java_available": bool(shutil.which("java")),
        "summary": summary,
        "documents": doc_results,
    }

    results_dir.mkdir(parents=True, exist_ok=True)
    json_path = results_dir / "independent_gt_results.json"
    md_path = results_dir / "independent_gt_results.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown_report(payload), encoding="utf-8")
    print(f"\nSaved: {json_path} and {md_path}")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gt-dir", type=Path, default=DEFAULT_GT_DIR)
    parser.add_argument("--results-dir", type=Path, default=ROOT_DIR / "benchmarks" / "results")
    parser.add_argument("--engines", nargs="*", choices=sorted(ENGINES))
    args = parser.parse_args()
    run_evaluation(args.gt_dir, args.results_dir, args.engines)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
