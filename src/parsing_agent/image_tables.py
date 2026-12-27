"""Local Table Transformer inference. All boxes are in page coordinates."""

from __future__ import annotations

import argparse
import csv
import html
import io
import itertools
import json
import math
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from threading import Lock

# Only the explicit download command accesses the network.
MODELS = {
    "detector": (
        "microsoft/table-transformer-detection",
        "2357cbe2b5a5d1c03e54f32764f06058933b65ab",
    ),
    "model": (
        "microsoft/table-transformer-structure-recognition-v1.1-all",
        "7587a7ef111d9dcbf8ac695f1376ab7014340a0c",
    ),
}
_LOCK = Lock()


def download(root):
    from huggingface_hub import snapshot_download

    for name, (repo, revision) in MODELS.items():
        snapshot_download(
            repo,
            revision=revision,
            local_dir=Path(root) / name,
            allow_patterns=[
                "config.json",
                "model.safetensors",
                "preprocessor_config.json",
            ],
        )


def _preferred_torch_device() -> str:
    import os
    import torch

    override = os.getenv("PARSING_AGENT_TORCH_DEVICE")
    if override:
        return override.strip()
    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


@lru_cache(maxsize=2)
def _load(path):
    from transformers import DetrImageProcessor, TableTransformerForObjectDetection

    device = _preferred_torch_device()
    network = TableTransformerForObjectDetection.from_pretrained(
        path, local_files_only=True, use_safetensors=True, use_pretrained_backbone=False
    ).eval()
    if device != "cpu":
        try:
            network = network.to(device)
        except Exception:
            device = "cpu"
    return network, DetrImageProcessor.from_pretrained(path, local_files_only=True), device


def _predict(image, root, stage):
    import torch

    side = 800 if stage == "detector" else 1000
    size = tuple(max(1, round(v * side / max(image.size))) for v in image.size)
    with _LOCK, torch.inference_mode():
        loaded = _load(str(Path(root, stage).resolve()))
        if len(loaded) == 3:
            model, processor, device = loaded
        else:
            model, processor = loaded
            device = "cpu"
        batch = processor(
            images=image.resize(size), do_resize=False, return_tensors="pt"
        )
        if device != "cpu":
            batch = {k: v.to(device) if hasattr(v, "to") else v for k, v in batch.items()}
        output = model(**batch)
        result = processor.post_process_object_detection(
            output, threshold=0.5, target_sizes=[(image.height, image.width)]
        )[0]
    items = []
    for label, score, box in zip(
        result["labels"].tolist(),
        result["scores"].tolist(),
        result["boxes"].tolist(),
        strict=True,
    ):
        clipped = [max(0, min(v, image.size[i % 2])) for i, v in enumerate(box)]
        if clipped[0] < clipped[2] and clipped[1] < clipped[3]:
            items.append((model.config.id2label[label], round(score, 5), clipped))
    return sorted(items, key=lambda item: -item[1])


def _overlap(a, b, axis):
    return max(0, min(a[axis + 2], b[axis + 2]) - max(a[axis], b[axis]))


def _tracks(items, label, axis):
    kept = []
    for kind, score, box in sorted(items, key=lambda t: -t[1]):
        if kind != label:
            continue
        if any(
            _overlap(box, other, axis)
            > 0.65 * min(box[axis + 2] - box[axis], other[axis + 2] - other[axis])
            for other in kept
        ):
            continue
        kept.append(box)
    return sorted(kept, key=lambda b: b[axis] + b[axis + 2])


def _cuts(boxes, axis):
    return [
        boxes[0][axis],
        *[(a[axis + 2] + b[axis]) / 2 for a, b in itertools.pairwise(boxes)],
        boxes[-1][axis + 2],
    ]


def _members(box, tracks, axis):
    return [
        i
        for i, t in enumerate(tracks)
        if _overlap(t, box, axis) > 0.5 * (t[axis + 2] - t[axis])
    ]


def _rules(mask, axis, tracks, *, closed=False):
    import numpy as np

    density = mask.mean(axis=axis)
    pixels = np.flatnonzero(density > 0.55)
    groups = np.split(pixels, np.where(np.diff(pixels) > 2)[0] + 1)
    cuts = [int(g[density[g].argmax()]) for g in groups if g.size]
    if len(cuts) < 3 or not tracks:
        return None
    # Some tables have interior rules but no outside border.
    start, end = tracks[0][axis], tracks[-1][axis + 2]
    if closed:
        # Reject partial axes, tiny slivers and header shading.
        if (
            abs(len(cuts) - 1 - len(tracks)) > max(2, len(tracks) * 0.25)
            or min(np.diff(cuts)) < 6
            or cuts[-1] - cuts[0] < 0.90 * (end - start)
            or any(len(g) > 8 for g in groups)
        ):
            return None
        return cuts
    if cuts[0] - start > max(8, (end - start) * 0.035):
        cuts.insert(0, max(0, int(start)))
    if end - cuts[-1] > max(8, (end - start) * 0.035):
        cuts.append(min(len(density), math.ceil(end)))
    if abs(len(cuts) - 1 - len(tracks)) > max(1, len(tracks) * 0.2):
        return None
    if min(np.diff(cuts)) < 6 or cuts[-1] - cuts[0] < 0.80 * (end - start):
        return None
    return cuts


def _components(mask, xs, ys, items):
    """Rectangular components across visibly absent internal rules only."""

    spans = [b for k, _, b in items if k == "table spanning cell"]

    def missing(view, x, y):
        # A header glyph can cross a putative rule. Require model support
        # for partial breaks and always respect a continuous printed line.
        supported = any(b[0] < x < b[2] and b[1] < y < b[3] for b in spans)
        return view.size > 0 and view.mean(axis=0).max() < (0.9 if supported else 0.4)

    neighbors = {}
    for r, (top, bottom) in enumerate(itertools.pairwise(ys)):
        for c, (left, right) in enumerate(itertools.pairwise(xs)):
            key = (r, c)
            neighbors.setdefault(key, set())
            if c and missing(
                mask[top + 2 : bottom - 2, left - 1 : left + 2],
                left,
                (top + bottom) / 2,
            ):
                neighbors[key].add((r, c - 1))
                neighbors[r, c - 1].add(key)
            if r and missing(
                mask[top - 1 : top + 2, left + 2 : right - 2].T, (left + right) / 2, top
            ):
                neighbors[key].add((r - 1, c))
                neighbors[r - 1, c].add(key)
    while neighbors:
        key = next(iter(neighbors))
        component = set()
        queue = [key]
        while queue:
            point = queue.pop()
            if point in neighbors:
                component.add(point)
                queue.extend(neighbors.pop(point))
        if len(component) < 2:
            continue
        rr, cc = zip(*component, strict=True)
        if (max(rr) - min(rr) + 1) * (max(cc) - min(cc) + 1) == len(component):
            yield (
                "pixel span",
                1.0,
                [xs[min(cc)], ys[min(rr)], xs[max(cc) + 1], ys[max(rr) + 1]],
            )


def refine(image, items):
    try:
        import numpy as np
    except ImportError:
        return list(items), {"rows": False, "columns": False}

    gray = np.asarray(image.convert("L"))
    mask = gray < 180
    xs = _rules(mask, 0, _tracks(items, "table column", 0))
    ys = _rules(mask, 1, _tracks(items, "table row", 1))
    # Very light hairlines can vanish after rasterization. Retry only when
    # both axes support a closed grid near the model's predicted extent.
    if not xs or not ys:
        for threshold in (180, 220):
            alt = gray < threshold
            axes = []
            for axis, kind in enumerate(("table column", "table row")):
                tracks = _tracks(items, kind, axis)
                cuts = _rules(alt, axis, tracks, closed=True)
                if not cuts:
                    break
                axes.append(cuts)
            if len(axes) == 2:
                xs, ys = axes
                mask = alt
                break
    result = list(items)
    if xs:
        result = [i for i in result if i[0] != "table column"]
        result.extend(
            ("table column", 1.0, [a, 0, b, image.height])
            for a, b in itertools.pairwise(xs)
        )
    if ys:
        result = [i for i in result if i[0] != "table row"]
        result.extend(
            ("table row", 1.0, [0, a, image.width, b])
            for a, b in itertools.pairwise(ys)
        )
    if xs and ys:
        result = [
            i
            for i in result
            if i[0]
            not in ("table spanning cell", "table projected row header", "pixel span")
        ]
        result.extend(_components(mask, xs, ys, items))
    return result, {"rows": bool(ys), "columns": bool(xs)}


def grid(items, words=()):
    """Resolve spanning cells once. A token can belong to only one logical cell."""
    rows = _tracks(items, "table row", 1)
    cols = _tracks(items, "table column", 0)
    if len(rows) < 2 or len(cols) < 2 or len(rows) * len(cols) > 5000:
        return None
    xs, ys = _cuts(cols, 0), _cuts(rows, 1)
    if any(a >= b for cuts in (xs, ys) for a, b in itertools.pairwise(cuts)):
        return None
    owners = {}
    spans = {}
    headers = set()
    for kind, score, box in sorted(items, key=lambda t: -t[1]):
        if kind == "table column header":
            headers.update(_members(box, rows, 1))
        if kind not in (
            "table spanning cell",
            "table projected row header",
            "pixel span",
        ):
            continue
        rr = _members(box, rows, 1)
        cc = _members(box, cols, 0)
        if len(rr) * len(cc) < 2:
            continue
        keys = [(r, c) for r in rr for c in cc]
        if any(k in owners for k in keys):
            continue
        if len(keys) != (rr[-1] - rr[0] + 1) * (cc[-1] - cc[0] + 1):
            continue
        for key in keys:
            owners[key] = keys[0]
        spans[keys[0]] = (len(rr), len(cc), "rules" if kind == "pixel span" else score)
    cells = {}
    for r in range(len(rows)):
        for c in range(len(cols)):
            key = (r, c)
            if owners.get(key, key) != key:
                continue
            h, w, confidence = spans.get(key, (1, 1, None))
            cells[key] = {
                "row": r,
                "column": c,
                "rowspan": h,
                "colspan": w,
                "header": r in headers,
                "bbox": [xs[c], ys[r], xs[c + w], ys[r + h]],
                "text": "",
            }
            if confidence is not None:
                if confidence == "rules":
                    cells[key]["span_source"] = "pixel_rules"
                else:
                    cells[key]["span_score"] = confidence
    from bisect import bisect_right

    for x, y, token in words:
        key = (bisect_right(ys, y) - 1, bisect_right(xs, x) - 1)
        cell = cells.get(owners.get(key, key))
        if cell:
            cell["text"] = (cell["text"] + " " + token).strip()
    return {"rows": len(rows), "columns": len(cols), "cells": list(cells.values())}


def _join_unit_header(table):
    """Repair an isolated parenthesized unit split off from a completely empty column."""
    if (
        table["rows"] < 4
        or table["columns"] < 3
        or any(c["rowspan"] != 1 or c["colspan"] != 1 for c in table["cells"])
    ):
        return
    n = table["columns"]
    for i in range(1, n):
        left = table["cells"][i - 1 :: n]
        right = table["cells"][i::n]
        if (
            not re.fullmatch(r"\([a-zA-Z%°/]{1,6}\)", right[0]["text"])
            or not left[0]["text"]
        ):
            continue
        if any(c["text"] for c in left[1:]) or not all(c["text"] for c in right[1:]):
            continue
        for a, b in zip(left, right, strict=True):
            b["bbox"][0] = a["bbox"][0]
            b["text"] = (a["text"] + " " + b["text"]).strip()
        table["cells"] = [c for c in table["cells"] if c["column"] != i - 1]
        for c in table["cells"]:
            if c["column"] >= i:
                c["column"] -= 1
        table["columns"] -= 1
        table["joined_unit_header"] = True
        return


def as_html(table):
    parts = ["<table>"]
    for r in range(table["rows"]):
        parts.append("<tr>")
        for cell in table["cells"]:
            if cell["row"] != r:
                continue
            tag = "th" if cell["header"] else "td"
            attrs = "".join(
                f' {k}="{cell[k]}"' for k in ("rowspan", "colspan") if cell[k] > 1
            )
            parts.append(f"<{tag}{attrs}>{html.escape(cell['text'])}</{tag}>")
        parts.append("</tr>")
    return "".join(parts) + "</table>"


def _ocr(image, lang):
    import numpy as np
    from PIL import Image

    # Remove long ruling strokes on an OCR-only copy, preserving the original model input.
    pixels = np.array(image.convert("L"))
    for plane in (pixels, pixels.T):
        for i in np.flatnonzero((plane < 190).mean(axis=1) > 0.5):
            plane[max(0, i - 2) : i + 3] = 255
    image = Image.fromarray(pixels)
    buf = io.BytesIO()
    image.save(buf, "PNG", compress_level=1)
    env = dict(os.environ)
    env.setdefault("OMP_THREAD_LIMIT", "1")
    output = subprocess.run(
        [
            "tesseract",
            "stdin",
            "stdout",
            "-l",
            lang,
            "--psm",
            "6",
            "-c",
            "tessedit_create_tsv=1",
        ],
        input=buf.getvalue(),
        capture_output=True,
        check=True,
        timeout=60,
        env=env,
    )
    words = []
    for row in csv.DictReader(
        io.StringIO(output.stdout.decode()), delimiter="\t", quoting=csv.QUOTE_NONE
    ):
        if (row["text"] or "").strip():
            words.append(
                (
                    int(row["left"]) + int(row["width"]) / 2,
                    int(row["top"]) + int(row["height"]) / 2,
                    row["text"],
                )
            )
    return words


def _regions(image, root, cropped):
    if cropped:
        return [("table", None, [0, 0, *image.size])]
    result = []
    for kind, score, box in _predict(image, root, "detector"):
        if score < 0.8:
            continue
        area = (box[2] - box[0]) * (box[3] - box[1])
        if any(
            _overlap(box, b, 0) * _overlap(box, b, 1) > 0.7 * area for _, _, b in result
        ):
            continue
        result.append((kind, score, box))
    return sorted(result, key=lambda t: (t[2][1], t[2][0]))


def _parse_vlm_table_cells(text: str, crop_w: float, crop_h: float):
    """Parse OTSL, HTML <table> (with rowspan/colspan), or Markdown table into TATR-style table dict."""
    from html.parser import HTMLParser

    cleaned = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL | re.IGNORECASE).strip()
    cells: list[dict] = []

    # 1. OTSL tokens (PaddleOCR-VL-1.5)
    otsl_re = re.compile(r"<(fcel|ecel|lcel|ucel|xcel|nl)>")
    if "<fcel>" in cleaned or "<ecel>" in cleaned:
        raw_rows: list[list[tuple[str, str]]] = [[]]
        tokens = list(otsl_re.finditer(cleaned))
        for i, m in enumerate(tokens):
            tag = m.group(1)
            if tag == "nl":
                if raw_rows[-1]:
                    raw_rows.append([])
                continue
            start = m.end()
            end = tokens[i + 1].start() if i + 1 < len(tokens) else len(cleaned)
            val = " ".join(cleaned[start:end].split()) if tag == "fcel" else ""
            raw_rows[-1].append((tag, val))
        rows = [r for r in raw_rows if r]
        owner: dict[tuple[int, int], dict] = {}
        for r_idx, row in enumerate(rows):
            for c_idx, (tag, val) in enumerate(row):
                if tag in {"fcel", "ecel"}:
                    cell = {"row": r_idx, "column": c_idx, "rowspan": 1, "colspan": 1, "text": val}
                    cells.append(cell)
                    owner[(r_idx, c_idx)] = cell
                elif tag == "lcel" and (r_idx, c_idx - 1) in owner:
                    o = owner[(r_idx, c_idx - 1)]
                    if o["row"] == r_idx:
                        o["colspan"] = max(o["colspan"], c_idx - o["column"] + 1)
                    owner[(r_idx, c_idx)] = o
                elif tag == "ucel" and (r_idx - 1, c_idx) in owner:
                    o = owner[(r_idx - 1, c_idx)]
                    if o["column"] == c_idx:
                        o["rowspan"] = max(o["rowspan"], r_idx - o["row"] + 1)
                    owner[(r_idx, c_idx)] = o
                elif tag == "xcel":
                    o = owner.get((r_idx - 1, c_idx)) or owner.get((r_idx, c_idx - 1))
                    if o is not None:
                        o["rowspan"] = max(o["rowspan"], r_idx - o["row"] + 1)
                        o["colspan"] = max(o["colspan"], c_idx - o["column"] + 1)
                        owner[(r_idx, c_idx)] = o

    # 2. HTML <table> (LightOnOCR-2-1B, chandra-ocr-2, qwen4)
    if not cells and "<table" in cleaned.lower():
        class _HtmlGrid(HTMLParser):
            def __init__(self) -> None:
                super().__init__(convert_charrefs=True)
                self.tables: list[list[dict]] = []
                self.depth = 0
                self.occ: set[tuple[int, int]] = set()
                self.cur: list[dict] = []
                self.r = -1
                self.c = 0
                self.in_cell = False
                self.buf: list[str] = []
                self.cr = self.cc = 0
                self.rs = self.cs = 1

            def _span(self, attrs, name):
                for k, v in attrs:
                    if k.lower() == name and v:
                        m = re.search(r"\d+", v)
                        if m:
                            return max(1, min(50, int(m.group(0))))
                return 1

            def handle_starttag(self, tag, attrs):
                t = tag.lower()
                if t == "table":
                    self.depth += 1
                    if self.depth == 1:
                        self.occ, self.cur, self.r = set(), [], -1
                elif self.depth == 1 and t == "tr":
                    self.r += 1
                    self.c = 0
                elif self.depth == 1 and t in {"td", "th"}:
                    if self.r < 0:
                        self.r = 0
                    while (self.r, self.c) in self.occ:
                        self.c += 1
                    self.in_cell, self.buf = True, []
                    self.cr, self.cc = self.r, self.c
                    self.rs, self.cs = self._span(attrs, "rowspan"), self._span(attrs, "colspan")
                elif self.depth == 1 and t == "br" and self.in_cell:
                    self.buf.append(" ")

            def handle_endtag(self, tag):
                t = tag.lower()
                if self.depth == 1 and t in {"td", "th"} and self.in_cell:
                    txt = " ".join("".join(self.buf).split())
                    self.cur.append(
                        {"row": self.cr, "column": self.cc, "rowspan": self.rs, "colspan": self.cs, "text": txt}
                    )
                    for dr in range(self.rs):
                        for dc in range(self.cs):
                            self.occ.add((self.cr + dr, self.cc + dc))
                    self.c = self.cc + self.cs
                    self.in_cell = False
                elif t == "table" and self.depth > 0:
                    if self.depth == 1 and self.cur:
                        self.tables.append(self.cur)
                    self.depth -= 1

            def handle_data(self, data):
                if self.depth == 1 and self.in_cell:
                    self.buf.append(data)

        p = _HtmlGrid()
        p.feed(cleaned)
        if p.tables:
            cells = max(p.tables, key=len)

    # 3. Markdown pipe table (qwen3.6, qwen3-vl, gemma4)
    if not cells:
        sep_re = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")

        def _split_row(ln: str) -> list[str]:
            s = ln.strip()
            if s.startswith("|"):
                s = s[1:]
            if s.endswith("|"):
                s = s[:-1]
            return [" ".join(part.strip().split()) for part in s.split("|")]

        lines = cleaned.splitlines()
        best_rows: list[list[str]] = []
        i = 0
        while i < len(lines):
            ln = lines[i].strip()
            if "|" in ln and (ln.startswith("|") or ln.endswith("|") or ln.count("|") >= 2):
                j = i
                block: list[list[str]] = []
                while j < len(lines) and "|" in lines[j] and lines[j].strip():
                    if not sep_re.match(lines[j]):
                        block.append(_split_row(lines[j]))
                    j += 1
                if len(block) >= 2 and len(block) > len(best_rows):
                    best_rows = block
                i = j
            else:
                i += 1
        if best_rows:
            ncols = max(len(r) for r in best_rows)
            for r_idx, row in enumerate(best_rows):
                padded = row + [""] * (ncols - len(row))
                for c_idx, val in enumerate(padded):
                    cells.append({"row": r_idx, "column": c_idx, "rowspan": 1, "colspan": 1, "text": val})

    if not cells:
        return None
    nrows = max(c["row"] + c["rowspan"] for c in cells)
    ncols = max(c["column"] + c["colspan"] for c in cells)
    if nrows < 1 or ncols < 1:
        return None
    row_h = crop_h / nrows
    col_w = crop_w / ncols
    for c in cells:
        c["header"] = c["row"] == 0
        c["bbox"] = [
            round(c["column"] * col_w, 2),
            round(c["row"] * row_h, 2),
            round((c["column"] + c["colspan"]) * col_w, 2),
            round((c["row"] + c["rowspan"]) * row_h, 2),
        ]
    return {"rows": nrows, "columns": ncols, "cells": cells}


def _ocr_table_crop_with_vlm(crop, base_url: str, model: str, timeout: float = 90.0):
    """Transcribe a cropped table image via an OpenAI-compatible VLM endpoint."""
    import base64
    import json
    from urllib import request
    from PIL import Image

    img = crop.convert("RGB")
    w, h = img.size
    if max(w, h) > 2200:
        scale = 2200.0 / max(w, h)
        img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    ml = (model or "").lower()
    if "paddleocr-vl" in ml:
        prompt = "Table Recognition:"
    elif "lightonocr" in ml:
        prompt = "Convert this document into markdown text."
    elif "chandra" in ml:
        prompt = (
            "OCR this image to HTML. Use colspan and rowspan attributes to match table structure. "
            "Maintain consistent formatting with the image, including spacing, indentation, "
            "subscripts/superscripts, and special characters."
        )
    else:
        prompt = (
            "Transcribe all tables in this image accurately into clean Markdown tables "
            "(or HTML <table> if merged cells exist). Preserve every number, symbol, and header verbatim. "
            "Output only the table."
        )

    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_url}},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
        "temperature": 0.0,
        "max_tokens": 4096,
    }
    req = request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer local"},
        method="POST",
    )
    with request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    choices = body.get("choices") or []
    content = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        if isinstance(msg, dict):
            content = str(msg.get("content") or "")
    return _parse_vlm_table_cells(content, float(crop.width), float(crop.height))


def analyze(
    path,
    root,
    *,
    max_pages=5,
    max_tables=10,
    cropped=False,
    ocr_lang=None,
    pages=None,
    recover=False,
    ocr_backend="default",
    vlm_base_url=None,
    vlm_model=None,
    vlm_timeout=90.0,
):
    """Detect in rendered pixels, then assign PDF words or optional local OCR tokens."""
    import fitz
    from PIL import Image

    from parsing_agent.region_routing import table_route

    if max_pages < 1 or max_tables < 1:
        raise ValueError("Positive page and table limits required")
    report = {"models": MODELS, "tables": [], "warnings": [], "review_required": True}
    with fitz.open(path) as doc:
        report["page_count"] = len(doc)
        if pages is not None:
            target_indices = [p - 1 for p in pages if 1 <= p <= len(doc)][:max_pages]
        else:
            if len(doc) > max_pages:
                report["warnings"].append("page_limit")
            target_indices = list(range(min(max_pages, len(doc))))
        attempted = 0
        for index in target_indices:
            page = doc[index]
            rect = page.rect
            scale = min(3, 2200 / max(rect.width, rect.height))
            pix = page.get_pixmap(
                matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False
            )
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            sx, sy = pix.width / rect.width, pix.height / rect.height
            native = [
                (fitz.Rect(w[:4]) * page.rotation_matrix, w[4])
                for w in page.get_text("words", sort=True)
            ]
            from parsing_agent.vision_preprocess import (
                PreprocessMeta,
                preprocess_scan_image,
                unrotate_bbox,
            )

            langs_split = set((ocr_lang or "").split("+"))
            prep_meta = PreprocessMeta(original_size=image.size)
            if not native:
                image, prep_meta = preprocess_scan_image(
                    image,
                    remove_red_stamps=("kor" in langs_split),
                    deskew=True,
                )
            english = Path(root) / "languages/english"
            korean = Path(root) / "languages/korean"
            english_ready = "eng" in langs_split and (english / "rec.onnx").exists()
            korean_ready = "kor" in langs_split and (korean / "rec.onnx").exists()
            cell_vision_ready = english_ready or korean_ready
            if (
                cell_vision_ready
                and not cropped
                and (
                    not native
                    or any(
                        fitz.Rect(info["bbox"]).get_area() >= rect.get_area() * 0.1
                        for info in page.get_image_info()
                    )
                )
            ):
                from parsing_agent.english_cells import regions

                candidates = (
                    regions(image, root, _predict, recover=True)
                    if recover
                    else regions(image, root, _predict)
                )
            else:
                candidates = [(*r, None) for r in _regions(image, root, cropped)]
            if not candidates and not cropped and len(doc) == 1 and not native:
                probe_preds = _predict(image, root, "model")
                probe_rows = len(_tracks(probe_preds, "table row", 1))
                probe_cols = len(_tracks(probe_preds, "table column", 0))
                if probe_rows >= 3 and probe_cols >= 3:
                    candidates = [("table", 0.75, [0, 0, *image.size], None)]
            for kind, score, box, axes in candidates:
                if attempted >= max_tables:
                    report["warnings"].append("table_limit")
                    return report
                attempted += 1
                # A caption outside the detection must not disable cell recognition.
                # Test before padding, in the same pixel frame as the detector.
                inside = []
                for rect_word, token in native:
                    u = (rect_word.x0 + rect_word.x1) * sx / 2
                    v = (rect_word.y0 + rect_word.y1) * sy / 2
                    if box[0] <= u < box[2] and box[1] <= v < box[3]:
                        inside.append((u, v, token))
                route = table_route(inside, ocr_lang, english_ready)
                enhanced = route.backend == "english_cells"
                kor_enhanced = not inside and korean_ready
                geom_enhanced = enhanced or kor_enhanced
                rotated = geom_enhanced and kind == "table rotated"
                if kind != "table" and not rotated:
                    report["warnings"].append(
                        f"page {index + 1}: rotated table needs review"
                    )
                    continue
                pad = round(max(image.size) * 0.01)
                vertical_pad = pad
                if geom_enhanced and score and score < 0.8:
                    vertical_pad = pad * (
                        6 if box[2] - box[0] > 3 * (box[3] - box[1]) else 4
                    )
                    pad *= 3
                elif (
                    geom_enhanced
                    and not rotated
                    and not axes
                    and box[3] - box[1] > image.height * 0.25
                ):
                    vertical_pad = pad * 2
                x, y = max(0, int(box[0]) - pad), max(0, int(box[1]) - vertical_pad)
                crop = image.crop(
                    (
                        x,
                        y,
                        min(image.width, math.ceil(box[2]) + pad),
                        min(image.height, math.ceil(box[3]) + vertical_pad),
                    )
                )
                if rotated:
                    crop = crop.transpose(Image.Transpose.ROTATE_270)
                backend_norm = str(ocr_backend or "default").strip().lower()
                vlm_table = None
                origin = "pdf" if inside else "none"
                if backend_norm == "vlm" and not inside:
                    if vlm_base_url:
                        eff_model = vlm_model or "local-vlm"
                        try:
                            vlm_table = _ocr_table_crop_with_vlm(
                                crop, vlm_base_url, eff_model, timeout=float(vlm_timeout)
                            )
                        except Exception as exc:  # noqa: BLE001 - optional remote VLM fallback
                            report["warnings"].append(
                                f"page {index + 1}: vlm table OCR failed ({type(exc).__name__}), falling back to default"
                            )
                        else:
                            if vlm_table is not None:
                                short_model = eff_model.split("/")[-1]
                                origin = f"vlm:{short_model}"
                            else:
                                report["warnings"].append(
                                    f"page {index + 1}: vlm table OCR returned no table, falling back to default"
                                )
                    else:
                        report["warnings"].append(
                            f"page {index + 1}: vlm table OCR requires ocr_vlm_base_url, falling back to default"
                        )
                if vlm_table is not None:
                    table = vlm_table
                    raw_shape = [table["rows"], table["columns"]]
                    rules = {"rows": False, "columns": False}
                    words = []
                    has_hangul_words = False
                else:
                    predictions = _predict(crop, root, "model")
                    words = [(u - x, v - y, token) for u, v, token in inside]
                    origin = "pdf" if words else "none"
                    use_caspian = backend_norm == "caspian"
                    if use_caspian and not inside:
                        from parsing_agent.caspian_ocr import (
                            is_caspian_available,
                            read_table_words_with_caspian,
                        )

                        if is_caspian_available():
                            try:
                                words = read_table_words_with_caspian(crop)
                                origin = "caspian"
                            except Exception as exc:  # noqa: BLE001 - optional backend fallback
                                report["warnings"].append(
                                    f"page {index + 1}: caspian OCR failed ({type(exc).__name__}), falling back to default"
                                )
                                use_caspian = False
                        else:
                            report["warnings"].append(
                                f"page {index + 1}: caspian OCR unavailable, falling back to default"
                            )
                            use_caspian = False
                    if origin != "caspian" and route.backend in {"english_cells", "tesseract"}:
                        try:
                            words = _ocr(crop, ocr_lang)
                            origin = "tesseract"
                        except (
                            OSError,
                            subprocess.SubprocessError,
                            KeyError,
                            ValueError,
                            csv.Error,
                        ):
                            report["warnings"].append(f"page {index + 1}: OCR unavailable")
                    raw_shape = [
                        len(_tracks(predictions, "table row", 1)),
                        len(_tracks(predictions, "table column", 0)),
                    ]
                    refined, rules = refine(crop, predictions)
                    if axes:
                        from parsing_agent.english_cells import form_grid

                        refined = form_grid(axes, x, y)
                        rules = {"rows": True, "columns": True}
                    if geom_enhanced and origin != "caspian":
                        from parsing_agent.english_cells import reject_false_spans

                        refined = reject_false_spans(refined, words)
                    table = grid(refined, words)
                    if table is None:
                        report["warnings"].append(
                            f"page {index + 1}: insufficient structure"
                        )
                        continue
                    has_hangul_words = any(
                        "\uac00" <= ch <= "\ud7a3"
                        for _, _, tok in words
                        for ch in str(tok)
                    )
                is_direct_backend = origin == "caspian" or origin.startswith("vlm:")
                use_english_cell_ocr = (not is_direct_backend) and (
                    enhanced
                    or (origin != "pdf" and english_ready and not has_hangul_words)
                )
                use_korean_cell_ocr = (
                    origin != "pdf"
                    and not is_direct_backend
                    and kor_enhanced
                    and not use_english_cell_ocr
                )
                if use_korean_cell_ocr:
                    from parsing_agent.cell_ocr import enrich
                    from parsing_agent.english_cells import split_double_rows

                    if not rules["rows"]:
                        split_double_rows(table, words)
                    if not rules["columns"]:
                        _join_unit_header(table)
                    try:
                        enrich(table, crop, korean)
                    except Exception as exc:  # noqa: BLE001 - optional native backend
                        report["warnings"].append(
                            f"page {index + 1}: cell OCR unavailable ({type(exc).__name__})"
                        )
                    else:
                        origin = (
                            "tesseract+ppocr" if origin == "tesseract" else "ppocr"
                        )
                if use_english_cell_ocr:
                    from parsing_agent.english_cells import enrich as english_ocr
                    from parsing_agent.english_cells import split_double_rows

                    if not rules["rows"]:
                        split_double_rows(table, words)
                    # Joining before cell crops prevents cutting a unit header in half.
                    if not rules["columns"]:
                        _join_unit_header(table)
                    try:
                        english_ocr(table, crop, english)
                    except Exception as exc:  # noqa: BLE001 - preserve initial OCR
                        report["warnings"].append(
                            f"page {index + 1}: English OCR unavailable ({type(exc).__name__})"
                        )
                    else:
                        origin = "tesseract+ppocr" if origin == "tesseract" else "ppocr"
                if origin != "pdf" and not is_direct_backend and ocr_lang:
                    from parsing_agent.cell_ocr import apple_vision_rescue

                    is_ko_tbl = has_hangul_words or any(
                        "\uac00" <= ch <= "\ud7a3"
                        for c_item in table.get("cells", ())
                        for ch in str(c_item.get("text") or "")
                    )
                    if apple_vision_rescue(table, crop, is_korean=is_ko_tbl) > 0:
                        origin = f"{origin}+vision" if origin != "none" else "vision"
                if origin != "pdf":
                    from parsing_agent.cell_ocr import clean_scan_cell_text

                    for c_item in table.get("cells", ()):
                        raw_txt = str(c_item.get("text") or "")
                        cleaned_txt = clean_scan_cell_text(
                            raw_txt,
                            is_header=bool(c_item.get("header") or c_item.get("row") == 0),
                        )
                        if (cleaned_txt or re.fullmatch(r"[|│┃｜\s]+", raw_txt)) and cleaned_txt != raw_txt:
                            c_item["text"] = cleaned_txt
                if not geom_enhanced and not rules["columns"]:
                    _join_unit_header(table)
                for cell in table["cells"]:
                    if rotated:
                        l, t, r, b = cell["bbox"]
                        cell["bbox"] = [t, crop.width - r, b, crop.width - l]
                        table["rotation_clockwise"] = 90
                    px_box = [
                        value + (x, y)[i % 2]
                        for i, value in enumerate(cell["bbox"])
                    ]
                    if prep_meta.skew_angle_deg:
                        px_box = unrotate_bbox(
                            px_box, prep_meta.skew_angle_deg, prep_meta.original_size
                        )
                    cell["bbox"] = [
                        round(val / (sx, sy)[i % 2], 2)
                        for i, val in enumerate(px_box)
                    ]
                raw_tbox = (
                    unrotate_bbox(box, prep_meta.skew_angle_deg, prep_meta.original_size)
                    if prep_meta.skew_angle_deg
                    else box
                )
                table.update(
                    model_shape=raw_shape,
                    pixel_rules=rules,
                    page=index + 1,
                    bbox=[round(v / (sx, sy)[i % 2], 2) for i, v in enumerate(raw_tbox)],
                    detection_score=score,
                    text_source=origin,
                    route=route.trace(),
                    page_size=[rect.width, rect.height],
                    **(
                        {"deskew_degrees": prep_meta.skew_angle_deg}
                        if prep_meta.skew_angle_deg
                        else {}
                    ),
                    **(
                        {"red_stamp_pixels_masked": prep_meta.red_stamp_pixels_masked}
                        if prep_meta.red_stamp_pixels_masked
                        else {}
                    ),
                )
                report["tables"].append(table)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--download-english", action="store_true")
    parser.add_argument("--download-korean", action="store_true")
    parser.add_argument("--recover-tables", action="store_true")
    parser.add_argument("--cropped", action="store_true")
    parser.add_argument("--ocr-lang")
    parser.add_argument("--max-pages", type=int, default=5)
    parser.add_argument("--max-tables", type=int, default=10)
    parser.add_argument("--html", action="store_true")
    args = parser.parse_args()
    if args.download:
        download(args.models)
    if args.download_english:
        from parsing_agent.cell_ocr import download as download_cells

        download_cells(args.models, "english")
    if args.download_korean:
        from parsing_agent.cell_ocr import download as download_korean

        download_korean(args.models)
    if args.input:
        report = analyze(
            args.input,
            args.models,
            cropped=args.cropped,
            ocr_lang=args.ocr_lang,
            max_pages=args.max_pages,
            max_tables=args.max_tables,
        )
        print(
            "\n".join(as_html(t) for t in report["tables"])
            if args.html
            else json.dumps(report, ensure_ascii=False, indent=2)
        )
    elif not args.download and not args.download_korean and not args.download_english:
        parser.error("Supply an input or --download")


if __name__ == "__main__":
    main()
