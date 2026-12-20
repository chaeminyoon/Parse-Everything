"""Paired native PDF extraction. Custom exact checks, not the official olmOCR score."""

import argparse
import hashlib
import json
import re
import signal
import statistics
import subprocess
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource
from parsing_agent.parsers import FastPdfParserAdapter

REVISION = "54a96a6fb6a2bd3b297e59869491db4d3625b711"
MANIFEST = Path(__file__).parent / "results" / "olm_pages.txt"
ENGINES = ("fast", "pymupdf4llm", "poppler")


def labels(root):
    result = defaultdict(list)
    for f in sorted((root / "bench_data").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            t = json.loads(line)
            result[t["pdf"]].append(t)
    return result


def source(name, tests):
    url = next((t.get("url") for t in tests if t.get("url")), None)
    return re.sub(r"/page/n?\d+.*", "", url or re.split(r"_pg\d+|_page_\d+", name)[0])


def check(text, t):
    kind = t["type"]
    if (
        kind not in {"order", "present", "absent", "table"}
        or t.get("first_n")
        or t.get("last_n")
    ):
        return None

    def norm(s):
        s = " ".join(unicodedata.normalize("NFKC", s).split())
        return s if t.get("case_sensitive", True) else s.casefold()

    body = norm(text)
    if kind == "order":
        before, after = norm(t["before"]), norm(t["after"])
        i = body.find(before)
        return bool(
            before and after and i >= 0 and body.find(after, i + len(before)) >= 0
        )
    term = norm(t["cell" if kind == "table" else "text"])
    if not term:
        return None
    return bool(body) and ((term in body) != (kind == "absent"))


def failure_kind(text, test):
    """Classify an already failed check without relaxing its matching rules."""
    if not text.strip():
        return "empty_output"
    if test["type"] == "order":
        found = sum(
            bool(check(text, {**test, "type": "present", "text": test[key]}))
            for key in ("before", "after")
        )
        return ("neither_phrase", "one_phrase", "both_present_wrong_order")[found]
    if test["type"] == "absent":
        return "excluded_text_present"
    return "missing_cell_text" if test["type"] == "table" else "missing_phrase"


def summarize(records, tests, expected=1000):
    seen = set()
    hashes = set()
    groups = Counter()
    digest = hashlib.sha256()
    counts = Counter()
    scored = set()
    stats = {
        k: {
            "nonempty": 0,
            "errors": {},
            "passed": Counter(),
            "failures": defaultdict(Counter),
            "times": [],
        }
        for k in ENGINES
    }
    for data in records:
        name = data["path"].removeprefix("bench_data/pdfs/")
        if not tests.get(name):
            raise ValueError(name)
        key = source(name, tests[name])
        if key in seen or data["sha"] in hashes:
            raise ValueError("Duplicate input")
        seen.add(key)
        hashes.add(data["sha"])
        digest.update((name + " " + data["sha"] + "\n").encode())
        groups[name.split("/")[0]] += 1
        for engine, s in stats.items():
            result = data[engine]
            text = result.get("text", "")
            s["nonempty"] += bool(text.strip())
            if "error" in result:
                e = result["error"]
                s["errors"][e] = s["errors"].get(e, 0) + 1
            s["times"].append(result["seconds"])
            for t in tests[name]:
                hit = check(text, t)
                if hit is None:
                    continue
                kind = "cell_text" if t["type"] == "table" else t["type"]
                if engine == ENGINES[0]:
                    counts[kind] += 1
                    scored.add(name)
                s["passed"][kind] += hit
                if not hit:
                    reason = (
                        "engine_error" if "error" in result else failure_kind(text, t)
                    )
                    s["failures"][kind][reason] += 1
    if len(seen) != expected:
        raise ValueError(len(seen))
    for s in stats.values():
        s["median_ms"] = round(1000 * statistics.median(s.pop("times")), 2)
    return {
        "revision": REVISION,
        "input_sha256": digest.hexdigest(),
        "pages": len(seen),
        "groups": groups,
        "pages_with_checks": len(scored),
        "checks": counts,
        "engines": stats,
    }


def measure(root, names, layout_dir=None):
    import pymupdf4llm

    cfg = WorkflowConfig(
        learned_layout_dir=layout_dir,
        ocr_enabled=False,
        langsmith_tracing=False,
        judge_api_key=None,
        layout_first_image_captioning_enabled=False,
    )
    fast = FastPdfParserAdapter()

    def parse(p):
        candidates = fast.parse(
            DocumentSource(p, "application/pdf", p.stat().st_size, p.stem), cfg
        )
        return candidates[0].content if candidates else ""

    def timeout(*a):
        raise TimeoutError()

    old = signal.signal(signal.SIGALRM, timeout)
    try:
        for name in names:
            path = "bench_data/pdfs/" + name
            p = root / path
            res = {"path": path, "sha": hashlib.sha256(p.read_bytes()).hexdigest()}
            for engine, func in [
                ("fast", parse),
                (
                    "pymupdf4llm",
                    lambda p: pymupdf4llm.to_markdown(str(p), show_progress=False),
                ),
                (
                    "poppler",
                    lambda p: subprocess.check_output(
                        ["pdftotext", "-layout", str(p), "-"], timeout=10
                    ).decode(),
                ),
            ]:
                started = time.perf_counter()
                signal.alarm(25)
                try:
                    res[engine] = {"text": func(p)}
                except Exception as e:  # noqa: BLE001 - count every engine failure
                    res[engine] = {"error": type(e).__name__}
                finally:
                    signal.alarm(0)
                res[engine]["seconds"] = time.perf_counter() - started
            yield res
    finally:
        signal.signal(signal.SIGALRM, old)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("root", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--learned-layout-dir")
    args = cli.parse_args()
    summary = summarize(
        measure(args.root, MANIFEST.read_text().splitlines(), args.learned_layout_dir),
        labels(args.root),
    )
    args.output.write_text(json.dumps(summary, indent=2) + "\n")
