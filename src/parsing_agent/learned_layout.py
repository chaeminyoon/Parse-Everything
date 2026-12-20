"""Optional offline PyMuPDF layout pass. No imports that activate layout in the parser."""

import argparse
import hashlib
import itertools
import json
import math
from pathlib import Path


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def load(path, folder):
    if not folder:
        return {}
    key = digest(path)
    target = Path(folder) / (key + ".json")
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf8"))
        if data["sha256"] != key or data["version"] != 1:
            return {}
        pages = data["pages"]
        if not isinstance(pages, dict):
            return {}
        for blocks in pages.values():
            if not isinstance(blocks, list) or len(blocks) > 3000:
                return {}
            for x, y, r, b, kind in blocks:
                if (
                    not isinstance(kind, str)
                    or not all(math.isfinite(v) for v in (x, y, r, b))
                    or x >= r
                    or y >= b
                ):
                    return {}
        return pages
    except (KeyError, OSError, TypeError, ValueError, OverflowError):
        return {}


def furniture(lines, blocks, height, body):
    margins = [
        (x, y, r, b)
        for x, y, r, b, k in blocks
        if (k == "page-header" and b <= 0.14 * height)
        or (k == "page-footer" and y >= 0.86 * height)
    ]
    notes = set()
    for line in lines:
        x, y, r, b = line.bbox
        if body and line.max_font_size > 1.15 * body:
            continue
        if any(
            l - 2 <= x and r <= right + 2 and top <= (y + b) / 2 <= bottom
            for l, top, right, bottom in margins
        ):
            notes.add(id(line))
    return notes if len(notes) < len(lines) * 0.4 else set()


def rank(elements, blocks):
    """Use model order only if every element has a unique containing region."""
    if not blocks or not elements or any(e[4] == "table" for e in elements):
        return elements
    keys = []
    for y, x, b, r, kind, _ in elements:
        u, v = (x + r) / 2, (y + b) / 2
        hits = [
            j
            for j, (l, t, right, bottom, k) in enumerate(blocks)
            if l <= u <= right and t <= v <= bottom
        ]
        if len(hits) != 1:
            return elements
        keys.append(hits[0])
    ordered = [elements[j] for j in sorted(range(len(keys)), key=keys.__getitem__)]
    # Reject a jump back up inside the same column.
    for prev, cur in itertools.pairwise(ordered):
        if prev[0] > cur[2] and abs(prev[1] - cur[1]) < 10:
            return elements
    return ordered


def export(path, folder):
    import pymupdf
    import pymupdf.layout

    key = digest(path)
    pages = {}
    with pymupdf.open(path) as doc:
        for page in doc:
            if page.rotation:
                continue
            page.get_layout()
            if page.layout_information:
                pages[str(page.number + 1)] = page.layout_information
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (key + ".json")
    target.write_text(
        json.dumps({"sha256": key, "version": 1, "pages": pages}), encoding="utf8"
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("folder", type=Path)
    cli.add_argument("inputs", nargs="+", type=Path)
    args = cli.parse_args()
    for path in args.inputs:
        export(path, args.folder)


def inside_paragraph(box, blocks):
    x, y, r, b = box
    return any(
        k == "text"
        and l - 2 <= x
        and right + 2 >= r
        and top <= (y + b) / 2 <= bottom
        and bottom - top >= 1.8 * (b - y)
        for l, top, right, bottom, k in blocks
    )
