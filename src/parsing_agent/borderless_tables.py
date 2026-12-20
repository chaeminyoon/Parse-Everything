"""General-purpose keyless borderless table detection and Markdown recovery.

Detects whitespace-aligned borderless tables directly from PyMuPDF word geometry
using 1D horizontal whitespace projection and vertical continuity checks, then
recovers plain-text table blocks in parser Markdown outputs idempotently.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
import statistics
from typing import Sequence

import fitz

from parsing_agent.textutil import rows_to_markdown

_WORD_RE = re.compile(r"\w+")
_TOC_LEADER_RE = re.compile(r"\.{3,}|·{3,}|…{2,}")
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•·◦▪]|\u2022)\s+")
_PAGE_MARKER_RE = re.compile(r"^<!-- page \d+ -->$")
_HTML_TABLE_START_RE = re.compile(r"<table\b", re.IGNORECASE)
_HTML_TABLE_END_RE = re.compile(r"</table>", re.IGNORECASE)


@dataclass(frozen=True)
class BorderlessTable:
    """Detected borderless table region and extracted cell grid."""

    page_number: int
    bbox: tuple[float, float, float, float]
    rows: list[list[str]]
    monthly: bool = False
    cells: tuple[object, ...] = ()
    has_spanning_cells: bool = False


@dataclass(frozen=True)
class _WordBox:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2.0

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2.0

    @property
    def height(self) -> float:
        return self.y1 - self.y0


@dataclass(frozen=True)
class _VisualLine:
    words: list[_WordBox]
    cy: float
    segments: list[list[_WordBox]]
    is_toc_leader: bool


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall((text or "").lower())


def _point_in_any_rect(x: float, y: float, rects: Sequence[fitz.Rect]) -> bool:
    return any(rect.x0 <= x <= rect.x1 and rect.y0 <= y <= rect.y1 for rect in rects)


def _extract_filtered_words(
    page: fitz.Page,
    exclude_rects: Sequence[fitz.Rect] | None,
) -> list[_WordBox]:
    try:
        raw_words = page.get_text("words")
    except Exception:
        return []

    excluded = [fitz.Rect(rect) for rect in exclude_rects] if exclude_rects else []
    words: list[_WordBox] = []
    for raw in raw_words:
        if len(raw) < 5:
            continue
        text = str(raw[4]).strip()
        if not text:
            continue
        x0, y0, x1, y1 = float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])
        if x1 <= x0 or y1 <= y0:
            continue
        cx = (x0 + x1) / 2.0
        cy = (y0 + y1) / 2.0
        if excluded and _point_in_any_rect(cx, cy, excluded):
            continue
        words.append(_WordBox(x0=x0, y0=y0, x1=x1, y1=y1, text=text))
    return words


def _group_words_into_lines(
    words: list[_WordBox],
    *,
    y_tolerance: float = 3.5,
) -> list[list[_WordBox]]:
    if not words:
        return []
    ordered = sorted(words, key=lambda word: (word.cy, word.x0))
    lines: list[list[_WordBox]] = []
    current: list[_WordBox] = []
    cy_sum = 0.0

    for word in ordered:
        if not current:
            current = [word]
            cy_sum = word.cy
            continue
        mean_cy = cy_sum / len(current)
        if abs(word.cy - mean_cy) <= y_tolerance:
            current.append(word)
            cy_sum += word.cy
        else:
            lines.append(sorted(current, key=lambda item: (item.x0, item.x1)))
            current = [word]
            cy_sum = word.cy

    if current:
        lines.append(sorted(current, key=lambda item: (item.x0, item.x1)))
    return lines


def _estimate_gutter_threshold(word_lines: list[list[_WordBox]]) -> float:
    heights = [word.height for line in word_lines for word in line if word.height > 0]
    median_height = statistics.median(heights) if heights else 10.0
    max_space_gap = max(12.0, median_height)

    space_gaps: list[float] = []
    for line in word_lines:
        for prev, curr in zip(line, line[1:], strict=False):
            gap = curr.x0 - prev.x1
            if 0.0 < gap <= max_space_gap:
                space_gaps.append(gap)

    median_space_gap = statistics.median(space_gaps) if space_gaps else 0.3 * median_height
    return max(10.0, 2.2 * median_space_gap)


def _is_toc_leader_line(line: list[_WordBox], segments: list[list[_WordBox]]) -> bool:
    joined = " ".join(word.text for word in line)
    if _TOC_LEADER_RE.search(joined):
        return True
    for segment in segments:
        seg_text = "".join(word.text for word in segment)
        if len(seg_text) >= 3 and set(seg_text) <= {".", "·", "…"}:
            return True
    return False


def _build_visual_lines(
    word_lines: list[list[_WordBox]],
    gutter_threshold: float,
) -> list[_VisualLine]:
    visual_lines: list[_VisualLine] = []
    for line in word_lines:
        segments: list[list[_WordBox]] = [[line[0]]]
        for prev, curr in zip(line, line[1:], strict=False):
            if curr.x0 - prev.x1 >= gutter_threshold:
                segments.append([curr])
            else:
                segments[-1].append(curr)
        cy = statistics.fmean(word.cy for word in line)
        visual_lines.append(
            _VisualLine(
                words=line,
                cy=cy,
                segments=segments,
                is_toc_leader=_is_toc_leader_line(line, segments),
            )
        )
    return visual_lines


def _split_run_by_vertical_gaps(run: list[_VisualLine]) -> list[list[_VisualLine]]:
    if len(run) < 3:
        return []
    dys = [run[idx].cy - run[idx - 1].cy for idx in range(1, len(run))]
    median_dy = statistics.median(dys)
    ref_dy = min(dys) if len(dys) == 2 and max(dys) > 2.4 * min(dys) else median_dy
    if ref_dy <= 0:
        return [run]

    max_dy = 2.4 * ref_dy
    sub_runs: list[list[_VisualLine]] = []
    current: list[_VisualLine] = [run[0]]
    for idx, line in enumerate(run[1:], start=1):
        dy = line.cy - run[idx - 1].cy
        if dy > max_dy:
            if len(current) >= 3:
                sub_runs.append(current)
            current = [line]
        else:
            current.append(line)
    if len(current) >= 3:
        sub_runs.append(current)
    return sub_runs


def _collect_candidate_runs(visual_lines: list[_VisualLine]) -> list[list[_VisualLine]]:
    raw_runs: list[list[_VisualLine]] = []
    current: list[_VisualLine] = []
    for line in visual_lines:
        if len(line.segments) >= 2 and not line.is_toc_leader:
            current.append(line)
        else:
            if len(current) >= 3:
                raw_runs.append(current)
            current = []
    if len(current) >= 3:
        raw_runs.append(current)

    runs: list[list[_VisualLine]] = []
    for raw_run in raw_runs:
        runs.extend(_split_run_by_vertical_gaps(raw_run))
    return runs


def _compute_column_bands(
    run: list[_VisualLine],
    *,
    min_gap: float = 8.0,
) -> list[tuple[float, float]]:
    intervals = sorted(
        ((word.x0, word.x1) for line in run for word in line.words),
        key=lambda span: (span[0], span[1]),
    )
    if not intervals:
        return []

    bands: list[tuple[float, float]] = [intervals[0]]
    for x0, x1 in intervals[1:]:
        prev_x0, prev_x1 = bands[-1]
        if x0 - prev_x1 < min_gap:
            bands[-1] = (prev_x0, max(prev_x1, x1))
        else:
            bands.append((x0, x1))
    return _merge_complementary_bands(run, bands)


def _band_row_occupancy(
    run: list[_VisualLine],
    bands: list[tuple[float, float]],
) -> list[set[int]]:
    occupancy: list[set[int]] = [set() for _ in bands]
    for row_idx, line in enumerate(run):
        for word in line.words:
            for col_idx, (bx0, bx1) in enumerate(bands):
                if bx0 <= word.cx <= bx1:
                    occupancy[col_idx].add(row_idx)
                    break
    return occupancy


def _merge_complementary_bands(
    run: list[_VisualLine],
    bands: list[tuple[float, float]],
    *,
    max_internal_gap: float = 120.0,
) -> list[tuple[float, float]]:
    """Merge adjacent bands that never co-occur on the same row (e.g. left header + right numbers)."""
    num_rows = len(run)
    merged = list(bands)
    while len(merged) > 1:
        occupancy = _band_row_occupancy(run, merged)
        best_pair: tuple[float, int] | None = None
        for idx in range(len(merged) - 1):
            gap = merged[idx + 1][0] - merged[idx][1]
            if gap > max_internal_gap:
                continue
            occ_left, occ_right = occupancy[idx], occupancy[idx + 1]
            if not occ_left or not occ_right or (occ_left & occ_right):
                continue
            min_occ = min(len(occ_left), len(occ_right))
            combined_ratio = len(occ_left | occ_right) / num_rows
            if min_occ <= max(1, num_rows // 3) or combined_ratio >= 0.70:
                if best_pair is None or gap < best_pair[0]:
                    best_pair = (gap, idx)
        if best_pair is None:
            break
        _, idx = best_pair
        merged[idx : idx + 2] = [(merged[idx][0], merged[idx + 1][1])]
    return merged


def _assign_words_to_bands(
    run: list[_VisualLine],
    bands: list[tuple[float, float]],
) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in run:
        cells: list[list[_WordBox]] = [[] for _ in bands]
        for word in line.words:
            cx = word.cx
            best_col = min(
                range(len(bands)),
                key=lambda col: max(0.0, bands[col][0] - cx, cx - bands[col][1]),
            )
            cells[best_col].append(word)
        row = [
            " ".join(word.text for word in sorted(col_words, key=lambda item: item.x0)).strip()
            for col_words in cells
        ]
        if any(row):
            rows.append(row)
    return rows


def _passes_table_guards(rows: list[list[str]], num_bands: int) -> bool:
    if len(rows) < 3 or num_bands < 3:
        return False

    total_cells = len(rows) * num_bands
    non_empty = [cell for row in rows for cell in row if cell]
    if not non_empty:
        return False

    fill_ratio = len(non_empty) / total_cells
    avg_non_empty = len(non_empty) / len(rows)
    if fill_ratio < 0.70 or avg_non_empty < 2.5:
        return False

    median_cell_words = statistics.median(len(cell.split()) for cell in non_empty)
    if median_cell_words > 6:
        return False

    bullet_rows = 0
    prose_sentence_rows = 0
    for row in rows:
        first_non_empty = next((cell for cell in row if cell), "")
        if _BULLET_PREFIX_RE.match(first_non_empty):
            bullet_rows += 1
        row_text = " ".join(cell for cell in row if cell)
        if len(row_text.split()) >= 10 and row_text.rstrip().endswith((".", "。")):
            prose_sentence_rows += 1

    if bullet_rows >= max(2, len(rows) // 2):
        return False
    if prose_sentence_rows >= 2 or (
        prose_sentence_rows >= 1 and prose_sentence_rows / len(rows) >= 0.30
    ):
        return False
    return True


def detect_borderless_tables(
    page: fitz.Page,
    *,
    exclude_rects: Sequence[fitz.Rect] | None = None,
) -> list[BorderlessTable]:
    """Detect whitespace-aligned borderless tables on a single PDF page."""
    words = _extract_filtered_words(page, exclude_rects)
    if not words:
        return []

    word_lines = _group_words_into_lines(words, y_tolerance=3.5)
    if len(word_lines) < 3:
        return []

    gutter_threshold = _estimate_gutter_threshold(word_lines)
    visual_lines = _build_visual_lines(word_lines, gutter_threshold)
    runs = _collect_candidate_runs(visual_lines)
    if not runs:
        return []

    raw_page_num = getattr(page, "number", 0)
    page_number = (raw_page_num if isinstance(raw_page_num, int) else 0) + 1

    tables: list[BorderlessTable] = []
    for run in runs:
        # Separate wide spanning top header row from multi-column body core rows so
        # a colspan parent header never bridges across body column gaps!
        seg_counts = [len(ln.segments) for ln in run]
        modal_segs = Counter(seg_counts).most_common(1)[0][0]
        header_prefix: list[_VisualLine] = []
        body_run = run
        if len(run) >= 4 and len(run[0].segments) < modal_segs and all(len(ln.segments) >= modal_segs - 1 for ln in run[1:]):
            header_prefix = [run[0]]
            body_run = run[1:]

        bands = _compute_column_bands(body_run, min_gap=8.0)
        if len(bands) < 3:
            bands = _compute_column_bands(run, min_gap=8.0)
            header_prefix = []
            body_run = run
        if len(bands) < 3:
            continue

        def _resolve_header_segment_span(
            sx0: float,
            sx1: float,
            left_bound: float,
            right_bound: float,
            col_bands: list[tuple[float, float]],
        ) -> list[int]:
            scx = (sx0 + sx1) * 0.5
            # 1. Direct horizontal overlap with column bands inside territory
            direct = [
                c
                for c, (bx0, bx1) in enumerate(col_bands)
                if left_bound - 2.0 <= (bx0 + bx1) * 0.5 <= right_bound + 2.0
                and (min(sx1, bx1) - max(sx0, bx0) > 0.0 or (sx0 - 4.0 <= (bx0 + bx1) * 0.5 <= sx1 + 4.0))
            ]
            if len(direct) >= 2:
                return list(range(min(direct), max(direct) + 1))

            # 2. Centered spanning header (e.g. "합 계" or "Seasonal Output" centered over the gap
            #    between two or more sub-columns without reaching both outer edges)
            eligible = [
                c
                for c, (bx0, bx1) in enumerate(col_bands)
                if left_bound - 4.0 <= (bx0 + bx1) * 0.5 <= right_bound + 4.0
            ]
            best_group: tuple[float, list[int]] | None = None
            for idx_a in range(len(eligible)):
                for idx_b in range(idx_a + 1, min(idx_a + 4, len(eligible))):
                    c_lo, c_hi = eligible[idx_a], eligible[idx_b]
                    gx0, gx1 = col_bands[c_lo][0], col_bands[c_hi][1]
                    gw = max(gx1 - gx0, 1.0)
                    gcx = (gx0 + gx1) * 0.5
                    # Require header segment to sit strictly within the group's outer x-bounds
                    # and be reasonably centered over the group (including straddling an internal gap)
                    straddles_gap = any(
                        sx0 < col_bands[c + 1][0] and sx1 > col_bands[c][1]
                        for c in range(c_lo, c_hi)
                    )
                    center_err = abs(scx - gcx) / gw
                    if straddles_gap and sx0 >= gx0 - 12.0 and sx1 <= gx1 + 12.0 and center_err <= 0.25:
                        score = center_err + 0.04 * (c_hi - c_lo)
                        if best_group is None or score < best_group[0]:
                            best_group = (score, list(range(c_lo, c_hi + 1)))
            if best_group is not None:
                return best_group[1]
            if direct:
                return direct
            nearest = min(
                range(len(col_bands)),
                key=lambda c: max(0.0, col_bands[c][0] - scx, scx - col_bands[c][1]),
            )
            return [nearest]

        def _segment_territories(segs: list[list[_WordBox]], rx0: float, rx1: float) -> list[tuple[float, float]]:
            bounds: list[tuple[float, float]] = []
            for s_i, seg in enumerate(segs):
                lo = rx0 - 12.0 if s_i == 0 else (segs[s_i - 1][-1].x1 + seg[0].x0) * 0.5
                hi = rx1 + 12.0 if s_i + 1 == len(segs) else (seg[-1].x1 + segs[s_i + 1][0].x0) * 0.5
                bounds.append((lo, hi))
            return bounds

        # Also check if 1 preceding visual line immediately above run[0] is a spanning parent header row
        first_line = run[0]
        try:
            first_v_idx = visual_lines.index(first_line)
        except ValueError:
            first_v_idx = -1
        run_x0 = min(w.x0 for ln in run for w in ln.words)
        run_x1 = max(w.x1 for ln in run for w in ln.words)
        if first_v_idx > 0 and not header_prefix:
            prev_vl = visual_lines[first_v_idx - 1]
            dys = [run[i].cy - run[i - 1].cy for i in range(1, len(run))]
            med_dy = statistics.median(dys) if dys else 14.0
            prev_x0 = min(w.x0 for w in prev_vl.words)
            prev_x1 = max(w.x1 for w in prev_vl.words)
            prev_txt = " ".join(w.text for w in prev_vl.words).strip()
            is_caption = bool(re.match(r"^(?:<\s*)?(?:표|그림|table|figure)\s*\d", prev_txt, re.IGNORECASE))
            if (
                not prev_vl.is_toc_leader
                and not is_caption
                and not prev_txt.endswith((".", "다.", "요."))
                and 0.4 * med_dy <= (first_line.cy - prev_vl.cy) <= 1.85 * med_dy
                and prev_x0 >= run_x0 - 8.0
                and prev_x1 <= run_x1 + 8.0
                and 1 <= len(prev_vl.segments) < len(bands)
                and len(prev_vl.words) <= len(bands) * 2
                and not any(re.search(r"\d", w.text) and not re.fullmatch(r"(?:19|20)\d{2}년?", w.text) for w in prev_vl.words)
            ):
                territories = _segment_territories(prev_vl.segments, run_x0, run_x1)
                overlaps_multi = any(
                    len(_resolve_header_segment_span(seg[0].x0, seg[-1].x1, lo, hi, bands)) >= 2
                    for seg, (lo, hi) in zip(prev_vl.segments, territories, strict=True)
                )
                if overlaps_multi:
                    header_prefix = [prev_vl]

        body_rows = _assign_words_to_bands(body_run, bands)
        if not _passes_table_guards(body_rows, len(bands)):
            continue

        all_run_lines = [*header_prefix, *body_run]
        run_words = [word for line in all_run_lines for word in line.words]
        bbox = (
            min(word.x0 for word in run_words),
            min(word.y0 for word in run_words),
            max(word.x1 for word in run_words),
            max(word.y1 for word in run_words),
        )

        if header_prefix:
            # Map parent header segments onto body column bands and flatten into Parent / Child headers!
            parent_labels = ["" for _ in bands]
            territories = _segment_territories(header_prefix[0].segments, run_x0, run_x1)
            for seg, (lo, hi) in zip(header_prefix[0].segments, territories, strict=True):
                sx0, sx1 = seg[0].x0, seg[-1].x1
                stxt = " ".join(w.text for w in seg).strip()
                spanned = _resolve_header_segment_span(sx0, sx1, lo, hi, bands)
                # Avoid copying a top-left pure corner stub word across non-numeric columns
                if min(spanned) == 0 and len(spanned) > 1 and not any(
                    re.search(r"\d", body_rows[r][c])
                    for r in range(1, len(body_rows))
                    for c in spanned[1:]
                ):
                    parent_labels[0] = stxt
                else:
                    for c in spanned:
                        parent_labels[c] = stxt
            child_header = body_rows[0]
            combined_header = [
                " / ".join(dict.fromkeys(v for v in (p, ch) if v))
                for p, ch in zip(parent_labels, child_header, strict=True)
            ]
            final_rows = [combined_header, *body_rows[1:]]
            tables.append(
                BorderlessTable(
                    page_number=page_number,
                    bbox=bbox,
                    rows=final_rows,
                    has_spanning_cells=True,
                )
            )
        else:
            tables.append(BorderlessTable(page_number=page_number, bbox=bbox, rows=body_rows))
    return tables


def _is_pipe_table_line(line: str) -> bool:
    stripped = line.strip()
    if "|" not in stripped:
        return False
    return (stripped.startswith("|") and stripped.endswith("|")) or stripped.count("|") >= 2


def _extract_existing_table_blocks(lines: list[str]) -> tuple[list[Counter[str]], set[int]]:
    counters: list[Counter[str]] = []
    table_indices: set[int] = set()
    idx = 0
    n = len(lines)

    while idx < n:
        if _is_pipe_table_line(lines[idx]):
            start = idx
            while idx < n and _is_pipe_table_line(lines[idx]):
                idx += 1
            block_lines = lines[start:idx]
            if len(block_lines) >= 2:
                table_indices.update(range(start, idx))
                tokens = _tokenize(" ".join(block_lines))
                if tokens:
                    counters.append(Counter(tokens))
            continue

        if _HTML_TABLE_START_RE.search(lines[idx]):
            start = idx
            while idx < n and not _HTML_TABLE_END_RE.search(lines[idx]):
                idx += 1
            if idx < n:
                idx += 1
            table_indices.update(range(start, idx))
            tokens = _tokenize(" ".join(lines[start:idx]))
            if tokens:
                counters.append(Counter(tokens))
            continue

        idx += 1

    return counters, table_indices


def _has_existing_table_overlap(
    target_counter: Counter[str],
    target_total: int,
    existing_counters: list[Counter[str]],
    *,
    threshold: float = 0.75,
) -> bool:
    if target_total <= 0:
        return True
    for existing in existing_counters:
        matched = sum((target_counter & existing).values())
        if matched / target_total >= threshold:
            return True
    return False


def _find_matching_plain_window(
    lines: list[str],
    table_indices: set[int],
    target_counter: Counter[str],
    target_total: int,
) -> tuple[int, int] | None:
    if target_total <= 0:
        return None

    line_tokens = [_tokenize(line) for line in lines]
    eligible = [
        idx not in table_indices and not _PAGE_MARKER_RE.match(line.strip())
        for idx, line in enumerate(lines)
    ]
    max_window_tokens = int(target_total / 0.75) + 5

    best_score: tuple[float, float, int] | None = None
    best_span: tuple[int, int] | None = None

    for start in range(len(lines)):
        if not eligible[start] or not lines[start].strip():
            continue
        start_toks = line_tokens[start]
        if not any(tok in target_counter for tok in start_toks):
            continue

        win_counter: Counter[str] = Counter()
        win_total = 0
        for end in range(start, len(lines)):
            if not eligible[end]:
                break
            toks = line_tokens[end]
            if toks:
                win_counter.update(toks)
                win_total += len(toks)
            if win_total > max_window_tokens:
                break
            if not lines[end].strip() or not any(tok in target_counter for tok in toks):
                continue

            matched = sum((win_counter & target_counter).values())
            precision = matched / win_total if win_total else 0.0
            recall = matched / target_total
            if precision >= 0.75 and recall >= 0.80:
                f1 = 2.0 * precision * recall / (precision + recall)
                score = (round(f1, 6), round(precision, 6), -(end - start))
                if best_score is None or score > best_score:
                    best_score = score
                    best_span = (start, end)

    return best_span


def has_ruled_table_drawings(page: fitz.Page, rect: fitz.Rect) -> bool:
    """Return True if vector drawings form ruled grid lines intersecting ``rect``.

    Guards against ``pymupdf-layout`` (activated globally when ``pymupdf4llm`` is
    imported) causing ``page.find_tables()`` to emit borderless tables with
    garbled columns and text.
    """
    if not hasattr(page, "get_drawings"):
        return True
    try:
        drawings = page.get_drawings()
    except Exception:
        return True
    if not drawings:
        return False

    expanded = fitz.Rect(rect.x0 - 4.0, rect.y0 - 4.0, rect.x1 + 4.0, rect.y1 + 4.0)
    has_horiz = False
    has_vert = False
    for drawing in drawings:
        draw_rect = drawing.get("rect")
        if draw_rect is not None and not fitz.Rect(draw_rect).intersects(expanded):
            continue
        for item in drawing.get("items", ()):
            op = item[0] if item else None
            if op == "re" and len(item) >= 2:
                item_rect = fitz.Rect(item[1])
                if item_rect.intersects(expanded):
                    if item_rect.width >= 20.0:
                        has_horiz = True
                    if item_rect.height >= 8.0:
                        has_vert = True
            elif op == "l" and len(item) >= 3:
                p1, p2 = item[1], item[2]
                seg_rect = fitz.Rect(min(p1.x, p2.x), min(p1.y, p2.y), max(p1.x, p2.x), max(p1.y, p2.y))
                if not seg_rect.intersects(expanded):
                    continue
                if abs(p1.y - p2.y) <= 2.0 and abs(p1.x - p2.x) >= 20.0:
                    has_horiz = True
                if abs(p1.x - p2.x) <= 2.0 and abs(p1.y - p2.y) >= 8.0:
                    has_vert = True
        if has_horiz and has_vert:
            return True
    return False


def _extract_pdf_borderless_tables(pdf_path: Path) -> list[BorderlessTable]:
    from parsing_agent.pdf_context import get_pdf_context

    try:
        ctx = get_pdf_context(pdf_path)
    except Exception:
        ctx = None

    if ctx is not None and ctx._borderless_tables is not None:
        return list(ctx._borderless_tables)

    tables: list[BorderlessTable] = []
    try:
        if ctx is not None:
            # Reuse cached ruled tables so we never re-run expensive page.find_tables()!
            ctx.get_ruled_tables()
            with fitz.open(pdf_path) as document:
                for page_index, page in enumerate(document, start=1):
                    exclude_rects = [
                        fitz.Rect(tbl.bbox)
                        for tbl in ctx.get_page_ruled_tables(page_index)
                    ]
                    tables.extend(detect_borderless_tables(page, exclude_rects=exclude_rects))
            ctx._borderless_tables = list(tables)
        else:
            with fitz.open(pdf_path) as document:
                for page in document:
                    exclude_rects = []
                    if hasattr(page, "find_tables"):
                        try:
                            finder = page.find_tables()
                        except Exception:
                            finder = None
                        layout_active = getattr(page, "layout_information", None) is not None
                        for table in getattr(finder, "tables", []) if finder is not None else []:
                            if getattr(table, "bbox", None):
                                rect = fitz.Rect(table.bbox)
                                if layout_active and not has_ruled_table_drawings(page, rect):
                                    continue
                                try:
                                    rows = table.extract()
                                except Exception:
                                    rows = None
                                if rows:
                                    exclude_rects.append(rect)
                    tables.extend(detect_borderless_tables(page, exclude_rects=exclude_rects))
    except Exception:
        return []
    return tables


def recover_borderless_tables_in_markdown(
    pdf_path: Path,
    content: str,
) -> tuple[str, int]:
    """Replace plain-text borderless table lines in Markdown using PDF geometry."""
    if not content.strip() or not pdf_path.exists():
        return content, 0

    detected = _extract_pdf_borderless_tables(pdf_path)
    if not detected:
        return content, 0

    trailing_newline = content.endswith("\n")
    lines = content.splitlines()
    recovered_count = 0
    existing_counters, table_indices = _extract_existing_table_blocks(lines)

    for bt in detected:
        table_tokens = _tokenize(" ".join(cell for row in bt.rows for cell in row))
        if not table_tokens:
            continue
        target_counter = Counter(table_tokens)
        target_total = len(table_tokens)

        if _has_existing_table_overlap(target_counter, target_total, existing_counters):
            continue

        span = _find_matching_plain_window(lines, table_indices, target_counter, target_total)
        if span is None:
            continue

        md_table = rows_to_markdown(bt.rows)
        if not md_table:
            continue

        start, end = span
        replacement = md_table.splitlines()
        if start > 0 and lines[start - 1].strip():
            replacement = ["", *replacement]
        if end + 1 < len(lines) and lines[end + 1].strip():
            replacement = [*replacement, ""]
        lines = [*lines[:start], *replacement, *lines[end + 1 :]]
        recovered_count += 1
        # Only rescan table blocks when lines were actually mutated.
        existing_counters, table_indices = _extract_existing_table_blocks(lines)

    if recovered_count == 0:
        return content, 0
    updated = "\n".join(lines)
    if trailing_newline:
        updated += "\n"
    return updated, recovered_count
