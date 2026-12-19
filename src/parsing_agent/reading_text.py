"""Standalone plain-text reading view for pages with columns or no text layer."""

from __future__ import annotations

import subprocess
from pathlib import Path

import fitz

from parsing_agent.parsers import _order_page_elements


def blocks_in_order(page):
    width = page.rect.width
    # PDF generators sometimes group aligned lines from two columns into
    # one block. Split only when a real gutter separates the two sets.
    blocks = []
    for block in page.get_text(
        "dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    )["blocks"]:
        lines = []
        for line in block.get("lines", []):
            text = "".join(span["text"] for span in line["spans"])
            if text.strip():
                lines.append((*line["bbox"], text))
        if not lines:
            continue
        a = [line for line in lines if line[2] < width * 0.49]
        b = [line for line in lines if line[0] > width * 0.51]
        groups = (a, b) if a and b and len(a) + len(b) == len(lines) else (lines,)
        for group in groups:
            blocks.append(
                (
                    min(v[1] for v in group),
                    min(v[0] for v in group),
                    max(v[3] for v in group),
                    max(v[2] for v in group),
                    "text",
                    "\n".join(v[4] for v in group),
                )
            )
    left = [a for a in blocks if a[3] <= width * 0.56 and a[1] < width * 0.45]
    right = [a for a in blocks if a[1] >= width * 0.44 and a[3] > width * 0.55]
    columns = (
        len(left) >= 2
        and len(right) >= 2
        and min(max(v[2] for v in left), max(v[2] for v in right))
        > max(min(v[0] for v in left), min(v[0] for v in right))
    )
    ordered = _order_page_elements(blocks, page_width=width, is_multicolumn=columns)
    return "\n".join(b[-1].strip() for b in ordered)


def read_page(page, *, ocr_lang=None):
    text = blocks_in_order(page)
    if text.strip() or not ocr_lang:
        return text
    rect = page.rect
    scale = min(3, 3200 / max(rect.width, rect.height))
    pix = page.get_pixmap(
        matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False
    )
    return (
        subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", ocr_lang, "--psm", "3"],
            input=pix.tobytes("png"),
            capture_output=True,
            check=True,
            timeout=60,
        )
        .stdout.decode()
        .strip()
    )


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--ocr-lang")
    args = parser.parse_args()
    with fitz.open(args.input) as pdf:
        for page in pdf:
            print(read_page(page, ocr_lang=args.ocr_lang))


if __name__ == "__main__":
    main()
