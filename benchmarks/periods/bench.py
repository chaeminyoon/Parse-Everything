"""Prepare verified extracts or measure final Markdown, one source page per run."""

import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

HERE = Path(__file__).parent
SOURCES = json.loads((HERE / "sources.json").read_text())


def cases():
    result = {}
    for line in (HERE / "gold.txt").read_text().splitlines():
        if line.startswith("#") or not line:
            continue
        if line.startswith("@"):
            _, key, index, pairs, *headers = line.split()
            rows = {}
            result[key] = (
                int(index) - 1,
                [] if pairs == "-" else list(map(int, pairs.split(","))),
                headers,
                rows,
            )
        else:
            name, *values = line.split()
            assert len(values) == len(headers) and name not in rows
            rows[name] = values
    return result


def prepare(source, dest):
    import fitz

    from parsing_agent.pdf_context import get_pdf_context
    from parsing_agent.period_columns import features

    dest.mkdir(exist_ok=True, parents=True)
    edges = []
    for key, (idx, joins, _, _) in cases().items():
        doc, page = key.split("-")
        path = source / (doc + ".pdf")
        if hashlib.sha256(path.read_bytes()).hexdigest() != SOURCES[doc]["sha256"]:
            raise ValueError(path)
        out = dest / (key + ".pdf")
        with fitz.open(path) as src, fitz.open() as single:
            single.insert_pdf(src, from_page=int(page) - 1, to_page=int(page) - 1)
            single.save(out)
        t = get_pdf_context(out).get_page_ruled_tables(1)[idx]
        for i in range(t.col_count - 1):
            edges.append(
                {
                    "doc": doc,
                    "key": key,
                    "split": SOURCES[doc]["split"],
                    "x": features(t, i),
                    "y": i in joins,
                }
            )
    (dest / "edges.json").write_text(json.dumps(edges))


def compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def measure(text, headers, rows):
    matches = {key: [] for key in rows}
    header = []
    for line in text.splitlines():
        if not line.startswith("|"):
            header = []
            continue
        cells = list(map(compact, line.split("|")[1:-1]))
        if not header:
            header = cells
            continue
        label = re.sub(r"^(?:[IVX]+|\d+)\.", "", cells[0]) if cells else ""
        if label not in rows and len(cells) > 1:
            label += "/" + cells[1]
        if label in rows and all(h in header for h in headers):
            matches[label].append((header, cells))
    for name, values in rows.items():
        for col, gold in zip(headers, values, strict=True):
            hits = [
                r[i] if i < len(r) else ""
                for h, r in matches[name]
                for i, c in enumerate(h)
                if c == col
            ]
            present = list(filter(bool, hits))
            yield (
                name,
                col,
                gold,
                hits,
                (
                    gold in present,
                    present == [gold] and len(matches[name]) == 1,
                    hits == [gold],
                ),
            )


def report(root):
    counts = {"train": [0] * 4, "test": [0] * 4}
    for key, (_, _, headers, rows) in cases().items():
        text = (root / key / (key + ".md")).read_text()
        totals = [0] * 4
        for name, col, gold, hits, metrics in measure(text, headers, rows):
            if not metrics[0]:
                print("missing", key, name, col, gold, hits)
            for i, v in enumerate((*metrics, 1)):
                totals[i] += v
                counts[SOURCES[key.split("-")[0]]["split"]][i] += v
        print(key, totals)
    print(counts)


def run(data, out, enabled):
    from parsing_agent.config import WorkflowConfig
    from parsing_agent.workflow import WorkflowRunner

    for key in cases():
        dest = out / key
        cfg = WorkflowConfig(
            result_cache_enabled=False,
            ocr_enabled=False,
            judge_api_key=None,
            langsmith_tracing=False,
            layout_first_image_captioning_enabled=False,
            judge_feedback_log_path=str(dest / "events"),
        )
        if enabled:
            cfg.period_model = True
        result, _ = WorkflowRunner(cfg).run(data / (key + ".pdf"), dest)
        print(
            key,
            result.report["routing"]["selected"],
            result.metrics.text_coverage,
            result.metrics.table_cell_similarity,
            result.report["human_review_decision"]["decision"],
        )
    report(out)


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    if command == "prepare":
        prepare(*map(Path, args))
    elif command == "report":
        report(Path(args[0]))
    elif command in ("default", "model"):
        run(Path(args[0]), Path(args[1]), command == "model")
    else:
        raise SystemExit("prepare SOURCE DATA | default/model DATA OUT | report OUT")
