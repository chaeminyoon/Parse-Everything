"""Fit a small decision head on disagreements anchored to reference phrases."""

import argparse
import itertools
import json
import re
from pathlib import Path

from parsing_agent.scan_recognition import features, predict


def tokens(text):
    return re.findall(r"[a-z]+", text.lower())


def examples(stats, options, tests):
    pairs = set()
    for test in tests:
        keys = {"present": ("text",), "order": ("before", "after")}.get(
            test["type"], ()
        )
        for key in keys:
            words = tokens(test[key])
            pairs.update(itertools.pairwise(words))
    words = stats["words"]
    for j, (alt, q) in options.items():
        raw = words[j]["text"]
        if raw == alt or not alt or any(c.isdigit() for c in raw + alt):
            continue
        left = tokens(words[j - 1]["text"]) if j else []
        right = tokens(words[j + 1]["text"]) if j + 1 < len(words) else []

        def matches(value, left=left, right=right):
            seq = tokens(value)
            return bool(
                seq
                and (
                    (left and (left[-1], seq[0]) in pairs)
                    or (right and (seq[-1], right[0]) in pairs)
                )
            )

        if matches(raw) != matches(alt):
            yield features(raw, words[j]["conf"], alt, q), int(matches(alt))


def fit(rows):
    if {label for _, label in rows} != {0, 1}:
        raise ValueError("Need both kinds of disagreement")
    weights = [0.0] * 10
    for _ in range(400):
        gradient = [0.0] * 10
        for x, y in rows:
            diff = predict(weights, x) - y
            for i, v in enumerate(x):
                gradient[i] += diff * v
        weights = [
            w - 0.4 * (g / len(rows) + 0.004 * w)
            for w, g in zip(weights, gradient, strict=True)
        ]
    return {
        "version": 1,
        "weights": weights,
        "training_pairs": len(rows),
        "alternative_wins": sum(y for _, y in rows),
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument(
        "records",
        type=Path,
        help="Training-only JSONL containing words, options and tests",
    )
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    rows = []
    for line in args.records.read_text().splitlines():
        data = json.loads(line)
        rows.extend(
            examples(
                data, {int(j): v for j, v in data["options"].items()}, data["tests"]
            )
        )
    args.output.write_text(json.dumps(fit(rows), indent=2) + "\n")
