"""Compare word selection policies with identical OCR proposals and no test-time labels."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import fitz

from benchmarks.fit_scan_gate import examples, fit
from benchmarks.independent_pages import MANIFEST, check, labels
from parsing_agent.ocr import _read_scan, _scan_render_settings
from parsing_agent.scan_recognition import apply_predictions, propose


def recognize(path, models):
    with TemporaryDirectory() as tmp, fitz.open(path) as doc:
        image = Path(tmp) / "scan.png"
        page = doc[0]
        scale, mode = _scan_render_settings(page)
        page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).save(image)
        stats, _ = _read_scan(image, mode, "tesseract", "eng", 60)
        return stats, propose(image, stats, models)


def trial(records, tests, split=50):
    training, validation = records[:split], records[split:]
    if not training or not validation:
        raise ValueError("Empty split")
    if {n for n, _, _ in training} & {n for n, _, _ in validation}:
        raise ValueError("Overlapping split")
    rows = [
        row
        for n, stats, options in training
        for row in examples(stats, options, tests[n])
    ]
    model = fit(rows)
    result = {}
    for label, group in [("training", training), ("validation", validation)]:
        totals = {}
        for name, st, ops in group:
            texts = [
                st["text"],
                apply_predictions(st, ops)["text"],
                apply_predictions(st, ops, model["weights"])["text"],
            ]
            for t in tests[name]:
                scores = [check(v, t) for v in texts]
                if scores[0] is None:
                    continue
                values = totals.setdefault(
                    t["type"],
                    {
                        "total": 0,
                        "baseline": 0,
                        "fixed": 0,
                        "trained": 0,
                        "fixed_gain": 0,
                        "fixed_loss": 0,
                    },
                )
                values["total"] += 1
                for k, passed in zip(
                    ("baseline", "fixed", "trained"), scores, strict=True
                ):
                    values[k] += passed
                if scores[0] != scores[1]:
                    values["fixed_gain" if scores[1] else "fixed_loss"] += 1
        result[label] = totals
    return model, result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("models", type=Path)
    parser.add_argument("weights", type=Path)
    args = parser.parse_args()
    names = [n for n in MANIFEST.read_text().splitlines() if n.startswith("old_scans/")]
    records = [
        (n, *recognize(args.root / "bench_data/pdfs" / n, args.models)) for n in names
    ]
    model, report = trial(records, labels(args.root))
    args.weights.write_text(json.dumps(model, indent=2) + "\n")
    print(json.dumps(report, indent=2))
