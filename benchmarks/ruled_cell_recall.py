"""Development diagnostic with automatic reference cells, not gold labels.

Run from the repository root with PYTHONPATH=src:. python -m
benchmarks.ruled_cell_recall PATH_TO_PUBLIC_PDFS. A table is chosen by
maximum value F1 on each single-page PDF, regardless of cell coordinates.
"""

import argparse
from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unicodedata import normalize

import fitz

from benchmarks.independent_metrics import _extract_predicted_table_trees
from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource
from parsing_agent.parsers import FastPdfParserAdapter


def values(items):
    cleaned = ("".join(normalize("NFKC", unescape(v or "")).split()) for v in items)
    return Counter(x for x in cleaned if x)


def numeric(counts):
    return sum(n for x, n in counts.items() if re.fullmatch(r"[-+△(]?[0-9][0-9,.]*[%)]?", x))


def score(ref, markdown):
    def f1(pred):
        return 2 * (ref & pred).total() / (ref.total() + pred.total())

    tables = _extract_predicted_table_trees(markdown, structure_only=False)
    candidates = (values(c.text for r in t.children for c in r.children) for t in tables)
    best = max(candidates, key=f1, default=Counter())
    return f1(best), numeric(ref & best), numeric(ref), best == ref


def run(root):
    data = json.loads(Path(__file__).with_name("results").joinpath("korean_public.json").read_text())
    cfg = WorkflowConfig(ocr_enabled=False, langsmith_tracing=False, judge_api_key=None,
                         layout_first_image_captioning_enabled=False)
    engine = FastPdfParserAdapter()
    scores = []
    with ExitStack() as stack:
        tmp = Path(stack.enter_context(TemporaryDirectory()))
        docs = {}
        for i, (name, n, rows, cols, size, _) in enumerate(data["pages"]):
            if name not in docs:
                path = root / name
                if sha256(path.read_bytes()).hexdigest() != data["sha256"][name]:
                    raise ValueError(f"Source mismatch for {name}")
                docs[name] = stack.enter_context(fitz.open(path))
            page_file = tmp / f"ko{i}.pdf"
            with fitz.open() as pdf:
                pdf.insert_pdf(docs[name], from_page=n-1, to_page=n-1)
                pdf.save(page_file, garbage=3)
            with fitz.open(page_file) as pdf:
                page = pdf[0]
                table = max(page.find_tables(strategy="lines_strict").tables,
                            key=lambda t: t.row_count * t.col_count)
                ref = values(v for row in table.extract() for v in row)
                if (table.row_count, table.col_count, ref.total()) != (rows, cols, size):
                    raise ValueError(f"Reference mismatch for {name} page {n}")
            source = DocumentSource(page_file, "application/pdf", page_file.stat().st_size, page_file.stem)
            result = engine.parse(source, cfg)
            scores.append(score(ref, result[0].content if result else ""))
    f1, hits, numbers, exact = map(sum, zip(*scores))
    return dict(pages=len(scores), mean_f1=f1/len(scores), numeric_hits=hits,
                numeric_total=numbers, numeric_recall=hits/numbers, exact_pages=exact)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    print(json.dumps(run(parser.parse_args().directory), indent=2))
