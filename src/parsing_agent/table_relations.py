"""Conservative projections of repeated period and paired measurement grids."""

from __future__ import annotations

from dataclasses import dataclass
import re

_NUMBER = r"[+−-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_YEAR = re.compile(r"(?:[‘’']\d{2}|(?:19|20)\d{2})(?:년|\([eEpP]\))?")
_INLINE = re.compile(
    rf"([‘’']?\d\d|(?:19|20)\d\d)\s+({_NUMBER})([%㎢㎡가-힣a-zA-Z²³]+)"
)
_UNIT = re.compile(r"[(（\[]?\s*(?:단\s*위|units?)\s*[:：]\s*[^|\n]+", re.I)
_RATE = re.compile(r"\((?:증가율|증감률|성장률|growth rate|% change)\)", re.I)


@dataclass(frozen=True)
class Projection:
    rows: list[list[str]]
    caption: str = ""
    operations: tuple[str, ...] = ()


def _periods(rows):
    # A data row can occupy the GFM header slot. Require the same ordered
    # period sequence on every row and a consistent unit within each series.
    if len({r[0] for r in rows}) != len(rows) or any(
        not re.search("[가-힣A-Za-z]", r[0]) for r in rows
    ):
        return None
    periods = None
    values = []
    for row in rows:
        matches = [_INLINE.fullmatch(s) for s in row[1:]]
        if not all(matches) or len({m[3] for m in matches}) != 1:
            return None
        labels = [m[1] for m in matches]
        if periods is not None and labels != periods:
            return None
        periods = labels
        values.append([row[0], *[m[2] + m[3] for m in matches]])
    korean = all(re.search("[가-힣]", r[0]) for r in rows)
    if all(len(y) == 2 for y in periods):
        # Bare two-digit numbers also occur as quantities. Require independent
        # time-series evidence, not just repeated leading digits.
        if not korean or not all(re.search("누적|연도|연간", r[0]) for r in rows):
            return None
        periods = ["‘" + y for y in periods]
    if not all(_YEAR.fullmatch(y) for y in periods) or len({len(y) for y in periods}) != 1:
        return None
    years = [int(y.lstrip("‘’'")) for y in periods]
    if years != sorted(set(years)):
        return None
    if korean:
        for row in values:
            for i in range(1, len(row)):
                row[i] = row[i].replace("km²", "㎢")
    return [["항목" if korean else "Item", *periods], *values]


def project(rows: list[list[str]]) -> Projection:
    original = Projection(rows)
    if len(rows) < 2 or len(rows[0]) < 3 or any(len(r) != len(rows[0]) for r in rows):
        return original
    caption = ""
    operations = []
    first = {v for v in rows[0] if v}
    if len(first) == 1 and _UNIT.fullmatch(next(iter(first))) and len(rows) >= 3:
        caption = next(iter(first))
        rows = rows[1:]
        operations.append("unit_caption")
    if not all(_YEAR.fullmatch(v) for v in rows[0][1:]):
        expanded = _periods(rows)
        if expanded:
            return Projection(expanded, caption, (*operations, "inline_periods"))
        return original
    if len(set(rows[0][1:])) != len(rows[0]) - 1:
        return original
    output = [rows[0]]
    for row in rows[1:]:
        prev = output[-1]
        if (
            len(output) > 1 and prev[0] and _RATE.fullmatch(row[0])
            and all(re.fullmatch(_NUMBER, x) for x in prev[1:])
            and all(re.fullmatch(rf"\({_NUMBER}%?\)", x) for x in row[1:])
        ):
            output[-1] = [a + " " + b for a, b in zip(prev, row, strict=True)]
            if "paired_rates" not in operations:
                operations.append("paired_rates")
        else:
            output.append(row)
    return Projection(output, caption, tuple(operations)) if operations else original


def repair_markdown(text: str) -> tuple[str, list[str]]:
    """Only rewrite complete rectangular pipe tables outside fenced code."""
    lines = text.split("\n")
    events = []
    fence = ""
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if fence:
            if s.startswith(fence) and not s.strip(fence[0]):
                fence = ""
            i += 1
            continue
        marker = re.match(r"^(\x60{3,}|~{3,})", s)
        if marker:
            fence = marker[0]
        if not s.startswith("|"):
            i += 1
            continue
        start = i
        while i < len(lines) and lines[i].strip().startswith("|"):
            i += 1
        block = lines[start:i]
        if len(block) < 3 or any(not l.rstrip().endswith("|") or "\\|" in l for l in block):
            continue
        grid = [[v.strip() for v in l.strip()[1:-1].split("|")] for l in block]
        if len(grid[1]) != len(grid[0]) or not all(re.fullmatch(":?-{3,}:?", x) for x in grid[1]):
            continue
        result = project([grid[0], *grid[2:]])
        if result.operations:
            rows = [result.rows[0], grid[1], *result.rows[1:]]
            new = [result.caption, ""] if result.caption else []
            new.extend("| " + " | ".join(row) + " |" for row in rows)
            lines[start:i] = new
            i = start + len(new)
            events.extend(result.operations)
    return "\n".join(lines), events


def physical_cells(table) -> list[dict]:
    """Anchor coordinates are page-local, zero-based, before logical projection."""
    width = table.col_count
    if not getattr(table, "row_major", False) or len(table.cells) != len(table.rows) * width:
        return []
    groups = {}
    for index, box in enumerate(table.cells):
        if box is None:
            return []
        groups.setdefault(tuple(box), []).append(divmod(index, width))
    cells = []
    for box, points in groups.items():
        r, c = points[0]
        height = points[-1][0] - r + 1
        span = max(j for _, j in points) - c + 1
        # Never turn L-shaped components or disjoint anchors into rectangular spans.
        if height * span != len(points) or any(j < c for _, j in points):
            return []
        if any(table.rows[i][j] for i, j in points[1:]):
            return []
        cells.append(dict(page=table.page_number, row=r, column=c, row_span=height,
                          col_span=span, bbox=list(box), text=str(table.rows[r][c] or "")))
    return cells
