"""Recognize adjacent detail/subtotal columns in Korean financial grids."""

import math
import re

_AMOUNT = re.compile(
    r"(?:[-–—]|[△−+-]?\d[\d,]*(?:\.\d+)?원?|\(\d[\d,]*(?:\.\d+)?원?\))"
)


def compact(value):
    return "".join(str(value or "").split())


def period_header(header):
    names = list(map(compact, header))
    return bool(
        names
        and names[0] == "과목"
        and len({n for n in names if re.fullmatch(r"제\d+(?:\([당전]\))?기(?:말)?", n)})
        >= 2
    )


def features(table, i):
    """Geometry and occupancy, with no issuer, year or magnitude inputs."""
    cells = table.cells
    width = table.col_count
    body = table.rows[1:]
    counts = [0] * 6
    for r, row in enumerate(body, 1):
        j = r * width + i
        a, b = cells[j : j + 2]
        left, right = map(compact, row[i : i + 2])
        counts[0] += bool(a and b and a != b)
        counts[1] += bool(left and not right)
        counts[2] += bool(right and not left)
        counts[3] += bool(left and right)
        counts[4] += bool(_AMOUNT.fullmatch(left))
        counts[5] += bool(_AMOUNT.fullmatch(right))
    return [
        int(bool(cells[i]) and cells[i] == cells[i + 1]),
        *[n / len(body) for n in counts],
    ]


def score(x):
    from parsing_agent._period_weights import LAYERS

    for weights, bias in LAYERS:
        z = [
            b + sum(a * w for a, w in zip(x, col, strict=True))
            for col, b in zip(weights, bias, strict=True)
        ]
        x = [max(0, v) for v in z]
    return 1 / (1 + math.exp(-z[0]))


def resolve_periods(table, rows):
    """Fail closed on ambiguity. Preserve the physical grid and original strings."""
    n = table.col_count
    start = n - 4
    if (
        start not in (1, 2)
        or len(rows) < 3
        or len(table.rows) != len(rows)
        or len(table.cells) != n * len(rows)
        or any(len(r) != n for r in [*rows, *table.rows])
        or not period_header(rows[0])
        or (start == 2 and compact(rows[0][1]) != "주석")
    ):
        return rows, []
    links = []
    for i in (start, start + 2):
        box = table.cells[i]
        if (
            not box
            or box != table.cells[i + 1]
            or table.cells[:n].count(box) != 2
            or compact(rows[0][i]) != compact(rows[0][i + 1])
        ):
            return rows, []
        for r, row in enumerate(rows[1:], 1):
            left, right = map(compact, row[i : i + 2])
            j = r * n + i
            a, b = table.cells[j : j + 2]
            if (left and right) or [left, right] != list(
                map(compact, table.rows[r][i : i + 2])
            ):
                return rows, []
            if (left or right) and (
                not _AMOUNT.fullmatch(left or right)
                or not a
                or not b
                or a[2] > b[0] + 1
                or abs(a[0] - box[0]) > 1
                or abs(b[2] - box[2]) > 1
            ):
                return rows, []
        x = features(table, i)
        confidence = score(x)
        if min(x[2], x[3]) <= 0 or confidence < 0.95:
            return rows, []
        links.append(
            {"columns": [i, i + 1], "bbox": list(box), "score": round(confidence, 6)}
        )
    return [
        row[:start] + [row[i] or row[i + 1] for i in (start, start + 2)] for row in rows
    ], links


def comparable_grid(reference, candidate):
    """Project source amounts independently of the classifier, only for a matching logical schema."""
    if not reference or not candidate:
        return reference
    head = reference[0]
    n = len(head)
    if n not in (5, 6) or len(candidate[0]) != n - 2 or not period_header(head):
        return reference
    if head[-3] or head[-1] or head[:-4] + head[-4::2] != candidate[0]:
        return reference
    projected = []
    for row in reference:
        if len(row) != n or (row[-4] and row[-3]) or (row[-2] and row[-1]):
            return reference
        if projected and any(
            cell and not _AMOUNT.fullmatch(compact(cell)) for cell in row[-4:]
        ):
            return reference
        projected.append(row[:-4] + [row[-4] or row[-3], row[-2] or row[-1]])
    return projected


def section_paths(rows):
    """Map repeated labels to their printed Roman-numbered section, header at row 0."""
    import unicodedata
    from collections import Counter

    labels = Counter(compact(row[0]) for row in rows[1:] if row)
    section = None
    paths = []
    for i, row in enumerate(rows[1:], 1):
        if not row:
            continue
        name = compact(row[0])
        if re.match(r"^[IVXL]+\.", unicodedata.normalize("NFKC", name)):
            section = row[0]
        elif section and name and labels[name] > 1:
            paths.append({"row": i, "section": section, "label": row[0]})
    return paths


def matching_grid(tables, bbox, rows):
    """Use Fast's row-major geometry only for one fully corroborated Layout region."""

    def signature(grid):
        return [list(map(compact, row)) for row in grid]

    matches = [
        t
        for t in tables
        if len(t.bbox) == len(bbox) == 4
        and all(abs(a - b) <= 1 for a, b in zip(t.bbox, bbox, strict=True))
    ]
    if len(matches) == 1 and signature(matches[0].rows) == signature(rows):
        return matches[0]
    return None
