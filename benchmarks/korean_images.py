"""Score image-only inference against independently located period benchmark cells."""

import argparse
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import fitz

from benchmarks.periods.bench import cases, compact
from parsing_agent.image_tables import analyze
from parsing_agent.pdf_context import get_pdf_context


def label(text):
    return re.sub(r"^(?:[IVX]+|\d+)\.", "", compact(text or ""))


def reference(pdf, case):
    idx, _, headers, rows = case
    ref = get_pdf_context(pdf).get_page_ruled_tables(1)[idx]
    gold = []
    for name, pair in rows.items():
        for h, v in zip(headers, pair, strict=True):
            matches = [
                (i, j)
                for i, row in enumerate(ref.rows)
                for j, c in enumerate(row)
                if j
                and label(row[0]) == name
                and compact(c or "") == v
                and compact(ref.rows[0][j] or ref.rows[0][j - 1] or "") == h
            ]
            if len(matches) != 1:
                raise ValueError((pdf, name, h, v, matches))
            gold.append((*matches[0], name, h, v))
    return [ref.row_count, ref.col_count], gold


def score(output, shape, gold):
    table = max(output["tables"], key=lambda t: t["rows"] * t["columns"], default=None)
    cells = table["cells"] if table else []
    look = {(c["row"], c["column"]): c["text"] for c in cells}
    result = {
        "targets": len(gold),
        "shape": int(bool(table) and [table["rows"], table["columns"]] == shape),
        "anywhere": 0,
        "position": 0,
        "linked": 0,
    }
    for i, j, name, h, v in gold:
        valid = compact(look.get((i, j), "")) == v
        nameok = label(look.get((i, 0), "")) == name
        period = any(
            c["row"] == 0
            and c["column"] <= j < c["column"] + c["colspan"]
            and compact(c["text"]) == h
            for c in cells
        )
        result["anywhere"] += any(compact(c["text"]) == v for c in cells)
        result["position"] += valid
        result["linked"] += valid and nameok and period
    return result


def evaluate(data, predict):
    pages = {}
    for key, case in cases().items():
        if key[0] not in "fg":
            continue
        pdf = data / (key + ".pdf")
        with TemporaryDirectory() as temp:
            png = Path(temp) / "page.png"
            with fitz.open(pdf) as doc:
                doc[0].get_pixmap(matrix=fitz.Matrix(2, 2)).save(png)
            output = predict(key, png)
        pages[key] = score(output, *reference(pdf, case))
        pages[key]["warnings"] = output["warnings"]
    totals = {
        metric: sum(p[metric] for p in pages.values())
        for metric in ("targets", "shape", "anywhere", "position", "linked")
    }
    if len(pages) != 8 or totals["targets"] != 146:
        raise ValueError("Unexpected benchmark size")
    return {"totals": totals, "pages": pages}


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("data", type=Path)
    cli.add_argument("models", type=Path)
    args = cli.parse_args()
    print(
        json.dumps(
            evaluate(
                args.data, lambda _, png: analyze(png, args.models, ocr_lang="kor+eng")
            ),
            indent=2,
        )
    )
