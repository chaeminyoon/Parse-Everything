"""Structured Document Intermediate Representation (IR) with page & bbox grounding.

Moves Parse-Everything beyond flat Markdown strings by producing a schema-backed
JSON representation of every heading, paragraph, list item, table (with cell-level
header-to-numeric pairs), and extracted figure — each linked to its enclosing
section heading and source PDF ``(page, bbox)`` coordinates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from parsing_agent.models import DocumentSource, ParseCandidate
from parsing_agent.period_columns import compact, period_header, section_paths
from parsing_agent.revisions import Revision, synchronize

_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9])[+−-]?\d+(?:,\d{3})*(?:\.\d+)?%?(?![A-Za-z0-9])"
)
_PAGE_MARKER_RE = re.compile(r"^\s*<!--\s*page\s+(\d+)\s*-->\s*$")
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_LIST_RE = re.compile(r"^\s*(?:[-*+•·◦▪●]|\d+[.)])\s+")


def _extract_header_numeric_pairs(
    headers: list[str],
    rows: list[list[str]],
    *,
    row_paths: list[list[str]] | None = None,
    column_paths: list[list[str]] | None = None,
) -> list[dict[str, Any]]:
    pairs: list[dict[str, Any]] = []
    financial = period_header(headers)
    monthly = len(headers) >= 5 and all(
        re.match(r"(?:Not )?seasonally adjusted / ", h, re.I) for h in headers[1:]
    )
    sections = (
        {path["row"] - 1: path["section"] for path in section_paths([headers, *rows])}
        if financial
        else {}
    )
    for r_idx, row in enumerate(rows):
        r_path = (
            row_paths[r_idx]
            if row_paths and r_idx < len(row_paths) and row_paths[r_idx]
            else ([str(row[0]).strip()] if row and str(row[0]).strip() else [])
        )
        row_label = (
            " / ".join(r_path)
            if len(r_path) > 1
            else (str(row[0]).strip() if row else "")
        )
        for c_idx, cell in enumerate(row):
            if monthly and c_idx == 0:
                continue  # Ages in group names are not observations.
            cell_str = str(cell or "").strip()
            if not cell_str:
                continue
            nums = [m.group(0) for m in _NUMBER_RE.finditer(cell_str)]
            if not nums:
                continue
            header = str(headers[c_idx]).strip() if c_idx < len(headers) else ""
            c_path = (
                column_paths[c_idx]
                if column_paths and c_idx < len(column_paths)
                else ([p.strip() for p in header.split(" / ") if p.strip()] if header else [])
            )
            if financial:
                if c_idx == 0 or compact(header) == "주석":
                    continue
                if len(nums) == 1 and compact(cell_str) in {
                    f"({nums[0]})",
                    f"△{nums[0]}",
                }:
                    nums = [compact(cell_str)]
            for num in nums:
                entry: dict[str, Any] = {
                    "header": header,
                    "row_label": row_label,
                    **({"section": sections[r_idx]} if r_idx in sections else {}),
                    "value": num,
                    "row_index": r_idx,
                    "col_index": c_idx,
                }
                if len(r_path) > 1:
                    entry["row_path"] = list(r_path)
                if len(c_path) > 1:
                    entry["column_path"] = list(c_path)
                pairs.append(entry)
    return pairs


@dataclass(slots=True)
class IRTable:
    table_id: str
    pages: list[int]
    bbox: list[float] | None
    label: str | None
    headers: list[str]
    rows: list[list[str]]
    row_count: int
    col_count: int
    has_spanning_cells: bool = False
    header_numeric_pairs: list[dict[str, Any]] = field(default_factory=list)
    period_columns: list[dict[str, Any]] = field(default_factory=list)
    cells_2d: list[dict[str, Any]] = field(default_factory=list)
    column_paths: list[list[str]] = field(default_factory=list)
    row_paths: list[list[str]] = field(default_factory=list)
    page_bboxes: dict[int, list[float]] | None = None
    provenance: str | None = None
    source_cells: list[dict[str, Any]] = field(default_factory=list)
    header_paths: list[list[str]] = field(default_factory=list)
    unit_caption: str = ""
    table_operations: list[str] = field(default_factory=list)

    def to_html(self) -> str:
        from parsing_agent.table_ir import render_cells_2d_to_html

        if self.cells_2d:
            max_r = max((int(c["row"]) + int(c.get("rowspan", 1)) for c in self.cells_2d), default=self.row_count)
            return render_cells_2d_to_html(self.cells_2d, max_r, self.col_count)
        return ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "table_id": self.table_id,
            "pages": list(self.pages),
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "label": self.label,
            "headers": list(self.headers),
            "rows": [list(r) for r in self.rows],
            "row_count": self.row_count,
            "col_count": self.col_count,
            "has_spanning_cells": self.has_spanning_cells,
        }
        if self.provenance:
            payload["provenance"] = self.provenance
        if self.page_bboxes:
            payload["page_bboxes"] = {str(k): list(v) for k, v in self.page_bboxes.items()}
        if self.column_paths:
            payload["column_paths"] = [list(p) for p in self.column_paths]
        if self.row_paths:
            payload["row_paths"] = [list(p) for p in self.row_paths]
        if self.cells_2d:
            payload["cells_2d"] = [dict(c) for c in self.cells_2d]
        if self.period_columns:
            payload["period_columns"] = list(self.period_columns)
        if self.header_paths:
            payload["header_paths"] = [list(p) for p in self.header_paths]
        if self.source_cells:
            payload["source_cells"] = [dict(c) for c in self.source_cells]
        if self.unit_caption:
            payload["unit_caption"] = self.unit_caption
        if self.table_operations:
            payload["table_operations"] = list(self.table_operations)
        payload["header_numeric_pairs"] = list(self.header_numeric_pairs)
        return payload


@dataclass(slots=True)
class IRFigure:
    figure_id: str
    page: int
    bbox: list[float] | None
    caption: str | None
    image_path: str | None = None
    relative_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "figure_id": self.figure_id,
            "page": self.page,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "caption": self.caption,
            "image_path": self.image_path,
            "relative_path": self.relative_path,
        }


@dataclass(slots=True)
class IRElement:
    element_id: str
    kind: str  # "heading" | "text" | "list" | "table" | "figure"
    page: int | None
    bbox: list[float] | None
    parent_heading_id: str | None
    text: str
    level: int | None = None
    table: IRTable | None = None
    figure: IRFigure | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "element_id": self.element_id,
            "kind": self.kind,
            "page": self.page,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "parent_heading_id": self.parent_heading_id,
            "text": self.text,
        }
        if self.level is not None:
            payload["level"] = self.level
        if self.table is not None:
            payload["table"] = self.table.to_dict()
        if self.figure is not None:
            payload["figure"] = self.figure.to_dict()
        return payload


@dataclass(slots=True)
class DocumentIR:
    source_file: str
    media_type: str
    page_count: int | None
    parser_name: str
    elements: list[IRElement]
    tables: list[IRTable]
    figures: list[IRFigure]
    revision: Revision | None = None

    def to_dict(self) -> dict[str, Any]:
        headings = [
            {
                "element_id": el.element_id,
                "level": el.level,
                "text": el.text,
                "page": el.page,
                "bbox": el.bbox,
                "parent_heading_id": el.parent_heading_id,
            }
            for el in self.elements
            if el.kind == "heading"
        ]
        grounded_elements = sum(1 for el in self.elements if el.bbox is not None)
        return {
            "revision": self.revision.report() if self.revision else None,
            "regions": [
                {"kind": r.kind, "page": r.page, "sha256": r.digest, "raw": r.raw}
                for r in self.revision.regions
            ]
            if self.revision
            else [],
            "schema_version": "1.0",
            "source_file": self.source_file,
            "media_type": self.media_type,
            "page_count": self.page_count,
            "parser_name": self.parser_name,
            "stats": {
                "element_count": len(self.elements),
                "heading_count": len(headings),
                "table_count": len(self.tables),
                "figure_count": len(self.figures),
                "grounded_bbox_elements": grounded_elements,
                "header_numeric_pairs": sum(
                    len(t.header_numeric_pairs) for t in self.tables
                ),
            },
            "headings": headings,
            "tables": [t.to_dict() for t in self.tables],
            "figures": [f.to_dict() for f in self.figures],
            "elements": [el.to_dict() for el in self.elements],
        }

    def summary_dict(self, *, ir_path: str | None = None) -> dict[str, Any]:
        full = self.to_dict()
        return {
            "schema_version": full["schema_version"],
            "ir_path": ir_path,
            "stats": full["stats"],
        }


def _build_elements_from_revision(revision: Revision) -> list[dict[str, Any]]:
    raw_elements = []
    first_page = 1 if any(r.kind == "page" for r in revision.regions) else None
    table_seq = 0
    for region in revision.regions:
        current_page = region.page if region.page is not None else first_page
        if region.kind in ("page", "space"):
            continue
        if region.kind == "table":
            grid = region.grid
            t_lines = region.raw.splitlines()
            if grid:
                table_seq += 1
                raw_elements.append(
                    {
                        "kind": "table",
                        "table_id": f"md-t{table_seq}",
                        "page": current_page,
                        "pages": [current_page] if current_page is not None else [],
                        "bbox": None,
                        "headers": list(grid[0]),
                        "rows": [list(r) for r in grid[1:]],
                        "row_count": len(grid),
                        "col_count": max(len(r) for r in grid),
                        "has_spanning_cells": False,
                        "label": None,
                        "text": "\n".join(t_lines),
                    }
                )
            continue
        for line in region.raw.splitlines():
            heading = _HEADING_RE.match(line)
            if heading:
                raw_elements.append(
                    {
                        "kind": "heading",
                        "page": current_page,
                        "bbox": None,
                        "level": len(heading[1]),
                        "text": heading[2].strip(),
                    }
                )
            else:
                kind = "list" if _LIST_RE.match(line) else "text"
                raw_elements.append(
                    {
                        "kind": kind,
                        "page": current_page,
                        "bbox": None,
                        "text": line.strip(),
                    }
                )
    return raw_elements


def build_document_ir(
    source: DocumentSource,
    candidate: ParseCandidate,
    *,
    figures: list[dict[str, Any]] | None = None,
) -> DocumentIR:
    """Build a schema-backed ``DocumentIR`` with section tree & bbox grounding."""
    candidate = synchronize(candidate)
    raw_items = candidate.metadata.get("ir_elements")
    if not isinstance(raw_items, list) or not raw_items:
        raw_items = _build_elements_from_revision(candidate.revision)

    elements: list[IRElement] = []
    tables: list[IRTable] = []
    ir_figures: list[IRFigure] = []

    # Stack of (level, element_id) to maintain parent heading hierarchy
    heading_stack: list[tuple[int, str]] = []
    elem_seq = 0

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "text")
        elem_seq += 1
        elem_id = f"el-{elem_seq:04d}"
        page = item.get("page")
        bbox = item.get("bbox")
        text = str(item.get("text") or "")

        if kind == "heading":
            level = int(item.get("level") or 1)
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            parent_id = heading_stack[-1][1] if heading_stack else None
            heading_stack.append((level, elem_id))
            elements.append(
                IRElement(
                    element_id=elem_id,
                    kind="heading",
                    page=int(page) if isinstance(page, int) else None,
                    bbox=[float(v) for v in bbox]
                    if isinstance(bbox, (list, tuple)) and len(bbox) == 4
                    else None,
                    parent_heading_id=parent_id,
                    text=text,
                    level=level,
                )
            )
            continue

        parent_id = heading_stack[-1][1] if heading_stack else None
        if kind == "table":
            headers = [str(c) for c in (item.get("headers") or ())]
            rows = [[str(c) for c in r] for r in (item.get("rows") or ())]
            pages = [int(p) for p in (item.get("pages") or ()) if isinstance(p, int)]
            if not pages and isinstance(page, int):
                pages = [page]
            col_paths = [list(p) for p in (item.get("column_paths") or ())]
            r_paths = [list(p) for p in (item.get("row_paths") or ())]
            raw_page_bboxes = item.get("page_bboxes")
            page_bboxes = (
                {int(k): [float(v) for v in vals] for k, vals in raw_page_bboxes.items() if isinstance(vals, (list, tuple)) and len(vals) == 4}
                if isinstance(raw_page_bboxes, dict)
                else None
            )
            ir_table = IRTable(
                table_id=str(item.get("table_id") or f"t-{len(tables) + 1}"),
                pages=pages,
                bbox=[float(v) for v in bbox]
                if isinstance(bbox, (list, tuple)) and len(bbox) == 4
                else None,
                label=str(item["label"]) if item.get("label") else None,
                headers=headers,
                rows=rows,
                row_count=int(
                    item.get("row_count") or (len(rows) + (1 if headers else 0))
                ),
                col_count=int(item.get("col_count") or len(headers)),
                has_spanning_cells=bool(item.get("has_spanning_cells")),
                period_columns=list(item.get("period_columns") or []),
                cells_2d=[dict(c) for c in (item.get("cells_2d") or ())],
                column_paths=col_paths,
                row_paths=r_paths,
                page_bboxes=page_bboxes,
                provenance=str(item["provenance"]) if item.get("provenance") else None,
                source_cells=list(item.get("source_cells") or []),
                header_paths=[list(p) for p in (item.get("header_paths") or ())] or col_paths,
                unit_caption=str(item.get("unit_caption") or ""),
                table_operations=list(item.get("table_operations") or []),
                header_numeric_pairs=_extract_header_numeric_pairs(
                    headers,
                    rows,
                    row_paths=r_paths or None,
                    column_paths=col_paths or None,
                ),
            )
            tables.append(ir_table)
            elements.append(
                IRElement(
                    element_id=elem_id,
                    kind="table",
                    page=pages[0] if pages else None,
                    bbox=ir_table.bbox,
                    parent_heading_id=parent_id,
                    text=text,
                    table=ir_table,
                )
            )
        else:
            elements.append(
                IRElement(
                    element_id=elem_id,
                    kind=kind,
                    page=int(page) if isinstance(page, int) else None,
                    bbox=[float(v) for v in bbox]
                    if isinstance(bbox, (list, tuple)) and len(bbox) == 4
                    else None,
                    parent_heading_id=parent_id,
                    text=text,
                )
            )

    # Attach extracted figures with parent-heading lookup by page
    heading_by_page: dict[int, str] = {}
    last_seen_heading: str | None = None
    for el in elements:
        if el.kind == "heading":
            last_seen_heading = el.element_id
        if el.page is not None and last_seen_heading is not None:
            heading_by_page[el.page] = last_seen_heading

    for fig in figures or ():
        elem_seq += 1
        fig_page = int(fig.get("page") or 1)
        fig_bbox = fig.get("bbox")
        ir_fig = IRFigure(
            figure_id=str(fig.get("figure_id") or f"fig-{len(ir_figures) + 1}"),
            page=fig_page,
            bbox=[float(v) for v in fig_bbox]
            if isinstance(fig_bbox, (list, tuple)) and len(fig_bbox) == 4
            else None,
            caption=str(fig["caption"]) if fig.get("caption") else None,
            image_path=str(fig["image_path"]) if fig.get("image_path") else None,
            relative_path=str(fig["relative_path"])
            if fig.get("relative_path")
            else None,
        )
        ir_figures.append(ir_fig)
        elements.append(
            IRElement(
                element_id=f"el-{elem_seq:04d}",
                kind="figure",
                page=fig_page,
                bbox=ir_fig.bbox,
                parent_heading_id=heading_by_page.get(fig_page),
                text=ir_fig.caption or f"Figure on page {fig_page}",
                figure=ir_fig,
            )
        )

    return DocumentIR(
        source_file=source.path.name,
        media_type=source.media_type,
        page_count=source.page_count,
        parser_name=candidate.parser_name,
        elements=elements,
        tables=tables,
        figures=ir_figures,
        revision=candidate.revision,
    )
