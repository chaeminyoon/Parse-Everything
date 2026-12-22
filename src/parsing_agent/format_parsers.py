"""Structured parser adapters for the non-PDF roadmap formats.

Roadmap coverage:
- text-based office formats: ``.docx`` / ``.pptx`` (stdlib ``zipfile`` + ``ElementTree``,
  no python-docx/python-pptx dependency),
- tabular text: ``.csv`` (rendered as a markdown table),
- web/data formats: ``.html`` / ``.htm`` (visible text as markdown), ``.json`` /
  ``.yaml`` / ``.yml`` (hierarchy rendered as nested markdown, homogeneous object
  arrays as tables).

Each adapter self-guards on suffix/media type like the PDF adapters and returns
``[]`` when it does not apply, so the workflow fallback chain stays intact. All
adapters emit a single markdown ``content`` string (the project-wide parse-output
contract) plus lightweight structure metadata. The ``extract_*_text`` helpers give
ingestion a plain-text rendering of the same walk so ``DocumentSource.extracted_text``
and evaluation stay meaningful for binary formats.
"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

try:  # optional; the data adapter degrades to the raw-text fallback without it
    import yaml
except ImportError:  # pragma: no cover - exercised via the None branch in tests
    yaml = None

from parsing_agent.config import WorkflowConfig
from parsing_agent.interfaces import ParserAdapter
from parsing_agent.models import DocumentSource, ParseCandidate
from parsing_agent.textutil import normalize_markdown_text, read_text_with_fallback, rows_to_markdown

# Single source of truth for suffix→base-parser routing (used by workflow).
STRUCTURED_SUFFIX_PARSERS = {
    ".hwpx": "hwp-structured",
    ".hwp": "hwp-structured",
    ".docx": "docx-structured",
    ".pptx": "pptx-structured",
    ".xlsx": "xlsx-structured",
    ".odt": "odt-structured",
    ".csv": "csv-structured",
    ".html": "html-structured",
    ".htm": "html-structured",
    ".json": "data-structured",
    ".yaml": "data-structured",
    ".yml": "data-structured",
    ".xml": "xml-structured",
}

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_ODF_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_ODF_TABLE = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"

_HEADING_STYLE_RE = re.compile(r"heading\s*([1-9])", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Shared block model: ("heading", level, text) | ("para", text) | ("list", text)
# | ("table", rows) | ("marker", label)
# ---------------------------------------------------------------------------


def _render_blocks_markdown(blocks: list[tuple]) -> str:
    parts: list[str] = []
    for block in blocks:
        kind = block[0]
        if kind == "heading":
            parts.append(f"{'#' * block[1]} {block[2]}")
        elif kind == "para":
            parts.append(block[1])
        elif kind == "list":
            parts.append(f"- {block[1]}")
        elif kind == "table":
            rendered = rows_to_markdown(block[1])
            if rendered:
                parts.append(rendered)
        elif kind == "marker":
            parts.append(f"<!-- {block[1]} -->")
    return normalize_markdown_text("\n\n".join(parts)).strip()


def _render_blocks_plain(blocks: list[tuple]) -> str:
    parts: list[str] = []
    for block in blocks:
        kind = block[0]
        if kind == "heading":
            parts.append(block[2])
        elif kind in ("para", "list"):
            parts.append(block[1])
        elif kind == "table":
            parts.extend(" ".join(str(cell) for cell in row if cell) for row in block[1])
    return normalize_markdown_text("\n".join(part for part in parts if part.strip())).strip()


def _clean_inline(text: str) -> str:
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# DOCX (word/document.xml)
# ---------------------------------------------------------------------------


def _docx_paragraph_text(paragraph: ElementTree.Element) -> str:
    return _clean_inline("".join(node.text or "" for node in paragraph.iter(f"{_W}t")))


def _docx_heading_level(paragraph: ElementTree.Element) -> int | None:
    properties = paragraph.find(f"{_W}pPr")
    if properties is None:
        return None
    outline = properties.find(f"{_W}outlineLvl")
    if outline is not None:
        raw = outline.get(f"{_W}val")
        if raw is not None and raw.isdigit():
            return min(int(raw) + 1, 6)
    style = properties.find(f"{_W}pStyle")
    if style is not None:
        match = _HEADING_STYLE_RE.search(style.get(f"{_W}val") or "")
        if match:
            return min(int(match.group(1)), 6)
    return None


def _docx_is_list_item(paragraph: ElementTree.Element) -> bool:
    properties = paragraph.find(f"{_W}pPr")
    return properties is not None and properties.find(f"{_W}numPr") is not None


def _blocks_to_ir_elements(blocks: list[tuple], provenance: str) -> tuple[list[dict], str]:
    import hashlib

    parts: list[str] = []
    ir_elements: list[dict] = []
    t_seq = 0
    for block in blocks:
        kind = block[0]
        if kind == "heading":
            parts.append(f"{'#' * block[1]} {block[2]}")
            ir_elements.append({"kind": "heading", "page": 1, "bbox": None, "level": block[1], "text": block[2]})
        elif kind == "para":
            parts.append(block[1])
            ir_elements.append({"kind": "text", "page": 1, "bbox": None, "text": block[1]})
        elif kind == "list":
            txt = f"- {block[1]}"
            parts.append(txt)
            ir_elements.append({"kind": "list", "page": 1, "bbox": None, "text": txt})
        elif kind == "table":
            t_seq += 1
            if len(block) >= 3 and isinstance(block[2], dict):
                ir_tbl = dict(block[2])
                parts.append(ir_tbl["text"])
                ir_elements.append(ir_tbl)
            else:
                rendered = rows_to_markdown(block[1])
                if rendered:
                    from parsing_agent.table_ir import build_2d_table_structure

                    rows = block[1]
                    col_cnt = max((len(r) for r in rows), default=0)
                    st = build_2d_table_structure(rows, [], len(rows), col_cnt, provenance=provenance)
                    parts.append(rendered)
                    ir_elements.append(
                        {
                            "kind": "table",
                            "table_id": f"{provenance}-t{t_seq}",
                            "page": 1,
                            "pages": [1],
                            "bbox": None,
                            "headers": list(rows[0]) if rows else [],
                            "rows": [list(r) for r in rows[1:]] if len(rows) > 1 else [],
                            "row_count": len(rows),
                            "col_count": col_cnt,
                            "has_spanning_cells": False,
                            "cells_2d": st["cells_2d"],
                            "column_paths": st["column_paths"],
                            "row_paths": st["row_paths"],
                            "header_paths": st["column_paths"],
                            "provenance": provenance,
                            "text": rendered,
                        }
                    )
        elif kind == "marker":
            parts.append(f"<!-- {block[1]} -->")
    markdown = normalize_markdown_text("\n\n".join(parts)).strip()
    return ir_elements, hashlib.sha256(markdown.encode("utf-8")).hexdigest()


def _docx_table_2d(table: ElementTree.Element, table_id: str) -> tuple[list[list[str]], dict | None]:
    """Extract DOCX ``<w:tbl>`` respecting ``<w:gridSpan>`` (colspan) and ``<w:vMerge>`` (rowspan)."""
    from parsing_agent.hwp_parser import build_2d_table_from_anchored_cells

    # Track active vertical merges by (start_col, colspan) -> index in anchored list
    active_vmerge: dict[tuple[int, int], int] = {}
    anchored: list[list] = []  # [row, col, rowspan, colspan, text]
    has_merge_tag = False

    for r_idx, row in enumerate(table.findall(f"{_W}tr")):
        c_cursor = 0
        next_vmerge: dict[tuple[int, int], int] = {}
        for cell in row.findall(f"{_W}tc"):
            tc_pr = cell.find(f"{_W}tcPr")
            cspan = 1
            vmerge_state: str | None = None  # None | "restart" | "continue"
            if tc_pr is not None:
                gs = tc_pr.find(f"{_W}gridSpan")
                if gs is not None:
                    raw_gs = gs.get(f"{_W}val") or "1"
                    if raw_gs.isdigit():
                        cspan = max(1, int(raw_gs))
                        if cspan > 1:
                            has_merge_tag = True
                vm = tc_pr.find(f"{_W}vMerge")
                if vm is not None:
                    has_merge_tag = True
                    vm_val = (vm.get(f"{_W}val") or "").lower()
                    vmerge_state = "restart" if vm_val == "restart" else "continue"

            txt = _clean_inline(" ".join(_docx_paragraph_text(p) for p in cell.iter(f"{_W}p")))
            key = (c_cursor, cspan)
            if vmerge_state == "continue" and key in active_vmerge:
                a_idx = active_vmerge[key]
                anchored[a_idx][2] += 1
                if txt:
                    anchored[a_idx][4] = f"{anchored[a_idx][4]} {txt}".strip()
                next_vmerge[key] = a_idx
            else:
                a_idx = len(anchored)
                anchored.append([r_idx, c_cursor, 1, cspan, txt])
                if vmerge_state in ("restart", "continue"):
                    next_vmerge[key] = a_idx
            c_cursor += cspan
        active_vmerge = next_vmerge

    if not anchored:
        return [], None
    built = build_2d_table_from_anchored_cells(
        [tuple(a) for a in anchored],  # type: ignore[misc]
        table_id=table_id,
        provenance="docx_native",
    )
    if built is not None:
        return built[0], built[1]
    return _docx_table_rows(table), None


def _docx_table_rows(table: ElementTree.Element) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in table.findall(f"{_W}tr"):
        cells = [
            _clean_inline(" ".join(_docx_paragraph_text(p) for p in cell.iter(f"{_W}p")))
            for cell in row.findall(f"{_W}tc")
        ]
        rows.append(cells)
    return rows


def _docx_blocks(path: Path) -> tuple[list[tuple], dict[str, int]]:
    with zipfile.ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    body = root.find(f"{_W}body")
    blocks: list[tuple] = []
    stats = {"paragraph_count": 0, "heading_count": 0, "table_count": 0}
    if body is None:
        return blocks, stats
    for child in body:
        if child.tag == f"{_W}p":
            text = _docx_paragraph_text(child)
            if not text:
                continue
            level = _docx_heading_level(child)
            if level is not None:
                blocks.append(("heading", level, text))
                stats["heading_count"] += 1
            elif _docx_is_list_item(child):
                blocks.append(("list", text))
                stats["paragraph_count"] += 1
            else:
                blocks.append(("para", text))
                stats["paragraph_count"] += 1
        elif child.tag == f"{_W}tbl":
            next_tid = f"docx-t{stats['table_count'] + 1}"
            rows, ir_tbl = _docx_table_2d(child, next_tid)
            if rows:
                blocks.append(("table", rows, ir_tbl) if ir_tbl is not None else ("table", rows))
                stats["table_count"] += 1
    return blocks, stats


def parse_docx(path: Path) -> tuple[str, str, dict[str, int]]:
    blocks, stats = _docx_blocks(path)
    return _render_blocks_markdown(blocks), _render_blocks_plain(blocks), stats


def extract_docx_text(path: Path) -> str:
    return parse_docx(path)[1]


# ---------------------------------------------------------------------------
# PPTX (ppt/slides/slideN.xml)
# ---------------------------------------------------------------------------

_SLIDE_NAME_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")


def _pptx_shape_paragraphs(shape: ElementTree.Element) -> list[str]:
    paragraphs: list[str] = []
    for paragraph in shape.iter(f"{_A}p"):
        text = _clean_inline("".join(node.text or "" for node in paragraph.iter(f"{_A}t")))
        if text:
            paragraphs.append(text)
    return paragraphs


def _pptx_is_title_shape(shape: ElementTree.Element) -> bool:
    placeholder = shape.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
    return placeholder is not None and placeholder.get("type") in ("title", "ctrTitle")


def _pptx_table_rows(table: ElementTree.Element) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in table.findall(f"{_A}tr"):
        cells = [
            _clean_inline(" ".join(_pptx_shape_paragraphs(cell)))
            for cell in row.findall(f"{_A}tc")
        ]
        rows.append(cells)
    return rows


def _pptx_blocks(path: Path) -> tuple[list[tuple], dict[str, int]]:
    with zipfile.ZipFile(path) as archive:
        slide_names = sorted(
            (name for name in archive.namelist() if _SLIDE_NAME_RE.match(name)),
            key=lambda name: int(_SLIDE_NAME_RE.match(name).group(1)),
        )
        blocks: list[tuple] = []
        stats = {"slide_count": len(slide_names), "table_count": 0}
        for index, name in enumerate(slide_names, start=1):
            root = ElementTree.fromstring(archive.read(name))
            tree = root.find(f"{_P}cSld/{_P}spTree")
            if tree is None:
                continue
            blocks.append(("marker", f"slide {index}"))
            for child in tree:
                if child.tag == f"{_P}sp":
                    paragraphs = _pptx_shape_paragraphs(child)
                    if not paragraphs:
                        continue
                    if _pptx_is_title_shape(child):
                        blocks.append(("heading", 2, paragraphs[0]))
                        blocks.extend(("para", text) for text in paragraphs[1:])
                    else:
                        blocks.extend(("list", text) for text in paragraphs)
                elif child.tag == f"{_P}graphicFrame":
                    for table in child.iter(f"{_A}tbl"):
                        rows = _pptx_table_rows(table)
                        if rows:
                            blocks.append(("table", rows))
                            stats["table_count"] += 1
    return blocks, stats


def parse_pptx(path: Path) -> tuple[str, str, dict[str, int]]:
    blocks, stats = _pptx_blocks(path)
    return _render_blocks_markdown(blocks), _render_blocks_plain(blocks), stats


def extract_pptx_text(path: Path) -> tuple[str, int]:
    _, plain, stats = parse_pptx(path)
    return plain, stats["slide_count"]


# ---------------------------------------------------------------------------
# HTML (visible text → markdown; stdlib html.parser)
# ---------------------------------------------------------------------------


class _HtmlToBlocks(HTMLParser):
    _SKIP_TAGS = {"script", "style", "head", "noscript", "template"}
    _HEADING_LEVELS = {f"h{n}": n for n in range(1, 7)}
    _FLUSH_TAGS = {"p", "div", "section", "article", "blockquote", "pre",
                   "header", "footer", "main", "aside", "figure", "figcaption"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple] = []
        self._buffer: list[str] = []
        self._pending: tuple | None = None  # ("heading", level) | ("list",)
        self._skip_depth = 0
        self._table_rows: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in self._HEADING_LEVELS:
            self._flush()
            self._pending = ("heading", self._HEADING_LEVELS[tag])
        elif tag == "li":
            self._flush()
            self._pending = ("list",)
        elif tag in self._FLUSH_TAGS:
            self._flush()
        elif tag == "br":
            self._buffer.append(" ")
        elif tag == "table":
            self._flush()
            self._table_rows = []
        elif tag == "tr" and self._table_rows is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(_clean_inline("".join(self._cell)))
            self._cell = None
        elif tag == "tr" and self._table_rows is not None and self._row is not None:
            self._table_rows.append(self._row)
            self._row = None
        elif tag == "table" and self._table_rows is not None:
            if any(any(cell for cell in row) for row in self._table_rows):
                self.blocks.append(("table", self._table_rows))
            self._table_rows = None
        elif tag in self._HEADING_LEVELS or tag in self._FLUSH_TAGS or tag == "li":
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._cell is not None:
            self._cell.append(data)
        else:
            self._buffer.append(data)

    def _flush(self) -> None:
        text = _clean_inline("".join(self._buffer))
        self._buffer = []
        pending, self._pending = self._pending, None
        if not text:
            return
        if pending and pending[0] == "heading":
            self.blocks.append(("heading", pending[1], text))
        elif pending and pending[0] == "list":
            self.blocks.append(("list", text))
        else:
            self.blocks.append(("para", text))

    def close(self) -> None:  # noqa: D102 - flush trailing text on close
        super().close()
        self._flush()


def _html_blocks(path: Path) -> list[tuple]:
    parser = _HtmlToBlocks()
    parser.feed(read_text_with_fallback(path))
    parser.close()
    return parser.blocks


def extract_html_text(path: Path) -> str:
    return _render_blocks_plain(_html_blocks(path))


# ---------------------------------------------------------------------------
# JSON / YAML (hierarchy → nested markdown; object arrays → tables)
# ---------------------------------------------------------------------------


def _is_scalar(value: object) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _is_table_like(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) > 1
        and all(isinstance(item, dict) and item for item in value)
        and all(all(_is_scalar(cell) for cell in item.values()) for item in value)
    )


def _data_table_rows(items: list[dict]) -> list[list[str]]:
    headers: list[str] = []
    for item in items:
        for key in item:
            if key not in headers:
                headers.append(key)
    rows = [headers]
    rows.extend([("" if item.get(key) is None else str(item.get(key, ""))) for key in headers] for item in items)
    return rows


def _render_data(value: object, depth: int = 0) -> list[str]:
    indent = "  " * depth
    lines: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if _is_scalar(item):
                rendered = "" if item is None else str(item)
                lines.append(f"{indent}- **{key}:** {rendered}".rstrip())
            elif _is_table_like(item):
                lines.append(f"{indent}- **{key}:**")
                lines.append("")
                lines.append(rows_to_markdown(_data_table_rows(item)))
                lines.append("")
            else:
                lines.append(f"{indent}- **{key}:**")
                lines.extend(_render_data(item, depth + 1))
    elif isinstance(value, list):
        if _is_table_like(value):
            lines.append(rows_to_markdown(_data_table_rows(value)))
        else:
            for item in value:
                if _is_scalar(item):
                    rendered = "" if item is None else str(item)
                    lines.append(f"{indent}- {rendered}".rstrip())
                else:
                    lines.append(f"{indent}-")
                    lines.extend(_render_data(item, depth + 1))
    else:
        rendered = "" if value is None else str(value)
        if rendered:
            lines.append(f"{indent}{rendered}")
    return lines


def render_data_markdown(value: object) -> str:
    return normalize_markdown_text("\n".join(_render_data(value))).strip()


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------


class DocxParserAdapter(ParserAdapter):
    name = "docx-structured"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if source.path.suffix.lower() != ".docx":
            return []
        blocks, stats = _docx_blocks(source.path)
        markdown = _render_blocks_markdown(blocks)
        if not markdown.strip():
            return []
        ir_els, sha = _blocks_to_ir_elements(blocks, "docx")
        return [
            ParseCandidate(
                parser_name=self.name,
                content=markdown,
                format_name=config.output_format,
                metadata={"media_type": source.media_type, **stats, "ir_elements": ir_els, "ir_content_sha256": sha},
                source_path=source.path,
            )
        ]


class PptxParserAdapter(ParserAdapter):
    name = "pptx-structured"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if source.path.suffix.lower() != ".pptx":
            return []
        markdown, _, stats = parse_pptx(source.path)
        if not markdown.strip():
            return []
        return [
            ParseCandidate(
                parser_name=self.name,
                content=markdown,
                format_name=config.output_format,
                metadata={"media_type": source.media_type, "page_count": stats["slide_count"], **stats},
                source_path=source.path,
            )
        ]


class CsvParserAdapter(ParserAdapter):
    name = "csv-structured"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if source.path.suffix.lower() != ".csv" and source.media_type != "text/csv":
            return []
        text = read_text_with_fallback(source.path)
        if not text.strip():
            return []
        try:
            dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        rows = [row for row in csv.reader(io.StringIO(text), dialect) if any(cell.strip() for cell in row)]
        markdown = rows_to_markdown(rows)
        if not markdown:
            return []
        return [
            ParseCandidate(
                parser_name=self.name,
                content=markdown,
                format_name=config.output_format,
                metadata={
                    "media_type": source.media_type,
                    "row_count": len(rows),
                    "column_count": max(len(row) for row in rows),
                    "delimiter": dialect.delimiter,
                },
                source_path=source.path,
            )
        ]


class HtmlParserAdapter(ParserAdapter):
    name = "html-structured"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if source.path.suffix.lower() not in (".html", ".htm") and source.media_type != "text/html":
            return []
        blocks = _html_blocks(source.path)
        markdown = _render_blocks_markdown(blocks)
        if not markdown.strip():
            return []
        table_count = sum(1 for block in blocks if block[0] == "table")
        heading_count = sum(1 for block in blocks if block[0] == "heading")
        return [
            ParseCandidate(
                parser_name=self.name,
                content=markdown,
                format_name=config.output_format,
                metadata={
                    "media_type": source.media_type,
                    "table_count": table_count,
                    "heading_count": heading_count,
                },
                source_path=source.path,
            )
        ]


class DataParserAdapter(ParserAdapter):
    """Structured rendering for JSON/YAML; invalid documents fall back to raw text."""

    name = "data-structured"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        suffix = source.path.suffix.lower()
        if suffix == ".json" or source.media_type == "application/json":
            data_format = "json"
        elif suffix in (".yaml", ".yml"):
            if yaml is None:
                return []
            data_format = "yaml"
        else:
            return []
        text = read_text_with_fallback(source.path)
        try:
            value = json.loads(text) if data_format == "json" else yaml.safe_load(text)
        except Exception:  # noqa: BLE001 - malformed documents use the raw-text fallback
            return []
        markdown = render_data_markdown(value)
        if not markdown.strip():
            return []
        return [
            ParseCandidate(
                parser_name=self.name,
                content=markdown,
                format_name=config.output_format,
                metadata={
                    "media_type": source.media_type,
                    "data_format": data_format,
                    "top_level_type": type(value).__name__,
                },
                source_path=source.path,
            )
        ]


# ---------------------------------------------------------------------------
# XLSX (xl/worksheets/sheetN.xml — SpreadsheetML)
# ---------------------------------------------------------------------------

_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


def _excel_column_index(ref: str) -> int | None:
    match = _CELL_REF_RE.match(ref or "")
    if match is None:
        return None
    index = 0
    for ch in match.group(1):
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return index - 1


def _xlsx_shared_strings(archive: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
    return [
        _clean_inline("".join(t.text or "" for t in si.iter(f"{_S}t")))
        for si in root.findall(f"{_S}si")
    ]


def _xlsx_cell_value(cell: ElementTree.Element, shared: list[str]) -> str:
    cell_type = cell.get("t", "n")
    if cell_type == "inlineStr":
        return _clean_inline("".join(t.text or "" for t in cell.iter(f"{_S}t")))
    value = cell.findtext(f"{_S}v") or ""
    if cell_type == "s":
        try:
            return shared[int(value)]
        except (ValueError, IndexError):
            return ""
    if cell_type == "b":
        return "TRUE" if value == "1" else "FALSE"
    return _clean_inline(value)


def _excel_cell_coord(ref: str) -> tuple[int, int] | None:
    match = _CELL_REF_RE.match((ref or "").strip().upper())
    if match is None:
        return None
    col = 0
    for ch in match.group(1):
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return int(match.group(2)) - 1, col - 1


def _xlsx_sheet_2d(
    root: ElementTree.Element,
    shared: list[str],
    table_id: str,
) -> tuple[list[list[str]], dict | None]:
    from parsing_agent.hwp_parser import build_2d_table_from_anchored_cells

    merges: dict[tuple[int, int], tuple[int, int]] = {}
    covered: set[tuple[int, int]] = set()
    for mc in root.iter(f"{_S}mergeCell"):
        ref = mc.get("ref") or ""
        if ":" not in ref:
            continue
        a_str, b_str = ref.split(":", 1)
        ca, cb = _excel_cell_coord(a_str), _excel_cell_coord(b_str)
        if ca is None or cb is None:
            continue
        r0, c0 = min(ca[0], cb[0]), min(ca[1], cb[1])
        r1, c1 = max(ca[0], cb[0]), max(ca[1], cb[1])
        merges[(r0, c0)] = (r1 - r0 + 1, c1 - c0 + 1)
        for rr in range(r0, r1 + 1):
            for cc in range(c0, c1 + 1):
                if (rr, cc) != (r0, c0):
                    covered.add((rr, cc))

    if not merges:
        rows = _xlsx_sheet_rows(root, shared)
        return rows, None

    cell_values: dict[tuple[int, int], str] = {}
    max_r = 0
    max_c = 0
    for row_idx_fallback, row in enumerate(root.iter(f"{_S}row")):
        r_num = int(row.get("r") or (row_idx_fallback + 1)) - 1
        c_next = 0
        for cell in row.findall(f"{_S}c"):
            coord = _excel_cell_coord(cell.get("r") or "")
            r_cur, c_cur = coord if coord is not None else (r_num, c_next)
            val = _xlsx_cell_value(cell, shared)
            if val or (r_cur, c_cur) in merges:
                cell_values[(r_cur, c_cur)] = val
                rs, cs = merges.get((r_cur, c_cur), (1, 1))
                max_r = max(max_r, r_cur + rs)
                max_c = max(max_c, c_cur + cs)
            c_next = c_cur + 1

    if max_r == 0 or max_c == 0:
        return [], None

    # Trim leading completely empty rows
    non_empty_rows = [
        r for r in range(max_r)
        if any(cell_values.get((r, c), "") for c in range(max_c)) or any(mr == r for mr, _ in merges)
    ]
    r_offset = min(non_empty_rows) if non_empty_rows else 0
    anchored: list[tuple[int, int, int, int, str]] = []
    for r in range(r_offset, max_r):
        for c in range(max_c):
            if (r, c) in covered:
                continue
            rs, cs = merges.get((r, c), (1, 1))
            anchored.append((r - r_offset, c, rs, cs, cell_values.get((r, c), "")))

    built = build_2d_table_from_anchored_cells(anchored, table_id=table_id, provenance="xlsx_native")
    if built is not None:
        return built[0], built[1]
    return _xlsx_sheet_rows(root, shared), None


def _xlsx_sheet_rows(root: ElementTree.Element, shared: list[str]) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in root.iter(f"{_S}row"):
        cells: list[str] = []
        next_index = 0
        for cell in row.findall(f"{_S}c"):
            index = _excel_column_index(cell.get("r", ""))
            if index is None:
                index = next_index
            while len(cells) < index:
                cells.append("")
            cells.append(_xlsx_cell_value(cell, shared))
            next_index = index + 1
        if any(cell for cell in cells):
            rows.append(cells)
    return rows


def _xlsx_blocks(path: Path) -> tuple[list[tuple], dict[str, int]]:
    blocks: list[tuple] = []
    stats = {"sheet_count": 0, "table_count": 0}
    with zipfile.ZipFile(path) as archive:
        shared = _xlsx_shared_strings(archive)
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        rels_root = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        rel_ns = "{http://schemas.openxmlformats.org/package/2006/relationships}"
        targets = {rel.get("Id"): rel.get("Target", "") for rel in rels_root.iter(f"{rel_ns}Relationship")}
        for sheet in workbook.iter(f"{_S}sheet"):
            target = targets.get(sheet.get(f"{_R_NS}id"), "")
            if not target:
                continue
            member = target if target.startswith("xl/") else f"xl/{target.lstrip('/')}"
            if member not in archive.namelist():
                continue
            sheet_xml = ElementTree.fromstring(archive.read(member))
            stats["sheet_count"] += 1
            rows, ir_tbl = _xlsx_sheet_2d(sheet_xml, shared, f"xlsx-s{stats['sheet_count']}")
            blocks.append(("heading", 2, sheet.get("name") or f"Sheet{stats['sheet_count']}"))
            if rows:
                blocks.append(("table", rows, ir_tbl) if ir_tbl is not None else ("table", rows))
                stats["table_count"] += 1
    return blocks, stats


def parse_xlsx(path: Path) -> tuple[str, str, dict[str, int]]:
    blocks, stats = _xlsx_blocks(path)
    return _render_blocks_markdown(blocks), _render_blocks_plain(blocks), stats


def extract_xlsx_text(path: Path) -> str:
    return parse_xlsx(path)[1]


# ---------------------------------------------------------------------------
# ODT (content.xml — OpenDocument Text)
# ---------------------------------------------------------------------------


def _odt_text(element: ElementTree.Element) -> str:
    return _clean_inline("".join(element.itertext()))


def _odt_table_rows(table: ElementTree.Element) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in table.findall(f"{_ODF_TABLE}table-row"):
        cells: list[str] = []
        for cell in row.findall(f"{_ODF_TABLE}table-cell"):
            repeat = int(cell.get(f"{_ODF_TABLE}number-columns-repeated", "1") or "1")
            cells.extend([_odt_text(cell)] * min(repeat, 64))
        rows.append(cells)
    return rows


def _odt_blocks(path: Path) -> tuple[list[tuple], dict[str, int]]:
    office = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
    with zipfile.ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("content.xml"))
    body = root.find(f"{office}body/{office}text")
    blocks: list[tuple] = []
    stats = {"paragraph_count": 0, "heading_count": 0, "table_count": 0}
    if body is None:
        return blocks, stats
    for child in body:
        if child.tag == f"{_ODF_TEXT}h":
            text = _odt_text(child)
            if text:
                level = int(child.get(f"{_ODF_TEXT}outline-level", "1") or "1")
                blocks.append(("heading", min(level, 6), text))
                stats["heading_count"] += 1
        elif child.tag == f"{_ODF_TEXT}p":
            text = _odt_text(child)
            if text:
                blocks.append(("para", text))
                stats["paragraph_count"] += 1
        elif child.tag == f"{_ODF_TEXT}list":
            for item in child.iter(f"{_ODF_TEXT}list-item"):
                text = _odt_text(item)
                if text:
                    blocks.append(("list", text))
                    stats["paragraph_count"] += 1
        elif child.tag == f"{_ODF_TABLE}table":
            rows = _odt_table_rows(child)
            if rows:
                blocks.append(("table", rows))
                stats["table_count"] += 1
    return blocks, stats


def parse_odt(path: Path) -> tuple[str, str, dict[str, int]]:
    blocks, stats = _odt_blocks(path)
    return _render_blocks_markdown(blocks), _render_blocks_plain(blocks), stats


def extract_odt_text(path: Path) -> str:
    return parse_odt(path)[1]


# ---------------------------------------------------------------------------
# XML (범용 — 계층은 리스트로, 동질 반복 요소는 표로)
# ---------------------------------------------------------------------------


def _xml_local_name(tag: str) -> str:
    return tag.split("}")[-1] if "}" in tag else tag


def _xml_is_flat(element: ElementTree.Element) -> bool:
    return len(element) == 0


def _xml_flat_children_table(children: list[ElementTree.Element]) -> list[list[str]] | None:
    """같은 태그의 평평한 형제가 2개 이상이면 attribute+text를 표로 편다."""
    if len(children) < 2 or not all(_xml_is_flat(child) for child in children):
        return None
    if len({_xml_local_name(child.tag) for child in children}) != 1:
        return None
    headers: list[str] = []
    for child in children:
        for key in child.attrib:
            name = _xml_local_name(key)
            if name not in headers:
                headers.append(name)
    has_text = any(_clean_inline(child.text or "") for child in children)
    columns = headers + (["text"] if has_text else [])
    if not columns:
        return None
    rows = [columns]
    for child in children:
        attrs = {_xml_local_name(k): v for k, v in child.attrib.items()}
        row = [attrs.get(name, "") for name in headers]
        if has_text:
            row.append(_clean_inline(child.text or ""))
        rows.append(row)
    return rows


def _render_xml_element(element: ElementTree.Element, depth: int = 0) -> list[str]:
    indent = "  " * depth
    name = _xml_local_name(element.tag)
    attrs = " ".join(f'{_xml_local_name(k)}="{v}"' for k, v in element.attrib.items())
    text = _clean_inline(element.text or "")
    label = f"{name} ({attrs})" if attrs else name
    lines = [f"{indent}- **{label}:** {text}".rstrip()]

    children = list(element)
    index = 0
    while index < len(children):
        child = children[index]
        # 같은 태그의 연속 형제 묶음을 찾아 표 후보로 검사한다.
        group = [child]
        while (
            index + len(group) < len(children)
            and children[index + len(group)].tag == child.tag
        ):
            group.append(children[index + len(group)])
        table_rows = _xml_flat_children_table(group)
        if table_rows is not None:
            lines.append("")
            lines.append(rows_to_markdown(table_rows))
            lines.append("")
        else:
            for member in group:
                lines.extend(_render_xml_element(member, depth + 1))
        index += len(group)
    return lines


def render_xml_markdown(root: ElementTree.Element) -> str:
    return normalize_markdown_text("\n".join(_render_xml_element(root))).strip()


# ---------------------------------------------------------------------------
# 추가 어댑터 (xlsx / odt / xml)
# ---------------------------------------------------------------------------


class XlsxParserAdapter(ParserAdapter):
    name = "xlsx-structured"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if source.path.suffix.lower() != ".xlsx":
            return []
        blocks, stats = _xlsx_blocks(source.path)
        markdown = _render_blocks_markdown(blocks)
        if not markdown.strip():
            return []
        ir_els, sha = _blocks_to_ir_elements(blocks, "xlsx")
        return [
            ParseCandidate(
                parser_name=self.name,
                content=markdown,
                format_name=config.output_format,
                metadata={"media_type": source.media_type, **stats, "ir_elements": ir_els, "ir_content_sha256": sha},
                source_path=source.path,
            )
        ]


class OdtParserAdapter(ParserAdapter):
    name = "odt-structured"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if source.path.suffix.lower() != ".odt":
            return []
        blocks, stats = _odt_blocks(source.path)
        markdown = _render_blocks_markdown(blocks)
        if not markdown.strip():
            return []
        ir_els, sha = _blocks_to_ir_elements(blocks, "odt")
        return [
            ParseCandidate(
                parser_name=self.name,
                content=markdown,
                format_name=config.output_format,
                metadata={"media_type": source.media_type, **stats, "ir_elements": ir_els, "ir_content_sha256": sha},
                source_path=source.path,
            )
        ]


class XmlParserAdapter(ParserAdapter):
    """범용 XML의 구조 보존 렌더. 파싱 실패 시 raw-text 폴백에 맡긴다."""

    name = "xml-structured"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if source.path.suffix.lower() != ".xml":
            return []
        text = read_text_with_fallback(source.path)
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError:
            return []
        markdown = render_xml_markdown(root)
        if not markdown.strip():
            return []
        return [
            ParseCandidate(
                parser_name=self.name,
                content=markdown,
                format_name=config.output_format,
                metadata={"media_type": source.media_type, "root_tag": _xml_local_name(root.tag)},
                source_path=source.path,
            )
        ]


# ---------------------------------------------------------------------------
# 데이터 포맷의 평가 기준 텍스트 (ingestion용)
#
# 원시 직렬화(JSON/XML)는 키·태그명이 레코드 수만큼 반복되므로, 표로 접는
# 정상 파싱이 커버리지/유사도에서 감점된다 (실측: 1,300+ 레코드에서 sim 0.001).
# 평가 기준은 "값 시퀀스"다 — 키/태그는 구조, 값이 콘텐츠다.
# ---------------------------------------------------------------------------


def _data_content_lines(value: object) -> list[str]:
    if isinstance(value, dict):
        lines: list[str] = []
        for item in value.values():
            lines.extend(_data_content_lines(item))
        return lines
    if isinstance(value, list):
        lines = []
        for item in value:
            lines.extend(_data_content_lines(item))
        return lines
    if value is None:
        return []
    rendered = _clean_inline(str(value))
    return [rendered] if rendered else []


def extract_data_text(path: Path) -> str:
    """JSON/YAML의 값 중심 평문 덤프. 파싱 실패 시 원문 텍스트로 폴백."""
    text = read_text_with_fallback(path)
    suffix = path.suffix.lower()
    try:
        if suffix == ".json":
            value = json.loads(text)
        elif yaml is not None:
            value = yaml.safe_load(text)
        else:
            return text
    except Exception:  # noqa: BLE001 - 깨진 문서는 raw 텍스트가 평가 기준
        return text
    return normalize_markdown_text("\n".join(_data_content_lines(value))).strip() or text


def extract_xml_text(path: Path) -> str:
    """XML의 값 중심 평문 덤프(속성값+요소 텍스트). 파싱 실패 시 원문 폴백."""
    text = read_text_with_fallback(path)
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return text
    lines: list[str] = []
    for element in root.iter():
        parts = [_clean_inline(v) for v in element.attrib.values() if _clean_inline(v)]
        element_text = _clean_inline(element.text or "")
        if element_text:
            parts.append(element_text)
        if parts:
            lines.append(" ".join(parts))
    return normalize_markdown_text("\n".join(lines)).strip() or text
