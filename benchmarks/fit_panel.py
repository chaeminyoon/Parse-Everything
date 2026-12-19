"""Fit the vertical alignment threshold from gold panel cells, offline."""

from pathlib import Path
import argparse
import json

from benchmarks.korean_gold import GOLD, norm
from parsing_agent.pdf_context import get_pdf_context
from parsing_agent.panel_layout import recover_panel


def fit(examples):
    trials = {}
    for tolerance in range(1, 13):
        correct = wrong = 0
        for blocks, truth in examples:
            panel = recover_panel(blocks, 1, tolerance)
            if not panel:
                continue
            rows = next(e["rows"] for e in panel if e["kind"] == "table")
            for row in rows[1:]:
                for header, value in zip(rows[0][1:], row[1:]):
                    key = norm(row[0]), norm(header)
                    if key in truth:
                        if norm(value) == truth[key]:
                            correct += 1
                        else:
                            wrong += 1
        trials[tolerance] = correct - 2 * wrong
    best = max(trials, key=trials.get)
    if trials[best] <= 0:
        raise ValueError("No supported training examples")
    return {"PARSING_AGENT_PANEL_TOLERANCE": best, "training_scores": trials}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    examples = []
    for (doc, page), labels in GOLD.items():
        truth = {
            (norm(row), norm(h)): norm(v)
            for row, hs, vs in labels
            for h, v in zip(hs, vs, strict=True)
            if h.startswith("‘")
        }
        if truth:
            examples.append(
                (
                    get_pdf_context(args.folder / (doc + ".pdf")).page_blocks[page - 1],
                    truth,
                )
            )
    print(json.dumps(fit(examples)))
