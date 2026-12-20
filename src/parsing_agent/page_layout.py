"""Geometry evidence for native PDF prose. Coordinates are in page points."""

import re
from bisect import bisect_right
from statistics import median


def gutters(lines, width):
    """Find valleys with sustained text on both sides, ignoring narrow table cells."""
    long = [
        line.bbox
        for line in lines
        if len(line.text) >= 16
        and line.bbox[2] - line.bbox[0] >= width * 0.15
        and line.bbox[3] > line.bbox[1]
    ]
    if width <= 0 or len(long) < 10:
        return ()
    height = median(b[3] - b[1] for b in long)

    # Sample a fixed number of positions. Require overlapping vertical extents.
    def cut(lo, hi):
        candidates = []
        for step in range(lo, hi + 1):
            x = width * step / 100
            left = [b for b in long if b[2] <= x]
            right = [b for b in long if b[0] >= x]
            cross = len(long) - len(left) - len(right)
            if (
                min(len(left), len(right)) < max(5, len(long) * 0.15)
                or cross > len(long) * 0.18
            ):
                continue
            extent = min(max(b[3] for b in group) for group in (left, right)) - max(
                min(b[1] for b in group) for group in (left, right)
            )
            if extent < 4 * height:
                continue
            near = sum(x - width * 0.08 <= b[2] <= x for b in left)
            starts = sum(x <= b[0] <= x + width * 0.08 for b in right)
            if min(near, starts) < 3:
                continue
            candidates.append((cross, -min(near, starts), abs(step - (lo + hi) / 2), x))
        return min(candidates)[-1] if candidates else None

    a, b = cut(27, 40), cut(60, 73)
    if a and b and sum(x >= a and r <= b for x, _, r, _ in long) >= 5:
        return (a, b)
    center = cut(39, 61)
    return (center,) if center else ()


def order_bands(elements, cuts):
    """Read columns within each band. Emit each full-width divider once."""
    columns = [[] for _ in range(len(cuts) + 1)]
    result = []

    def flush():
        for col in columns:
            result.extend(col)
            col.clear()

    for item in sorted(elements, key=lambda v: (round(v[0], 1), v[1])):
        _, x, _, r, _, _ = item
        if any(x + 4 < c < r - 4 for c in cuts):
            flush()
            result.append(item)
        else:
            columns[bisect_right(cuts, (x + r) / 2)].append(item)
    flush()
    return result


_PAGE = re.compile(r"(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?", re.IGNORECASE)
_PUBLICATION = re.compile(r"\b(?:ISSN|ISBN|DOI|copyright)\b|©|https?://", re.IGNORECASE)


def margin_notes(lines, height, body):
    """Separate isolated running furniture. Preserve the original in metadata."""
    if len(lines) < 10 or not body:
        return set()
    notes = set()
    for top in (True, False):

        def bounds(line, top=top):
            _, y, _, b = line.bbox
            return (y, b) if top else (height - b, height - y)

        ordered = sorted(lines, key=bounds)
        band = []
        end = 0
        for line in ordered:
            y, b = bounds(line)
            if band and y - end > max(7, body * 0.8):
                break
            if b > height * 0.11:
                band = []
                break
            band.append(line)
            end = max(end, b)
        if not band or len(band) > 7 or len(ordered) - len(band) < 7:
            continue
        numbers = [line for line in band if _PAGE.fullmatch(line.text.strip())]
        publication = any(_PUBLICATION.search(line.text) for line in band)
        if not (numbers or publication):
            continue
        for line in band:
            text = line.text.strip()
            if len(text) > 145 or line.max_font_size > body * 1.03:
                continue
            if re.match(r"^(?:\d+[.)]|chapter\b|section\b)", text, re.IGNORECASE):
                continue
            aligned = any(abs(n.bbox[3] - line.bbox[3]) <= body * 0.45 for n in numbers)
            if not aligned and not (
                _PUBLICATION.search(text) and line.max_font_size < body * 0.96
            ):
                continue
            if re.search(r"\d[,.]\d|[%$€₩]", text) and not _PUBLICATION.search(text):
                continue
            if line.is_bold and not publication and line.max_font_size >= body:
                continue
            if not _PAGE.fullmatch(text):
                notes.add(id(line))
    return notes
