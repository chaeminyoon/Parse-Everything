"""Compare uniquely identified numeric cells without relying on document averages."""

from collections import defaultdict
from decimal import Decimal
import re

from parsing_agent.table_metrics import Grid

_NUMBER = re.compile(
    r"([+−△-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([%a-zA-Z°℃㎡㎥㎢가-힣/²³]*)"
)


def quantity(value: str):
    match = _NUMBER.fullmatch(value.strip())
    if not match:
        return None
    return Decimal(
        match[1].replace(",", "").replace("−", "-").replace("△", "-")
    ), match[2]


def _index(grids: list[Grid]):
    index = defaultdict(list)
    for table, grid in enumerate(grids, 1):
        if not grid:
            continue
        headers = tuple(" ".join(cell.casefold().split()) for cell in grid[0])
        for row in grid[1:]:
            if not row or not row[0].strip():
                continue
            label = " ".join(row[0].casefold().split())
            for col, header in enumerate(headers[1:], 1):
                if header:
                    index[headers, label, header].append(
                        (table, row[col] if col < len(row) else "")
                    )
    return index


def numeric_conflicts(reference: list[Grid], candidate: list[Grid]) -> list[dict]:
    """Skip ambiguous joins such as repeated row labels in multiple tables."""
    if not reference:
        return []
    targets = _index(candidate)
    conflicts = []
    for key, values in _index(reference).items():
        matches = targets.get(key, [])
        if len(values) != 1 or len(matches) != 1:
            continue
        table, expected = values[0]
        _, actual = matches[0]
        if expected == actual:
            continue
        number = quantity(expected)
        if number is not None and number != quantity(actual):
            conflicts.append(
                dict(
                    reference_table=table,
                    headers=list(key[0]),
                    row=key[1],
                    column=key[2],
                    expected=expected,
                    actual=actual,
                )
            )
    return conflicts


def confirms_corrections(conflicts: list[dict], text: str) -> bool:
    if not conflicts:
        return True
    from parsing_agent.table_metrics import _extract_candidate_grids

    index = _index(_extract_candidate_grids(text))
    for item in conflicts:
        key = tuple(item["headers"]), item["row"], item["column"]
        matches = index.get(key, [])
        if len(matches) != 1 or quantity(matches[0][1]) != quantity(item["expected"]):
            return False
    return True


def binding_metrics(reference, candidate):
    """Strict row, header and quantity agreement. Report unmatched cells explicitly."""
    targets = _index(candidate)
    total = correct = missing = ambiguous = 0
    for key, entries in _index(reference).items():
        for _, value in entries:
            expected = quantity(value)
            if expected is None:
                continue
            total += 1
            matches = targets.get(key, [])
            if len(entries) != 1 or len(matches) > 1:
                ambiguous += 1
            elif not matches:
                missing += 1
            elif quantity(matches[0][1]) == expected:
                correct += 1
    return dict(
        total=total,
        correct=correct,
        missing=missing,
        ambiguous=ambiguous,
        mismatched=total - correct - missing - ambiguous,
        recall=correct / total if total else None,
    )


def page_binding_metrics(reference, pages, text):
    """Compare within physical pages. Missing marked pages count as misses."""
    from parsing_agent.table_metrics import _extract_candidate_grids

    parts = re.split(r"(?m)^<!-- page (\d+) -->\s*$", text)
    if not pages or len(reference) != len(pages) or len(parts) < 3:
        return None
    candidates = defaultdict(list)
    for page, body in zip(parts[1::2], parts[2::2], strict=True):
        candidates[int(page)].extend(_extract_candidate_grids(body))
    sources = defaultdict(list)
    for page, grid in zip(pages, reference, strict=True):
        sources[page].append(grid)
    counts = dict.fromkeys(
        ("total", "correct", "missing", "ambiguous", "mismatched"), 0
    )
    for page, grids in sources.items():
        score = binding_metrics(grids, candidates[page])
        for name in counts:
            counts[name] += score[name]
    return dict(
        counts, recall=counts["correct"] / counts["total"] if counts["total"] else None
    )
