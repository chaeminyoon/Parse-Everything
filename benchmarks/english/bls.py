"""Use official HTML header IDs as an independent oracle for archived PDF extracts."""

import hashlib
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree

HERE = Path(__file__).parent
SOURCES = json.loads((HERE / "sources.json").read_text())
PAGES = [(0, 0), (1, 2), (3, 3), (4, 4)]


def norm(s):
    return " ".join(s.replace("’", "'").lower().split())


def text(e):
    return norm(" ".join(e.itertext()))


def oracle(html, number):
    fragment = re.search(
        rf'<table class="regular" id="cps_empsit_a0{number}">.*?</table>',
        html,
        re.DOTALL,
    )[0]
    clean = re.sub(
        '<span class="footnoteRefs">.*?</span>', "", fragment, flags=re.DOTALL
    )
    table = ElementTree.fromstring(clean.replace("&nbsp;", " "))
    columns = {h.attrib["id"]: text(h) for h in table.findall("thead/tr/th")}
    gold = {}
    section = group = ""
    for row in table.findall("tbody/tr"):
        stub = row.find("th")
        if stub is None:
            if row.findall('.//span[@class="datavalue"]'):
                raise ValueError("missing stub")
            continue
        cells = row.findall("td")
        label = text(stub)
        if len(cells) == 1 and cells[0].get("colspan") == "9":
            if label in (
                "white",
                "black or african american",
                "asian",
                "hispanic or latino ethnicity",
            ):
                section = label
                group = ""
            else:
                group = label
            continue
        if len(cells) != 9:
            raise ValueError((label, len(cells)))
        name = " / ".join(filter(None, [section, group, label]))
        for td in cells:
            ids = td.attrib["headers"].split()
            if ids[0] != stub.attrib["id"] or len(ids) != 3:
                raise ValueError(ids)
            header = " / ".join(columns[k] for k in ids[1:])
            value = text(td)
            if not re.fullmatch(r"[\d,]+(?:\.\d+)?", value) or (name, header) in gold:
                raise ValueError((name, header, value))
            gold[name, header] = value
    return gold


def prepare(source, dest):
    import fitz

    dest.mkdir(parents=True, exist_ok=True)
    for key, entry in SOURCES.items():
        for suffix in ("htm", "pdf"):
            path = source / f"{key}.{suffix}"
            if hashlib.sha256(path.read_bytes()).hexdigest() != entry[suffix]:
                raise ValueError(path)
        html = (source / f"{key}.htm").read_text(encoding="cp1252")
        with fitz.open(path) as pdf:
            for number, (first, last) in enumerate(PAGES, 1):
                name = f"{key}-{number}"
                gold = oracle(html, number)
                print(name, len(gold))
                if len(gold) != entry["counts"][number - 1]:
                    raise ValueError("unexpected oracle size")
                (dest / f"{name}.json").write_text(
                    json.dumps([[*k, v] for k, v in gold.items()])
                )
                offset = entry["page"] - 1
                with fitz.open() as part:
                    for i in range(offset + first, offset + last + 1):
                        if f"Table A-{number}." not in pdf[i].get_text()[:90]:
                            raise ValueError(i)
                    part.insert_pdf(
                        pdf, from_page=offset + first, to_page=offset + last
                    )
                    part.save(dest / f"{name}.pdf")


def measure(markdown, gold):
    from parsing_agent.table_metrics import _extract_candidate_grids

    found = defaultdict(list)
    for grid in _extract_candidate_grids(markdown):
        for row in grid[1:]:
            for h, v in zip(grid[0][1:], row[1:], strict=False):
                found[norm(row[0]), norm(h)].append(norm(v))
    return (
        sum(found[k] == [v] for k, v in gold.items()),
        len(gold),
        sum(map(len, found.values())),
    )


def measure_ir(path, gold):
    found = defaultdict(list)
    for table in json.loads(path.read_text())["tables"]:
        for item in table["header_numeric_pairs"]:
            found[norm(item["row_label"]), norm(item["header"])].append(
                norm(item["value"])
            )
    return (
        sum(found[k] == [v] for k, v in gold.items()),
        len(gold),
        sum(map(len, found.values())),
    )


def run(data, out, parse):
    from parsing_agent.config import WorkflowConfig
    from parsing_agent.workflow import WorkflowRunner

    for doc in SOURCES:
        for n in range(1, 5):
            name = f"{doc}-{n}"
            dest = out / name
            gold = {
                (k, h): v for k, h, v in json.loads((data / f"{name}.json").read_text())
            }
            info = []
            if parse:
                cfg = WorkflowConfig(
                    result_cache_enabled=False,
                    ocr_enabled=False,
                    judge_api_key=None,
                    langsmith_tracing=False,
                    layout_first_image_captioning_enabled=False,
                    judge_feedback_log_path=str(dest / "events"),
                )
                r, _ = WorkflowRunner(cfg).run(data / f"{name}.pdf", dest)
                info = [
                    r.report["routing"]["selected"],
                    r.metrics.text_coverage,
                    r.report["human_review_decision"]["decision"],
                ]
            print(
                name,
                measure((dest / f"{name}.md").read_text(), gold),
                measure_ir(dest / f"{name}.ir.json", gold),
                *info,
                flush=True,
            )


if __name__ == "__main__":
    mode, a, b = sys.argv[1:]
    if mode == "prepare":
        prepare(Path(a), Path(b))
    elif mode in ("run", "score"):
        run(Path(a), Path(b), mode == "run")
    else:
        raise SystemExit("prepare SOURCE DATA | run/score DATA OUTPUT")
