"""Standalone plain-text reading view for pages with columns or no text layer."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import fitz

from parsing_agent.parsers import _find_column_gutters, _order_page_elements

_UNICODE_DEHYPHEN_NL_RE = re.compile(r"([^\W\d_]{2,})[-‐‑]\s*\n\s*([^\W\d_]{2,})")
_ENDASH_WRAP_RE = re.compile(r"([^\W\d_])–\s*\n\s*([^\W\d_])")
_QUOTE_TRANSLATE = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


def _normalize_reading_text(text: str) -> str:
    """Clean soft hyphens, line-wrap hyphenation, and typographic quotes for reading text."""
    if not text:
        return ""
    out = text.replace("\u00ad", "").translate(_QUOTE_TRANSLATE)
    out = _UNICODE_DEHYPHEN_NL_RE.sub(r"\1\2", out)
    out = _ENDASH_WRAP_RE.sub(r"\1–\2", out)
    return out


def _join_line_spans(spans: list[dict]) -> str:
    parts: list[str] = []
    prev_x1: float | None = None
    prev_size = 10.0
    for span in spans:
        stext = str(span.get("text") or "")
        sbbox = span.get("bbox")
        if not stext:
            continue
        if not stext.strip():
            if parts and not parts[-1].endswith(" "):
                parts.append(" ")
            if sbbox and len(sbbox) >= 4:
                prev_x1 = float(sbbox[2])
            continue
        ssize = float(span.get("size") or 0.0)
        if (
            prev_x1 is not None
            and sbbox
            and len(sbbox) >= 4
            and parts
            and not parts[-1].endswith(" ")
            and not stext.startswith(" ")
        ):
            gap = float(sbbox[0]) - prev_x1
            if gap > max(1.4, (ssize or prev_size) * 0.16):
                parts.append(" ")
        parts.append(stext)
        if sbbox and len(sbbox) >= 4:
            prev_x1 = float(sbbox[2])
        if ssize > 0.0:
            prev_size = ssize
    return "".join(parts)


def _split_line_tuples(lines: list[tuple[float, float, float, float, str]], width: float) -> list[list[tuple[float, float, float, float, str]]]:
    if width <= 0 or len(lines) < 2:
        return [lines]
    narrow = [ln for ln in lines if (ln[2] - ln[0]) < width * 0.56]
    wide = [ln for ln in lines if (ln[2] - ln[0]) >= width * 0.56]
    if len(narrow) < 2:
        return [lines]

    left_lns = [ln for ln in narrow if ln[2] <= width * 0.505]
    right_lns = [ln for ln in narrow if ln[0] >= width * 0.495]
    if (
        left_lns
        and right_lns
        and len(left_lns) + len(right_lns) == len(narrow)
        and (min(ln[0] for ln in right_lns) - max(ln[2] for ln in left_lns)) >= max(4.0, width * 0.01)
    ):
        groups = [wide] if wide else []
        groups.extend([left_lns, right_lns])
        return groups

    lo_x, hi_x = width * 0.25, width * 0.75
    step = (hi_x - lo_x) / 80.0
    if step <= 0:
        return [lines]
    open_xs = [
        lo_x + i * step
        for i in range(81)
        if not any(ln[0] < (lo_x + i * step) - 1.5 and ln[2] > (lo_x + i * step) + 1.5 for ln in narrow)
    ]
    if not open_xs:
        return [lines]
    intervals: list[tuple[float, float]] = []
    start = prev = open_xs[0]
    for cx in open_xs[1:]:
        if cx - prev > step * 1.5:
            intervals.append((start, prev))
            start = cx
        prev = cx
    intervals.append((start, prev))
    min_gap = max(6.0, width * 0.015)
    cuts = [(a + b) * 0.5 for a, b in intervals if (b - a) >= min_gap]
    if not cuts:
        return [lines]
    chosen: list[float] = []
    for c in cuts:
        if not chosen or (c - chosen[-1]) >= width * 0.22:
            chosen.append(c)
        if len(chosen) == 2:
            break
    buckets: list[list[tuple[float, float, float, float, str]]] = [[] for _ in range(len(chosen) + 1)]
    for ln in narrow:
        mid = (ln[0] + ln[2]) * 0.5
        buckets[sum(1 for c in chosen if mid > c)].append(ln)
    non_empty = [b for b in buckets if b]
    if len(non_empty) >= 2:
        groups = [wide] if wide else []
        groups.extend(non_empty)
        return groups
    return [lines]


def blocks_in_order(page):
    width = page.rect.width
    # PDF generators sometimes group aligned lines from multiple columns into
    # one block. Split whenever clean vertical gutters separate the lines.
    blocks = []
    for block in page.get_text(
        "dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    )["blocks"]:
        lines = []
        for line in block.get("lines", []):
            text = _join_line_spans(line.get("spans", []))
            if text.strip():
                lines.append((*line["bbox"], text))
        if not lines:
            continue
        for group in _split_line_tuples(lines, width):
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
    ) or bool(_find_column_gutters(blocks, width))
    ordered = _order_page_elements(blocks, page_width=width, is_multicolumn=columns)
    return _normalize_reading_text("\n".join(b[-1].strip() for b in ordered))


def read_page(page, *, ocr_lang=None):
    text = blocks_in_order(page)
    if text.strip() or not ocr_lang:
        return text
    rect = page.rect
    scale = min(3, 3200 / max(rect.width, rect.height))
    pix = page.get_pixmap(
        matrix=fitz.Matrix(scale, scale), colorspace=fitz.csGRAY, alpha=False
    )
    env = dict(os.environ)
    env.setdefault("OMP_THREAD_LIMIT", "1")
    raw = (
        subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", ocr_lang, "--psm", "3"],
            input=pix.tobytes("png"),
            capture_output=True,
            check=True,
            timeout=60,
            env=env,
        )
        .stdout.decode()
        .strip()
    )
    return _normalize_reading_text(raw)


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
