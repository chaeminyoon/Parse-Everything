"""Measure page.find_tables calls in a single process. Use a fresh interpreter per pass."""

import argparse
import json
import os
from pathlib import Path
from unittest.mock import patch

import fitz

from benchmarks.real_corpus import measure


def profile(path):
    original = fitz.Page.find_tables
    calls = []

    def count(page, *args, **kwargs):
        calls.append((page.parent.name, page.number))
        return original(page, *args, **kwargs)

    with patch.object(fitz.Page, "find_tables", count):
        result = measure(path)
    return dict(result, calls=len(calls), duplicate=len(calls) - len(set(calls)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    os.environ["PARSING_AGENT_MULTICORE_WORKERS"] = "1"
    paths = sorted(args.folder.glob("*.pdf"))
    if not paths:
        parser.error("No PDFs")
    with args.results.open("x", encoding="utf8") as stream:
        for path in paths:
            print(json.dumps(profile(path)), file=stream, flush=True)
