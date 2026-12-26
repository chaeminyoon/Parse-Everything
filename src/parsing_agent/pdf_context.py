"""Shared single-pass PDF analysis context, fast vector tables, and multi-core page chunking.

Eliminates redundant ``fitz.open()``, ``pypdf.PdfReader``, ``page.get_text()``, and
``page.find_tables()`` passes across ingestion, parser adapters, deterministic
evaluation, cross-parser fusion, TOC extraction, and borderless table recovery.
"""
from __future__ import annotations

import atexit
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import statistics
import threading
from typing import Any

import fitz

from parsing_agent.borderless_tables import BorderlessTable, detect_borderless_tables, has_ruled_table_drawings
from parsing_agent.fast_vector_tables import extract_fast_vector_tables

_WS_RE = re.compile(r"\s+")
_INVISIBLE_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_MULTI_SPACE_RE = re.compile(r"\s{2,}")
_TABLE_LABEL_CAPTURE_RE = re.compile(
    r"^\s*((?:table|\uD45C)\s*(?:<\s*)?(\d+(?:\.\d+)*(?:-\d+)?)(?:\s*>)?)",
    re.IGNORECASE,
)

_MAX_CACHED_DOCS = 32
_CACHE_LOCK = threading.Lock()
_FITZ_LOCK = threading.RLock()
_DOC_CACHE: OrderedDict[tuple[str, int, int], "PdfDocumentContext"] = OrderedDict()

_POOL_LOCK = threading.Lock()
_PROCESS_POOL: ProcessPoolExecutor | None = None


def _get_multicore_min_pages() -> int:
    try:
        return int(os.getenv("PARSING_AGENT_MULTICORE_MIN_PAGES", "40"))
    except ValueError:
        return 40


def _get_multicore_workers() -> int:
    raw = os.getenv("PARSING_AGENT_MULTICORE_WORKERS")
    if raw is not None:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    cpu = os.cpu_count() or 1
    return max(1, min(cpu, 4))


def _shutdown_process_pool() -> None:
    global _PROCESS_POOL
    with _POOL_LOCK:
        if _PROCESS_POOL is not None:
            _PROCESS_POOL.shutdown(wait=False, cancel_futures=True)
            _PROCESS_POOL = None


atexit.register(_shutdown_process_pool)


def _get_process_pool(workers: int) -> ProcessPoolExecutor:
    global _PROCESS_POOL
    with _POOL_LOCK:
        if _PROCESS_POOL is None:
            _PROCESS_POOL = ProcessPoolExecutor(max_workers=workers)
        return _PROCESS_POOL


def _normalize_cell(text: str | None) -> str:
    return _WS_RE.sub(" ", (text or "").strip()).lower()


def _extract_table_label_parts(line: str) -> tuple[str, str] | None:
    match = _TABLE_LABEL_CAPTURE_RE.match(line.strip())
    if match is None:
        return None
    return match.group(1).strip(), match.group(2).strip()


def _drawings_have_ruled_candidates(drawings: list[dict[str, Any]]) -> bool:
    """Fast pre-check (~0.02ms) over already-fetched page drawings."""
    if not drawings:
        return False
    horiz_count = 0
    vert_count = 0
    rect_count = 0
    for drawing in drawings:
        items = drawing.get("items") or ()
        for item in items:
            if not item:
                continue
            op = item[0]
            if op == "re" and len(item) >= 2:
                r = fitz.Rect(item[1])
                if r.width >= 15.0 or r.height >= 8.0:
                    rect_count += 1
                    if r.width >= 15.0:
                        horiz_count += 1
                    if r.height >= 8.0:
                        vert_count += 1
            elif op == "l" and len(item) >= 3:
                p1, p2 = item[1], item[2]
                dx = abs(p1.x - p2.x)
                dy = abs(p1.y - p2.y)
                if dy <= 2.5 and dx >= 15.0:
                    horiz_count += 1
                elif dx <= 2.5 and dy >= 8.0:
                    vert_count += 1
            elif op == "qu" and len(item) >= 2:
                rect_count += 1
                horiz_count += 1
                vert_count += 1
            if (horiz_count >= 2 and vert_count >= 2) or rect_count >= 2 or horiz_count >= 3:
                return True
    return False


def page_has_ruled_drawing_candidates(page: fitz.Page) -> bool:
    """Fast pre-check (~0.05ms) before invoking ruled table detection."""
    if not hasattr(page, "get_drawings"):
        return True
    try:
        drawings = page.get_drawings()
    except Exception:
        return True
    return _drawings_have_ruled_candidates(drawings)


def _has_spanning_cells_fast(cells: list[object], row_count: int, col_count: int) -> bool:
    if row_count <= 0 or col_count <= 0 or len(cells) != row_count * col_count:
        return False
    seen: set[tuple[float, float, float, float]] = set()
    for cell in cells:
        if cell is None:
            continue
        try:
            r = fitz.Rect(cell)
        except Exception:
            continue
        if r.is_empty:
            continue
        key = (round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2))
        if key in seen:
            return True
        seen.add(key)
    return False


def _detect_page_multicolumn(blocks: list[dict[str, Any]], page_width: float) -> bool:
    """Detect 2-column (symmetric or asymmetric) or 3-column layouts on a page."""
    if page_width <= 0:
        return False
    narrow: list[tuple[float, float, float, float]] = []
    spanning = 0
    for block in blocks:
        if block.get("type") != 0:
            continue
        bbox = block.get("bbox")
        if not bbox or len(bbox) < 4:
            continue
        x0, y0, x1, y1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
        width = x1 - x0
        if width < page_width * 0.12 or (y1 - y0) < 8.0:
            continue
        if width > page_width * 0.56:
            spanning += 1
        elif x0 < page_width * 0.92 and x1 > page_width * 0.08:
            narrow.append((x0, y0, x1, y1))

    if len(narrow) < 4:
        return False

    # Fast check 1: classic 2-column centered layout
    gutter_lo = page_width * 0.44
    gutter_hi = page_width * 0.56
    left_blocks = [(y0, y1) for x0, y0, x1, y1 in narrow if x1 <= gutter_hi]
    right_blocks = [(y0, y1) for x0, y0, x1, y1 in narrow if x0 >= gutter_lo]
    if len(left_blocks) >= 2 and len(right_blocks) >= 2:
        overlap = min(max(y1 for _, y1 in left_blocks), max(y1 for _, y1 in right_blocks)) - max(
            min(y0 for y0, _ in left_blocks), min(y0 for y0, _ in right_blocks)
        )
        if overlap > 40.0 and (len(left_blocks) + len(right_blocks)) >= spanning * 2:
            return True

    # General check 2: 3-column or asymmetric 2-column via vertical gutter sweep
    lo_x = page_width * 0.22
    hi_x = page_width * 0.78
    step = (hi_x - lo_x) / 100.0
    if step <= 0:
        return False
    max_cross = max(0, int(len(narrow) * 0.05))
    open_xs = [
        lo_x + i * step
        for i in range(101)
        if sum(1 for x0, _, x1, _ in narrow if x0 < (lo_x + i * step) - 2.0 and x1 > (lo_x + i * step) + 2.0) <= max_cross
    ]
    if not open_xs:
        return False
    intervals: list[tuple[float, float]] = []
    start = prev = open_xs[0]
    for cx in open_xs[1:]:
        if cx - prev > step * 1.5:
            intervals.append((start, prev))
            start = cx
        prev = cx
    intervals.append((start, prev))
    cuts = [(a + b) * 0.5 for a, b in intervals if (b - a) >= max(2.0, page_width * 0.008)]
    if not cuts:
        return False

    for cut_pair in (
        [(cuts[i], cuts[j]) for i in range(len(cuts)) for j in range(i + 1, len(cuts)) if cuts[j] - cuts[i] >= page_width * 0.22]
        + [(c,) for c in cuts if page_width * 0.28 <= c <= page_width * 0.72]
    ):
        buckets: list[list[tuple[float, float]]] = [[] for _ in range(len(cut_pair) + 1)]
        for x0, y0, x1, y1 in narrow:
            if any(x0 < c - 4.0 and x1 > c + 4.0 for c in cut_pair):
                continue
            mid = (x0 + x1) * 0.5
            buckets[sum(1 for c in cut_pair if mid > c)].append((y0, y1))
        if all(len(b) >= 2 for b in buckets):
            ok_overlap = True
            for a, b in zip(buckets, buckets[1:]):
                ov = min(max(y1 for _, y1 in a), max(y1 for _, y1 in b)) - max(min(y0 for y0, _ in a), min(y0 for y0, _ in b))
                if ov <= 40.0:
                    ok_overlap = False
                    break
            if ok_overlap and sum(len(b) for b in buckets) >= spanning * 2:
                return True
    return False


def _split_lines_by_gutters(
    block_lines: list[CachedPageLine],
    page_width: float,
) -> list[list[CachedPageLine]]:
    """Split a PDF block whose lines span 2 or 3 columns across clean vertical gutters."""
    if page_width <= 0 or len(block_lines) < 2:
        return [block_lines]

    # Try 3-column or dynamic 2-column vertical gutter split on narrow lines
    narrow = [ln for ln in block_lines if (ln.bbox[2] - ln.bbox[0]) < page_width * 0.56]
    wide = [ln for ln in block_lines if (ln.bbox[2] - ln.bbox[0]) >= page_width * 0.56]
    if len(narrow) < 2:
        return [block_lines]

    # Fast path: centered 2-column split (including mixed blocks with 1-2 spanning lines)
    left_lns = [ln for ln in narrow if ln.bbox[2] <= page_width * 0.505]
    right_lns = [ln for ln in narrow if ln.bbox[0] >= page_width * 0.495]
    if (
        left_lns
        and right_lns
        and len(left_lns) + len(right_lns) == len(narrow)
        and (min(ln.bbox[0] for ln in right_lns) - max(ln.bbox[2] for ln in left_lns)) >= max(4.0, page_width * 0.01)
    ):
        groups: list[list[CachedPageLine]] = []
        if wide:
            groups.append(wide)
        groups.extend([left_lns, right_lns])
        return groups

    # General 3-column or asymmetric 2-column gutter split
    lo_x = page_width * 0.25
    hi_x = page_width * 0.75
    step = (hi_x - lo_x) / 80.0
    if step <= 0:
        return [block_lines]
    open_xs = [
        lo_x + i * step
        for i in range(81)
        if not any(ln.bbox[0] < (lo_x + i * step) - 1.5 and ln.bbox[2] > (lo_x + i * step) + 1.5 for ln in narrow)
    ]
    if not open_xs:
        return [block_lines]
    intervals: list[tuple[float, float]] = []
    start = prev = open_xs[0]
    for cx in open_xs[1:]:
        if cx - prev > step * 1.5:
            intervals.append((start, prev))
            start = cx
        prev = cx
    intervals.append((start, prev))
    min_gap = max(6.0, page_width * 0.015)
    cuts = [(a + b) * 0.5 for a, b in intervals if (b - a) >= min_gap]
    if not cuts:
        return [block_lines]

    # Pick up to 2 well-separated cuts
    chosen: list[float] = []
    for c in cuts:
        if not chosen or (c - chosen[-1]) >= page_width * 0.22:
            chosen.append(c)
        if len(chosen) == 2:
            break

    buckets: list[list[CachedPageLine]] = [[] for _ in range(len(chosen) + 1)]
    for ln in narrow:
        mid = (ln.bbox[0] + ln.bbox[2]) * 0.5
        buckets[sum(1 for c in chosen if mid > c)].append(ln)
    non_empty = [b for b in buckets if b]
    if len(non_empty) >= 2:
        groups = []
        if wide:
            groups.append(wide)
        groups.extend(non_empty)
        return groups
    return [block_lines]


@dataclass(frozen=True, slots=True)
class CachedPageLine:
    bbox: tuple[float, float, float, float]
    text: str
    max_font_size: float
    is_bold: bool


@dataclass(frozen=True, slots=True)
class CachedPageBlock:
    bbox: tuple[float, float, float, float]
    lines: tuple[CachedPageLine, ...]


@dataclass(frozen=True, slots=True)
class CachedPdfTable:
    page_number: int
    region_index: int
    bbox: tuple[float, float, float, float]
    rows: list[list[object]]
    row_count: int
    col_count: int
    cells: list[object]
    has_spanning_cells: bool
    normalized_grid: list[list[str]]
    label_text: str | None = None
    label_number: str | None = None
    row_major: bool = False


@dataclass(frozen=True, slots=True)
class PdfPageProfile:
    page_number: int
    width: float
    height: float
    text_length: int
    image_area_ratio: float
    image_block_count: int
    has_ruled_drawings: bool
    is_multicolumn: bool
    complexity: str  # "fast" | "heavy"
    heavy_reasons: tuple[str, ...] = ()
    image_boxes: tuple[tuple[float, float, float, float], ...] = ()
    outline_text: bool = False


@dataclass(frozen=True, slots=True)
class NativeTable:
    """Detached from the lifetime of a PyMuPDF page and safe for worker transfer."""

    bbox: tuple
    cells: tuple
    col_count: int
    rows: tuple

    def extract(self):
        return [list(row) for row in self.rows]


def _native_tables(page):
    return tuple(
        NativeTable(
            tuple(t.bbox),
            tuple(getattr(t, "cells", ()) or ()),
            getattr(t, "col_count", 0),
            tuple(tuple(row) for row in (t.extract() or ())),
        )
        for t in page.find_tables().tables
        if getattr(t, "bbox", None)
    )


@dataclass(frozen=True, slots=True)
class _PageAnalysisChunkItem:
    page_number: int
    page_text: str
    profile: PdfPageProfile
    blocks: tuple[CachedPageBlock, ...]
    ruled_tables: tuple[CachedPdfTable, ...]
    borderless_tables: tuple[BorderlessTable, ...]
    page_area: float
    image_area: float
    font_size_samples: tuple[float, ...]
    heading_size_candidates: tuple[float, ...]
    native_tables: tuple[NativeTable, ...] | None = None


@dataclass
class PdfDocumentContext:
    path: Path
    page_count: int
    page_texts: list[str]
    toc: list[tuple[int, str, int]]
    image_diagnostics: dict[str, Any]
    page_profiles: list[PdfPageProfile]
    page_blocks: list[tuple[CachedPageBlock, ...]] = field(default_factory=list)
    body_font_size: float = 10.0
    heading_size_ranks: tuple[float, ...] = ()
    _ruled_tables_by_page: dict[int, list[CachedPdfTable]] = field(default_factory=dict)
    _scanned_ruled_pages: set[int] = field(default_factory=set)
    _borderless_tables_by_page: dict[int, list[BorderlessTable]] = field(default_factory=dict)
    _borderless_tables: list[Any] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    _native: dict[int, tuple[NativeTable, ...]] = field(
        default_factory=dict, repr=False
    )

    def native_tables(self, page):
        number = page.number + 1
        with self._lock:
            if number not in self._native:
                self._native[number] = _native_tables(page)
            return self._native[number]

    @property
    def full_text(self) -> str:
        return "\n\n".join(self.page_texts).strip()

    @property
    def heavy_page_numbers(self) -> list[int]:
        return [profile.page_number for profile in self.page_profiles if profile.complexity == "heavy"]

    def get_ruled_tables(self, *, max_pages: int | None = None) -> list[CachedPdfTable]:
        limit = self.page_count if max_pages is None else min(self.page_count, max(0, max_pages))
        needed_pages = [
            page_num
            for page_num in range(1, limit + 1)
            if page_num not in self._scanned_ruled_pages
        ]
        if needed_pages:
            with self._lock:
                still_needed = [
                    page_num
                    for page_num in needed_pages
                    if page_num not in self._scanned_ruled_pages
                ]
                if still_needed:
                    self._scan_ruled_tables(still_needed)

        tables: list[CachedPdfTable] = []
        for page_num in range(1, limit + 1):
            tables.extend(self._ruled_tables_by_page.get(page_num, ()))
        return tables

    def get_page_ruled_tables(self, page_number: int) -> list[CachedPdfTable]:
        if page_number < 1 or page_number > self.page_count:
            return []
        if page_number not in self._scanned_ruled_pages:
            with self._lock:
                if page_number not in self._scanned_ruled_pages:
                    self._scan_ruled_tables([page_number])
        return list(self._ruled_tables_by_page.get(page_number, ()))

    def get_page_borderless_tables(self, page_number: int) -> list[BorderlessTable]:
        return list(self._borderless_tables_by_page.get(page_number, ()))

    def get_reference_grids(
        self, *, max_pages: int | None = None
    ) -> list[list[list[str]]]:
        grids: list[list[list[str]]] = []
        for tbl in self.get_ruled_tables(max_pages=max_pages):
            if len(tbl.normalized_grid) >= 2 and max(len(r) for r in tbl.normalized_grid) >= 2:
                grids.append(tbl.normalized_grid)
        return grids

    def _scan_ruled_tables(self, page_numbers: list[int]) -> None:
        """Fallback scan if any pages were not pre-scanned during context build."""
        for p in page_numbers:
            self._ruled_tables_by_page.setdefault(p, [])
            self._scanned_ruled_pages.add(p)


def _resolve_table_label_for_rect(
    table_bbox: tuple[float, float, float, float],
    label_candidates: list[tuple[tuple[float, float, float, float], str, str]],
) -> tuple[str, str] | None:
    tx0, ty0, tx1, _ty1 = table_bbox
    best_match: tuple[float, tuple[str, str]] | None = None
    for (cx0, _cy0, cx1, cy1), label_text, label_number in label_candidates:
        if cy1 > ty0 + 40.0:
            continue
        vertical_gap = ty0 - cy1
        if vertical_gap < 0.0 or vertical_gap > 180.0:
            continue
        horizontal_overlap = max(0.0, min(tx1, cx1) - max(tx0, cx0))
        if horizontal_overlap <= 0.0:
            continue
        score = vertical_gap - min(horizontal_overlap, 200.0) / 1000.0
        if best_match is None or score < best_match[0]:
            best_match = (score, (label_text, label_number))
    return None if best_match is None else best_match[1]


def _page_may_have_borderless_table(
    blocks: list[CachedPageBlock],
    exclude_bboxes: list[tuple[float, float, float, float]],
) -> bool:
    """Fast O(L) pre-check before invoking ``page.get_text('words')`` for borderless tables.

    A 3+ column, 3+ row borderless table requires at least 3 visual y-bands outside
    ruled tables that each contain >= 2 horizontally separated line segments (or a
    multi-space tabular gap). Pages with ordinary single-column prose skip
    ``get_text('words')`` completely.
    """
    row_buckets: dict[int, int] = {}
    multi_space_rows = 0

    for block in blocks:
        for line in block.lines:
            lx0, ly0, lx1, ly1 = line.bbox
            cx = (lx0 + lx1) * 0.5
            cy = (ly0 + ly1) * 0.5
            if exclude_bboxes and any(
                rx0 <= cx <= rx1 and ry0 <= cy <= ry1 for rx0, ry0, rx1, ry1 in exclude_bboxes
            ):
                continue
            y_bucket = int(round(cy / 4.0))
            row_buckets[y_bucket] = row_buckets.get(y_bucket, 0) + 1
            if _MULTI_SPACE_RE.search(line.text):
                multi_space_rows += 1

    if multi_space_rows >= 3:
        return True
    multi_seg_rows = sum(1 for cnt in row_buckets.values() if cnt >= 2)
    return multi_seg_rows >= 3


def _analyze_page_chunk(
    path_str: str,
    start_index: int,
    end_index: int,
    typography_sample_limit: int = 12,
) -> list[_PageAnalysisChunkItem]:
    """Top-level picklable worker analyzing ``[start_index, end_index)`` in ONE pass.

    Calls ``page.get_text('dict')`` and ``page.get_drawings()`` ONCE per page, runs
    fast vector-grid table extraction (falling back to ``page.find_tables()`` only
    when needed), and pre-filters borderless table detection.
    """
    items: list[_PageAnalysisChunkItem] = []
    with fitz.open(path_str) as document:
        for index in range(start_index, min(end_index, document.page_count)):
            page = document.load_page(index)
            page_num = index + 1
            page_width = float(page.rect.width)
            page_height = float(page.rect.height)
            page_area = float(page.rect.get_area())

            try:
                page_dict = page.get_text("dict")
            except Exception:
                page_dict = {}
            raw_blocks = page_dict.get("blocks", ())

            page_img_area = 0.0
            page_img_blocks = 0
            image_boxes: list[tuple[float, float, float, float]] = []
            text_lines_flat: list[str] = []
            cached_blocks: list[CachedPageBlock] = []
            label_candidates: list[tuple[tuple[float, float, float, float], str, str]] = []
            font_samples: list[float] = []
            heading_candidates: list[float] = []
            collect_typo = index < typography_sample_limit

            for block in raw_blocks:
                btype = block.get("type")
                bbox = block.get("bbox")
                if not bbox or len(bbox) < 4:
                    continue
                bx0, by0, bx1, by1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
                if btype == 1:
                    page_img_area += max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
                    page_img_blocks += 1
                    image_boxes.append((bx0, by0, bx1, by1))
                    continue
                if btype != 0:
                    continue

                block_lines: list[CachedPageLine] = []
                for line_obj in block.get("lines", ()):
                    lbbox = line_obj.get("bbox") or bbox
                    lx0, ly0, lx1, ly1 = float(lbbox[0]), float(lbbox[1]), float(lbbox[2]), float(lbbox[3])
                    spans = line_obj.get("spans", ())
                    parts: list[str] = []
                    raw_parts: list[str] = []
                    max_size = 0.0
                    bold_chars = 0
                    total_chars = 0
                    prev_x1: float | None = None
                    prev_size = 10.0
                    for span in spans:
                        stext = str(span.get("text") or "")
                        sbbox = span.get("bbox")
                        raw_parts.append(stext)
                        cleaned_s = _INVISIBLE_RE.sub("", stext)
                        stripped_s = cleaned_s.strip()
                        if not stripped_s:
                            # Preserve explicit space spans (critical for LaTeX justified PDFs!)
                            if cleaned_s and parts and not parts[-1].endswith(" "):
                                parts.append(" ")
                            if sbbox and len(sbbox) >= 4:
                                prev_x1 = float(sbbox[2])
                            continue
                        ssize = float(span.get("size") or 0.0)
                        if (
                            prev_x1 is not None
                            and sbbox
                            and len(sbbox) >= 4
                            and parts
                            and not parts[-1].endswith(" ")
                            and not cleaned_s.startswith(" ")
                        ):
                            gap = float(sbbox[0]) - prev_x1
                            if gap > max(1.4, (ssize or prev_size) * 0.16):
                                parts.append(" ")
                        parts.append(cleaned_s)
                        if sbbox and len(sbbox) >= 4:
                            prev_x1 = float(sbbox[2])
                        if ssize > 0.0:
                            prev_size = ssize
                        if ssize > max_size:
                            max_size = ssize
                        flags = int(span.get("flags") or 0)
                        font_name = str(span.get("font") or "").lower()
                        is_span_bold = bool(flags & 16) or ("bold" in font_name) or ("black" in font_name)
                        nchars = len(stripped_s)
                        total_chars += nchars
                        if is_span_bold:
                            bold_chars += nchars
                        if collect_typo and ssize > 4.0:
                            weight = min(max(nchars // 8, 1), 12)
                            font_samples.extend([round(ssize, 1)] * weight)

                    raw_joined = _INVISIBLE_RE.sub("", "".join(raw_parts)).strip()
                    if raw_joined:
                        text_lines_flat.append(raw_joined)

                    line_text = " ".join(_INVISIBLE_RE.sub("", "".join(parts)).split()).strip()
                    if not line_text:
                        continue
                    # Skip rotated sidebar metadata (e.g. vertical arXiv stamps) from typography heading candidates
                    line_dir = line_obj.get("dir")
                    is_rotated = (
                        isinstance(line_dir, (tuple, list))
                        and len(line_dir) >= 2
                        and abs(float(line_dir[0])) < 0.7
                    )
                    is_bold = total_chars > 0 and (bold_chars / total_chars) >= 0.6
                    if collect_typo and not is_rotated and len(line_text) <= 120 and max_size > 0.0:
                        heading_candidates.append(round(max_size, 1))
                    label_parts = _extract_table_label_parts(line_text)
                    if label_parts is not None:
                        label_candidates.append(((bx0, by0, bx1, by1), label_parts[0], label_parts[1]))
                    block_lines.append(
                        CachedPageLine(
                            bbox=(lx0, ly0, lx1, ly1),
                            text=line_text,
                            max_font_size=max_size,
                            is_bold=is_bold,
                        )
                    )
                if block_lines:
                    # PDF generators sometimes group multi-column lines into one block.
                    line_groups = _split_lines_by_gutters(block_lines, page_width)
                    for grp in line_groups:
                        gbbox = (
                            min(ln.bbox[0] for ln in grp),
                            min(ln.bbox[1] for ln in grp),
                            max(ln.bbox[2] for ln in grp),
                            max(ln.bbox[3] for ln in grp),
                        )
                        cached_blocks.append(CachedPageBlock(bbox=gbbox, lines=tuple(grp)))

            page_text = "\n".join(text_lines_flat).strip()
            split_block_dicts = [{"type": 0, "bbox": cb.bbox} for cb in cached_blocks]
            is_multicolumn = _detect_page_multicolumn(split_block_dicts, page_width)
            img_ratio = min(page_img_area / page_area, 1.0) if page_area > 0 else 0.0

            try:
                drawings = page.get_drawings() if hasattr(page, "get_drawings") else []
            except Exception:
                drawings = []
            has_ruled = _drawings_have_ruled_candidates(drawings)

            # Ruled table extraction: fast vector-grid first, fallback to page.find_tables() only if needed.
            ruled_tables: list[CachedPdfTable] = []
            native_tables = None
            if has_ruled:
                fast_tables, reliable = extract_fast_vector_tables(page_dict, drawings, page=page)
                if reliable:
                    for reg_idx, ft in enumerate(fast_tables, start=1):
                        label_parts = _resolve_table_label_for_rect(ft.bbox, label_candidates)
                        ruled_tables.append(
                            CachedPdfTable(
                                page_number=page_num,
                                region_index=reg_idx,
                                bbox=ft.bbox,
                                rows=ft.rows,
                                row_count=ft.row_count,
                                col_count=ft.col_count,
                                cells=ft.cells,
                                row_major=True,
                                has_spanning_cells=ft.has_spanning_cells,
                                normalized_grid=ft.normalized_grid,
                                label_text=label_parts[0] if label_parts else None,
                                label_number=label_parts[1] if label_parts else None,
                            )
                        )
                elif hasattr(page, "find_tables"):
                    try:
                        native_tables = _native_tables(page)
                    except Exception:
                        native_tables = None
                    layout_active = getattr(page, "layout_information", None) is not None
                    reg_idx = 0
                    for table in native_tables or ():
                        if not getattr(table, "bbox", None):
                            continue
                        rect = fitz.Rect(table.bbox)
                        if layout_active and not has_ruled_table_drawings(page, rect):
                            continue
                        try:
                            rows = table.extract() or []
                        except Exception:
                            continue
                        if not rows:
                            continue
                        reg_idx += 1
                        col_count = getattr(table, "col_count", None) or max(len(r) for r in rows)
                        row_count = len(rows)
                        cells = list(getattr(table, "cells", ()) or ())
                        has_spans = _has_spanning_cells_fast(cells, row_count, col_count)
                        norm_grid = [[_normalize_cell(cell) for cell in row] for row in rows if row]
                        norm_grid = [row for row in norm_grid if any(row)]
                        tbbox = (float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1))
                        label_parts = _resolve_table_label_for_rect(tbbox, label_candidates)
                        ruled_tables.append(
                            CachedPdfTable(
                                page_number=page_num,
                                region_index=reg_idx,
                                bbox=tbbox,
                                rows=rows,
                                row_count=row_count,
                                col_count=col_count,
                                cells=cells,
                                has_spanning_cells=has_spans,
                                normalized_grid=norm_grid,
                                label_text=label_parts[0] if label_parts else None,
                                label_number=label_parts[1] if label_parts else None,
                            )
                        )

            # Borderless tables: run only on pages passing O(L) multi-column row pre-check.
            ruled_bboxes = [t.bbox for t in ruled_tables]
            borderless_tables: list[BorderlessTable] = []
            if not ruled_bboxes and "not seasonally adjusted" in page_text.lower():
                from parsing_agent.monthly_tables import recover_monthly

                monthly = recover_monthly(cached_blocks, page_num)
                if monthly:
                    borderless_tables.append(monthly)
            if not borderless_tables and _page_may_have_borderless_table(
                cached_blocks, ruled_bboxes
            ):
                exclude_rects = [fitz.Rect(b) for b in ruled_bboxes]
                borderless_tables = detect_borderless_tables(page, exclude_rects=exclude_rects)

            heavy_reasons: list[str] = []
            if img_ratio >= 0.25 or page_img_blocks >= 5:
                heavy_reasons.append("high_raster_content")
            if len(page_text) < 30 and page_img_blocks >= 1:
                heavy_reasons.append("possible_scanned_page")
            if is_multicolumn:
                heavy_reasons.append("multicolumn_layout")

            profile = PdfPageProfile(
                page_number=page_num,
                width=page_width,
                height=page_height,
                text_length=len(page_text),
                image_area_ratio=round(img_ratio, 4),
                image_block_count=page_img_blocks,
                image_boxes=tuple(image_boxes),
                # Repeated small, filled curved paths can be outlined glyphs.
                outline_text=not page_text and not image_boxes and sum(
                    1 for d in drawings if d.get("fill") is not None and d.get("rect")
                    and 2 <= d["rect"].width <= 36 and 4 <= d["rect"].height <= 40
                    and any(item[0] == "c" for item in d.get("items", ()) if item)
                ) >= 24,
                has_ruled_drawings=has_ruled,
                is_multicolumn=is_multicolumn,
                complexity="heavy" if heavy_reasons else "fast",
                heavy_reasons=tuple(heavy_reasons),
            )
            items.append(
                _PageAnalysisChunkItem(
                    page_number=page_num,
                    page_text=page_text,
                    profile=profile,
                    blocks=tuple(cached_blocks),
                    ruled_tables=tuple(ruled_tables),
                    native_tables=native_tables,
                    borderless_tables=tuple(borderless_tables),
                    page_area=page_area,
                    image_area=page_img_area,
                    font_size_samples=tuple(font_samples),
                    heading_size_candidates=tuple(heading_candidates),
                )
            )
    return items


def _build_pdf_context(path: Path, *, image_diagnostic_max_pages: int = 40) -> PdfDocumentContext:
    toc: list[tuple[int, str, int]] = []
    with _FITZ_LOCK, fitz.open(path) as document:
        page_count = document.page_count
        raw_toc = document.get_toc() or []
        for entry in raw_toc:
            if len(entry) < 3:
                continue
            level, title, page_num = entry[0], str(entry[1] or "").strip(), entry[2]
            if title and isinstance(level, int) and level >= 1:
                toc.append((min(level, 6), title, int(page_num) if isinstance(page_num, (int, float)) else 0))

    workers = _get_multicore_workers()
    min_pages = _get_multicore_min_pages()
    path_str = str(path)

    if workers > 1 and page_count >= min_pages:
        chunk_size = max(1, (page_count + workers * 3 - 1) // (workers * 3))
        ranges = [
            (start, min(start + chunk_size, page_count))
            for start in range(0, page_count, chunk_size)
        ]
        try:
            pool = _get_process_pool(workers)
            futures = [
                pool.submit(_analyze_page_chunk, path_str, s, e, 12)
                for s, e in ranges
            ]
            chunk_items = [item for fut in futures for item in fut.result()]
        except Exception:  # noqa: BLE001 - fall back to in-process single pass
            with _FITZ_LOCK:
                chunk_items = _analyze_page_chunk(path_str, 0, page_count, 12)
    else:
        with _FITZ_LOCK:
            chunk_items = _analyze_page_chunk(path_str, 0, page_count, 12)

    page_texts: list[str] = []
    page_profiles: list[PdfPageProfile] = []
    page_blocks: list[tuple[CachedPageBlock, ...]] = []
    ruled_by_page: dict[int, list[CachedPdfTable]] = {}
    scanned_pages: set[int] = set()
    borderless_by_page: dict[int, list[BorderlessTable]] = {}
    all_borderless: list[BorderlessTable] = []

    total_area = 0.0
    total_image_area = 0.0
    total_image_blocks = 0
    sampled_pages = 0
    all_font_samples: list[float] = []
    all_heading_candidates: list[float] = []

    for item in chunk_items:
        page_texts.append(item.page_text)
        page_profiles.append(item.profile)
        page_blocks.append(item.blocks)
        ruled_by_page[item.page_number] = list(item.ruled_tables)
        scanned_pages.add(item.page_number)
        if item.borderless_tables:
            bt_list = list(item.borderless_tables)
            borderless_by_page[item.page_number] = bt_list
            all_borderless.extend(bt_list)
        if item.page_number <= image_diagnostic_max_pages:
            sampled_pages += 1
            total_area += item.page_area
            total_image_area += item.image_area
            total_image_blocks += item.profile.image_block_count
        if item.font_size_samples:
            all_font_samples.extend(item.font_size_samples)
        if item.heading_size_candidates:
            all_heading_candidates.extend(item.heading_size_candidates)

    body_font_size = float(statistics.median(all_font_samples)) if all_font_samples else 10.0
    distinct_larger = sorted(
        {s for s in all_heading_candidates if s >= body_font_size * 1.08},
        reverse=True,
    )
    clustered_ranks: list[float] = []
    for s in distinct_larger:
        if not clustered_ranks or abs(clustered_ranks[-1] - s) >= 0.8:
            clustered_ranks.append(s)

    diagnostics: dict[str, Any] = {}
    if total_area > 0 and sampled_pages > 0:
        diagnostics = {
            "image_area_ratio": round(min(total_image_area / total_area, 1.0), 4),
            "image_block_count": total_image_blocks,
            "sampled_pages": sampled_pages,
            "heavy_page_count": sum(1 for p in page_profiles if p.complexity == "heavy"),
            "multicolumn_page_count": sum(1 for p in page_profiles if p.is_multicolumn),
        }

    return PdfDocumentContext(
        path=path,
        page_count=page_count,
        page_texts=page_texts,
        toc=toc,
        image_diagnostics=diagnostics,
        page_profiles=page_profiles,
        page_blocks=page_blocks,
        body_font_size=body_font_size,
        heading_size_ranks=tuple(clustered_ranks[:6]),
        _native={
            item.page_number: item.native_tables
            for item in chunk_items
            if item.native_tables is not None
        },
        _ruled_tables_by_page=ruled_by_page,
        _scanned_ruled_pages=scanned_pages,
        _borderless_tables_by_page=borderless_by_page,
        _borderless_tables=all_borderless,
    )


def cached_pdf_context(path):
    """Look up an existing analysis without forcing a full document scan."""
    resolved = Path(path).resolve()
    stat = resolved.stat()
    with _CACHE_LOCK:
        return _DOC_CACHE.get((str(resolved), stat.st_mtime_ns, stat.st_size))


def get_pdf_context(path: Path | str) -> PdfDocumentContext:
    """Return a cached single-pass ``PdfDocumentContext`` for ``path``."""
    resolved = Path(path).resolve()
    stat = resolved.stat()
    cache_key = (str(resolved), stat.st_mtime_ns, stat.st_size)
    with _CACHE_LOCK:
        cached = _DOC_CACHE.get(cache_key)
        if cached is not None:
            _DOC_CACHE.move_to_end(cache_key)
            return cached

    context = _build_pdf_context(resolved)
    with _CACHE_LOCK:
        _DOC_CACHE[cache_key] = context
        _DOC_CACHE.move_to_end(cache_key)
        while len(_DOC_CACHE) > _MAX_CACHED_DOCS:
            _DOC_CACHE.popitem(last=False)
    return context


def clear_pdf_context_cache(path: Path | str | None = None) -> None:
    """Clear cached PDF contexts (all or for a specific path)."""
    with _CACHE_LOCK:
        if path is None:
            _DOC_CACHE.clear()
            return
        resolved = str(Path(path).resolve())
        for key in [k for k in _DOC_CACHE if k[0] == resolved]:
            del _DOC_CACHE[key]
