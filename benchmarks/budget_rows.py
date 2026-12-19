"""Calibrate row alignment on the MOF 2022 budget proposal, physical page 2."""

import argparse
import re
from bisect import bisect
from hashlib import sha256
from itertools import pairwise
from pathlib import Path

import fitz

from parsing_agent.fast_vector_tables import aligned_lines

SHA = "6af9750fbb0bfe51b7d1ba2dbd5db4cd92bb7229f7fe8922d2818c28d415349d"
ROWS = [
    ("• 수산·어촌", "26,736 27,095 28,005 1,269 4.7"),
    ("• 해운·항만", "21,099 21,164 20,074 △1,025 △4.9"),
    ("• 해양·환경", "11,699 11,699 12,834 1,135 9.7"),
    ("• 기타", "2,093 2,093 2,150 57 2.7"),
    ("(R&D)", "7,825 7,825 8,262 437 5.6"),
    ("(정보화)", "502 502 580 78 15.5"),
]
BANDS = [152, 167, 183, 198, 214, 229, 245]


def fit(page):
    scores = {}
    for tolerance in (0.5, 1, 2, 3, 4, 6):
        score = 0
        for start, end in [(0, 4), (4, 6)]:
            words = page.get_text("words", clip=(68, BANDS[start], 535, BANDS[end]))
            expected = [[label, *values.split()] for label, values in ROWS[start:end]]
            for drift in [0, 1, 2, 4, 6]:
                buckets = [[] for _ in range(6)]
                for x, y, right, _, text, *_ in words:
                    c = bisect([194, 272, 350, 428, 491], (x + right) / 2)
                    buckets[c].append((y + (drift if c == 5 else 0), x, text))
                lines = aligned_lines(buckets, tolerance)
                actual = (
                    [
                        list(r)
                        for r in zip(*(v.splitlines() for v in lines), strict=True)
                    ]
                    if lines
                    else []
                )
                if drift <= 2:
                    score += sum(
                        5 if row == truth else -10
                        for row, truth in zip(actual, expected)
                    )
                elif actual:
                    score -= 10 * len(expected)
        scores[tolerance] = score
    if max(scores.values()) <= 0:
        raise ValueError("no positive alignment")
    return max(scores, key=scores.get), scores


def evaluate(outputs):
    correct = exact = 0
    for (_, truth), out in zip(ROWS, outputs, strict=True):
        tokens = re.findall(r"[△+-]?\d+(?:,\d{3})*(?:\.\d+)?", out)
        correct += sum(a == b for a, b in zip(tokens, truth.split()))
        exact += tokens == truth.split()
    return correct, exact


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    if sha256(args.pdf.read_bytes()).hexdigest() != SHA:
        raise ValueError("unexpected source")
    with fitz.open(args.pdf) as doc:
        print(fit(doc[1]))
        args.folder.mkdir(exist_ok=True, parents=True)
        for i, (a, b) in enumerate(pairwise(BANDS)):
            doc[1].get_pixmap(matrix=fitz.Matrix(4, 4), clip=(194, a, 534, b)).save(
                args.folder / f"c{i}.png"
            )
    for kind in ("ocr", "vlm"):
        files = [args.folder / f"c{i}.png.{kind}" for i in range(len(ROWS))]
        if all(p.exists() for p in files):
            print(kind, evaluate([p.read_text() for p in files]))
