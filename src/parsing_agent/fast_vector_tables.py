"""Ultra-fast ruled table extraction from PyMuPDF vector drawings + bisect grid assignment.

PyMuPDF's built-in ``page.find_tables()`` runs pure-Python ``make_chars()`` over every
glyph on the page (~25-40ms per page). This module extracts ruled grids directly from
C-level ``page.get_drawings()`` segments, detects merged cells (rowspan/colspan) via
interior wall absence, and assigns pre-extracted text spans via O(log N) binary search
(~0.5-1.5ms per page — 25-50x faster).

When a page has ambiguous drawings (e.g. horizontal-only tables without vertical rules
or spans crossing unmerged walls), callers can safely fall back to ``page.find_tables()``.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, deque
from dataclasses import dataclass
import re
from typing import Any

import fitz

_WS_RE = re.compile(r"\s+")
_INVISIBLE_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_SNAP_TOL = 2.5
_MIN_H_LEN = 12.0
_MIN_V_LEN = 7.0
_THIN_RECT_MAX = 3.5


def _clean_span_text(text: str | None) -> str:
    cleaned = _INVISIBLE_RE.sub("", text or "")
    return _WS_RE.sub(" ", cleaned).strip()


def _normalize_cell(text: str | None) -> str:
    return _clean_span_text(text).lower()


def aligned_lines(buckets, tolerance=2.0):
    """Retain physical lines only for parallel label + numeric columns."""
    if len(buckets) < 3 or any(len(bucket) < 2 for bucket in buckets):
        return None
    columns = []
    for bucket in buckets:
        lines = []
        for y, x, text in sorted(bucket):
            if not lines or y - lines[-1][0] > tolerance:
                lines.append((y, []))
            lines[-1][1].append((x, text))
        if len(lines) < 2 or (columns and len(lines) != len(columns[0])):
            return None
        columns.append(lines)
    result = []
    for line in zip(*columns, strict=True):
        heights = [cell[0] for cell in line]
        if max(heights) - min(heights) > tolerance:
            return None
        row = [
            _clean_span_text(" ".join(t for x, t in sorted(tokens)))
            for _, tokens in line
        ]
        if not re.search("[가-힣A-Za-z]", row[0]) or not all(
            re.fullmatch(r"[△▲−+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?", v)
            for v in row[1:]
        ):
            return None
        result.append(row)
    if len({row[0] for row in result}) != len(result):
        return None
    return ["\n".join(col) for col in zip(*result, strict=True)]


@dataclass(frozen=True, slots=True)
class FastVectorTable:
    bbox: tuple[float, float, float, float]
    rows: list[list[object]]
    row_count: int
    col_count: int
    cells: list[object]
    has_spanning_cells: bool
    normalized_grid: list[list[str]]


def extract_drawing_segments(
    drawings: list[dict[str, Any]],
) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]:
    """Extract horizontal ``(y, x0, x1)`` and vertical ``(x, y0, y1)`` segments from drawings."""
    h_segs: list[tuple[float, float, float]] = []
    v_segs: list[tuple[float, float, float]] = []

    for drawing in drawings:
        items = drawing.get("items") or ()
        for item in items:
            if not item:
                continue
            op = item[0]
            if op == "l" and len(item) >= 3:
                p1, p2 = item[1], item[2]
                x0, x1 = (p1.x, p2.x) if p1.x <= p2.x else (p2.x, p1.x)
                y0, y1 = (p1.y, p2.y) if p1.y <= p2.y else (p2.y, p1.y)
                dx = x1 - x0
                dy = y1 - y0
                if dy <= _SNAP_TOL and dx >= _MIN_H_LEN:
                    h_segs.append(((y0 + y1) * 0.5, x0, x1))
                elif dx <= _SNAP_TOL and dy >= _MIN_V_LEN:
                    v_segs.append(((x0 + x1) * 0.5, y0, y1))
            elif op == "re" and len(item) >= 2:
                r = item[1]
                x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
                w = x1 - x0
                h = y1 - y0
                if h <= _THIN_RECT_MAX and w >= _MIN_H_LEN:
                    h_segs.append(((y0 + y1) * 0.5, x0, x1))
                elif w <= _THIN_RECT_MAX and h >= _MIN_V_LEN:
                    v_segs.append(((x0 + x1) * 0.5, y0, y1))
                elif w >= _MIN_H_LEN and h >= _MIN_V_LEN:
                    h_segs.append((y0, x0, x1))
                    h_segs.append((y1, x0, x1))
                    v_segs.append((x0, y0, y1))
                    v_segs.append((x1, y0, y1))
            elif op == "qu" and len(item) >= 2:
                q = item[1]
                r = q.rect if hasattr(q, "rect") else fitz.Rect(q)
                x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
                w = x1 - x0
                h = y1 - y0
                if w >= _MIN_H_LEN and h >= _MIN_V_LEN:
                    h_segs.append((y0, x0, x1))
                    h_segs.append((y1, x0, x1))
                    v_segs.append((x0, y0, y1))
                    v_segs.append((x1, y0, y1))

    return h_segs, v_segs


def _cluster_coords(values: list[float], tol: float = _SNAP_TOL) -> list[float]:
    if not values:
        return []
    ordered = sorted(values)
    clusters: list[float] = []
    cur_sum = ordered[0]
    cur_cnt = 1
    cur_last = ordered[0]
    for v in ordered[1:]:
        if v - cur_last <= tol:
            cur_sum += v
            cur_cnt += 1
            cur_last = v
        else:
            clusters.append(cur_sum / cur_cnt)
            cur_sum = v
            cur_cnt = 1
            cur_last = v
    clusters.append(cur_sum / cur_cnt)
    return clusters


def _implicit_rules(horizontal, vertical):
    """Recover missing internal rules from repeated, abutting vertical strokes.

    A run needs four distinct walls shared by adjacent bands and at least
    two missing boundaries. A partial horizontal rule is evidence of a
    deliberate span and must never be extended. Keep separate frames apart.
    """
    if len(vertical) < 12:
        return []
    # Exporters leave sub-point gaps between successive pen strokes.
    # Snap endpoints to the first edge, avoiding transitive drift.
    endpoints = {}
    anchor = None
    for y in sorted({v for _, a, b in vertical for v in (a, b)}):
        if anchor is None or y - anchor > 0.5:
            anchor = y
        endpoints[y] = anchor
    bands = {}
    for x, top, bottom in vertical:
        # Quantize only for matching. PDF coordinates are points.
        if bottom - top >= 9:
            bands.setdefault((endpoints[top], endpoints[bottom]), set()).add(round(x, 1))
    starts = {}
    for (top, bottom), xs in bands.items():
        if len(xs) >= 4:
            starts.setdefault(top, []).append((bottom, xs))
    # Bound a proposed rule by an existing continuous horizontal footprint.
    # Two side-by-side tables can share all their y coordinates.
    strokes = {}
    for y, left, right in horizontal:
        strokes.setdefault(round(y), []).append((left, right))
    frames = [interval for row in strokes.values() for interval in _merge_intervals(row)]
    rules = []
    for top, following in starts.items():
        for bottom, walls in following:
            for end, next_walls in starts.get(bottom, ()):
                shared = sorted(walls & next_walls)
                if len(shared) < 4 or shared[-1] - shared[0] < 90:
                    continue
                left, right = shared[0], shared[-1]
                if not any(x0 <= left + _SNAP_TOL and x1 >= right - _SNAP_TOL
                           for x0, x1 in frames):
                    continue
                if any(abs(y - bottom) <= _SNAP_TOL and x1 > left and x0 < right
                       for y, x0, x1 in horizontal):
                    continue
                rules.append((top, bottom, end, left, right))
    # Require a chain of three or more rows with aligned outer boundaries.
    heads = {(a, b, l, r) for a, b, _, l, r in rules}
    tails = {(b, c, l, r) for _, b, c, l, r in rules}
    return sorted({(b, l, r) for a, b, c, l, r in rules
                   if (a, b, l, r) in tails or (b, c, l, r) in heads})


def _cluster_segments_into_tables(
    h_segs: list[tuple[float, float, float]],
    v_segs: list[tuple[float, float, float]],
    tol: float = 4.0,
) -> list[tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]]:
    """Group intersecting/touching horizontal & vertical segments into table clusters."""
    if len(h_segs) < 3 or len(v_segs) < 3:
        return []

    n_h = len(h_segs)
    n_v = len(v_segs)
    total = n_h + n_v
    parent = list(range(total))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    # Connect horizontal segments with intersecting vertical segments.
    # Sort vertical segments by x to keep checks tight.
    v_indexed = sorted(enumerate(v_segs), key=lambda item: item[1][0])
    v_xs = [item[1][0] for item in v_indexed]

    for hi, (hy, hx0, hx1) in enumerate(h_segs):
        # Find vertical segments with x in [hx0 - tol, hx1 + tol]
        lo = bisect_right(v_xs, hx0 - tol - 1e-6)
        # Back up if exact match at lo - 1
        while lo > 0 and v_xs[lo - 1] >= hx0 - tol:
            lo -= 1
        hi_idx = bisect_right(v_xs, hx1 + tol)
        for vi_pos in range(lo, hi_idx):
            orig_vi, (vx, vy0, vy1) = v_indexed[vi_pos]
            if vy0 - tol <= hy <= vy1 + tol:
                union(hi, n_h + orig_vi)

    # Group by root
    groups_h: dict[int, list[tuple[float, float, float]]] = {}
    groups_v: dict[int, list[tuple[float, float, float]]] = {}
    for hi, seg in enumerate(h_segs):
        root = find(hi)
        groups_h.setdefault(root, []).append(seg)
    for vi, seg in enumerate(v_segs):
        root = find(n_h + vi)
        groups_v.setdefault(root, []).append(seg)

    clusters: list[tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]] = []
    for root, ch in groups_h.items():
        cv = groups_v.get(root)
        if cv and len(ch) >= 3 and len(cv) >= 3:
            clusters.append((ch, cv))

    # Order tables top-to-bottom, left-to-right
    clusters.sort(key=lambda c: (min(s[0] for s in c[0]), min(s[0] for s in c[1])))
    return clusters


def _has_wall_coverage(
    segments_at_coord: list[tuple[float, float]],
    start: float,
    end: float,
    min_ratio: float = 0.55,
) -> bool:
    """Return True if merged intervals cover at least ``min_ratio`` of ``[start, end]``."""
    span = end - start
    if span <= 1.0:
        return True
    if not segments_at_coord:
        return False
    covered = 0.0
    for s0, s1 in segments_at_coord:
        ov0 = start if s0 < start else s0
        ov1 = end if s1 > end else s1
        if ov1 > ov0:
            covered += ov1 - ov0
            if covered / span >= min_ratio:
                return True
    return False


def _merge_intervals(intervals: list[tuple[float, float]], gap: float = 2.5) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged: list[tuple[float, float]] = [ordered[0]]
    for s0, s1 in ordered[1:]:
        p0, p1 = merged[-1]
        if s0 <= p1 + gap:
            if s1 > p1:
                merged[-1] = (p0, s1)
        else:
            merged.append((s0, s1))
    return merged


def _snap_index(value: float, coords: list[float], tol: float = _SNAP_TOL + 1.0) -> int | None:
    idx = bisect_right(coords, value)
    best_i = None
    best_d = tol + 1.0
    for cand in (idx - 1, idx):
        if 0 <= cand < len(coords):
            d = abs(coords[cand] - value)
            if d < best_d:
                best_d = d
                best_i = cand
    return best_i if best_d <= tol else None


def extract_fast_vector_tables(
    page_dict: dict[str, Any],
    drawings: list[dict[str, Any]],
    *,
    page: fitz.Page | None = None,
) -> tuple[list[FastVectorTable], bool]:
    """Extract ruled tables from vector drawings + pre-extracted ``page_dict`` spans.

    Returns ``(tables, reliable)``:
    - When ``reliable`` is True, all ruled structures on the page were cleanly parsed
      (so callers can skip slow ``page.find_tables()``).
    - When ``reliable`` is False, callers should fall back to ``page.find_tables()``.
    """
    h_segs, v_segs = extract_drawing_segments(drawings)
    if len(h_segs) < 3 or len(v_segs) < 3:
        # Could be horizontal-only ruled table (e.g. booktabs) -> fall back if >= 3 h_segs
        return [], len(h_segs) < 3

    original, reliable = _extract_grid(page_dict, h_segs, v_segs, page)
    # Preserve the existing fallback when no vector grid was trustworthy.
    if not original:
        return original, reliable
    inferred = _implicit_rules(h_segs, v_segs)
    if not inferred:
        return original, reliable
    walls = {}
    for x, top, bottom in v_segs:
        walls.setdefault(x, []).append((top, bottom))
    joined = [(x, a, b) for x, intervals in walls.items()
              for a, b in _merge_intervals(intervals, gap=0.5)]
    candidate, _ = _extract_grid(page_dict, h_segs + inferred, joined, page)
    if (_numeric_cells(original) < _numeric_cells(candidate)
            and all(any(_covers(old.bbox, new.bbox) for new in candidate) for old in original)):
        return candidate, True
    return original, reliable


def _covers(old, new):
    return (new[0] <= old[0] + _SNAP_TOL and new[1] <= old[1] + _SNAP_TOL
            and new[2] >= old[2] - _SNAP_TOL and new[3] >= old[3] - _SNAP_TOL)


def _numeric_cells(tables):
    """Count standalone numbers with multiplicity, signs and grouping punctuation."""
    return Counter(
        re.sub(r"\s+", "", str(value))
        for table in tables for row in table.rows for value in row
        if value and re.fullmatch(r"[△▲+−(\-]?\s*\d[\d,.]*(?:%|\))?", str(value).strip())
    )


def _extract_grid(page_dict, h_segs, v_segs, page):
    clusters = _cluster_segments_into_tables(h_segs, v_segs)
    if not clusters:
        return [], False

    # Pre-collect all text spans from page_dict once: (x0, y0, x1, y1, text)
    page_spans: list[tuple[float, float, float, float, str]] = []
    for block in page_dict.get("blocks", ()):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", ()):
            for span in line.get("spans", ()):
                text = _clean_span_text(str(span.get("text") or ""))
                if not text:
                    continue
                bbox = span.get("bbox")
                if not bbox or len(bbox) < 4:
                    continue
                page_spans.append((float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]), text))

    tables: list[FastVectorTable] = []
    rejected_as_figure = False
    for ch, cv in clusters:
        ys = _cluster_coords([s[0] for s in ch], tol=_SNAP_TOL)
        # Snap adjacent vertical lines within 6.0pt to collapse double-borders / HTML cell-spacing bevels
        xs = _cluster_coords([s[0] for s in cv], tol=6.0)
        if len(ys) < 3 or len(xs) < 3:
            continue

        row_count = len(ys) - 1
        col_count = len(xs) - 1
        # Guard against huge decorative grids (e.g. graph paper / plots)
        if row_count > 300 or col_count > 60:
            rejected_as_figure = True
            continue

        tx0, ty0, tx1, ty1 = xs[0], ys[0], xs[-1], ys[-1]
        if (tx1 - tx0) < 30.0 or (ty1 - ty0) < 16.0:
            continue

        # Map segments onto snapped grid lines and merge collinear intervals
        h_by_row: list[list[tuple[float, float]]] = [[] for _ in range(len(ys))]
        for hy, hx0, hx1 in ch:
            ri = _snap_index(hy, ys)
            if ri is not None:
                h_by_row[ri].append((hx0, hx1))
        h_by_row = [_merge_intervals(segs) for segs in h_by_row]

        v_by_col: list[list[tuple[float, float]]] = [[] for _ in range(len(xs))]
        for vx, vy0, vy1 in cv:
            ci = _snap_index(vx, xs, tol=6.5)
            if ci is not None:
                v_by_col[ci].append((vy0, vy1))
        v_by_col = [_merge_intervals(segs) for segs in v_by_col]

        # Build merged-cell components via BFS over atomic (r, c) cells where walls are absent
        visited = [[False] * col_count for _ in range(row_count)]
        # Map each atomic (r, c) -> (anchor_r, anchor_c, cell_bbox)
        anchor_map: list[list[tuple[int, int]]] = [[(r, c) for c in range(col_count)] for r in range(row_count)]
        cells_flat: list[object] = [None] * (row_count * col_count)
        has_spanning = False

        for r0 in range(row_count):
            for c0 in range(col_count):
                if visited[r0][c0]:
                    continue
                comp: list[tuple[int, int]] = []
                queue: deque[tuple[int, int]] = deque([(r0, c0)])
                visited[r0][c0] = True
                while queue:
                    r, c = queue.popleft()
                    comp.append((r, c))
                    # Right neighbor (wall at xs[c + 1])
                    if c + 1 < col_count and not visited[r][c + 1]:
                        if not _has_wall_coverage(v_by_col[c + 1], ys[r], ys[r + 1]):
                            visited[r][c + 1] = True
                            queue.append((r, c + 1))
                    # Left neighbor (wall at xs[c])
                    if c - 1 >= 0 and not visited[r][c - 1]:
                        if not _has_wall_coverage(v_by_col[c], ys[r], ys[r + 1]):
                            visited[r][c - 1] = True
                            queue.append((r, c - 1))
                    # Bottom neighbor (wall at ys[r + 1])
                    if r + 1 < row_count and not visited[r + 1][c]:
                        if not _has_wall_coverage(h_by_row[r + 1], xs[c], xs[c + 1]):
                            visited[r + 1][c] = True
                            queue.append((r + 1, c))
                    # Top neighbor (wall at ys[r])
                    if r - 1 >= 0 and not visited[r - 1][c]:
                        if not _has_wall_coverage(h_by_row[r], xs[c], xs[c + 1]):
                            visited[r - 1][c] = True
                            queue.append((r - 1, c))

                min_r = min(r for r, _ in comp)
                max_r = max(r for r, _ in comp)
                min_c = min(c for _, c in comp)
                max_c = max(c for _, c in comp)
                if max_r > min_r or max_c > min_c:
                    has_spanning = True
                cell_rect = (xs[min_c], ys[min_r], xs[max_c + 1], ys[max_r + 1])
                for r, c in comp:
                    anchor_map[r][c] = (min_r, min_c)
                    cells_flat[r * col_count + c] = cell_rect

        # Collect spans inside table bbox; if any span crosses an unmerged column wall,
        # use word-level extraction clipped strictly to the table rect (fast & exact).
        table_tokens: list[tuple[float, float, float, float, str]] = []
        span_crosses_wall = False
        pad = 2.0
        for sx0, sy0, sx1, sy1, stext in page_spans:
            cx = (sx0 + sx1) * 0.5
            cy = (sy0 + sy1) * 0.5
            if cx < tx0 - pad or cx > tx1 + pad or cy < ty0 - pad or cy > ty1 + pad:
                continue
            c_idx = bisect_right(xs, cx) - 1
            r_idx = bisect_right(ys, cy) - 1
            if c_idx < 0:
                c_idx = 0
            elif c_idx >= col_count:
                c_idx = col_count - 1
            if r_idx < 0:
                r_idx = 0
            elif r_idx >= row_count:
                r_idx = row_count - 1
            cell_box = cells_flat[r_idx * col_count + c_idx]
            if isinstance(cell_box, tuple) and (sx0 < cell_box[0] - 4.0 or sx1 > cell_box[2] + 4.0):
                span_crosses_wall = True
                break
            table_tokens.append((sx0, sy0, sx1, sy1, stext))

        if span_crosses_wall and page is not None:
            table_tokens = []
            try:
                raw_words = page.get_text("words", clip=fitz.Rect(tx0 - pad, ty0 - pad, tx1 + pad, ty1 + pad))
            except Exception:
                return [], False
            for rw in raw_words:
                if len(rw) >= 5 and str(rw[4]).strip():
                    table_tokens.append((float(rw[0]), float(rw[1]), float(rw[2]), float(rw[3]), str(rw[4]).strip()))

        # Assign tokens into anchor cells using O(log(R+C)) bisect
        cell_buckets: list[list[list[tuple[float, float, str]]]] = [
            [[] for _ in range(col_count)] for _ in range(row_count)
        ]
        physical = {}
        for sx0, sy0, sx1, sy1, stext in table_tokens:
            cx = (sx0 + sx1) * 0.5
            cy = (sy0 + sy1) * 0.5
            r_idx = bisect_right(ys, cy) - 1
            c_idx = bisect_right(xs, cx) - 1
            if r_idx < 0:
                r_idx = 0
            elif r_idx >= row_count:
                r_idx = row_count - 1
            if c_idx < 0:
                c_idx = 0
            elif c_idx >= col_count:
                c_idx = col_count - 1
            ar, ac = anchor_map[r_idx][c_idx]
            cell_buckets[ar][ac].append((sy0, sx0, stext))
            if has_spanning:
                physical.setdefault((r_idx, c_idx), []).append((sy0, sx0, stext))

        # A partially ruled body can have horizontal walls only in the final
        # column. Require parallel numeric baselines and a populated final cell.
        if has_spanning and col_count >= 4:
            for r in range(1, row_count - 1):
                if anchor_map[r + 1][0] != (r, 0):
                    continue
                stop = r + 1
                while stop < row_count and anchor_map[stop][0] == (r, 0):
                    stop += 1
                if not all(
                    anchor_map[k][-1] == (k, col_count - 1)
                    and physical.get((k, col_count - 1))
                    for k in range(r, stop)
                ):
                    continue
                if any(
                    anchor_map[k][c] != (r, c) or not physical.get((k, c))
                    for k in range(r, stop)
                    for c in range(col_count - 1)
                ):
                    continue
                if any(
                    cells_flat[r * col_count + c][3] != ys[stop]
                    for c in range(col_count - 1)
                ):
                    continue
                lines = aligned_lines(cell_buckets[r][:-1])
                if not lines or len(lines[0].splitlines()) != stop - r:
                    continue
                for k in range(r, stop):
                    for c in range(col_count - 1):
                        anchor_map[k][c] = (k, c)
                        cell_buckets[k][c] = physical[k, c]
                        cells_flat[k * col_count + c] = (
                            xs[c],
                            ys[k],
                            xs[c + 1],
                            ys[k + 1],
                        )

        # Discard a thin border strip only when all its text is anchored
        # across the following row, whose independent cells carry the values.
        for r in range(1, row_count - 1):
            if ys[r + 1] - ys[r] > 3.5 or ys[r + 2] - ys[r + 1] < 8:
                continue
            shared = [c for c in range(col_count) if anchor_map[r + 1][c] == (r, c)]
            if (
                not shared
                or any(anchor_map[r][c] != (r, c) for c in range(col_count))
                or any(cell_buckets[r][c] for c in range(col_count) if c not in shared)
            ):
                continue
            if not any(cell_buckets[r + 1][c] for c in range(col_count)):
                continue
            for c in shared:
                cell_buckets[r + 1][c], cell_buckets[r][c] = cell_buckets[r][c], []
                anchor_map[r + 1][c] = (r + 1, c)

        rows: list[list[object]] = []
        non_empty_cell_count = 0
        max_cell_chars = 0
        for r in range(row_count):
            row_vals: list[object] = []
            for c in range(col_count):
                ar, ac = anchor_map[r][c]
                if (ar, ac) != (r, c):
                    row_vals.append(None)
                    continue
                bucket = cell_buckets[r][c]
                if not bucket:
                    row_vals.append("")
                else:
                    bucket.sort(key=lambda item: (round(item[0] / 3.0), item[1]))
                    cell_text = _clean_span_text(" ".join(item[2] for item in bucket))
                    # Fix common PDF cell line-wrap hyphenation ("in- troduced" -> "introduced")
                    cell_text = re.sub(r"([A-Za-z]{2,})-\s+([a-z]{2,})", r"\1\2", cell_text)
                    # Fix stray space before closing paren or punctuation from sub-pixel y jitter
                    cell_text = re.sub(r"\s+([,.;:)])", r"\1", cell_text)
                    cell_text = re.sub(r"\(\s+", "(", cell_text)
                    if cell_text:
                        non_empty_cell_count += 1
                        if len(cell_text) > max_cell_chars:
                            max_cell_chars = len(cell_text)
                    row_vals.append(cell_text)
            # Keep original grid dimensions for span mapping and source checks.
            lines = aligned_lines(cell_buckets[r]) if r else None
            rows.append(lines or row_vals)

        if non_empty_cell_count < 2:
            # Empty decorative grid (e.g. chart frame) -> ignore, not a text table
            rejected_as_figure = True
            continue

        # Guard against vector diagram / embedded page screenshot boxes mistaken for tables:
        # e.g. a 7x8 frame wrapping a 4,800-char embedded paper page in 2 giant cells.
        total_atomic = row_count * col_count
        if max_cell_chars > 1_200 or (has_spanning and total_atomic >= 25 and (non_empty_cell_count / total_atomic) < 0.16):
            rejected_as_figure = True
            continue

        # Trim completely empty gutter/double-border padding columns while keeping
        # horizontal colspan alignment intact for real headers.
        active_cols = [
            c
            for c in range(col_count)
            if any(
                (rows[r][c] is not None and str(rows[r][c]).strip() != "")
                for r in range(row_count)
            )
            or any(
                (
                    rows[r][c] is None
                    and (xs[c + 1] - xs[c]) >= 12.0
                    and rows[anchor_map[r][c][0]][anchor_map[r][c][1]]
                )
                for r in range(min(2, row_count))
            )
        ]
        if len(active_cols) < 2:
            rejected_as_figure = True
            continue
        if len(active_cols) < col_count:
            trimmed_rows = [[rows[r][c] for c in active_cols] for r in range(row_count)]
            trimmed_cells = [cells_flat[r * col_count + c] for r in range(row_count) for c in active_cols]
            rows = trimmed_rows
            cells_flat = trimmed_cells
            col_count = len(active_cols)

        # Also trim completely empty rows (e.g. double-border horizontal strips)
        active_rows = [
            r
            for r in range(row_count)
            if any(cell is not None and str(cell).strip() != "" for cell in rows[r])
        ]
        if len(active_rows) < 2:
            rejected_as_figure = True
            continue
        if len(active_rows) < row_count:
            rows = [rows[r] for r in active_rows]
            cells_flat = [cells_flat[r * col_count + c] for r in active_rows for c in range(col_count)]
            row_count = len(active_rows)

        norm_grid = [[_normalize_cell(str(cell) if cell is not None else "") for cell in row] for row in rows]
        norm_grid = [row for row in norm_grid if any(row)]
        if len(norm_grid) < 2:
            continue

        tables.append(
            FastVectorTable(
                bbox=(float(tx0), float(ty0), float(tx1), float(ty1)),
                rows=rows,
                row_count=row_count,
                col_count=col_count,
                cells=cells_flat,
                has_spanning_cells=has_spanning,
                normalized_grid=norm_grid,
            )
        )

    # Filter out nested inner callout/hyperlink boxes completely contained inside a larger table.
    if len(tables) > 1:
        kept_tables: list[FastVectorTable] = []
        for idx, cand in enumerate(tables):
            cx0, cy0, cx1, cy1 = cand.bbox
            c_area = max((cx1 - cx0) * (cy1 - cy0), 1.0)
            contained = False
            for o_idx, other in enumerate(tables):
                if idx == o_idx:
                    continue
                ox0, oy0, ox1, oy1 = other.bbox
                o_area = max((ox1 - ox0) * (oy1 - oy0), 1.0)
                if o_area <= c_area * 1.1:
                    continue
                ix0, iy0 = max(cx0, ox0), max(cy0, oy0)
                ix1, iy1 = min(cx1, ox1), min(cy1, oy1)
                if ix1 > ix0 and iy1 > iy0:
                    overlap_ratio = ((ix1 - ix0) * (iy1 - iy0)) / c_area
                    if overlap_ratio >= 0.85:
                        contained = True
                        break
            if not contained:
                kept_tables.append(cand)
        tables = kept_tables

    # If we cleanly parsed tables OR explicitly rejected decorative vector figures,
    # mark reliable=True so we don't waste seconds falling back to find_tables() on diagrams.
    return tables, bool(tables) or rejected_as_figure
