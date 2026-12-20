"""Replay supplemental native and OCR checks from a checkout of either revision."""

import argparse
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.independent_pages import (
    MANIFEST,
    DocumentSource,
    FastPdfParserAdapter,
    WorkflowConfig,
    check,
    labels,
    source,
)
from parsing_agent.ocr import run_tesseract_ocr


def measure(root, scans=False, **options):
    tests = labels(root)
    original = MANIFEST.read_text().splitlines()
    if scans:
        names = [n for n in original if n.startswith("old_scans/")]
    else:
        names = MANIFEST.with_name("olm_extra.txt").read_text().splitlines()
        keys = {source(n, tests[n]) for n in original + names}
        if len(keys) != len(original) + len(names):
            raise ValueError("Repeated source")
    config = WorkflowConfig(
        **options,
        ocr_enabled=scans,
        ocr_languages="eng",
        ocr_fail_open=False,
        langsmith_tracing=False,
        layout_first_image_captioning_enabled=False,
        judge_api_key=None,
    )
    parser = FastPdfParserAdapter()
    total, passed = Counter(), Counter()
    scored = nonempty = 0
    for n in names:
        path = root / "bench_data/pdfs" / n
        if scans:
            with TemporaryDirectory() as tmp:
                result = run_tesseract_ocr(
                    input_path=path, output_dir=Path(tmp), config=config
                )
                text = (result.text or "").removeprefix("<!-- page 1 -->").strip()
        else:
            doc = DocumentSource(
                path, "application/pdf", path.stat().st_size, path.stem
            )
            candidates = parser.parse(doc, config)
            text = candidates[0].content if candidates else ""
        nonempty += bool(text.strip())
        hits = 0
        for test in tests[n]:
            hit = check(text, test)
            if hit is None:
                continue
            hits += 1
            kind = "cell_text" if test["type"] == "table" else test["type"]
            total[kind] += 1
            passed[kind] += hit
        scored += bool(hits)
    return {
        "pages": len(names),
        "pages_with_checks": scored,
        "nonempty": nonempty,
        "checks": total,
        "passed": passed,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("--scans", action="store_true")
    cli.add_argument("--scan-recognizer")
    cli.add_argument("--scan-gate")
    cli.add_argument("--learned-layout-dir")
    args = cli.parse_args()
    print(json.dumps(measure(**vars(args)), indent=2))
