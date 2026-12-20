"""Lossless 2D Table Intermediate Representation (TableIR) and BBox-preserving reconciliation.

Provides:
- 2D cell graph representation (``IRTableCell``) preserving ``rowspan``, ``colspan``,
  ``role`` (``stub_header`` / ``col_header`` / ``row_header`` / ``data`` / ``total``),
  cell-level ``bbox``, ``provenance``, and OCR candidate evidence.
- Deterministic ``column_paths`` and ``row_paths`` resolution across multi-level headers
  and multi-column row stubs without duplicating corner stub labels across columns.
- Conversion adapters from vector grids, Table Transformer (``image_tables``), and HTML
  ``<table>`` blocks, plus lossless HTML rendering and region-level ``ir_elements``
  reconciliation so repairs never wipe out document bounding boxes.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import html
from html.parser import HTMLParser
import re
from typing import Any

import fitz

from parsing_agent.textutil import clean_table_cell as _clean_cell

_WS_RE = re.compile(r"\s+")
_PURE_NUMERIC_RE = re.compile(
    r"^[△▲−+-]?(?:\(\d[\d,.]*\)|\d[\d,.]*)(?:\s*[%a-zA-Z/°℃㎡㎥㎞]+)?$"
)
_DASH_OR_EMPTY_RE = re.compile(r"^[-–—―·∙.\s]*$")
_TOTAL_LABEL_RE = re.compile(
    r"^(?:합\s*계|총\s*계|소\s*계|계|total|subtotal|grand\s+total)\b",
    re.IGNORECASE,
)
_YEAR_TOKEN_RE = re.compile(r"^(?:19|20)\d{2}(?:년|\s*[./-]\s*\d{1,2})?$")
_MD_IMAGE_LINK_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")


def _norm(text: str | None) -> str:
    return _WS_RE.sub(" ", (text or "").strip()).lower()


def is_numeric_like_cell(text: str | None) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    return bool(_PURE_NUMERIC_RE.match(cleaned))


def _is_dash_or_empty(text: str | None) -> bool:
    return bool(_DASH_OR_EMPTY_RE.match((text or "").strip()))


def _normalized_rect_key(cell: object) -> tuple[float, float, float, float] | None:
    if cell is None:
        return None
    try:
        rect = fitz.Rect(cell)
    except Exception:
        return None
    if rect.is_empty:
        return None
    return (round(rect.x0, 2), round(rect.y0, 2), round(rect.x1, 2), round(rect.y1, 2))


def compute_span_map(
    cells: list[object],
    row_count: int,
    col_count: int,
) -> tuple[
    dict[tuple[int, int], tuple[int, int]],
    dict[tuple[int, int], tuple[int, int]],
    dict[tuple[int, int], list[float]],
]:
    """Return ``(anchor_spans, owner_of, anchor_bboxes)`` from flat row-major cell rects."""
    anchor_spans: dict[tuple[int, int], tuple[int, int]] = {}
    owner_of: dict[tuple[int, int], tuple[int, int]] = {}
    anchor_bboxes: dict[tuple[int, int], list[float]] = {}

    if row_count <= 0 or col_count <= 0 or len(cells) != row_count * col_count:
        for r in range(max(row_count, 0)):
            for c in range(max(col_count, 0)):
                anchor_spans[(r, c)] = (1, 1)
                owner_of[(r, c)] = (r, c)
        return anchor_spans, owner_of, anchor_bboxes

    coords_by_key: dict[tuple[float, float, float, float], list[tuple[int, int]]] = defaultdict(list)
    for r in range(row_count):
        base = r * col_count
        for c in range(col_count):
            key = _normalized_rect_key(cells[base + c])
            if key is not None:
                coords_by_key[key].append((r, c))
            else:
                anchor_spans[(r, c)] = (1, 1)
                owner_of[(r, c)] = (r, c)

    for rect_key, coords in coords_by_key.items():
        min_r = min(r for r, _ in coords)
        max_r = max(r for r, _ in coords)
        min_c = min(c for _, c in coords)
        max_c = max(c for _, c in coords)
        anchor = (min_r, min_c)
        anchor_spans[anchor] = (max_r - min_r + 1, max_c - min_c + 1)
        anchor_bboxes[anchor] = [float(rect_key[0]), float(rect_key[1]), float(rect_key[2]), float(rect_key[3])]
        for r in range(min_r, max_r + 1):
            for c in range(min_c, max_c + 1):
                owner_of[(r, c)] = anchor

    for r in range(row_count):
        for c in range(col_count):
            if (r, c) not in owner_of:
                owner_of[(r, c)] = (r, c)
                anchor_spans[(r, c)] = (1, 1)

    return anchor_spans, owner_of, anchor_bboxes


@dataclass(slots=True)
class IRTableCell:
    row: int
    col: int
    rowspan: int = 1
    colspan: int = 1
    role: str = "data"  # "stub_header" | "col_header" | "row_header" | "data" | "total"
    text: str = ""
    bbox: list[float] | None = None
    confidence: float | None = None
    provenance: str = "vector"
    ocr: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "row": self.row,
            "col": self.col,
            "rowspan": self.rowspan,
            "colspan": self.colspan,
            "role": self.role,
            "text": self.text,
        }
        if self.bbox is not None:
            payload["bbox"] = [round(float(v), 2) for v in self.bbox]
        if self.confidence is not None:
            payload["confidence"] = round(float(self.confidence), 4)
        if self.provenance:
            payload["provenance"] = self.provenance
        if self.ocr is not None:
            payload["ocr"] = dict(self.ocr)
        return payload


def _infer_header_depth(
    grid: list[list[str]],
    anchor_spans: dict[tuple[int, int], tuple[int, int]],
    row_count: int,
    col_count: int,
) -> int:
    if row_count <= 1:
        return 1
    depth = 1
    for level in range(min(7, row_count - 2)):
        groups = [
            (c, span[1])
            for (r, c), span in anchor_spans.items()
            if r == level and 1 < span[1] <= max(6, col_count - 1)
        ]
        if level >= 2 and not groups:
            break
        parent = grid[level]
        child = grid[level + 1]
        if not groups and (level > 0 or not any(not cell for cell in parent[1:])):
            break
        labels = [v for v in child if v]
        if len(labels) < max(2, col_count // 2) or any(len(v) > 80 for v in labels):
            break
        years = [v for v in child[1:] if v]
        year_header = (
            bool(groups)
            and child[0] in ("", parent[0])
            and len(set(years)) >= 2
            and all(bool(_YEAR_TOKEN_RE.match(v)) for v in years)
        )
        if not year_header and any(is_numeric_like_cell(v) for v in labels):
            break
        if level > 0 and child[0] not in ("", parent[0]):
            break
        depth += 1
    return depth


def column_has_numeric_body(grid: list[list[str]], col: int, header_depth: int) -> bool:
    for r in range(header_depth, len(grid)):
        if col < len(grid[r]) and is_numeric_like_cell(grid[r][col]):
            return True
    return False


def detect_stub_column_count(
    grid: list[list[str]],
    header_depth: int,
    col_count: int,
    *,
    anchor_spans: dict[tuple[int, int], tuple[int, int]] | None = None,
) -> int:
    """Count leading categorical/row-label columns before quantitative metric columns begin."""
    if col_count <= 1 or header_depth >= len(grid):
        return 1
    corner_colspan = anchor_spans.get((0, 0), (1, 1))[1] if anchor_spans else 1
    body_rows = len(grid) - header_depth
    stub_cols = 0
    for c in range(min(col_count - 1, 4)):
        non_empty = 0
        numeric = 0
        embedded_digits = 0
        max_len = 0
        for r in range(header_depth, len(grid)):
            val = grid[r][c] if c < len(grid[r]) else ""
            if _is_dash_or_empty(val):
                continue
            non_empty += 1
            max_len = max(max_len, len(val))
            if is_numeric_like_cell(val):
                numeric += 1
            elif len(re.findall(r"\d[\d,.]{2,}", val)) >= 1:
                embedded_digits += 1
        if c == 0 and (non_empty == 0 or numeric / max(non_empty, 1) < 0.5):
            stub_cols += 1
        elif c > 0 and non_empty > 0 and numeric == 0:
            explicit_corner = corner_colspan > c
            prev_vals = [
                grid[r][c - 1].strip()
                for r in range(header_depth, len(grid))
                if c - 1 < len(grid[r]) and not _is_dash_or_empty(grid[r][c - 1])
            ]
            prev_has_rowspan = bool(
                anchor_spans
                and any(
                    r >= header_depth and col_i < c and span[0] > 1
                    for (r, col_i), span in anchor_spans.items()
                )
            )
            prev_groups_rows = (
                prev_has_rowspan
                or len(prev_vals) < body_rows
                or len(set(prev_vals)) < len(prev_vals)
            )
            looks_like_prose_attr = max_len > 24 or (embedded_digits > 0 and not explicit_corner)
            if (explicit_corner or prev_groups_rows) and not looks_like_prose_attr:
                stub_cols += 1
            else:
                break
        else:
            break
    return max(1, stub_cols)


def build_2d_table_structure(
    raw_rows: list[list[object]],
    cells: list[object],
    row_count: int,
    col_count: int,
    *,
    provenance: str = "vector",
    explicit_header_rows: set[int] | None = None,
) -> dict[str, Any]:
    """Construct lossless 2D ``IRTableCell`` list plus semantic ``column_paths`` and ``row_paths``."""
    if not raw_rows or row_count <= 0 or col_count <= 0:
        return {
            "cells_2d": [],
            "header_depth": 0,
            "stub_col_count": 0,
            "column_paths": [],
            "row_paths": [],
            "headers": [],
            "rows": [],
            "has_spanning_cells": False,
        }

    grid: list[list[str]] = [
        [_clean_cell(cell) for cell in row[:col_count]] + [""] * max(0, col_count - len(row))
        for row in raw_rows[:row_count]
    ]
    anchor_spans, owner_of, anchor_bboxes = compute_span_map(cells, row_count, col_count)
    has_spans = any(span != (1, 1) for span in anchor_spans.values())

    # Resolve anchor texts (sometimes PDF text sits inside a non-top-left subcell of a merged box)
    anchor_text: dict[tuple[int, int], str] = {}
    for (r0, c0), (rspan, cspan) in anchor_spans.items():
        val = grid[r0][c0] if r0 < len(grid) and c0 < col_count else ""
        if not val and (rspan > 1 or cspan > 1):
            parts: list[str] = []
            for rr in range(r0, min(r0 + rspan, row_count)):
                for cc in range(c0, min(c0 + cspan, col_count)):
                    if grid[rr][cc]:
                        parts.append(grid[rr][cc])
            val = " ".join(dict.fromkeys(parts))
        anchor_text[(r0, c0)] = val
        if r0 < len(grid) and c0 < col_count:
            grid[r0][c0] = val

    if explicit_header_rows:
        header_depth = max(1, min(row_count - 1, max(explicit_header_rows) + 1)) if row_count > 1 else 1
    else:
        header_depth = _infer_header_depth(grid, anchor_spans, row_count, col_count)

    stub_col_count = detect_stub_column_count(
        grid,
        header_depth,
        col_count,
        anchor_spans=anchor_spans,
    )

    # Identify whether top-left (0, 0) is a multi-column corner stub header without distinct sub-headers
    corner_span = anchor_spans.get((0, 0), (1, 1))
    corner_val = anchor_text.get((0, 0), "")
    is_pure_corner_stub = False
    if corner_span[1] > 1 and corner_val:
        cspan = corner_span[1]
        has_distinct_child = any(
            grid[rr][cc] and grid[rr][cc] != corner_val
            for rr in range(1, header_depth)
            for cc in range(min(cspan, col_count))
            if owner_of.get((rr, cc)) != (0, 0)
        )
        any_numeric_subcol = any(
            column_has_numeric_body(grid, cc, header_depth)
            for cc in range(1, min(cspan, col_count))
        )
        if not has_distinct_child and not any_numeric_subcol:
            is_pure_corner_stub = True

    # Build lossless 2D IRTableCell objects
    cells_2d: list[IRTableCell] = []
    for (r0, c0) in sorted(anchor_spans):
        rspan, cspan = anchor_spans[(r0, c0)]
        txt = anchor_text.get((r0, c0), "")
        if r0 < header_depth:
            if c0 == 0 and (cspan <= stub_col_count or is_pure_corner_stub):
                role = "stub_header"
            else:
                role = "col_header"
        else:
            row_first = anchor_text.get(owner_of.get((r0, 0), (r0, 0)), "")
            if _TOTAL_LABEL_RE.match(row_first):
                role = "total"
            elif c0 < stub_col_count:
                role = "row_header"
            else:
                role = "data"
        cells_2d.append(
            IRTableCell(
                row=r0,
                col=c0,
                rowspan=rspan,
                colspan=cspan,
                role=role,
                text=txt,
                bbox=anchor_bboxes.get((r0, c0)),
                provenance=provenance,
            )
        )

    # Compute hierarchical column_paths for each column 0..col_count-1
    column_paths: list[list[str]] = []
    for c in range(col_count):
        if is_pure_corner_stub and 0 < c < corner_span[1]:
            # Pure non-numeric continuation of a 2D corner stub block (e.g. "구분" colspan=3):
            # avoid fabricating duplicate ["구분", "구분", "구분"] headers.
            column_paths.append([])
            continue
        path_tokens: list[str] = []
        for r in range(header_depth):
            anc = owner_of.get((r, c), (r, c))
            val = anchor_text.get(anc, "")
            if not val and r == 0 and c > 0 and header_depth > 1:
                # Implicit horizontal group in unboxed header tier (e.g. '%' next to '증감')
                prev_val = anchor_text.get(owner_of.get((0, c - 1), (0, c - 1)), "")
                child_val = anchor_text.get(owner_of.get((1, c), (1, c)), "")
                if child_val == "%" and re.search(r"증감|변동|change", prev_val, re.IGNORECASE):
                    val = prev_val
            if val and val not in path_tokens:
                path_tokens.append(val)
        column_paths.append(path_tokens)

    flat_headers = [" / ".join(path) for path in column_paths]

    # Build body rows with conservative vertical rowspan propagation for stub/category columns
    flat_body_rows: list[list[str]] = []
    row_paths: list[list[str]] = []
    for r in range(header_depth, row_count):
        body_row: list[str] = []
        for c in range(col_count):
            anc = owner_of.get((r, c), (r, c))
            rspan, cspan = anchor_spans.get(anc, (1, 1))
            if anc == (r, c):
                body_row.append(anchor_text.get(anc, ""))
            elif rspan > 1 and cspan == 1 and rspan <= 15 and len(anchor_text.get(anc, "")) <= 60:
                body_row.append(anchor_text.get(anc, ""))
            else:
                body_row.append("")
        if not any(body_row):
            continue
        flat_body_rows.append(body_row)
        r_path: list[str] = []
        for sc in range(min(stub_col_count, len(body_row))):
            sval = body_row[sc].strip()
            if sval and sval not in r_path:
                # Exclude redundant echo of the corner stub header word itself (e.g. "구분")
                if sc > 0 and is_pure_corner_stub and sval == corner_val and len(body_row) > stub_col_count:
                    continue
                r_path.append(sval)
        if not r_path and body_row[0].strip():
            r_path.append(body_row[0].strip())
        row_paths.append(r_path)

    return {
        "cells_2d": [c.to_dict() for c in cells_2d],
        "header_depth": header_depth,
        "stub_col_count": stub_col_count,
        "column_paths": column_paths,
        "row_paths": row_paths,
        "headers": flat_headers,
        "rows": flat_body_rows,
        "raw_row_count": row_count,
        "col_count": col_count,
        "has_spanning_cells": has_spans,
    }


def render_cells_2d_to_html(
    cells_2d: list[dict[str, Any]],
    row_count: int,
    col_count: int,
) -> str:
    """Losslessly render 2D ``cells_2d`` into an HTML ``<table>`` preserving ``rowspan`` & ``colspan``."""
    if not cells_2d or row_count <= 0 or col_count <= 0:
        return ""
    by_row: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for cell in cells_2d:
        by_row[int(cell["row"])].append(cell)
    lines = ["<table>"]
    for r in range(row_count):
        row_cells = sorted(by_row.get(r, ()), key=lambda item: int(item["col"]))
        if not row_cells:
            continue
        lines.append("  <tr>")
        for cell in row_cells:
            role = str(cell.get("role") or "data")
            tag = "th" if role in ("stub_header", "col_header") else "td"
            attrs = ""
            rspan = int(cell.get("rowspan") or 1)
            cspan = int(cell.get("colspan") or 1)
            if rspan > 1:
                attrs += f' rowspan="{rspan}"'
            if cspan > 1:
                attrs += f' colspan="{cspan}"'
            escaped = html.escape(str(cell.get("text") or "").strip(), quote=False)
            lines.append(f"    <{tag}{attrs}>{escaped}</{tag}>")
        lines.append("  </tr>")
    lines.append("</table>")
    return "\n".join(lines)


def tatr_table_to_ir_payload(
    tatr_table: dict[str, Any],
    *,
    page_number: int,
    region_index: int,
) -> dict[str, Any] | None:
    """Convert ``image_tables.analyze()`` 2D cell output directly into a grounded ``IRTable`` dict."""
    raw_cells = tatr_table.get("cells") or []
    row_count = int(tatr_table.get("rows") or 0)
    col_count = int(tatr_table.get("columns") or 0)
    if not raw_cells or row_count < 2 or col_count < 2:
        return None

    grid = [["" for _ in range(col_count)] for _ in range(row_count)]
    flat_rects: list[object] = [None] * (row_count * col_count)
    header_rows: set[int] = set()
    ocr_by_anchor: dict[tuple[int, int], dict[str, Any]] = {}
    bbox_by_anchor: dict[tuple[int, int], list[float]] = {}

    for idx, cell in enumerate(raw_cells):
        r0 = int(cell.get("row", 0))
        c0 = int(cell.get("column", 0))
        rspan = max(1, int(cell.get("rowspan", 1)))
        cspan = max(1, int(cell.get("colspan", 1)))
        if not (0 <= r0 < row_count and 0 <= c0 < col_count):
            continue
        txt = _clean_cell(cell.get("text") or "")
        grid[r0][c0] = txt
        cbbox = cell.get("bbox")
        if isinstance(cbbox, (list, tuple)) and len(cbbox) == 4:
            rect_tuple = (float(cbbox[0]), float(cbbox[1]), float(cbbox[2]), float(cbbox[3]))
            bbox_by_anchor[(r0, c0)] = [float(v) for v in rect_tuple]
        else:
            # Synthetic unique box per anchor so compute_span_map preserves exact spans
            rect_tuple = (float(c0 * 20), float(r0 * 20), float((c0 + cspan) * 20), float((r0 + rspan) * 20))
        for rr in range(r0, min(r0 + rspan, row_count)):
            for cc in range(c0, min(c0 + cspan, col_count)):
                flat_rects[rr * col_count + cc] = rect_tuple
        if cell.get("header") and r0 < min(3, row_count - 1):
            header_rows.add(r0)
        if isinstance(cell.get("ocr"), dict):
            ocr_by_anchor[(r0, c0)] = dict(cell["ocr"])

    provenance = f"image_table:{tatr_table.get('text_source') or 'tatr'}"
    structure = build_2d_table_structure(
        grid,
        flat_rects,
        row_count,
        col_count,
        provenance=provenance,
        explicit_header_rows=header_rows or None,
    )
    for cell_dict in structure["cells_2d"]:
        anc = (int(cell_dict["row"]), int(cell_dict["col"]))
        if anc in bbox_by_anchor:
            cell_dict["bbox"] = [round(v, 2) for v in bbox_by_anchor[anc]]
        if anc in ocr_by_anchor:
            cell_dict["ocr"] = ocr_by_anchor[anc]

    tbbox = tatr_table.get("bbox")
    norm_bbox = (
        [float(v) for v in tbbox]
        if isinstance(tbbox, (list, tuple)) and len(tbbox) == 4
        else None
    )
    return {
        "kind": "table",
        "table_id": f"p{page_number}-img-t{region_index}",
        "page": page_number,
        "pages": [page_number],
        "bbox": norm_bbox,
        "label": None,
        "headers": structure["headers"],
        "rows": structure["rows"],
        "row_count": len(structure["rows"]) + (1 if structure["headers"] else 0),
        "col_count": structure["col_count"],
        "has_spanning_cells": structure["has_spanning_cells"],
        "cells_2d": structure["cells_2d"],
        "header_depth": structure["header_depth"],
        "stub_col_count": structure["stub_col_count"],
        "column_paths": structure["column_paths"],
        "row_paths": structure["row_paths"],
        "provenance": provenance,
    }


class _Html2DTableParser(HTMLParser):
    """Parse an HTML ``<table>`` into an exact 2D grid preserving ``rowspan`` and ``colspan``."""

    def __init__(self) -> None:
        super().__init__()
        self.raw_cells: list[tuple[int, int, int, int, bool, str]] = []
        self._occupied: set[tuple[int, int]] = set()
        self._row_idx = -1
        self._col_cursor = 0
        self._in_cell = False
        self._cell_is_header = False
        self._cell_rspan = 1
        self._cell_cspan = 1
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._row_idx += 1
            self._col_cursor = 0
            return
        if t in ("th", "td") and self._row_idx >= 0:
            while (self._row_idx, self._col_cursor) in self._occupied:
                self._col_cursor += 1
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            try:
                rspan = max(1, min(int(attr_map.get("rowspan") or "1"), 200))
            except ValueError:
                rspan = 1
            try:
                cspan = max(1, min(int(attr_map.get("colspan") or "1"), 60))
            except ValueError:
                cspan = 1
            self._in_cell = True
            self._cell_is_header = t == "th"
            self._cell_rspan = rspan
            self._cell_cspan = cspan
            self._buf = []
        elif t == "br" and self._in_cell:
            self._buf.append(" ")

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("th", "td") and self._in_cell:
            txt = _clean_cell("".join(self._buf))
            r0 = self._row_idx
            c0 = self._col_cursor
            for rr in range(r0, r0 + self._cell_rspan):
                for cc in range(c0, c0 + self._cell_cspan):
                    self._occupied.add((rr, cc))
            self.raw_cells.append((r0, c0, self._cell_rspan, self._cell_cspan, self._cell_is_header, txt))
            self._col_cursor += self._cell_cspan
            self._in_cell = False


def html_table_to_2d_structure(
    html_markup: str,
    *,
    provenance: str = "html",
) -> dict[str, Any] | None:
    """Parse an HTML ``<table>`` string into a lossless 2D structure dict."""
    parser = _Html2DTableParser()
    try:
        parser.feed(html_markup)
    except Exception:
        return None
    if not parser.raw_cells:
        return None
    row_count = max(r + rs for r, _, rs, _, _, _ in parser.raw_cells)
    col_count = max(c + cs for _, c, _, cs, _, _ in parser.raw_cells)
    if row_count < 2 or col_count < 1:
        return None

    grid = [["" for _ in range(col_count)] for _ in range(row_count)]
    flat_rects: list[object] = [None] * (row_count * col_count)
    header_rows: set[int] = set()
    for r0, c0, rspan, cspan, is_th, txt in parser.raw_cells:
        grid[r0][c0] = txt
        rect_tuple = (float(c0 * 20), float(r0 * 20), float((c0 + cspan) * 20), float((r0 + rspan) * 20))
        for rr in range(r0, min(r0 + rspan, row_count)):
            for cc in range(c0, min(c0 + cspan, col_count)):
                flat_rects[rr * col_count + cc] = rect_tuple
        if is_th and r0 < min(3, row_count - 1):
            header_rows.add(r0)

    return build_2d_table_structure(
        grid,
        flat_rects,
        row_count,
        col_count,
        provenance=provenance,
        explicit_header_rows=header_rows or None,
    )


def _strip_injected_figure_links(text: str) -> str:
    return _WS_RE.sub(" ", _MD_IMAGE_LINK_RE.sub("", text)).strip().lower()


def _grid_tokens(grid: tuple[tuple[str, ...], ...] | list[list[str]]) -> set[str]:
    return {tok for row in grid for cell in row for tok in re.findall(r"\w+", (cell or "").lower())}


def reconcile_ir_elements(
    previous_elements: list[dict[str, Any]] | None,
    revision: Any,
) -> list[dict[str, Any]] | None:
    """Reconcile grounded ``ir_elements`` against an updated ``Revision`` without losing ``bbox``.

    - Untouched headings, paragraphs, lists, and tables keep 100% of their original
      ``(page, bbox, cells_2d, column_paths, row_paths, label)``.
    - Repaired or normalized tables inherit their page/slot ``bbox`` and ``label``, updating
      ``headers``/``rows``/``column_paths``/``row_paths`` to reflect the repaired grid.
    - Multi-page merged tables inherit ``pages=[p1, p2, ...]`` and ``page_bboxes`` from their
      constituent per-page tables.
    """
    if not previous_elements or revision is None:
        return None

    heading_re = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
    list_re = re.compile(r"^\s*(?:[-*+•·◦▪●]|\d+[.)])\s+")

    # Index previous elements
    prev_non_tables_by_page: dict[tuple[int | None, str], list[dict[str, Any]]] = defaultdict(list)
    prev_tables: list[dict[str, Any]] = []
    for item in previous_elements:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "text")
        if kind == "table":
            prev_tables.append(item)
        else:
            prev_non_tables_by_page[(item.get("page"), kind)].append(item)

    used_non_table_ids: set[int] = set()
    used_prev_tables: set[int] = set()
    reconciled: list[dict[str, Any]] = []

    has_page_markers = any(r.kind == "page" for r in revision.regions)
    default_page = 1 if has_page_markers else None
    table_seq = 0

    for region in revision.regions:
        current_page = region.page if region.page is not None else default_page
        if region.kind in ("page", "space"):
            continue

        if region.kind == "table":
            grid = [list(row) for row in region.grid]
            if not grid:
                continue
            table_seq += 1
            reg_tokens = _grid_tokens(grid)

            # 1. Exact grid match on same page (or any page if single-page)
            best_idx: int | None = None
            best_overlap = 0.0
            exact_hit = False
            for idx, pt in enumerate(prev_tables):
                if idx in used_prev_tables:
                    continue
                pt_grid = [
                    [_norm(c) for c in (pt.get("headers") or ())],
                    *[[_norm(c) for c in r] for r in (pt.get("rows") or ())],
                ]
                pt_grid = [r for r in pt_grid if any(r)]
                same_page = (current_page is None) or (pt.get("page") == current_page) or (current_page in (pt.get("pages") or ()))
                if same_page and pt_grid == grid:
                    best_idx = idx
                    exact_hit = True
                    break
                pt_tokens = _grid_tokens(pt_grid)
                if reg_tokens and pt_tokens:
                    overlap = len(reg_tokens & pt_tokens) / max(1, min(len(reg_tokens), len(pt_tokens)))
                    score = overlap + (0.15 if same_page else 0.0)
                    if overlap >= 0.45 and score > best_overlap:
                        best_overlap = score
                        best_idx = idx

            if exact_hit and best_idx is not None:
                used_prev_tables.add(best_idx)
                preserved = dict(prev_tables[best_idx])
                preserved["text"] = region.raw.strip()
                reconciled.append(preserved)
                continue

            # 2. Check if this region is a stitched multi-page table combining >=2 previous tables
            contributing: list[int] = []
            if reg_tokens and len(grid) >= 3:
                for idx, pt in enumerate(prev_tables):
                    if idx in used_prev_tables:
                        continue
                    pt_grid = [
                        [_norm(c) for c in (pt.get("headers") or ())],
                        *[[_norm(c) for c in r] for r in (pt.get("rows") or ())],
                    ]
                    pt_tokens = _grid_tokens(pt_grid)
                    if pt_tokens and len(reg_tokens & pt_tokens) / len(pt_tokens) >= 0.75:
                        contributing.append(idx)

            raw_lines = [ln for ln in region.raw.splitlines() if ln.strip().startswith("|")]
            parsed_rows: list[list[str]] = []
            for ln in raw_lines:
                cells = [c.strip() for c in ln.strip().split("|")[1:-1]]
                if cells and all(set(c) <= {"-", ":", " "} for c in cells):
                    continue
                parsed_rows.append(cells)
            headers = parsed_rows[0] if parsed_rows else list(grid[0])
            body_rows = parsed_rows[1:] if len(parsed_rows) > 1 else [list(r) for r in grid[1:]]
            col_cnt = max((len(r) for r in [headers, *body_rows]), default=0)

            if len(contributing) >= 2:
                for idx in contributing:
                    used_prev_tables.add(idx)
                first_pt = prev_tables[contributing[0]]
                merged_pages = sorted(
                    {
                        p
                        for idx in contributing
                        for p in (prev_tables[idx].get("pages") or [prev_tables[idx].get("page")])
                        if isinstance(p, int)
                    }
                )
                page_bboxes = {
                    int(prev_tables[idx]["page"]): prev_tables[idx]["bbox"]
                    for idx in contributing
                    if isinstance(prev_tables[idx].get("page"), int) and prev_tables[idx].get("bbox")
                }
                structure = build_2d_table_structure(
                    [headers, *body_rows],
                    [],
                    1 + len(body_rows),
                    col_cnt,
                    provenance=str(first_pt.get("provenance") or "stitched"),
                )
                reconciled.append(
                    {
                        "kind": "table",
                        "table_id": first_pt.get("table_id") or f"md-t{table_seq}",
                        "page": merged_pages[0] if merged_pages else current_page,
                        "pages": merged_pages or ([current_page] if current_page else []),
                        "bbox": first_pt.get("bbox"),
                        "page_bboxes": page_bboxes or None,
                        "headers": headers,
                        "rows": body_rows,
                        "row_count": 1 + len(body_rows),
                        "col_count": col_cnt,
                        "has_spanning_cells": any(
                            bool(prev_tables[idx].get("has_spanning_cells")) for idx in contributing
                        ),
                        "label": first_pt.get("label"),
                        "cells_2d": first_pt.get("cells_2d") if len(contributing) == 1 else structure["cells_2d"],
                        "column_paths": first_pt.get("column_paths") or [
                            [p.strip() for p in h.split(" / ") if p.strip()] for h in headers
                        ],
                        "row_paths": structure["row_paths"],
                        "provenance": str(first_pt.get("provenance") or "stitched"),
                        **{
                            k: first_pt[k]
                            for k in ("source_cells", "header_paths", "unit_caption", "table_operations")
                            if first_pt.get(k)
                        },
                        "text": region.raw.strip(),
                    }
                )
                continue

            # 3. Single modified/repaired table matching a previous slot
            matched_pt = prev_tables[best_idx] if best_idx is not None else None
            if best_idx is not None:
                used_prev_tables.add(best_idx)
            structure = build_2d_table_structure(
                [headers, *body_rows],
                [],
                1 + len(body_rows),
                col_cnt,
                provenance=str((matched_pt or {}).get("provenance") or "repaired"),
            )
            reconciled.append(
                {
                    "kind": "table",
                    "table_id": (matched_pt or {}).get("table_id") or f"md-t{table_seq}",
                    "page": (matched_pt or {}).get("page") or current_page,
                    "pages": list((matched_pt or {}).get("pages") or ([current_page] if current_page else [])),
                    "bbox": (matched_pt or {}).get("bbox"),
                    "headers": headers,
                    "rows": body_rows,
                    "row_count": 1 + len(body_rows),
                    "col_count": col_cnt,
                    "has_spanning_cells": bool((matched_pt or {}).get("has_spanning_cells")),
                    "label": (matched_pt or {}).get("label"),
                    "cells_2d": structure["cells_2d"],
                    "column_paths": [
                        [p.strip() for p in h.split(" / ") if p.strip()] for h in headers
                    ],
                    "row_paths": structure["row_paths"],
                    "provenance": str((matched_pt or {}).get("provenance") or "repaired"),
                    **{
                        k: (matched_pt or {})[k]
                        for k in ("source_cells", "unit_caption", "table_operations")
                        if (matched_pt or {}).get(k)
                    },
                    "header_paths": [
                        [p.strip() for p in h.split(" / ") if p.strip()] for h in headers
                    ],
                    "text": region.raw.strip(),
                }
            )
            continue

        # Non-table lines (heading / list / text)
        for line in region.raw.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if _MD_IMAGE_LINK_RE.fullmatch(stripped):
                continue
            h_match = heading_re.match(line)
            if h_match:
                kind = "heading"
                lvl = len(h_match[1])
                txt = h_match[2].strip()
            else:
                kind = "list" if list_re.match(line) else "text"
                lvl = None
                txt = stripped

            norm_txt = _strip_injected_figure_links(txt)
            matched_bbox = None
            pool = [
                *prev_non_tables_by_page.get((current_page, kind), ()),
                *prev_non_tables_by_page.get((current_page, "text"), ()),
            ]
            for cand_el in pool:
                el_id = id(cand_el)
                if el_id in used_non_table_ids:
                    continue
                cand_norm = _strip_injected_figure_links(str(cand_el.get("text") or ""))
                if cand_norm and (cand_norm == norm_txt or (len(norm_txt) >= 20 and (cand_norm in norm_txt or norm_txt in cand_norm))):
                    used_non_table_ids.add(el_id)
                    matched_bbox = cand_el.get("bbox")
                    break

            entry: dict[str, Any] = {
                "kind": kind,
                "page": current_page,
                "bbox": matched_bbox,
                "text": txt,
            }
            if lvl is not None:
                entry["level"] = lvl
            reconciled.append(entry)

    return reconciled
