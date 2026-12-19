"""Score the plain-text view with the unchanged exact order checks."""

import json
import subprocess
from collections import Counter
from pathlib import Path

import fitz

from benchmarks.independent_pages import MANIFEST, check, labels
from parsing_agent.reading_text import read_page


def evaluate(root):
    ts = labels(root)
    scores = Counter()
    for name in MANIFEST.read_text().splitlines():
        tests = [t for t in ts[name] if t["type"] == "order"]
        if not tests:
            continue
        scores["pages"] += 1
        with fitz.open(root / "bench_data/pdfs" / name) as doc:
            native = read_page(doc[0])
            if not native.strip():
                scores["ocr_pages"] += 1
            try:
                text = native if native.strip() else read_page(doc[0], ocr_lang="eng")
            except (OSError, subprocess.SubprocessError):
                scores["errors"] += 1
                text = ""
        for t in tests:
            scores["checks"] += 1
            scores["native"] += check(native, t)
            scores["with_ocr"] += check(text, t)
            scores["both_present"] += all(
                check(
                    text,
                    {
                        "type": "present",
                        "text": t[k],
                        "case_sensitive": t.get("case_sensitive", True),
                    },
                )
                for k in ("before", "after")
            )
    return scores


if __name__ == "__main__":
    import sys

    print(json.dumps(evaluate(Path(sys.argv[1])), indent=2))
