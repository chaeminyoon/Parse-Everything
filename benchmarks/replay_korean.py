"""Replay a frozen manifest against local PDFs with OCR and network judges off."""

import argparse
import csv
from hashlib import sha256
from pathlib import Path

from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner


def replay(manifest, folder, output):
    rows = list(csv.DictReader(manifest.open(encoding="utf-8")))
    for row in rows:
        doc = row["id"]
        if not doc.isalnum():
            raise ValueError(doc)
        path = folder / (doc + ".pdf")
        if sha256(path.read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError(f"{doc}: PDF hash mismatch")
        target = output / doc
        config = WorkflowConfig(
            result_cache_enabled=False,
            judge_api_key=None,
            ocr_enabled=False,
            langsmith_tracing=False,
            judge_feedback_log_path=str(target / "events"),
        )
        result, _ = WorkflowRunner(config).run(path, target)
        yield (
            doc,
            result.report["human_review_decision"]["decision"],
            result.metrics.text_coverage,
            result.metrics.table_cell_similarity,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("manifest", "folder", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    with (args.output / "metrics.csv").open(
        "w", newline="", encoding="utf-8"
    ) as stream:
        writer = csv.writer(stream)
        writer.writerow(["id", "decision", "coverage", "similarity"])
        writer.writerows(replay(args.manifest, args.folder, args.output))
