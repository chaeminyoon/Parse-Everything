"""Fit small CART models and evaluate held-out role and department links."""

import argparse
import csv
import itertools
import json
import re
from hashlib import sha256
from pathlib import Path
from statistics import fmean

from parsing_agent.config import WorkflowConfig
from parsing_agent.contact_structure import (
    compact,
    contact_grid,
    link_features,
    role,
    route_features,
)
from parsing_agent.models import DocumentSource
from parsing_agent.parsers import FastPdfParserAdapter, LayoutFirstPdfParserAdapter
from parsing_agent.pdf_context import clear_pdf_context_cache, get_pdf_context
from parsing_agent.routing import route_document
from parsing_agent.table_metrics import _extract_candidate_grids

ROOT = Path(__file__).parent / "results"


def fit(samples, depth=3, minimum=5):
    """Least squares split with minimum leaf size and deterministic ties."""
    mean = fmean(y for x, y in samples)
    if depth == 0 or len(samples) < 2 * minimum:
        return mean
    best = 1e-10
    choice = None
    for i in range(len(samples[0][0])):
        values = sorted({x[i] for x, y in samples})
        for a, b in itertools.pairwise(values):
            cut = (a + b) / 2
            left = [s for s in samples if s[0][i] <= cut]
            right = [s for s in samples if s[0][i] > cut]
            if min(len(left), len(right)) < minimum:
                continue
            gain = sum(
                len(group) * (fmean(y for x, y in group) - mean) ** 2
                for group in (left, right)
            )
            if gain > best:
                best = gain
                choice = (i, cut, left, right)
    if not choice:
        return mean
    i, cut, left, right = choice
    return [i, cut, fit(left, depth - 1, minimum), fit(right, depth - 1, minimum)]


def grids(md, gold):
    parts = re.split(r"(?m)^<!-- page (\d+) -->\s*$", md)
    if gold["page"]:
        md = dict(zip(parts[1::2], parts[2::2])).get(
            gold["page"], md if len(parts) == 1 and gold["page"] == "1" else ""
        )
    return [g for g in _extract_candidate_grids(md) if any(role(row) for row in g)]


def score(md, gold):
    rows = [r for g in grids(md, gold) for r in g]
    truth = gold["roles"].upper()
    span = int(gold["span"])
    predicted = "".join(role(r) or "?" for r in rows)
    matches = sum(a == b for a, b in zip(predicted, truth))
    links = sum(
        i < len(truth)
        and role(row) == truth[i]
        and gold["department"] in compact(row[1])
        for i, row in enumerate(rows[:span])
    )
    return (
        (matches + links) / max(1, max(len(rows), len(truth)) + span)
        if truth or rows
        else 1.0
    )


def examples(md, gold):
    for g in grids(md, gold):
        if not contact_grid(g) or gold["department"] not in compact(g[0][1]):
            continue
        span = int(gold["span"])
        if len(g) < span or any(
            role(r) and role(r) != label for r, label in zip(g, gold["roles"].upper())
        ):
            continue
        for i in range(1, min(len(g), span + 1)):
            yield link_features(g[i - 1], g[i]), int(i < span)
        break


def collect(folder, split, policy):
    with (ROOT / "contact_gold.csv").open(encoding="utf8") as stream:
        labels = {r["id"]: r for r in csv.DictReader(stream)}
    with (ROOT / f"korean_{split}.csv").open(encoding="utf8") as stream:
        manifest = list(csv.DictReader(stream))
    cfg = WorkflowConfig(
        ocr_enabled=False,
        judge_api_key=None,
        layout_first_image_captioning_enabled=False,
        langsmith_tracing=False,
        result_cache_enabled=False,
    )
    learned = WorkflowConfig(
        contact_policy=policy,
        ocr_enabled=False,
        judge_api_key=None,
        layout_first_image_captioning_enabled=False,
        langsmith_tracing=False,
        result_cache_enabled=False,
    )
    for entry in manifest:
        doc = entry["id"]
        path = folder / (doc + ".pdf")
        if sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError(doc)
        source = DocumentSource(path, "application/pdf", path.stat().st_size, doc)
        route = route_document(source, "fast-pdf", cfg)
        ctx = get_pdf_context(path)
        fast = FastPdfParserAdapter().parse(source, cfg)[0].content
        adapter = LayoutFirstPdfParserAdapter()
        layout = adapter.parse(source, cfg)[0].content
        gold = labels[doc]
        result = {
            "id": doc,
            "default": route.preferred,
            "fast": score(fast, gold),
            "layout": score(layout, gold),
        }
        if not policy:
            result.update(
                vector=route_features(ctx, route.features),
                links=list(examples(layout, gold)),
            )
        else:
            decision = route_document(source, "fast-pdf", learned)
            result.update(
                selected=decision.preferred,
                reason=decision.reason,
                restored=score(adapter.parse(source, learned)[0].content, gold),
            )
        clear_pdf_context_cache()
        yield result


def train(rows):
    links = [pair for row in rows for pair in row["links"]]
    pairs = [
        (r["vector"], r["fast"] - r["layout"]) for r in rows if r["vector"] is not None
    ]
    return {"links": fit(links, minimum=2), "router": fit(pairs, minimum=10)}


def report(rows):
    for key in (
        "fast",
        "layout",
        "restored",
        "default",
        "only_structure",
        "only_router",
        "combined",
    ):
        scores = []
        for row in rows:
            if key in ("fast", "layout", "restored"):
                scores.append(row[key])
                continue
            route = row["selected" if key in ("only_router", "combined") else "default"]
            scores.append(
                row["fast"]
                if route == "fast-pdf"
                else row[
                    "restored" if key in ("only_structure", "combined") else "layout"
                ]
            )
        print(key, round(fmean(scores), 6), scores.count(1.0), len(scores))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("train", type=Path)
    parser.add_argument("reserve", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    training = list(collect(args.train, "100", {}))
    policy = train(training)
    print(policy, flush=True)
    (args.out / "contact_policy.json").write_text(json.dumps(policy, indent=2) + "\n")
    rows = list(collect(args.reserve, "reserve", policy))
    report(rows)
    with (args.out / "contact_scores.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
