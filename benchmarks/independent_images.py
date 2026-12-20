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
    texts = [{norm(c["text"]) for c in t["cells"]} for t in report["tables"]]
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
        linked = any(expected.issubset(set(relations(t, c))) for t, c in matches)
        tally["linked"] += linked
        if not linked:
            target = norm(test["cell"])
            required = {v for _, v in expected} | {target}
            if not texts:
                reason = "no_table"
            elif not matches:
                reason = "target_missing"
            elif not required.issubset(set().union(*texts)):
                reason = "related_text_missing"
            elif not any(required <= items for items in texts):
                reason = "different_tables"
            else:
                reason = "relation_or_occurrence"
            tally["failed_" + reason] += 1
    return tally


def captioned_pdf(png):
    """Add a native caption outside the raster without changing its pixels."""
    path = png.with_suffix(".pdf")
    with fitz.open(png) as source, fitz.open() as doc:
        width, height = source[0].rect.width, source[0].rect.height
        page = doc.new_page(width=width, height=height + 55)
        page.insert_image(fitz.Rect(0, 55, width, height + 55), filename=str(png))
        page.insert_text((15, 20), "Reference appendix", fontsize=12)
        doc.save(path)
    return path


def evaluate(root, predict, *, offset=0, captioned=False):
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
            input_path = captioned_pdf(png) if captioned else png
            totals.update(score(predict(name, input_path), tests[name]))
    return totals


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("models", type=Path)
    cli.add_argument("--offset", type=int, choices=(0, 25, 50, 75, 100, 125), default=0)
    cli.add_argument(
        "--captioned-pdf",
        action="store_true",
        help="Wrap each raster in a PDF with a native caption.",
    )
    cli.add_argument("--recover-tables", action="store_true")
    args = cli.parse_args()
    print(
        json.dumps(
            evaluate(
                args.root,
                lambda _, png: analyze(
                    png, args.models, ocr_lang="eng", recover=args.recover_tables
                ),
                offset=args.offset,
                captioned=args.captioned_pdf,
            ),
            indent=2,
        )
    )
