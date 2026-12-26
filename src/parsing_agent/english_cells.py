"""Optional image-only English recognition and secondary table proposals."""

import re
import subprocess
from itertools import pairwise

from parsing_agent.cell_ocr import REPO, REVISION, _read, _read_batch, _session


def _runs(mask):
    import numpy as np

    indices = np.flatnonzero(mask)
    return [
        (int(g[0]), int(g[-1]))
        for g in np.split(indices, np.where(np.diff(indices) > 3)[0] + 1)
        if g.size
    ]


def ruled_forms(image):
    """Locate regular, closed rows under a shaded header on scanned forms."""
    try:
        import numpy as np
    except ImportError:
        return

    ink = np.asarray(image.convert("L")) < 165
    bands = _runs(ink.mean(1) > 0.41)
    for i, (top, end) in enumerate(bands):
        if end - top < 12:
            continue
        edges = [end]
        for a, b in bands[i + 1 :]:
            if b - a > 6 or a - edges[-1] < 12:
                break
            if len(edges) > 1 and abs((a + b) // 2 - edges[-1] - (edges[1] - end)) > 4:
                break
            edges.append((a + b) // 2)
        if len(edges) < 4:
            continue
        height = edges[1] - end
        if end - top < height * 0.7:
            continue
        edges.insert(0, max(top, end - height))
        xs = [
            (a + b) // 2
            for a, b in _runs(ink[end + 2 : edges[-1]].mean(0) > 0.70)
            if b - a <= 6
        ]
        if len(xs) < 3 or xs[-1] - xs[0] < image.width * 0.4 or min(np.diff(xs)) < 14:
            continue
        if any(
            ink[y - 2 : y + 3, xs[0] : xs[-1]].mean(1).max() < 0.7 for y in edges[1:]
        ):
            continue
        yield [xs[0], edges[0], xs[-1], edges[-1]], (xs, edges)


def form_grid(axes, x, y):
    xs, ys = axes
    items = [
        ("table column", 1, [a - x, ys[0] - y, b - x, ys[-1] - y])
        for a, b in pairwise(xs)
    ]
    items.extend(
        ("table row", 1, [xs[0] - x, a - y, xs[-1] - x, b - y]) for a, b in pairwise(ys)
    )
    items.append(
        ("table column header", 1, [xs[0] - x, ys[0] - y, xs[-1] - x, ys[1] - y])
    )
    return items


def _runs_from_indices(indices: list[int]) -> list[tuple[int, int]]:
    if not indices:
        return []
    runs: list[tuple[int, int]] = []
    start = prev = indices[0]
    for idx in indices[1:]:
        if idx - prev > 3:
            runs.append((start, prev))
            start = idx
        prev = idx
    runs.append((start, prev))
    return runs


def upright_evidence(image, box):
    """Veto rotation only for repeated horizontal baselines with clear whitespace."""
    try:
        import numpy as np
    except ImportError:
        gray = image.crop(tuple(map(round, box))).convert("L")
        w, h = gray.size
        if min(w, h) < 80:
            return False
        raw = gray.tobytes()
        row_counts = [0] * h
        col_counts = [0] * w
        for y in range(h):
            base = y * w
            rc = 0
            for x in range(w):
                if raw[base + x] < 170:
                    rc += 1
                    col_counts[x] += 1
            row_counts[y] = rc
        row_dens = [c / w for c in row_counts]
        col_dens = [c / h for c in col_counts]
        r_bands = _runs_from_indices([i for i, d in enumerate(row_dens) if d > 0.016])
        c_bands = _runs_from_indices([i for i, d in enumerate(col_dens) if d > 0.016])
        rows = sum(5 <= b - a <= 45 for a, b in r_bands)
        cols = sum(5 <= b - a <= 45 for a, b in c_bands)
        white = sum(1 for d in row_dens if d < 0.004) / h
        vertical = sum(1 for d in col_dens if d < 0.004) / w
        return rows >= 10 and rows > cols * 1.4 and white > 0.14 and white > vertical * 0.55

    ink = np.asarray(image.crop(tuple(map(round, box))).convert("L")) < 170
    if min(ink.shape) < 80:
        return False

    def strength(mask):
        density = mask.mean(1)
        bands = _runs(density > 0.016)
        return sum(5 <= b - a <= 45 for a, b in bands), float((density < 0.004).mean())

    rows, white = strength(ink)
    cols, vertical = strength(ink.T)
    return rows >= 10 and rows > cols * 1.4 and white > 0.14 and white > vertical * 0.55


def regions(image, root, predict, *, recover=False):
    from parsing_agent.image_tables import _overlap

    found = []

    def add(kind, confidence, box, axes=None):
        area = (box[2] - box[0]) * (box[3] - box[1])
        for _, _, b, _ in found:
            if _overlap(box, b, 0) * _overlap(box, b, 1) > 0.6 * min(
                area, (b[2] - b[0]) * (b[3] - b[1])
            ):
                return
        found.append((kind, confidence, box, axes))

    for box, axes in ruled_forms(image):
        add("table", None, box, axes)
    for k, s, b in predict(image, root, "detector"):
        if s >= 0.8 or (s >= 0.53 and not found and k == "table"):
            add(k, s, b)
    if recover and found:
        # Mask confident detections for one extra pass on sparse pages.
        area = sum((b[2] - b[0]) * (b[3] - b[1]) for _, _, b, _ in found)
        if area < 0.24 * image.width * image.height:
            masked = image.copy()
            for _, _, box, _ in found:
                masked.paste("white", tuple(map(round, box)))
            for k, s, b in predict(masked, root, "detector"):
                if k == "table" and s >= 0.92:
                    add(k, s, b)
        found = [
            (
                "table" if k == "table rotated" and upright_evidence(image, b) else k,
                s,
                b,
                axes,
            )
            for k, s, b, axes in found
        ]
    if not found:
        w, h = image.size
        for x in (0, int(0.43 * w)):
            for y in (0, int(0.43 * h)):
                tile = image.crop(
                    (x, y, min(w, x + round(0.57 * w)), min(h, y + round(0.57 * h)))
                )
                for k, s, b in predict(tile, root, "detector"):
                    if (
                        k == "table"
                        and s >= 0.6
                        and b[0] > 2
                        and b[1] > 2
                        and b[2] < tile.width - 2
                        and b[3] < tile.height - 2
                    ):
                        add(
                            k,
                            s,
                            [
                                a + offset
                                for a, offset in zip(b, [x, y] * 2, strict=True)
                            ],
                        )
    return sorted(found, key=lambda t: (t[2][1], t[2][0]))


def _ink(z):
    import numpy as np

    if min(z.shape) < 4:
        return None
    z = z.copy()
    bg = float(np.median(z))
    if bg < 175 and z.max() > bg + 45:
        z = np.clip(
            (float(z.max()) - z.astype(float)) * 255 / (float(z.max()) - bg), 0, 255
        ).astype("uint8")
        z[:, (z < 170).mean(0) > 0.88] = 255
        z[(z < 170).mean(1) > 0.88, :] = 255
    z[z.mean(1) < 86, :] = 255
    z[:, z.mean(0) < 86] = 255
    # Strip anti-aliased horizontal rules clinging to the top/bottom 4px edge of a cell crop
    edge_h = min(4, z.shape[0] // 4)
    if edge_h > 0:
        for row_idx in (*range(edge_h), *range(z.shape[0] - edge_h, z.shape[0])):
            if (z[row_idx] < 185).mean() > 0.75:
                z[row_idx, :] = 255
    yy, xx = np.where(z < min(185, float(np.median(z)) - 45))
    if len(xx) < 6 or np.ptp(yy) < 3:
        return None
    return z[yy.min() : yy.max() + 1, xx.min() : xx.max() + 1]


def marker(z):
    """An isolated narrow hollow lozenge after a text label."""
    import numpy as np

    ink = z < 140
    runs = _runs(ink.any(0))
    if len(runs) < 2:
        return False
    left, right = runs[-1]
    part = ink[:, left : right + 1]
    part = part[part.any(1)]
    h, w = part.shape
    if h < 12 or not 0.42 < w / h < 0.78 or left - runs[-2][1] < h * 0.25:
        return False
    width = w - part.argmax(1) - part[:, ::-1].argmax(1)
    mid = width[h // 3 : 2 * h // 3]
    return bool(
        mid.mean() > 0.74 * w
        and width[:2].mean() < 0.51 * w
        and width[-2:].mean() < 0.51 * w
        and not part[h // 2, w // 2]
        and np.mean(np.diff(width[: h // 2]) >= 0) > 0.75
        and np.mean(np.diff(width[h // 2 :]) <= 0) > 0.75
    )


def choose(raw, opts, *, decimal=False):
    text, conf = max(opts, key=lambda p: p[1])
    clean = raw.strip().strip("|").strip()
    if re.fullmatch(r"[—−–]\d+(?:\.\d+)?", clean):
        clean = "-" + clean[1:]
    if not text or conf < 0.70 or clean == text:
        return clean
    if (
        clean.isalpha()
        and re.fullmatch(r"[0-9]+[A-Za-z]{2,}", text)
        and conf > 0.94
        and len(opts) == 2
        and opts[0][0].casefold() == opts[1][0].casefold()
    ):
        return text
    if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)*", clean):
        if len(opts) == 2 and opts[0][0] == opts[1][0]:
            min_p = min(p for _, p in opts)
            max_p = max(p for _, p in opts)
            if (
                decimal
                and clean.isdigit()
                and re.fullmatch(r"\d*\.\d+", text)
                and text.replace(".", "") == clean
                and (min_p > 0.90 or (max_p >= 0.94 and min_p >= 0.80))
            ):
                return text
            if (
                min_p > 0.90
                and decimal
                and text.startswith("+")
                and len(text) == len(clean)
                and text[1:] == clean[1:]
                and clean.startswith("4")
                and "." in text
            ):
                return text
            if (
                min_p > 0.90
                and clean.isdigit()
                and len(text) >= len(clean) >= 8
                and len(text) - len(clean) <= 1
                and re.fullmatch(r"[A-Z0-9]+", text)
                and len(re.findall("[A-Z]", text)) >= 2
            ):
                return text
        if (
            len(opts) == 2
            and opts[0][0] == opts[1][0]
            and min(p for _, p in opts) > 0.95
            and text.endswith(clean)
            and text[: -len(clean)].isdigit()
            and "." in clean
        ):
            return text
        return clean
    if (
        clean.isalpha()
        and text.endswith(clean)
        and text[: -len(clean)].strip().isdigit()
    ):
        return clean
    if (
        clean.count("(") == clean.count(")")
        and text.count("(") != text.count(")")
        and len(clean) > 4
    ):
        return clean
    # Reject stray brackets and case noise at a crop boundary. A capital
    # inside a title-cased word is often a ruling stroke read as I.
    if clean.isalpha() and text.strip("[]{}|") == clean:
        return clean
    if (
        clean.istitle()
        and len(clean.split()) >= 2
        and len(text.split()) == len(clean.split())
        and len(text) > len(clean)
        and re.fullmatch(r"[A-Za-z ]+", text)
        and not text.istitle()
        and any(a == b for a, b in zip(clean.split(), text.split(), strict=True))
    ):
        return clean
    # Isolated letter disagreements in an otherwise intact phrase are
    # unreliable on tight crops. Retain the full-table transcription.
    if (
        len(clean) == len(text)
        and re.fullmatch(r"[A-Za-z]+(?: [A-Za-z]+)+", clean)
        and re.fullmatch(r"[A-Za-z]+(?: [A-Za-z]+)+", text)
        and sum(a != b for a, b in zip(clean, text, strict=True)) == 1
    ):
        return clean
    if len(clean) == 1 and clean.casefold() == text.casefold():
        return clean
    if (
        not clean
        or clean in {"_", "="}
        or conf >= 0.97
        or (len(opts) > 1 and opts[0][0] == opts[1][0] and conf >= 0.88)
    ):
        return text
    return clean


def light_text(z):
    import numpy as np
    from PIL import Image, ImageOps

    from parsing_agent.image_tables import _ocr

    bg = float(np.median(z))
    if bg >= 175 or z.max() < bg + 45:
        return ""
    ink = z > bg + (float(z.max()) - bg) * 0.45
    ink[:, ink.mean(0) > 0.78] = False
    ink[ink.mean(1) > 0.78, :] = False
    _, xx = np.where(ink)
    if len(xx) < 20:
        return ""
    img = ImageOps.expand(
        Image.fromarray((~ink).astype("uint8") * 255), border=10, fill=255
    )
    words = _ocr(img.resize((img.width * 2, img.height * 2)), "eng")
    return " ".join(t for _, _, t in words if any(c.isalnum() for c in t))


def _wrapped_lines(z):
    """Require distinct baselines with comparable glyph heights."""
    import numpy as np

    if z.shape[0] < 15:
        return []
    ink = z < min(185, float(np.median(z)) - 45)
    bands = _runs(ink.sum(1) >= 2)
    if not 2 <= len(bands) <= 6:
        return []
    heights = [b - a + 1 for a, b in bands]
    if min(heights) < 6 or max(heights) > 2 * min(heights):
        return []
    lines = []
    for a, b in bands:
        xs = np.flatnonzero(ink[a : b + 1].any(0))
        if xs[-1] - xs[0] < b - a:
            return []
        lines.append(z[a : b + 1, xs[0] : xs[-1] + 1])
    return lines


def _wrapped_choice(original, reads):
    if not reads or any(not t or score < 0.86 for t, score in reads):
        return original
    text = " ".join(t.strip() for t, _ in reads)
    text = re.sub(r"([a-z]{3,})-\s+([a-z]{2,})", r"\1\2", text)
    text = re.sub(r"(?<=[a-zA-Z]-) (?=[a-z])", "", text)

    # Only extend a transcription when its existing words survive.
    def key(s):
        return "".join(s.casefold().split())

    if key(original) == key(text):
        return text if "- " in original else original
    if re.search(r"\d", text + original):
        return original
    if len(text) < 8 or min(p for _, p in reads) < 0.93:
        return original
    if key(original) in key(text) or key(original).replace("—", "") == key(text):
        return text
    return original


def enrich(table, crop, folder):
    from collections import Counter
    import numpy as np

    model, dictionary = _session(folder)
    pixels = np.asarray(crop.convert("L"))
    dec_re = re.compile(r"(?:^|[<>+\-−])\d*\.\d+")
    decimals = Counter(
        c["column"] for c in table["cells"] if dec_re.search(str(c.get("text") or ""))
    )

    # Collect valid cell crops once for width-bucketed batch ONNX inference
    entries = []
    for cell in table["cells"]:
        x, y, r, b = map(round, cell["bbox"])
        z = _ink(pixels[max(0, y + 2) : b - 2, max(0, x + 2) : r - 2])
        if z is None:
            continue
        entries.append((cell, z, x, y, r, b))

    # Batch Pass 1 (padding=3)
    pass1 = _read_batch([(z, 3) for _, z, _, _, _, _ in entries], model, dictionary)

    # Include high-confidence Pass-1 decimals in per-column decimal evidence
    for (cell, _, _, _, _, _), (p1_text, p1_conf) in zip(entries, pass1, strict=True):
        if p1_conf >= 0.90 and re.fullmatch(r"[+-]?\d*\.\d+", p1_text):
            if not dec_re.search(str(cell.get("text") or "")):
                decimals[cell["column"]] += 1

    # Batch Pass 2 (padding=6) only for cells whose Pass-1 differs from Tesseract raw text
    retry_indices = [
        idx
        for idx, ((cell, _, _, _, _, _), (p1_text, _)) in enumerate(
            zip(entries, pass1, strict=True)
        )
        if p1_text != cell["text"]
    ]
    pass2_list = _read_batch(
        [(entries[idx][1], 6) for idx in retry_indices], model, dictionary
    )
    pass2_map = dict(zip(retry_indices, pass2_list, strict=True))

    # Resolve Pass 1/2 choices, light_text (dark-bg header rescue), and collect wrapped lines
    intermediate = []
    wrapped_flat = []
    wrapped_owners: list[tuple[int, int]] = []
    line_budget = 64
    budget = 10
    for idx, ((cell, z, x, y, r, b), p1_pred) in enumerate(
        zip(entries, pass1, strict=True)
    ):
        raw = cell["text"]
        opts = [p1_pred]
        if idx in pass2_map:
            opts.append(pass2_map[idx])
        choice = choose(raw, opts, decimal=decimals[cell["column"]] >= 2)
        if cell.get("split_from_baselines") and raw:
            choice = raw
        if re.search(r"\d\. +\d+([a-zA-Z]+)\b", choice):
            choice = re.sub(r"(?<=\d\.) +(?=\d+[a-zA-Z]+\b)", "", choice)
        if re.search(r"[a-zA-Z]{2,} [0O>o]$", raw) and marker(z):
            choice = raw[:-1] + "◊"
        alt = ""
        if (
            budget
            and cell["row"] < 3
            and not raw
            and min(b - y, r - x) > 6
            and np.median(pixels[y + 1 : b - 1, x + 1 : r - 1]) < 175
        ):
            budget -= 1
            try:
                alt = light_text(pixels[y + 1 : b - 1, x + 1 : r - 1])
            except (OSError, subprocess.SubprocessError):
                pass
            if alt and (
                not choice
                or len(alt) > 10
                or (alt.isalpha() and len(alt) >= len(choice))
            ):
                choice = alt
        if line_budget and not alt and not cell.get("split_from_baselines"):
            lines = _wrapped_lines(z)
            if lines and len(lines) <= line_budget:
                line_budget -= len(lines)
                wrapped_flat.extend((line, 3) for line in lines)
                wrapped_owners.append((idx, len(lines)))
        intermediate.append((cell, choice, opts, alt))

    # Batch Pass 3: wrapped multi-line strips
    wrapped_preds = (
        _read_batch(wrapped_flat, model, dictionary) if wrapped_flat else []
    )
    wrapped_map: dict[int, list[tuple[str, float]]] = {}
    cursor = 0
    for owner_idx, count in wrapped_owners:
        wrapped_map[owner_idx] = wrapped_preds[cursor : cursor + count]
        cursor += count

    pending = []
    for idx, (cell, choice, opts, alt) in enumerate(intermediate):
        reads = wrapped_map.get(idx, [])
        if reads:
            updated = _wrapped_choice(choice, reads)
            if updated != choice:
                choice = updated
            else:
                reads = []
        pending.append((cell, choice, opts, alt, reads))
    for cell, text, opts, alt, reads in pending:
        cell["ocr"] = {
            "original": cell["text"],
            "alternatives": opts,
            "selection": "original"
            if text == cell["text"]
            else "recognizer"
            if text in [t for t, _ in opts]
            else "normalized",
        }
        if reads:
            cell["ocr"].update(selection="lines", lines=reads)
        if alt:
            cell["ocr"]["inverted_tesseract"] = alt
            if text == alt:
                cell["ocr"]["selection"] = "inverted_tesseract"
        cell["text"] = text
    table["cell_recognizer"] = {
        "repo": REPO,
        "revision": REVISION,
        "language": "english",
    }


def split_double_rows(table, words):
    """Split an unusually tall row only on aligned baselines in every column."""
    from statistics import median

    n = table["columns"]
    if (
        not 2 <= n <= 5
        or table["rows"] < 8
        or any(c["rowspan"] != 1 for c in table["cells"])
    ):
        return
    cells = table["cells"]
    step = median(c["bbox"][3] - c["bbox"][1] for c in cells)
    total = 0
    groups = [[] for _ in range(table["rows"])]
    for c in cells:
        groups[c["row"]].append(c)
    result = []
    for row in range(table["rows"]):
        group = groups[row]
        _, top, _, bottom = group[0]["bbox"]
        chunks = [group]
        if (
            len(group) == n
            and 1.28 * step < bottom - top < 2.4 * step
            and not group[0]["header"]
        ):
            mid = (top + bottom) / 2
            chunks = [[], []]
            for c in group:
                x, _, r, _ = c["bbox"]
                for k, (y, b) in enumerate(((top, mid), (mid, bottom))):
                    tokens = [
                        (u, v, t) for u, v, t in words if x <= u < r and y <= v < b
                    ]
                    if not tokens or any(
                        abs(v - (y + b) / 2) > 0.36 * step for _, v, _ in tokens
                    ):
                        continue
                    chunks[k].append(
                        {
                            **c,
                            "split_from_baselines": True,
                            "bbox": [x, y, r, b],
                            "text": " ".join(t for _, _, t in sorted(tokens)),
                        }
                    )
            if not all(len(part) == n for part in chunks):
                chunks = [group]
        for chunk in chunks:
            for c in chunk:
                c["row"] = total
            total += 1
            result.extend(chunk)
    table["cells"] = result
    table["rows"] = total


def reject_false_spans(items, words):
    """Ignore tall or wide populated merges when separate cells contradict them."""
    from parsing_agent.image_tables import _members, _tracks

    num_re = re.compile(r"[-+−△(]?\d[\d,.]*%?\)?")
    rows = _tracks(items, "table row", 1)
    cols = _tracks(items, "table column", 0)
    header_boxes = [b for k, _, b in items if k == "table column header"]
    if header_boxes:
        header_bottom = max(b[3] for b in header_boxes)
    elif rows:
        header_bottom = rows[0][3]
    else:
        header_bottom = 0.0
    valid = []
    for kind, s, b in items:
        if kind in ("table spanning cell", "table projected row header"):
            row_members = _members(b, rows, 1)
            if kind == "table spanning cell" and len(row_members) >= 4:
                lines = {
                    i
                    for i, r in enumerate(rows)
                    if any(
                        b[0] <= x < b[2] and max(b[1], r[1]) <= y < min(b[3], r[3])
                        for x, y, _ in words
                    )
                }
                if len(lines) >= 4:
                    continue
            col_members = _members(b, cols, 0)
            if len(col_members) >= 3 and b[3] > header_bottom + 2:
                has_wide_numeric_row = False
                for r_idx in row_members:
                    r_box = rows[r_idx]
                    ry0, ry1 = r_box[1], r_box[3]
                    if ry1 <= ry0:
                        continue
                    numeric_cols = set()
                    for c_idx in col_members:
                        c_box = cols[c_idx]
                        cx0 = max(b[0], c_box[0])
                        cx1 = min(b[2], c_box[2])
                        if cx1 <= cx0:
                            continue
                        if any(
                            cx0 <= x < cx1
                            and ry0 <= y < ry1
                            and num_re.fullmatch(str(tok).strip())
                            for x, y, tok in words
                        ):
                            numeric_cols.add(c_idx)
                    if len(numeric_cols) >= 3:
                        has_wide_numeric_row = True
                        break
                if has_wide_numeric_row:
                    continue
        valid.append((kind, s, b))
    return valid
