"""Image-only diagnostic on consecutive sets of 25 table pages of the paired PDF sample."""

import argparse
import json
import unicodedata
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

import fitz

from benchmarks.independent_pages import MANIFEST, labels
from parsing_agent.image_tables import analyze


def norm(text):
    return " ".join(unicodedata.normalize("NFKC", text).split())


def relations(table, cell):
    r, c = cell["row"], cell["column"]
    end_r, end_c = r + cell["rowspan"], c + cell["colspan"]
    for other in table["cells"]:
        i, j = other["row"], other["column"]
        bottom, right = i + other["rowspan"], j + other["colspan"]
        text = norm(other["text"])
        if c < right and j < end_c:
            if bottom == r:
                yield "up", text
            if i == end_r:
                yield "down", text
            if bottom <= r:
                yield "top_heading", text
        if r < bottom and i < end_r:
            if right == c:
                yield "left", text
            if j == end_c:
                yield "right", text
            if right <= c:
                yield "left_heading", text


def score(report, tests):
    tally = Counter(
        pages=1, detected=int(bool(report["tables"])), warnings=len(report["warnings"])
    )
    for test in tests:
        if not test.get("cell") or not norm(test["cell"]):
            continue
        expected = {
            (key, norm(test[key]))
            for key in ("up", "down", "left", "right", "left_heading", "top_heading")
            if test.get(key)
        }
        if not expected:
            continue
        tally["checks"] += 1
        matches = [
            (t, c)
            for t in report["tables"]
            for c in t["cells"]
            if norm(c["text"]) == norm(test["cell"])
        ]
        tally["cell"] += bool(matches)
        tally["linked"] += any(
            expected.issubset(set(relations(t, c))) for t, c in matches
        )
    return tally


def evaluate(root, predict, *, offset=0):
    tests = labels(root)
    totals = Counter()
    names = [n for n in MANIFEST.read_text().splitlines() if n.startswith("tables/")][
        offset : offset + 25
    ]
    if len(names) != 25:
        raise ValueError("Wrong sample size")
    for name in names:
        path = root / "bench_data/pdfs" / name
        with TemporaryDirectory() as tmp:
            png = Path(tmp) / "page.png"
            with fitz.open(path) as doc:
                doc[0].get_pixmap(matrix=fitz.Matrix(2, 2)).save(png)
            totals.update(score(predict(name, png), tests[name]))
    return totals


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("models", type=Path)
    cli.add_argument("--offset", type=int, choices=(0, 25, 50, 75, 100, 125), default=0)
    args = cli.parse_args()
    print(
        json.dumps(
            evaluate(
                args.root,
                lambda _, png: analyze(png, args.models, ocr_lang="eng"),
                offset=args.offset,
            ),
            indent=2,
        )
    )
