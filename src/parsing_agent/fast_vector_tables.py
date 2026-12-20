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


def _extract_booktabs_tables(
    page_spans: list[tuple[float, float, float, float, str]],
    h_segs: list[tuple[float, float, float]],
    v_segs: list[tuple[float, float, float]],
    *,
    excluded_bboxes: list[tuple[float, float, float, float]],
    page: fitz.Page | None = None,
) -> list[FastVectorTable]:
    """Extract horizontal-rule-only tables (LaTeX ``booktabs`` / modern academic & financial tables).

    Uses ``toprule`` / ``midrule`` / ``bottomrule`` (and optional partial ``cmidrule`` rules)
    to isolate header vs. body zones, computes X-column bands strictly from body data rows so
    spanning parent headers never collapse adjacent columns, and maps multi-row headers +
    ``cmidrule`` intervals onto those column bands with exact ``colspan``.
    """
    if len(h_segs) < 3:
        return []

    # Merge collinear horizontal segments at each snapped Y coordinate
    ys_all = _cluster_coords([s[0] for s in h_segs], tol=_SNAP_TOL)
    if len(ys_all) < 3:
        return []

    rules_by_y: list[tuple[float, list[tuple[float, float]]]] = []
    for y_val in ys_all:
        segs = [(hx0, hx1) for hy, hx0, hx1 in h_segs if abs(hy - y_val) <= _SNAP_TOL + 0.5]
        merged = _merge_intervals(segs, gap=3.0)
        if merged:
            rules_by_y.append((y_val, merged))

    # Identify full-width horizontal rules (width >= 85pt) not inside already-extracted ruled tables
    full_rules: list[tuple[float, float, float]] = []
    for y_val, intervals in rules_by_y:
        longest = max(intervals, key=lambda iv: iv[1] - iv[0])
        if longest[1] - longest[0] < 85.0:
            continue
        cx = (longest[0] + longest[1]) * 0.5
        if any(bx0 - 4.0 <= cx <= bx1 + 4.0 and by0 - 4.0 <= y_val <= by1 + 4.0 for bx0, by0, bx1, by1 in excluded_bboxes):
            continue
        full_rules.append((y_val, longest[0], longest[1]))

    if len(full_rules) < 3:
        return []

    # Group full-width rules sharing consistent [x0, x1] bounds into candidate booktabs stacks
    stacks: list[list[tuple[float, float, float]]] = []
    used_rule = [False] * len(full_rules)
    for i in range(len(full_rules)):
        if used_rule[i]:
            continue
        y0, rx0, rx1 = full_rules[i]
        stack = [full_rules[i]]
        used_rule[i] = True
        for j in range(i + 1, len(full_rules)):
            if used_rule[j]:
                continue
            yj, x0j, x1j = full_rules[j]
            if yj - stack[-1][0] > 420.0:
                break
            if abs(x0j - rx0) <= 14.0 and abs(x1j - rx1) <= 14.0:
                stack.append(full_rules[j])
                used_rule[j] = True
        if len(stack) >= 3:
            stacks.append(stack)

    recovered: list[FastVectorTable] = []
    for stack in stacks:
        tx0 = min(r[1] for r in stack)
        tx1 = max(r[2] for r in stack)
        ty0 = stack[0][0]
        ty1 = stack[-1][0]
        if (tx1 - tx0) < 85.0 or (ty1 - ty0) < 24.0:
            continue

        # Skip if >= 3 vertical rules cross this box (already handled by closed ruled grid clustering)
        crossing_v = sum(
            1
            for vx, vy0, vy1 in v_segs
            if tx0 - 4.0 <= vx <= tx1 + 4.0 and min(vy1, ty1) - max(vy0, ty0) >= (ty1 - ty0) * 0.35
        )
        if crossing_v >= 3:
            continue

        # Extract word-level boxes inside [tx0, tx1] x [ty0, ty1] for accurate column gap separation
        words: list[tuple[float, float, float, float, str]] = []
        if page is not None and hasattr(page, "get_text"):
            try:
                raw_words = page.get_text("words", clip=fitz.Rect(tx0 - 3.0, ty0 - 2.0, tx1 + 3.0, ty1 + 2.0))
                for rw in raw_words:
                    if len(rw) >= 5 and str(rw[4]).strip():
                        wx0, wy0, wx1, wy1 = float(rw[0]), float(rw[1]), float(rw[2]), float(rw[3])
                        wcy = (wy0 + wy1) * 0.5
                        if ty0 - 1.5 <= wcy <= ty1 + 1.5:
                            words.append((wx0, wy0, wx1, wy1, _clean_span_text(str(rw[4]))))
            except Exception:
                words = []
        if not words:
            for sx0, sy0, sx1, sy1, stext in page_spans:
                cx = (sx0 + sx1) * 0.5
                cy = (sy0 + sy1) * 0.5
                if tx0 - 3.0 <= cx <= tx1 + 3.0 and ty0 - 1.5 <= cy <= ty1 + 1.5:
                    words.append((sx0, sy0, sx1, sy1, stext))
        if len(words) < 4:
            continue

        # Choose the header-separating midrule (first internal full-width rule with text above & below)
        y_mid: float | None = None
        for cand_rule in stack[1:-1]:
            ym = cand_rule[0]
            above = sum(1 for w in words if ty0 <= (w[1] + w[3]) * 0.5 < ym)
            below = sum(1 for w in words if ym < (w[1] + w[3]) * 0.5 <= ty1)
            if above >= 2 and below >= 2:
                y_mid = ym
                break
        if y_mid is None:
            continue

        # Group words into visual lines by vertical center
        words.sort(key=lambda w: ((w[1] + w[3]) * 0.5, w[0]))
        v_lines: list[list[tuple[float, float, float, float, str]]] = []
        for w in words:
            wcy = (w[1] + w[3]) * 0.5
            if not v_lines:
                v_lines.append([w])
                continue
            mean_cy = sum((item[1] + item[3]) * 0.5 for item in v_lines[-1]) / len(v_lines[-1])
            if abs(wcy - mean_cy) <= 3.2:
                v_lines[-1].append(w)
            else:
                v_lines[-1].sort(key=lambda item: item[0])
                v_lines.append([w])
        if v_lines:
            v_lines[-1].sort(key=lambda item: item[0])

        header_lines = [ln for ln in v_lines if sum((w[1] + w[3]) * 0.5 for w in ln) / len(ln) < y_mid]
        body_lines = [ln for ln in v_lines if sum((w[1] + w[3]) * 0.5 for w in ln) / len(ln) > y_mid]
        if not header_lines or not body_lines or len(header_lines) > 4:
            continue

        # Estimate normal intra-phrase space gap vs inter-column gap from body words
        intra_gaps: list[float] = []
        for ln in body_lines:
            for a, b in zip(ln, ln[1:], strict=False):
                g = b[0] - a[2]
                if 0.0 < g <= 10.0:
                    intra_gaps.append(g)
        median_space = sorted(intra_gaps)[len(intra_gaps) // 2] if intra_gaps else 2.5
        col_gap = max(7.0, median_space * 2.2)

        # Segment each body line into horizontal chunks, then cluster body chunks into column bands
        body_segments_per_line: list[list[tuple[float, float, str]]] = []
        for ln in body_lines:
            segs: list[list[tuple[float, float, float, float, str]]] = [[ln[0]]]
            for prev_w, cur_w in zip(ln, ln[1:], strict=False):
                if cur_w[0] - prev_w[2] >= col_gap:
                    segs.append([cur_w])
                else:
                    segs[-1].append(cur_w)
            body_segments_per_line.append(
                [(s[0][0], s[-1][2], " ".join(x[4] for x in s)) for s in segs]
            )

        # Exclude single-segment section sub-banners inside body when computing column X-bands
        multi_seg_body = [segs for segs in body_segments_per_line if len(segs) >= 2]
        if not multi_seg_body or len(multi_seg_body) / len(body_segments_per_line) < 0.5:
            continue

        intervals = sorted((s[0], s[1]) for segs in multi_seg_body for s in segs)
        col_bands: list[tuple[float, float]] = [intervals[0]]
        for ix0, ix1 in intervals[1:]:
            px0, px1 = col_bands[-1]
            if ix0 - px1 < max(5.5, col_gap * 0.75):
                col_bands[-1] = (px0, max(px1, ix1))
            else:
                col_bands.append((ix0, ix1))

        # Merge complementary bands that never co-occur on the same body row
        merged_changed = True
        while merged_changed and len(col_bands) > 2:
            merged_changed = False
            occ: list[set[int]] = [set() for _ in col_bands]
            for r_i, segs in enumerate(multi_seg_body):
                for sx0, sx1, _ in segs:
                    scx = (sx0 + sx1) * 0.5
                    best_c = min(
                        range(len(col_bands)),
                        key=lambda c: max(0.0, col_bands[c][0] - scx, scx - col_bands[c][1]),
                    )
                    occ[best_c].add(r_i)
            for c_i in range(len(col_bands) - 1):
                if (col_bands[c_i + 1][0] - col_bands[c_i][1]) <= 60.0 and not (occ[c_i] & occ[c_i + 1]):
                    if min(len(occ[c_i]), len(occ[c_i + 1])) <= max(1, len(multi_seg_body) // 4):
                        col_bands[c_i : c_i + 2] = [(col_bands[c_i][0], col_bands[c_i + 1][1])]
                        merged_changed = True
                        break

        col_count = len(col_bands)
        if col_count < 2 or col_count > 30:
            continue

        # Prose callout box guard: reject if cells look like long prose sentences
        sample_word_counts = [len(txt.split()) for segs in multi_seg_body for _, _, txt in segs if txt]
        if not sample_word_counts or sorted(sample_word_counts)[len(sample_word_counts) // 2] > 7:
            continue

        # Build Synthetic X grid coordinates separating col_bands
        col_xs = [tx0]
        for a, b in zip(col_bands, col_bands[1:], strict=False):
            col_xs.append((a[1] + b[0]) * 0.5)
        col_xs.append(tx1)

        all_lines = [*header_lines, *body_lines]
        row_count = len(all_lines)
        line_ys = [
            (min(w[1] for w in ln), max(w[3] for w in ln))
            for ln in all_lines
        ]
        row_ys = [ty0]
        for a, b in zip(line_ys, line_ys[1:], strict=False):
            row_ys.append((a[1] + b[0]) * 0.5)
        row_ys.append(ty1)

        # Collect partial cmidrule segments inside the header zone (ty0 < y < y_mid)
        cmidrules: list[tuple[float, float, float]] = []
        for y_val, ivs in rules_by_y:
            if ty0 + 2.0 < y_val < y_mid - 2.0:
                for ix0, ix1 in ivs:
                    if tx0 - 4.0 <= ix0 and ix1 <= tx1 + 4.0 and (ix1 - ix0) < (tx1 - tx0) * 0.92:
                        cmidrules.append((y_val, ix0, ix1))

        rows_out: list[list[object]] = []
        cells_flat: list[object] = [None] * (row_count * col_count)
        has_spanning = False

        # Map header lines onto col_bands with colspan inference!
        n_hdr = len(header_lines)
        for h_idx, ln in enumerate(header_lines):
            # Split header words by col_gap OR cmidrule boundaries right below this header tier
            ln_y1 = line_ys[h_idx][1]
            active_cmids = [
                (cx0, cx1)
                for cy_r, cx0, cx1 in cmidrules
                if ln_y1 - 1.0 <= cy_r <= (line_ys[h_idx + 1][0] + 2.0 if h_idx + 1 < n_hdr else y_mid)
            ]
            h_segs_line: list[list[tuple[float, float, float, float, str]]] = [[ln[0]]]
            for prev_w, cur_w in zip(ln, ln[1:], strict=False):
                same_cmid = any(
                    cx0 - 3.0 <= (prev_w[0] + prev_w[2]) * 0.5 <= cx1 + 3.0
                    and cx0 - 3.0 <= (cur_w[0] + cur_w[2]) * 0.5 <= cx1 + 3.0
                    for cx0, cx1 in active_cmids
                )
                diff_cmid = bool(active_cmids) and not same_cmid and (
                    any(cx0 - 3.0 <= (prev_w[0] + prev_w[2]) * 0.5 <= cx1 + 3.0 for cx0, cx1 in active_cmids)
                    or any(cx0 - 3.0 <= (cur_w[0] + cur_w[2]) * 0.5 <= cx1 + 3.0 for cx0, cx1 in active_cmids)
                )
                if diff_cmid or (not same_cmid and (cur_w[0] - prev_w[2]) >= col_gap):
                    h_segs_line.append([cur_w])
                else:
                    h_segs_line[-1].append(cur_w)

            row_vals: list[object] = ["" for _ in range(col_count)]
            occupied = [False] * col_count
            for seg in h_segs_line:
                sx0, sx1 = seg[0][0], seg[-1][2]
                stxt = _clean_span_text(" ".join(w[4] for w in seg))
                # Expand segment span to matching cmidrule if enclosed by one
                for cx0, cx1 in active_cmids:
                    if cx0 - 4.0 <= sx0 and sx1 <= cx1 + 4.0:
                        sx0, sx1 = min(sx0, cx0), max(sx1, cx1)
                        break
                overlapped = [
                    c
                    for c, (bx0, bx1) in enumerate(col_bands)
                    if not occupied[c] and min(sx1, bx1) - max(sx0, bx0) >= -2.0 and sx0 <= bx1 + 4.0 and sx1 >= bx0 - 4.0
                    and (min(sx1, bx1) - max(sx0, bx0) > 2.0 or (bx0 <= (sx0 + sx1) * 0.5 <= bx1))
                ]
                if not overlapped:
                    scx = (sx0 + sx1) * 0.5
                    free_cols = [c for c in range(col_count) if not occupied[c]]
                    if not free_cols:
                        continue
                    nearest = min(
                        free_cols,
                        key=lambda c: max(0.0, col_bands[c][0] - scx, scx - col_bands[c][1]),
                    )
                    overlapped = [nearest]
                # Only allow multi-column span on parent header tiers (h_idx < n_hdr - 1)
                if h_idx == n_hdr - 1 and len(overlapped) > 1:
                    scx = (sx0 + sx1) * 0.5
                    nearest = min(
                        overlapped,
                        key=lambda c: abs((col_bands[c][0] + col_bands[c][1]) * 0.5 - scx),
                    )
                    overlapped = [nearest]
                c_start, c_end = min(overlapped), max(overlapped)
                if c_end > c_start:
                    has_spanning = True
                cell_rect = (col_xs[c_start], row_ys[h_idx], col_xs[c_end + 1], row_ys[h_idx + 1])
                row_vals[c_start] = stxt
                cells_flat[h_idx * col_count + c_start] = cell_rect
                for c in range(c_start + 1, c_end + 1):
                    occupied[c] = True
                    row_vals[c] = None
                    cells_flat[h_idx * col_count + c] = cell_rect
                occupied[c_start] = True
            for c in range(col_count):
                if cells_flat[h_idx * col_count + c] is None:
                    cells_flat[h_idx * col_count + c] = (col_xs[c], row_ys[h_idx], col_xs[c + 1], row_ys[h_idx + 1])
            rows_out.append(row_vals)

        # Map body rows onto col_bands
        for b_offset, ln in enumerate(body_lines):
            r_idx = n_hdr + b_offset
            buckets: list[list[str]] = [[] for _ in range(col_count)]
            for wx0, _wy0, wx1, _wy1, wtxt in ln:
                wcx = (wx0 + wx1) * 0.5
                best_c = min(
                    range(col_count),
                    key=lambda c: max(0.0, col_bands[c][0] - wcx, wcx - col_bands[c][1]),
                )
                buckets[best_c].append(wtxt)
            row_vals = [_clean_span_text(" ".join(b)) for b in buckets]
            for c in range(col_count):
                cells_flat[r_idx * col_count + c] = (col_xs[c], row_ys[r_idx], col_xs[c + 1], row_ys[r_idx + 1])
            rows_out.append(row_vals)

        norm_grid = [[_normalize_cell(str(cell) if cell is not None else "") for cell in row] for row in rows_out]
        norm_grid = [row for row in norm_grid if any(row)]
        if len(norm_grid) < 2:
            continue

        recovered.append(
            FastVectorTable(
                bbox=(float(tx0), float(ty0), float(tx1), float(ty1)),
                rows=rows_out,
                row_count=row_count,
                col_count=col_count,
                cells=cells_flat,
                has_spanning_cells=has_spanning,
                normalized_grid=norm_grid,
            )
        )

    return recovered


def _implicit_rules(horizontal, vertical):
    """Recover missing internal rules from repeated, abutting vertical strokes.

    A run needs four distinct walls shared by adjacent bands and at least
    two missing boundaries. A partial horizontal rule is evidence of a
    deliberate span and must never be extended. Keep separate frames apart.
    """
    if len(vertical) < 12:
        return []
    endpoints = {}
    anchor = None
    for y in sorted({v for _, a, b in vertical for v in (a, b)}):
        if anchor is None or y - anchor > 0.5:
            anchor = y
        endpoints[y] = anchor
    bands = {}
    for x, top, bottom in vertical:
        if bottom - top >= 9:
            bands.setdefault((endpoints[top], endpoints[bottom]), set()).add(round(x, 1))
    starts = {}
    for (top, bottom), xs in bands.items():
        if len(xs) >= 4:
            starts.setdefault(top, []).append((bottom, xs))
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
                if not any(
                    x0 <= left + _SNAP_TOL and x1 >= right - _SNAP_TOL
                    for x0, x1 in frames
                ):
                    continue
                if any(
                    abs(y - bottom) <= _SNAP_TOL and x1 > left and x0 < right
                    for y, x0, x1 in horizontal
                ):
                    continue
                rules.append((top, bottom, end, left, right))
    heads = {(a, b, l, r) for a, b, _, l, r in rules}
    tails = {(b, c, l, r) for _, b, c, l, r in rules}
    return sorted(
        {
            (b, l, r)
            for a, b, c, l, r in rules
            if (a, b, l, r) in tails or (b, c, l, r) in heads
        }
    )


def _covers(old, new):
    return (
        new[0] <= old[0] + _SNAP_TOL
        and new[1] <= old[1] + _SNAP_TOL
        and new[2] >= old[2] - _SNAP_TOL
        and new[3] >= old[3] - _SNAP_TOL
    )


def _numeric_cells(tables):
    """Count standalone numbers with multiplicity, signs and grouping punctuation."""
    return Counter(
        re.sub(r"\s+", "", str(value))
        for table in tables
        for row in table.rows
        for value in row
        if value and re.fullmatch(r"[△▲+−(\-]?\s*\d[\d,.]*(?:%|\))?", str(value).strip())
    )


def extract_fast_vector_tables(
    page_dict: dict[str, Any],
    drawings: list[dict[str, Any]],
    *,
    page: fitz.Page | None = None,
) -> tuple[list[FastVectorTable], bool]:
    """Extract ruled tables (both closed grids and horizontal-rule ``booktabs`` tables)
    from vector drawings + pre-extracted ``page_dict`` spans.

    Returns ``(tables, reliable)``:
    - When ``reliable`` is True, all ruled structures on the page were cleanly parsed
      (so callers can skip slow ``page.find_tables()``).
    - When ``reliable`` is False, callers should fall back to ``page.find_tables()``.
    """
    h_segs, v_segs = extract_drawing_segments(drawings)
    if len(h_segs) < 3:
        return [], True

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

    if len(v_segs) < 3:
        booktabs = _extract_booktabs_tables(
            page_spans, h_segs, v_segs, excluded_bboxes=[], page=page
        )
        if booktabs:
            return booktabs, True
        return [], False

    original, reliable = _extract_closed_grids(page_spans, h_segs, v_segs, page)
    if original:
        inferred = _implicit_rules(h_segs, v_segs)
        if inferred:
            walls: dict[float, list[tuple[float, float]]] = {}
            for x, top, bottom in v_segs:
                walls.setdefault(x, []).append((top, bottom))
            joined = [
                (x, a, b)
                for x, intervals in walls.items()
                for a, b in _merge_intervals(intervals, gap=0.5)
            ]
            candidate, _ = _extract_closed_grids(
                page_spans, h_segs + inferred, joined, page
            )
            if _numeric_cells(original) < _numeric_cells(candidate) and all(
                any(_covers(old.bbox, new.bbox) for new in candidate)
                for old in original
            ):
                original, reliable = candidate, True

    tables = list(original)
    # Also check for horizontal-rule-only (booktabs) tables outside already-extracted closed grids
    booktabs_extra = _extract_booktabs_tables(
        page_spans,
        h_segs,
        v_segs,
        excluded_bboxes=[t.bbox for t in tables],
        page=page,
    )
    if booktabs_extra:
        tables.extend(booktabs_extra)
        tables.sort(key=lambda t: (t.bbox[1], t.bbox[0]))
        reliable = True

    return tables, reliable


def _extract_closed_grids(
    page_spans: list[tuple[float, float, float, float, str]],
    h_segs: list[tuple[float, float, float]],
    v_segs: list[tuple[float, float, float]],
    page: fitz.Page | None,
) -> tuple[list[FastVectorTable], bool]:
    clusters = _cluster_segments_into_tables(h_segs, v_segs)
    if not clusters:
        booktabs = _extract_booktabs_tables(
            page_spans, h_segs, v_segs, excluded_bboxes=[], page=page
        )
        if booktabs:
            return booktabs, True
        return [], False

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
