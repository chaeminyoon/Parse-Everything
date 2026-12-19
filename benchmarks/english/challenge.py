"""Perturb final Markdown with fixed perfect upstream scores and verify the independent gate."""

import sys
from pathlib import Path

from bls import SOURCES

from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource, EvaluationMetrics, ParseCandidate
from parsing_agent.pdf_context import get_pdf_context
from parsing_agent.verification import evaluate_verification_and_hitl_decision


def mutations(text):
    lines = text.splitlines()
    h = next(i for i, s in enumerate(lines) if s.startswith("|"))
    r = h + 2
    for name, index in [
        ("header", h),
        ("value", r),
        ("swap", r),
        ("duplicate", r),
        ("missing", r),
    ]:
        changed = lines.copy()
        tokens = lines[index].split("|")
        if name == "header":
            tokens[2], tokens[5] = tokens[5], tokens[2]
        elif name == "value":
            tokens[2] = " 999,999,999 "
        elif name == "swap":
            j = next(j for j in range(3, len(tokens) - 1) if tokens[j] != tokens[2])
            tokens[2], tokens[j] = tokens[j], tokens[2]
        changed[index] = "|".join(tokens)
        if name == "duplicate":
            changed.insert(r, lines[r])
        if name == "missing":
            changed.pop(r)
        yield name, "\n".join(changed)


def challenge(data, out):
    total = 0
    for doc in SOURCES:
        for n in range(1, 5):
            key = f"{doc}-{n}"
            path = data / f"{key}.pdf"
            context = get_pdf_context(path)
            source = DocumentSource(
                path,
                "application/pdf",
                path.stat().st_size,
                key,
                extracted_text="\n".join(context.page_texts),
            )
            text = (out / key / f"{key}.md").read_text()
            for label, content in mutations(text):
                result = evaluate_verification_and_hitl_decision(
                    source,
                    ParseCandidate("fast-pdf", content, "markdown"),
                    EvaluationMetrics(1, 1, 1, 1, 0, 0, 1),
                    WorkflowConfig(),
                    quality_gate_failures=[],
                )
                if (
                    result.auto_processable
                    or "monthly_table_mismatch" not in result.review_reasons
                ):
                    raise AssertionError((key, label, result.review_reasons))
                total += 1
    print(total, "corruptions routed to review")


if __name__ == "__main__":
    challenge(*map(Path, sys.argv[1:]))
