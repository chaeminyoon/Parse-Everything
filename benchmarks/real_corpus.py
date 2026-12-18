"""Offline corpus runner. Supply a directory of PDFs and a JSONL destination."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner


def measure(path):
    row = {"id": path.stem, "sha256": sha256(path.read_bytes()).hexdigest()}
    with TemporaryDirectory() as tmp:
        try:
            cfg = WorkflowConfig(
                result_cache_enabled=False,
                judge_api_key=None,
                langsmith_tracing=False,
                ocr_enabled=False,
                judge_feedback_log_path=str(Path(tmp) / "events"),
            )
            runner = WorkflowRunner(cfg)
            start = perf_counter()
            r, art = runner.run(path, Path(tmp))
            row.update(
                ms=round(1000 * (perf_counter() - start), 2),
                pages=r.source.page_count,
                parser=r.best_candidate.parser_name,
                score=round(r.metrics.total_score, 5),
                decision=r.report["human_review_decision"]["decision"],
                reasons=r.report["human_review_decision"]["review_reasons"],
                output_hash=sha256(art["parsed_output"].read_bytes()).hexdigest(),
                tables=r.report["document_ir"]["stats"]["table_count"],
                coverage=round(r.metrics.text_coverage, 5),
                profile=r.report.get("routing", {}).get("profile"),
                skipped_layout=r.report.get("routing", {}).get("skipped_layout", False),
                repairs=len(r.repairs),
            )
        except Exception as exc:
            row["error"] = type(exc).__name__
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    paths = sorted(args.folder.glob("*.pdf"))
    if not paths:
        parser.error("No PDF files")
    with ProcessPoolExecutor(args.workers) as pool, args.results.open("x") as out:
        for row in pool.map(measure, paths):
            print(json.dumps(row), file=out, flush=True)


if __name__ == "__main__":
    main()
