"""Estimate raw parser reliability per issuer. Never treat training cells as independent votes."""

import sys
from pathlib import Path
from statistics import mean

from bench import SOURCES, cases, measure

from parsing_agent.config import WorkflowConfig
from parsing_agent.models import DocumentSource
from parsing_agent.parsers import FastPdfParserAdapter, LayoutFirstPdfParserAdapter


def compare(data):
    cfg = WorkflowConfig(
        period_model=True,
        layout_first_image_captioning_enabled=False,
        langsmith_tracing=False,
        judge_api_key=None,
    )
    for parser in (FastPdfParserAdapter(), LayoutFirstPdfParserAdapter()):
        groups = {}
        for key, (_, _, headers, rows) in cases().items():
            doc = key.split("-")[0]
            path = data / (key + ".pdf")
            source = DocumentSource(path, "application/pdf", path.stat().st_size, key)
            outputs = parser.parse(source, cfg)
            text = outputs[0].content if outputs else ""
            scores = [int(metrics[-1]) for *_, metrics in measure(text, headers, rows)]
            groups.setdefault(doc, []).extend(scores)
        train = [
            mean(values)
            for doc, values in groups.items()
            if SOURCES[doc]["split"] == "train"
        ]
        test = [
            mean(values)
            for doc, values in groups.items()
            if SOURCES[doc]["split"] == "test"
        ]
        print(parser.name, {doc: (sum(v), len(v)) for doc, v in groups.items()})
        print("Development document mean", mean(train), "test issuer mean", mean(test))


if __name__ == "__main__":
    compare(Path(sys.argv[1]))
