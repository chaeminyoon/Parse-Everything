"""Exercise both models on PNGs with no text layer. Run from the repository root."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

import fitz

from parsing_agent.image_tables import analyze


def compare(report, markup):
    expected = [
        [cell.text or "" for cell in row]
        for row in ElementTree.fromstring(markup).iter("tr")
    ]
    count = sum(map(len, expected))
    if len(report["tables"]) != 1:
        return {"detected": len(report["tables"]), "correct": 0, "total": count}
    table = report["tables"][0]
    found = {(c["row"], c["column"]): c["text"] for c in table["cells"]}
    matches = sum(
        found.get((r, c)) == value
        for r, row in enumerate(expected)
        for c, value in enumerate(row)
    )
    return {
        "expected": [len(expected), len(expected[0])],
        "model": table["model_shape"],
        "final": [table["rows"], table["columns"]],
        "correct": matches,
        "total": count,
        "text_source": table["text_source"],
        "warnings": report["warnings"],
    }


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("models", type=Path)
    cli.add_argument(
        "--korean", type=Path, help="Optional f3-22.pdf from the periods benchmark"
    )
    args = cli.parse_args()
    base = Path(__file__).parent / "gt_pdfs"
    docs = json.loads((base / "gt_spec.json").read_text())["documents"]
    with TemporaryDirectory() as directory:
        png = Path(directory) / "page.png"

        def run(path, lang):
            with fitz.open(path) as pdf:
                pdf[0].get_pixmap(matrix=fitz.Matrix(2, 2)).save(png)
            return analyze(png, args.models, ocr_lang=lang)

        for doc in docs:
            if doc["filename"] in {"03_bordered_table.pdf", "04_borderless_table.pdf"}:
                print(
                    doc["filename"],
                    compare(run(base / doc["filename"], "eng"), doc["tables_html"][0]),
                )
        if args.korean:
            result = run(args.korean, "kor+eng")
            for table in result["tables"]:
                print(
                    "Korean income statement",
                    table["rows"],
                    table["columns"],
                    "spans",
                    [
                        (c["row"], c["column"], c["colspan"])
                        for c in table["cells"]
                        if c["colspan"] > 1
                    ],
                    "operating profit",
                    next(
                        (
                            c["text"]
                            for c in table["cells"]
                            if (c["row"], c["column"]) == (5, 2)
                        ),
                        None,
                    ),
                )
            print(result["warnings"])


if __name__ == "__main__":
    main()
