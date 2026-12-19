"""Recover monthly statistical tables with two seasonal-adjustment bands."""

import itertools
import re
from statistics import median

from parsing_agent.borderless_tables import BorderlessTable

_MONTH = re.compile(
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?",
    re.IGNORECASE,
)
_VALUE = re.compile(r"[-+−]?\d[\d,]*(?:\.\d+)?%?")


def _x(line):
    return (line.bbox[0] + line.bbox[2]) / 2


def _y(line):
    return (line.bbox[1] + line.bbox[3]) / 2


def recover_monthly(blocks, page):
    lines = [l for block in blocks for l in block.lines if l.text.strip()]
    groups = sorted(
        (
            l
            for l in lines
            if re.fullmatch(r"(?:Not )?seasonally adjusted\d*", l.text, re.IGNORECASE)
        ),
        key=_x,
    )
    if (
        len(groups) != 2
        or not groups[0].text.lower().startswith("not ")
        or groups[1].text.lower().startswith("not ")
        or abs(_y(groups[0]) - _y(groups[1])) > 3
    ):
        return None
    y = _y(groups[0])
    months = sorted(
        (l for l in lines if y < _y(l) < y + 24 and _MONTH.fullmatch(l.text)), key=_x
    )
    years = sorted(
        (
            l
            for l in lines
            if y < _y(l) < y + 36 and re.fullmatch(r"(?:19|20)\d{2}", l.text)
        ),
        key=_x,
    )
    if len(months) < 4 or len(months) != len(years):
        return None
    centers = [_x(l) for l in years]
    steps = [b - a for a, b in itertools.pairwise(centers)]
    step = median(steps)
    if step < 12 or any(abs(v - step) > step * 0.12 for v in steps):
        return None
    split = round(1 + 2 * (_x(groups[0]) - centers[0]) / step)
    if not 1 <= split < len(years) or any(
        abs((band[0] + band[-1]) / 2 - _x(g)) > step * 0.22
        for g, band in zip(groups, [centers[:split], centers[split:]], strict=True)
    ):
        return None
    boundary = centers[0] - step / 2
    stubs = [
        l for l in lines if l.bbox[2] < boundary + 1 and y - 1 < _y(l) <= _y(years[0])
    ]
    if len(stubs) != 1:
        return None
    header = [stubs[0].text]
    for i, (m, yr) in enumerate(zip(months, years, strict=True)):
        if (
            abs(_x(m) - _x(yr)) > 2
            or not 0 < _y(yr) - _y(m) < 18
            or abs(_y(yr) - _y(years[0])) > 2
        ):
            return None
        band = groups[int(i >= split)].text.rstrip("0123456789")
        header.append(f"{band} / {m.text} {yr.text}")
    if len(set(header)) != len(header):
        return None
    body = sorted((l for l in lines if _y(l) > _y(years[0]) + 2), key=_y)
    numbered = [
        l for l in body if l.bbox[0] >= boundary - 1 and _VALUE.fullmatch(l.text)
    ]
    if not numbered:
        return None
    end = max(_y(l) for l in numbered)
    bands = []
    for l in body:
        if _y(l) > end + 2:
            break
        if not bands or _y(l) - _y(bands[-1][0]) > 2:
            bands.append([])
        bands[-1].append(l)
    rows = [header]
    root = group = ""
    seen = set()
    for band in bands:
        band.sort(key=_x)
        stub = band[0]
        if stub.bbox[2] > boundary + 1:
            return None
        if len(band) == 1 and stub.is_bold:
            title = stub.text
            note = re.search(r"(?<=[a-z])(\d+)$", title)
            if note and any(
                _y(l) > end and l.text.startswith(note[1] + " ") for l in body
            ):
                title = title[: note.start()]
            if title.isupper() and title != "TOTAL":
                root = title
                group = ""
            else:
                group = title
            continue
        if len(band) != len(header):
            return None
        label = stub.text.rstrip(". ")
        if not label:
            return None
        name = " / ".join(filter(None, (root, group, label)))
        if name in seen:
            return None
        seen.add(name)
        for x, cell in zip(centers, band[1:], strict=True):
            if (
                not _VALUE.fullmatch(cell.text)
                or cell.bbox[0] < x - step / 2 - 1
                or cell.bbox[2] > x + step / 2 + 1
            ):
                return None
        rows.append([name, *[l.text for l in band[1:]]])
    if len(rows) < 4:
        return None
    bounds = [*groups, *months, *years, *stubs, *[l for band in bands for l in band]]
    bbox = tuple(
        op(l.bbox[i] for l in bounds) for i, op in enumerate([min, min, max, max])
    )
    return BorderlessTable(page, bbox, rows, monthly=True)


def monthly_matches(tables, grids):
    """Check ordered header and row bindings across repeated page headers."""

    def normalize(row):
        return tuple(" ".join(cell.lower().split()) for cell in row)

    keys = {normalize(t.rows[0]) for t in tables}
    expected = [
        (normalize(t.rows[0]), normalize(r)) for t in tables for r in t.rows[1:]
    ]
    actual = [
        (normalize(grid[0]), normalize(r))
        for grid in grids
        if grid and normalize(grid[0]) in keys
        for r in grid[1:]
    ]
    return actual == expected


def monthly_evidence(ctx):
    """Require review if a recognizable two-tier monthly header was not resolved."""
    tables = []
    unresolved = []
    for page, txt in enumerate(ctx.page_texts, 1):
        if "not seasonally adjusted" not in txt.lower():
            continue
        monthly = [t for t in ctx.get_page_borderless_tables(page) if t.monthly]
        tables.extend(monthly)
        if (
            not monthly
            and re.search(r"(?im)^seasonally adjusted\d*\s*$", txt)
            and len(re.findall(r"(?m)^(?:19|20)\d\d$", txt)) >= 4
        ):
            unresolved.append(page)
    return tables, unresolved
