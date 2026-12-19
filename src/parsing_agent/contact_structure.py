"""Optional learned row links for Korean public contact tables."""

import re

ROLES = {"책임자": "R", "담당자": "D"}


def compact(value):
    return "".join(str(value or "").split())


def role(row):
    return ROLES.get(compact(row[2]), "") if len(row) >= 4 else ""


def contact_grid(rows):
    return (
        len(rows) >= 2
        and all(len(r) >= 4 for r in rows)
        and role(rows[0]) == "R"
        and bool(compact(rows[0][1]))
        and any(role(r) == "D" for r in rows)
    )


def link_features(prev, row):
    return [
        int(role(row) == "R"),
        int(role(row) == "D"),
        int(bool(compact(row[0]))),
        int(role(prev) == "D"),
        int(any(compact(v) for v in row[3:])),
    ]


def predict(tree, features):
    while isinstance(tree, list):
        index, cut, left, right = tree
        tree = left if features[index] <= cut else right
    return tree


def restore_links(rows, tree):
    """Only materialize empty cells under a recognized department anchor."""
    if tree is None or not contact_grid(rows):
        return rows
    result = [list(row) for row in rows]
    for i, row in enumerate(result[1:], 1):
        prev = result[i - 1]
        if (
            compact(row[0])
            or row[1] is not None
            or not role(prev)
            or not any(compact(v) for v in row[3:])
        ):
            continue
        if compact(row[2]) and not role(row):
            continue
        if predict(tree, link_features(rows[i - 1], rows[i])) < 0.9:
            continue
        row[1] = prev[1]
        if row[2] is None:
            row[2] = prev[2]
    return result


def route_features(context, profile):
    text = "".join("".join(context.page_texts).split())
    if "책임자" not in text or "담당자" not in text:
        return None
    return [profile[k] for k in ("pages", "multi", "ruled", "raster", "chars")] + [
        text.count("책임자"),
        text.count("담당자"),
        len(re.findall(r"\d{2,3}-\d{3,4}-\d{4}", text)),
    ]


def load_policy(path):
    """Read a bounded data-only tree. Reject invalid files before parsing."""
    import json
    import math
    from pathlib import Path

    def number(x):
        return type(x) in (float, int) and abs(x) <= 1e10 and math.isfinite(x)

    def validate(node, features, lower, depth=0):
        if number(node) and lower <= node <= 1:
            return
        if not isinstance(node, list) or len(node) != 4 or depth >= 8:
            raise ValueError("Invalid contact policy tree")
        col, cut, left, right = node
        if type(col) != int or not 0 <= col < features or not number(cut):
            raise ValueError("Invalid contact policy feature")
        for child in (left, right):
            validate(child, features, lower, depth + 1)

    with Path(path).open(encoding="utf8") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError("Oversize contact policy")
    policy = json.loads(data)
    if not isinstance(policy, dict) or not policy or set(policy) - {"links", "router"}:
        raise ValueError("Expected links or router")
    if "links" in policy:
        validate(policy["links"], 5, 0)
    if "router" in policy:
        validate(policy["router"], 8, -1)
    return policy


def patch_roles(primary, alternative, tree):
    """Transfer only missing role cells with unique physical-page and row evidence."""
    from collections import Counter

    def records(lines):
        page = 1
        previous = None
        for i, line in enumerate(lines):
            marker = re.fullmatch(r"<!-- page (\d+) -->", line.strip())
            if marker:
                page = int(marker[1])
            if (
                not line.startswith("|")
                or not line.rstrip().endswith("|")
                or "\\|" in line
            ):
                previous = None
                continue
            row = line.rstrip().split("|")[1:-1]
            if len(row) < 4:
                previous = None
                continue
            if all(re.fullmatch(r"[: -]+", v) for v in row):
                continue
            if (
                previous
                and not compact(row[0])
                and not compact(row[1])
                and role(previous)
                and role(row) != "R"
            ):
                row[1] = previous[1]
            dept = compact(row[1])
            tail = tuple(compact(v) for v in row[3:])
            if dept and any(tail):
                yield i, (page, dept, tail), row, previous
            previous = row

    lines = primary.splitlines(keepends=True)
    source = list(records(lines))
    counts = Counter(key for _, key, _, _ in source)
    matches = {}
    for _, key, row, _ in records(alternative.splitlines()):
        matches[key] = None if key in matches else role(row)
    for i, key, row, prev in source:
        if (
            counts[key] != 1
            or compact(row[2])
            or not prev
            or compact(prev[1]) != key[1]
        ):
            continue
        if not role(prev) or matches.get(key) != role(prev):
            continue
        if tree is not None and predict(tree, link_features(prev, row)) < 0.9:
            continue
        cells = lines[i].split("|")
        cells[3] = " " + compact(prev[2]) + " "
        lines[i] = "|".join(cells)
    return "".join(lines)
