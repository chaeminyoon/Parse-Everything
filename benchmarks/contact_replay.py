"""Compare final workflow outputs with and without a scoped contact policy."""

import argparse
import csv
from hashlib import sha256
from pathlib import Path

from benchmarks.contact_learning import ROOT, score
from parsing_agent.config import WorkflowConfig
from parsing_agent.contact_structure import load_policy
from parsing_agent.workflow import WorkflowRunner


def replay(folder, split, output, policy):
    with (ROOT / "contact_gold.csv").open(encoding="utf8") as f:
        labels = {r["id"]: r for r in csv.DictReader(f)}
    with (ROOT / f"korean_{split}.csv").open(encoding="utf8") as f:
        entries = sorted(csv.DictReader(f), key=lambda r: r["id"])
    for row in entries:
        doc = row["id"]
        pdf = folder / (doc + ".pdf")
        if sha256(pdf.read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError(doc)
        result = [doc, split]
        for name, data in (("original", {}), ("scoped", policy)):
            target = output / name / doc
            cfg = WorkflowConfig(
                contact_policy=data,
                ocr_enabled=False,
                judge_api_key=None,
                langsmith_tracing=False,
                result_cache_enabled=False,
                layout_first_image_captioning_enabled=False,
                judge_feedback_log_path=str(target / "events"),
            )
            parsed, _ = WorkflowRunner(cfg).run(pdf, target)
            text = (target / (doc + ".md")).read_text(encoding="utf8")
            result.extend(
                [
                    score(text, labels[doc]),
                    parsed.metrics.text_coverage,
                    parsed.metrics.table_cell_similarity,
                    parsed.report["human_review_decision"]["decision"],
                ]
            )
        yield result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("train", "reserve", "output", "model"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    model = load_policy(args.model)
    with (args.output / "contact_workflow.csv").open(
        "w", newline="", encoding="utf8"
    ) as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(
            [
                "id",
                "split",
                *[
                    f"{tag}_{metric}"
                    for tag in ("before", "after")
                    for metric in ("score", "coverage", "similarity", "decision")
                ],
            ]
        )
        for split, folder in (("100", args.train), ("reserve", args.reserve)):
            writer.writerows(replay(folder, split, args.output, model))
