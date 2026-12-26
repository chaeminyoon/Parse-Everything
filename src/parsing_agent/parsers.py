from __future__ import annotations

from collections import Counter, defaultdict
import base64
import html
import hashlib
import json
import mimetypes
from pathlib import Path
import re
import statistics
from tempfile import TemporaryDirectory
from typing import Iterable
import urllib.error
import urllib.request

import fitz
from pypdf import PdfReader

try:
    import opendataloader_pdf
except ImportError:  # pragma: no cover - optional dependency guard
    opendataloader_pdf = None

from parsing_agent.table_relations import physical_cells, project
from parsing_agent.pdf_ocr import corrected_blocks, corrected_table
from parsing_agent.period_columns import (
    matching_grid,
    period_header,
    resolve_periods,
    section_paths,
)
from parsing_agent.borderless_tables import detect_borderless_tables, has_ruled_table_drawings
from parsing_agent.config import WorkflowConfig
from parsing_agent.filetype import TEXT_SUFFIXES, is_pdf_source as _is_pdf_source, is_text_like_source
from parsing_agent.docling_parser import DoclingPdfParserAdapter
from parsing_agent.format_parsers import (
    CsvParserAdapter,
    DataParserAdapter,
    DocxParserAdapter,
    HtmlParserAdapter,
    OdtParserAdapter,
    PptxParserAdapter,
    XlsxParserAdapter,
    XmlParserAdapter,
)
from parsing_agent.hwp_parser import HwpParserAdapter
from parsing_agent.contact_structure import restore_links
from parsing_agent.interfaces import ParserAdapter
from parsing_agent.models import DocumentSource, ParseCandidate
from parsing_agent.page_layout import gutters, margin_notes, order_bands
from parsing_agent.pdf_context import _FITZ_LOCK, cached_pdf_context, get_pdf_context
from parsing_agent.textutil import (
    clean_table_cell as _clean_cell,
    read_text_with_fallback as _read_text_with_fallback,
    rows_to_markdown as _rows_to_markdown,
)

_WORD_RE = re.compile(r"\w+")
_MARKDOWN_IMAGE_RE = re.compile(r"!\[[^\]]*\]\((?P<target><[^>]+>|[^)]+)\)")
_TABLE_LABEL_LINE_RE = re.compile(
    r"^\s*(?:table|\uD45C)\s*(?:<\s*)?\d+(?:\.\d+)*(?:-\d+)?(?:\s*>)?",
    re.IGNORECASE,
)
_TABLE_LABEL_CAPTURE_RE = re.compile(
    r"^\s*((?:table|\uD45C)\s*(?:<\s*)?(\d+(?:\.\d+)*(?:-\d+)?)(?:\s*>)?)",
    re.IGNORECASE,
)
_PAGE_MARKER_RE = re.compile(r"^<!-- page (\d+) -->$")


def _extract_pdf_page_texts(source: DocumentSource) -> list[str]:
    if not _is_pdf_source(source):
        return []
    try:
        return list(get_pdf_context(source.path).page_texts)
    except Exception:
        reader = PdfReader(str(source.path))
        return [(page.extract_text() or "").strip() for page in reader.pages]


def _clean_html_cell(value: object) -> str:
    if value is None:
        return ""
    return html.escape(" ".join(str(value).replace("\n", " ").split()), quote=False)


def _compact_text(text: str) -> str:
    return "".join(str(text).split())


def _token_coverage(source_text: str, candidate_text: str) -> float:
    source_tokens = Counter(_WORD_RE.findall(source_text.lower()))
    if not source_tokens:
        return 1.0 if not candidate_text.strip() else 0.0
    candidate_tokens = Counter(_WORD_RE.findall(candidate_text.lower()))
    matched_tokens = sum(min(count, candidate_tokens[token]) for token, count in source_tokens.items())
    return matched_tokens / sum(source_tokens.values())


def _extract_page_words(page: fitz.Page) -> list[tuple[fitz.Rect, str, int, int, float, float]]:
    try:
        raw_words = page.get_text("words")
    except Exception:
        return []

    words: list[tuple[fitz.Rect, str, int, int, float, float]] = []
    for raw_word in raw_words:
        if len(raw_word) < 5:
            continue
        text = str(raw_word[4]).strip()
        if not text:
            continue
        try:
            rect = fitz.Rect(raw_word[:4])
        except Exception:
            continue
        if rect.is_empty:
            continue
        line_no = int(raw_word[6]) if len(raw_word) > 6 else 0
        word_no = int(raw_word[7]) if len(raw_word) > 7 else 0
        words.append((rect, text, line_no, word_no, rect.y0, rect.x0))
    return words


def _rebuild_block_text_from_words(
    page_words: list[tuple[fitz.Rect, str, int, int, float, float]],
    rect: fitz.Rect,
    raw_block_text: str,
) -> str:
    if not page_words:
        return raw_block_text

    r_y0, r_y1, r_x0, r_x1 = rect.y0, rect.y1, rect.x0, rect.x1
    selected_words = [
        (text, line_no, word_no, y0, x0)
        for word_rect, text, line_no, word_no, y0, x0 in page_words
        if word_rect.y1 >= r_y0
        and word_rect.y0 <= r_y1
        and word_rect.x1 >= r_x0
        and word_rect.x0 <= r_x1
        and _rect_overlap_ratio(word_rect, rect) >= 0.8
    ]
    if not selected_words:
        return raw_block_text

    selected_words.sort(key=lambda item: (item[1], item[3], item[4], item[2]))
    lines: list[list[str]] = []
    current_line_key: tuple[int, float] | None = None
    current_line: list[str] = []
    for text, line_no, _word_no, y0, _x0 in selected_words:
        line_key = (line_no, round(y0, 1))
        if current_line_key is None or line_key == current_line_key:
            current_line.append(text)
            current_line_key = line_key
            continue
        lines.append(current_line)
        current_line = [text]
        current_line_key = line_key
    if current_line:
        lines.append(current_line)

    rebuilt_text = "\n".join(" ".join(line) for line in lines if line)
    if not rebuilt_text:
        return raw_block_text
    if len(_compact_text(rebuilt_text)) < len(_compact_text(raw_block_text)) * 0.8:
        return raw_block_text
    return rebuilt_text


def _clean_target_path(target: str) -> str:
    cleaned = target.strip()
    if cleaned.startswith("<") and cleaned.endswith(">"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def _resolve_relative_asset_path(target: str, markdown_path: Path) -> Path | None:
    cleaned = _clean_target_path(target)
    if not cleaned or "://" in cleaned or cleaned.startswith("data:"):
        return None
    asset_path = (markdown_path.parent / cleaned).resolve()
    if not asset_path.exists():
        return None
    return asset_path


def _image_file_to_data_url(image_path: Path) -> str | None:
    mime_type, _ = mimetypes.guess_type(image_path.name)
    if mime_type is None or not mime_type.startswith("image/"):
        return None
    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _extract_markdown_image_data_urls(markdown_text: str, markdown_path: Path) -> dict[str, str]:
    embedded_images: dict[str, str] = {}
    for match in _MARKDOWN_IMAGE_RE.finditer(markdown_text):
        cleaned_target = _clean_target_path(match.group("target"))
        if cleaned_target in embedded_images:
            continue
        asset_path = _resolve_relative_asset_path(cleaned_target, markdown_path)
        if asset_path is None:
            continue
        data_url = _image_file_to_data_url(asset_path)
        if data_url is None:
            continue
        embedded_images[cleaned_target] = data_url
    return embedded_images


def _split_markdown_table_cells(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_markdown_table_separator(line: str) -> bool:
    cells = _split_markdown_table_cells(line)
    if not cells:
        return False
    return all(cell and set(cell) <= {":", "-"} for cell in cells)


def _is_markdown_table_row(line: str) -> bool:
    stripped = line.strip()
    return stripped.count("|") >= 2 and (stripped.startswith("|") or stripped.endswith("|"))


def _extract_table_label_parts(line: str) -> tuple[str, str] | None:
    match = _TABLE_LABEL_CAPTURE_RE.match(line.strip())
    if match is None:
        return None
    return match.group(1).strip(), match.group(2).strip()


def _extract_page_label_candidates(page: fitz.Page) -> list[tuple[fitz.Rect, str, str]]:
    candidates: list[tuple[fitz.Rect, str, str]] = []
    try:
        blocks = page.get_text("blocks")
    except Exception:
        return candidates
    for block in blocks:
        rect = fitz.Rect(block[:4])
        block_text = str(block[4] or "").strip()
        block_type = block[6] if len(block) > 6 else 0
        if block_type != 0 or not block_text:
            continue
        for line in block_text.splitlines():
            label_parts = _extract_table_label_parts(line.strip())
            if label_parts is None:
                continue
            candidates.append((rect, label_parts[0], label_parts[1]))
    return candidates


def _resolve_table_label_for_rect(
    table_rect: fitz.Rect,
    label_candidates: list[tuple[fitz.Rect, str, str]],
) -> tuple[str, str] | None:
    best_match: tuple[float, tuple[str, str]] | None = None
    for candidate_rect, label_text, label_number in label_candidates:
        if candidate_rect.y1 > table_rect.y0 + 40:
            continue
        vertical_gap = table_rect.y0 - candidate_rect.y1
        if vertical_gap < 0 or vertical_gap > 180:
            continue
        horizontal_overlap = max(0.0, min(table_rect.x1, candidate_rect.x1) - max(table_rect.x0, candidate_rect.x0))
        if horizontal_overlap <= 0:
            continue
        score = vertical_gap - min(horizontal_overlap, 200.0) / 1000.0
        if best_match is None or score < best_match[0]:
            best_match = (score, (label_text, label_number))
    return None if best_match is None else best_match[1]


def _extract_markdown_table_grounding(markdown_text: str, page_count: int | None) -> dict[str, object]:
    lines = markdown_text.splitlines()
    current_page = 1 if page_count else None
    page_table_counts: dict[int, int] = {}
    table_regions: list[dict[str, object]] = []
    table_label_pages: dict[str, int] = {}
    table_label_positions: dict[str, dict[str, int]] = {}
    global_index = 0
    pending_label: tuple[str, str] | None = None
    index = 0
    while index < len(lines):
        raw_line = lines[index]
        stripped = raw_line.strip()
        page_match = _PAGE_MARKER_RE.match(stripped)
        if page_match is not None:
            current_page = int(page_match.group(1))
            pending_label = None
            index += 1
            continue
        label_parts = _extract_table_label_parts(stripped)
        if label_parts is not None:
            pending_label = label_parts
            index += 1
            continue
        if index + 1 < len(lines) and _is_markdown_table_row(stripped) and _is_markdown_table_separator(lines[index + 1]):
            table_lines = [lines[index]]
            row_count = 1
            col_count = len(_split_markdown_table_cells(lines[index]))
            cursor = index + 2
            while cursor < len(lines) and _is_markdown_table_row(lines[cursor].strip()):
                table_lines.append(lines[cursor])
                row_count += 1
                cursor += 1
            page_number = current_page if current_page is not None else 1
            page_table_counts[page_number] = page_table_counts.get(page_number, 0) + 1
            region_index = page_table_counts[page_number]
            global_index += 1
            label_text = pending_label[0] if pending_label is not None else None
            label_number = pending_label[1] if pending_label is not None else None
            table_region: dict[str, object] = {
                "table_id": f"p{page_number}-t{region_index}",
                "page": page_number,
                "row_count": row_count,
                "col_count": col_count,
                "extraction_mode": "markdown",
            }
            if label_text is not None:
                table_region["label"] = label_text
                table_label_pages.setdefault(label_text, page_number)
                table_label_positions.setdefault(
                    label_text,
                    {"page": page_number, "region_index": region_index, "global_index": global_index},
                )
            if label_number is not None:
                table_label_pages.setdefault(label_number, page_number)
                table_label_positions.setdefault(
                    label_number,
                    {"page": page_number, "region_index": region_index, "global_index": global_index},
                )
            table_regions.append(table_region)
            pending_label = None
            index = cursor
            continue
        if stripped:
            pending_label = None
        index += 1
    return {
        "table_regions": table_regions,
        "table_label_pages": table_label_pages,
        "table_label_positions": table_label_positions,
        "table_format": "markdown",
    }


def _extract_pdf_table_grounding_metadata(source: DocumentSource) -> dict[str, object]:
    if not _is_pdf_source(source):
        return {
            "table_regions": [],
            "table_label_pages": {},
            "table_label_positions": {},
        }
    table_regions: list[dict[str, object]] = []
    table_label_pages: dict[str, int] = {}
    table_label_positions: dict[str, dict[str, int]] = {}
    global_index = 0
    try:
        ctx = get_pdf_context(source.path)
        for tbl in ctx.get_ruled_tables():
            global_index += 1
            table_region: dict[str, object] = {
                "table_id": f"p{tbl.page_number}-t{tbl.region_index}",
                "page": tbl.page_number,
                "bbox": list(tbl.bbox),
                "row_count": tbl.row_count,
                "col_count": tbl.col_count,
                "extraction_mode": "grounding",
                "has_spanning_cells": tbl.has_spanning_cells,
            }
            if tbl.label_text is not None:
                table_region["label"] = tbl.label_text
                table_label_pages.setdefault(tbl.label_text, tbl.page_number)
                position_payload = {
                    "page": tbl.page_number,
                    "region_index": tbl.region_index,
                    "global_index": global_index,
                }
                table_label_positions.setdefault(tbl.label_text, position_payload)
                if tbl.label_number is not None:
                    table_label_pages.setdefault(tbl.label_number, tbl.page_number)
                    table_label_positions.setdefault(tbl.label_number, position_payload)
            table_regions.append(table_region)
    except Exception:
        return {
            "table_regions": [],
            "table_label_pages": {},
            "table_label_positions": {},
        }
    return {
        "table_regions": table_regions,
        "table_label_pages": table_label_pages,
        "table_label_positions": table_label_positions,
    }


def _merge_table_grounding_metadata(
    primary: dict[str, object],
    secondary: dict[str, object],
) -> dict[str, object]:
    merged_regions = list(primary.get("table_regions", []))
    if not merged_regions:
        merged_regions = list(secondary.get("table_regions", []))
    merged_label_pages = dict(secondary.get("table_label_pages", {}))
    merged_label_pages.update(primary.get("table_label_pages", {}))
    merged_label_positions = dict(secondary.get("table_label_positions", {}))
    merged_label_positions.update(primary.get("table_label_positions", {}))
    merged: dict[str, object] = {
        "table_regions": merged_regions,
        "table_label_pages": merged_label_pages,
        "table_label_positions": merged_label_positions,
    }
    if "table_format" in primary:
        merged["table_format"] = primary["table_format"]
    elif "table_format" in secondary:
        merged["table_format"] = secondary["table_format"]
    return merged


def _normalized_cell_key(cell: object) -> tuple[float, float, float, float] | None:
    if cell is None:
        return None
    try:
        rect = fitz.Rect(cell)
    except Exception:
        return None
    if rect.is_empty:
        return None
    return (round(rect.x0, 2), round(rect.y0, 2), round(rect.x1, 2), round(rect.y1, 2))


def _cell_span_map(cells: list[object], row_count: int, col_count: int) -> dict[tuple[int, int], tuple[int, int] | None]:
    if row_count <= 0 or col_count <= 0 or len(cells) != row_count * col_count:
        return {}

    coords_by_key: dict[tuple[float, float, float, float], list[tuple[int, int]]] = defaultdict(list)
    for row_index in range(row_count):
        base = row_index * col_count
        for col_index in range(col_count):
            key = _normalized_cell_key(cells[base + col_index])
            if key is not None:
                coords_by_key[key].append((row_index, col_index))

    spans: dict[tuple[int, int], tuple[int, int] | None] = {}
    for coordinates in coords_by_key.values():
        min_row = min(r for r, _ in coordinates)
        max_row = max(r for r, _ in coordinates)
        min_col = min(c for _, c in coordinates)
        max_col = max(c for _, c in coordinates)
        for coord in coordinates:
            spans[coord] = None
        spans[(min_row, min_col)] = (max_row - min_row + 1, max_col - min_col + 1)
    return spans


def _has_spanning_cells(cells: list[object], row_count: int, col_count: int) -> bool:
    spans = _cell_span_map(cells, row_count, col_count)
    return any(span not in {None, (1, 1)} for span in spans.values())


def _is_simple_table_candidate(
    rows: list[list[object]],
    *,
    cells: list[object],
    row_count: int,
    col_count: int,
    is_continuation: bool,
) -> bool:
    if not rows or row_count <= 0 or col_count <= 0:
        return False
    if is_continuation:
        return False
    if any(len(row) != col_count for row in rows):
        return False
    if _has_spanning_cells(cells, row_count, col_count):
        return False
    if col_count > 2 and any(not _clean_cell(cell) for cell in rows[0]):
        return False
    return True


def _rows_to_html(
    rows: list[list[object]],
    *,
    cells: list[object] | None = None,
    row_count: int | None = None,
    col_count: int | None = None,
    table_attributes: str = "",
) -> str:
    if not rows or not any(any(_clean_html_cell(cell) for cell in row) for row in rows):
        return ""

    resolved_row_count = row_count or len(rows)
    resolved_col_count = col_count or max(len(row) for row in rows)
    normalized_rows = [
        [_clean_html_cell(cell) for cell in row[:resolved_col_count]] + [""] * max(resolved_col_count - len(row), 0)
        for row in rows[:resolved_row_count]
    ]
    spans = _cell_span_map(cells or [], resolved_row_count, resolved_col_count)
    lines = [f"<table{table_attributes}>"]
    for row_index, row in enumerate(normalized_rows):
        lines.append("  <tr>")
        tag = "th" if row_index == 0 else "td"
        for col_index, cell in enumerate(row):
            span = spans.get((row_index, col_index), (1, 1))
            if span is None:
                continue
            rowspan, colspan = span
            attributes = ""
            if rowspan > 1:
                attributes += f' rowspan="{rowspan}"'
            if colspan > 1:
                attributes += f' colspan="{colspan}"'
            lines.append(f"    <{tag}{attributes}>{cell}</{tag}>")
        lines.append("  </tr>")
    lines.append("</table>")
    return "\n".join(lines)


def _table_to_html(
    table: object,
    rows: list[list[object]] | None = None,
    *,
    continuation: bool = False,
    continued_from_page: int | None = None,
) -> str:
    table_rows = table.extract() if rows is None else rows
    row_count = len(table_rows)
    col_count = getattr(table, "col_count", None) or (max(len(row) for row in table_rows) if table_rows else 0)
    attributes = ""
    if continuation:
        attributes = ' data-continuation="true"'
        if continued_from_page is not None:
            attributes += f' data-continued-from-page="{continued_from_page}"'
    return _rows_to_html(
        table_rows,
        cells=list(getattr(table, "cells", []) or []),
        row_count=row_count,
        col_count=col_count,
        table_attributes=attributes,
    )


def _rect_overlap_ratio(rect: fitz.Rect, other: fitz.Rect) -> float:
    intersection = rect & other
    if intersection.is_empty or rect.is_empty:
        return 0.0
    return intersection.get_area() / max(rect.get_area(), 1.0)


def _rect_vertical_overlap_ratio(rect: fitz.Rect, other: fitz.Rect) -> float:
    intersection = rect & other
    if intersection.is_empty or rect.is_empty:
        return 0.0
    horiz_overlap = max(intersection.x1 - intersection.x0, 0.0) / max(rect.x1 - rect.x0, 1.0)
    if horiz_overlap < 0.50:
        return 0.0
    return max(intersection.y1 - intersection.y0, 0.0) / max(rect.y1 - rect.y0, 1.0)


def _table_overlap_metrics(rect: fitz.Rect, table_rects: list[fitz.Rect]) -> tuple[float, float]:
    max_area_ratio = 0.0
    max_vertical_ratio = 0.0
    for table_rect in table_rects:
        max_area_ratio = max(max_area_ratio, _rect_overlap_ratio(rect, table_rect))
        max_vertical_ratio = max(max_vertical_ratio, _rect_vertical_overlap_ratio(rect, table_rect))
    return max_area_ratio, max_vertical_ratio


def _should_drop_text_block_for_table_overlap(rect: fitz.Rect, table_rects: list[fitz.Rect]) -> tuple[bool, float, float]:
    max_area_ratio, max_vertical_ratio = _table_overlap_metrics(rect, table_rects)
    should_drop = max_area_ratio >= 0.6 or max_vertical_ratio >= 0.85
    return should_drop, max_area_ratio, max_vertical_ratio


def _render_source_page_with_layout_elements(
    source_page_text: str,
    table_contents: list[str],
    image_contents: list[str],
) -> str:
    if not source_page_text.strip():
        return "\n\n".join(part for part in [*table_contents, *image_contents] if part.strip())

    lines = source_page_text.splitlines()
    remaining_tables = list(table_contents)
    rendered_lines: list[str] = []
    for line in lines:
        rendered_lines.append(line.rstrip())
        if remaining_tables and _TABLE_LABEL_LINE_RE.search(line):
            rendered_lines.append("")
            rendered_lines.append(remaining_tables.pop(0))
            rendered_lines.append("")

    trailing_blocks = [*remaining_tables, *image_contents]
    if trailing_blocks:
        if rendered_lines and rendered_lines[-1].strip():
            rendered_lines.append("")
        for block in trailing_blocks:
            rendered_lines.append(block)
            rendered_lines.append("")
    return "\n".join(rendered_lines).strip()


def _render_table_reference_block(table_region: dict[str, object]) -> str:
    bbox = table_region.get("bbox")
    bbox_text = ",".join(str(value) for value in bbox) if isinstance(bbox, list) else "unknown"
    return (
        f"[Table reference: id={table_region.get('table_id', 'unknown')} "
        f"page={table_region.get('page', 'unknown')} "
        f"bbox={bbox_text} "
        f"rows={table_region.get('row_count', 'unknown')} "
        f"cols={table_region.get('col_count', 'unknown')}]"
    )


def _looks_like_duplicate_table_header(block_text: str, table_rows: list[list[object]], rect: fitz.Rect, table_rects: list[fitz.Rect]) -> bool:
    normalized_block = _compact_text(block_text)
    if not normalized_block:
        return False
    for table_rect, table_rows_item in zip(table_rects, table_rows, strict=False):
        if rect.y0 > table_rect.y0:
            continue
        if table_rect.y0 - rect.y1 > 80:
            continue
        header_line = _compact_text(" ".join(_clean_cell(cell) for cell in table_rows_item[0] if _clean_cell(cell)))
        if header_line and normalized_block == header_line:
            return True
    return False


def _is_noise_margin_block(rect: fitz.Rect, page_rect: fitz.Rect, top_margin: float, bottom_margin: float) -> bool:
    if top_margin > 0 and rect.y1 <= page_rect.y0 + top_margin:
        return True
    if bottom_margin > 0 and rect.y0 >= page_rect.y1 - bottom_margin:
        return True
    return False


def _render_crop_data_url(page: fitz.Page, rect: fitz.Rect, padding: float) -> str:
    clip = fitz.Rect(rect)
    clip.x0 = max(page.rect.x0, clip.x0 - padding)
    clip.y0 = max(page.rect.y0, clip.y0 - padding)
    clip.x1 = min(page.rect.x1, clip.x1 + padding)
    clip.y1 = min(page.rect.y1, clip.y1 + padding)
    pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=clip, alpha=False)
    encoded = base64.b64encode(pixmap.tobytes("png")).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _extract_response_text(payload: dict[str, object]) -> str:
    output_text = payload.get("output_text")
    if isinstance(output_text, str):
        return output_text.strip()
    fragments: list[str] = []
    for item in payload.get("output", []) if isinstance(payload.get("output"), list) else []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content", []) if isinstance(item.get("content"), list) else []:
            if isinstance(content, dict) and isinstance(content.get("text"), str):
                fragments.append(content["text"])
    return "\n".join(fragments).strip()


def _post_response(payload: dict[str, object], config: WorkflowConfig, timeout_seconds: float) -> dict[str, object]:
    request = urllib.request.Request(
        f"{config.judge_base_url.rstrip('/')}/responses",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.judge_api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        return json.loads(response.read().decode("utf-8"))


def _caption_image_block(page: fitz.Page, rect: fitz.Rect, page_index: int, config: WorkflowConfig) -> str | None:
    if not config.judge_api_key or not config.layout_first_image_caption_model:
        return None
    image_url = _render_crop_data_url(page, rect, config.layout_first_image_crop_padding)
    prompt = (
        "이 PDF 페이지의 이미지/차트 영역만 보고 마크다운 문서에 들어갈 짧은 한국어 설명을 작성하세요. "
        "차트라면 축, 범례, 핵심 수치/추세를 우선 요약하고, 지도/도면이라면 위치와 표시 요소를 요약하세요. "
        "확실하지 않은 내용은 추측하지 말고 '확인 불가'라고 쓰세요."
    )
    payload = {
        "model": config.layout_first_image_caption_model,
        "input": [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": prompt},
                    {"type": "input_image", "image_url": image_url},
                ],
            }
        ],
        "max_output_tokens": 220,
    }
    try:
        caption = _extract_response_text(
            _post_response(payload, config, config.layout_first_image_caption_timeout_seconds)
        )
    except (TimeoutError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, OSError):
        return None
    if not caption:
        return None
    return f"**Figure (page {page_index}):** {caption}"


class LocalTextParserAdapter(ParserAdapter):
    name = "text-fallback"
    _TEXT_SUFFIXES = TEXT_SUFFIXES

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if not self._is_text_like(source):
            return []

        # 결정론적 로컬 폴백. 인코딩은 UTF-8 계열 → cp949/euc-kr 순으로 시도한다
        # (레거시 완성형 .txt가 전체 파서 실패로 이어지던 버그 수정).
        content = _read_text_with_fallback(source.path)
        return [
            ParseCandidate(
                parser_name=self.name,
                content=content,
                format_name=config.output_format,
                metadata={"media_type": source.media_type},
                source_path=source.path,
            )
        ]

    def _is_text_like(self, source: DocumentSource) -> bool:
        return is_text_like_source(source)


class ExtractedSourceTextParserAdapter(ParserAdapter):
    name = "source-text"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if source.extracted_text is None:
            return []
        if is_text_like_source(source):
            return []
        if not source.extracted_text.strip():
            return []
        return [
            ParseCandidate(
                parser_name=self.name,
                content=source.extracted_text,
                format_name=config.output_format,
                metadata={"media_type": source.media_type, "page_count": source.page_count},
                source_path=source.path,
            )
        ]


class LayoutFirstPdfParserAdapter(ParserAdapter):
    name = "layout-first-pdf"

    def parse(
        self, source: DocumentSource, config: WorkflowConfig, *, pages=None
    ) -> list[ParseCandidate]:
        if not _is_pdf_source(source):
            return []

        content_parts: list[str] = []
        table_regions: list[dict[str, object]] = []
        table_count = 0
        text_block_count = 0
        image_block_count = 0
        image_caption_count = 0
        margin_filtered_text_block_count = 0
        table_overlap_filtered_text_block_count = 0
        partial_table_overlap_retained_text_block_count = 0
        rebuilt_word_text_block_count = 0
        source_text_fallback_page_count = 0
        previous_table: dict[str, object] | None = None
        source_page_texts = _extract_pdf_page_texts(source)

        context = cached_pdf_context(source.path)
        with fitz.open(source.path) as document:
            selected = (
                enumerate(document, start=1)
                if pages is None
                else ((index, document[index - 1]) for index in sorted(pages))
            )
            for page_index, page in selected:
                elements: list[tuple[float, float, str, str]] = []
                page_table_regions: list[dict[str, object]] = []
                structured_table_rects: list[fitz.Rect] = []
                structured_table_rows_for_dedupe: list[list[list[object]]] = []
                page_table_index = 0
                page_words = _extract_page_words(page)
                if hasattr(page, "find_tables"):
                    try:
                        native_tables = (
                            context.native_tables(page)
                            if context
                            else page.find_tables().tables
                        )
                    except Exception:
                        native_tables = ()
                    layout_active = getattr(page, "layout_information", None) is not None
                    for table in native_tables:
                        if not getattr(table, "bbox", None):
                            continue
                        rect = fitz.Rect(table.bbox)
                        if layout_active and not has_ruled_table_drawings(page, rect):
                            continue
                        rows = table.extract()
                        if not rows:
                            continue
                        col_count = getattr(table, "col_count", None) or max(len(row) for row in rows)
                        row_count = len(rows)
                        previous_page = previous_table.get("page_index") if previous_table is not None else None
                        is_continuation = bool(
                            config.layout_first_merge_multipage_tables
                            and previous_table
                            and previous_page == page_index - 1
                            and previous_table.get("ended_near_bottom")
                            and previous_table.get("col_count") == col_count
                            and rect.y0 <= page.rect.y0 + page.rect.height * 0.25
                        )
                        page_table_index += 1
                        table_region: dict[str, object] = {
                            "table_id": f"p{page_index}-t{page_table_index}",
                            "page": page_index,
                            "bbox": [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)],
                            "row_count": row_count,
                            "col_count": col_count,
                        }
                        if is_continuation and isinstance(previous_page, int):
                            table_region["continued_from_page"] = previous_page
                        links = []
                        if (
                            config.period_model
                            and col_count in (5, 6)
                            and not is_continuation
                            and config.layout_first_table_format.lower() == "markdown"
                            and period_header(rows[0])
                        ):
                            # Native find_tables cells need not be in row-major order.
                            if context is None:
                                context = get_pdf_context(source.path)
                            grid = matching_grid(
                                context.get_page_ruled_tables(page_index),
                                table.bbox,
                                rows,
                            )
                            if grid is not None:
                                flat = _flatten_merged_table_rows(
                                    rows, grid.cells, row_count, col_count
                                )
                                logical, links = resolve_periods(grid, flat)
                            if links:
                                rows = logical
                                table_region.update(
                                    geometry_source="fast-pdf",
                                    period_columns=links,
                                    col_count=len(rows[0]),
                                    section_paths=section_paths(rows),
                                )
                        if links or _is_simple_table_candidate(
                            rows,
                            cells=list(getattr(table, "cells", []) or []),
                            row_count=row_count,
                            col_count=col_count,
                            is_continuation=is_continuation,
                        ):
                            if config.layout_first_table_format.lower() == "markdown":
                                table_content = _rows_to_markdown(
                                    restore_links(
                                        rows, config.contact_policy.get("links")
                                    )
                                )
                            else:
                                table_content = _table_to_html(table, rows)
                            if table_content:
                                structured_table_rects.append(rect)
                                structured_table_rows_for_dedupe.append(rows)
                                table_count += 1
                                elements.append((rect.y0, rect.x0, "table", table_content))
                                table_region["extraction_mode"] = (
                                    "period_columns" if links else "structured"
                                )
                            else:
                                table_region["extraction_mode"] = "reference"
                        else:
                            table_region["extraction_mode"] = "reference"
                        table_regions.append(table_region)
                        page_table_regions.append(table_region)
                        previous_table = {
                            "col_count": col_count,
                            "header": rows[0],
                            "page_index": page_index,
                            "ended_near_bottom": rect.y1 >= page.rect.y1 - page.rect.height * 0.15,
                        }

                monthly_tables = (
                    [
                        bt
                        for bt in context.get_page_borderless_tables(page_index)
                        if bt.monthly
                    ]
                    if context and not structured_table_rects
                    else []
                )
                for borderless_table in monthly_tables or detect_borderless_tables(
                    page, exclude_rects=structured_table_rects
                ):
                    bt_rect = fitz.Rect(borderless_table.bbox)
                    bt_rows = borderless_table.rows
                    bt_col_count = max((len(row) for row in bt_rows), default=0)
                    if config.layout_first_table_format.lower() == "markdown":
                        table_content = _rows_to_markdown(bt_rows)
                    else:
                        table_content = _rows_to_html(
                            bt_rows,
                            row_count=len(bt_rows),
                            col_count=bt_col_count,
                        )
                    if not table_content:
                        continue
                    page_table_index += 1
                    table_count += 1
                    structured_table_rects.append(bt_rect)
                    structured_table_rows_for_dedupe.append(bt_rows)
                    elements.append((bt_rect.y0, bt_rect.x0, "table", table_content))
                    bt_region: dict[str, object] = {
                        "table_id": f"p{page_index}-t{page_table_index}",
                        "page": page_index,
                        "bbox": [
                            float(bt_rect.x0),
                            float(bt_rect.y0),
                            float(bt_rect.x1),
                            float(bt_rect.y1),
                        ],
                        "row_count": len(bt_rows),
                        "col_count": bt_col_count,
                        "extraction_mode": "monthly"
                        if borderless_table.monthly
                        else "borderless",
                    }
                    table_regions.append(bt_region)
                    page_table_regions.append(bt_region)

                for block in page.get_text("blocks"):
                    rect = fitz.Rect(block[:4])
                    block_text = str(block[4]).strip()
                    block_type = block[6] if len(block) > 6 else 0
                    if _is_noise_margin_block(
                        rect,
                        page.rect,
                        config.layout_first_skip_top_margin,
                        config.layout_first_skip_bottom_margin,
                    ):
                        if block_type == 0 and block_text:
                            margin_filtered_text_block_count += 1
                        continue
                    if block_type != 0:
                        image_block_count += 1
                        caption = None
                        if (
                            config.layout_first_image_captioning_enabled
                            and image_caption_count < max(config.layout_first_image_caption_max_blocks, 0)
                        ):
                            caption = _caption_image_block(page, rect, page_index, config)
                        if caption:
                            image_caption_count += 1
                        elements.append((rect.y0, rect.x0, "image", caption or f"[Image block omitted: page={page_index}]"))
                        continue
                    if not block_text:
                        continue
                    if _looks_like_duplicate_table_header(
                        block_text,
                        structured_table_rows_for_dedupe,
                        rect,
                        structured_table_rects,
                    ):
                        table_overlap_filtered_text_block_count += 1
                        continue
                    rebuilt_block_text = _rebuild_block_text_from_words(page_words, rect, block_text)
                    if rebuilt_block_text != block_text:
                        rebuilt_word_text_block_count += 1
                        block_text = rebuilt_block_text
                    should_drop_for_overlap, overlap_area_ratio, overlap_vertical_ratio = (
                        _should_drop_text_block_for_table_overlap(rect, structured_table_rects)
                    )
                    if should_drop_for_overlap:
                        table_overlap_filtered_text_block_count += 1
                        continue
                    if overlap_area_ratio > 0 or overlap_vertical_ratio > 0:
                        partial_table_overlap_retained_text_block_count += 1
                    text_block_count += 1
                    elements.append((rect.y0, rect.x0, "text", " ".join(block_text.split())))

                ordered_elements = sorted(elements, key=lambda item: (item[0], item[1])) if elements else []
                ordered_table_contents = [content for _, _, kind, content in ordered_elements if kind == "table"]
                ordered_image_contents = [content for _, _, kind, content in ordered_elements if kind == "image"]
                ordered_text_contents = [content for _, _, kind, content in ordered_elements if kind == "text"]
                page_text_from_layout = "\n\n".join(content for content in ordered_text_contents if content.strip())
                source_page_text = source_page_texts[page_index - 1] if page_index - 1 < len(source_page_texts) else ""
                use_source_text_fallback = bool(
                    source_page_text
                    and _token_coverage(source_page_text, page_text_from_layout) < 0.9
                )

                if use_source_text_fallback:
                    source_text_fallback_page_count += 1
                    content_parts.append(f"<!-- page {page_index} -->")
                    content_parts.append(
                        _render_source_page_with_layout_elements(
                            source_page_text,
                            ordered_table_contents,
                            ordered_image_contents,
                        )
                    )
                    continue

                if ordered_elements:
                    content_parts.append(f"<!-- page {page_index} -->")
                    content_parts.extend(content for _, _, _, content in ordered_elements)
                    continue

                reference_table_blocks = [
                    _render_table_reference_block(table_region)
                    for table_region in page_table_regions
                    if table_region.get("extraction_mode") == "reference"
                ]
                if reference_table_blocks:
                    content_parts.append(f"<!-- page {page_index} -->")
                    content_parts.extend(reference_table_blocks)

        content = "\n\n".join(part for part in content_parts if part.strip())
        if not content.strip():
            return []
        return [
            ParseCandidate(
                parser_name=self.name,
                content=content,
                format_name="md",
                metadata={
                    "page_count": source.page_count,
                    "table_count": table_count,
                    "text_block_count": text_block_count,
                    "image_block_count": image_block_count,
                    "image_caption_count": image_caption_count,
                    "margin_filtered_text_block_count": margin_filtered_text_block_count,
                    "table_overlap_filtered_text_block_count": table_overlap_filtered_text_block_count,
                    "partial_table_overlap_retained_text_block_count": partial_table_overlap_retained_text_block_count,
                    "rebuilt_word_text_block_count": rebuilt_word_text_block_count,
                    "source_text_fallback_page_count": source_text_fallback_page_count,
                    "table_format": config.layout_first_table_format,
                    "multipage_table_merge": config.layout_first_merge_multipage_tables,
                    "layout_engine": "pymupdf",
                    "table_regions": table_regions,
                },
                source_path=source.path,
            )
        ]


class OpenDataLoaderPdfParserAdapter(ParserAdapter):
    name = "opendataloader-pdf"

    def __init__(self, converter=None) -> None:
        self._converter = converter

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        from parsing_agent.table_ir import build_2d_table_structure

        if not _is_pdf_source(source):
            return []
        converter = self._converter or self._resolve_converter()
        with TemporaryDirectory(prefix=f"opendataloader-{source.run_id}-") as temp_dir:
            output_dir = Path(temp_dir)
            converter(
                input_path=[str(source.path)],
                output_dir=str(output_dir),
                format="markdown",
                quiet=True,
                use_struct_tree=True,
            )
            markdown_paths = sorted(output_dir.rglob("*.md"))
            if not markdown_paths:
                raise ValueError(f"OpenDataLoader did not emit markdown output for {source.path}")
            return [
                (
                    lambda grounding: ParseCandidate(
                        parser_name=self.name,
                        content=markdown_text,
                        format_name="md",
                        metadata={
                            "candidate_index": index,
                            "emitted_name": markdown_path.name,
                            "embedded_image_data_urls": _extract_markdown_image_data_urls(markdown_text, markdown_path),
                            **grounding,
                        },
                        source_path=source.path,
                    )
                )(
                    _merge_table_grounding_metadata(
                        _extract_markdown_table_grounding(markdown_text, source.page_count),
                        _extract_pdf_table_grounding_metadata(source),
                    )
                )
                for index, markdown_path in enumerate(markdown_paths)
                for markdown_text in [_read_text_with_fallback(markdown_path)]
            ]

    def _resolve_converter(self):
        if opendataloader_pdf is None:
            raise RuntimeError("opendataloader-pdf is not installed.")
        return opendataloader_pdf.convert


class ParserRegistry:
    def __init__(self, adapters: Iterable[ParserAdapter] | None = None) -> None:
        self._adapters: dict[str, ParserAdapter] = {}
        for adapter in adapters or (LocalTextParserAdapter(),):
            self.register(adapter)

    def register(self, adapter: ParserAdapter) -> None:
        if adapter.name in self._adapters:
            raise ValueError(f"Parser adapter already registered: {adapter.name}")
        self._adapters[adapter.name] = adapter

    def get(self, name: str) -> ParserAdapter:
        try:
            return self._adapters[name]
        except KeyError as exc:
            raise KeyError(f"Unknown parser adapter: {name}") from exc

    def has(self, name: str) -> bool:
        return name in self._adapters

    def run(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        candidates: list[ParseCandidate] = []
        for name in config.parser_names:
            candidates.extend(self.get(name).parse(source, config))
        return candidates


_FAST_NUMERIC_CELL_RE = re.compile(r"^[-+]?\d[\d,.]*(?:\s*[%a-zA-Z/°℃]+)?$")
_FAST_SECTION_HEADING_RE = re.compile(
    r"^(?:제\s*\d+\s*장|chapter\s+\d+|\d+(?:\.\d+){0,3}\.?)\s+\S",
    re.IGNORECASE,
)


def _flatten_merged_table_rows(
    rows: list[list[object]],
    cells: list[object],
    row_count: int,
    col_count: int,
    *,
    header_paths: list[list[str]] | None = None,
) -> list[list[str]]:
    """Normalize merged cells and multi-row headers into clean rectangular rows.

    - Propagates spanned cell values (rowspan/colspan) from their anchor cell so
      every data row retains its full row-label and column-header binding.
    - When row 0 has horizontal spans (colspan) and row 1 is a non-numeric
      sub-header row, combines them into ``Parent / Child`` column headers so
      header-to-numeric binding is preserved in Markdown tables.
    """
    if not rows or row_count <= 0 or col_count <= 0:
        return []

    grid: list[list[str]] = [
        [_clean_cell(cell) for cell in row[:col_count]] + [""] * max(0, col_count - len(row))
        for row in rows[:row_count]
    ]
    spans = _cell_span_map(cells, row_count, col_count)

    # Detect whether top-left (0, 0) is a pure multi-column corner stub block
    # (e.g. "구분" spanning 3 row-category columns with no distinct sub-headers and no numeric values).
    pure_corner_stub_width = 0
    top_left_span = spans.get((0, 0)) if spans else None
    if top_left_span and top_left_span[1] > 1:
        tl_rspan, tl_cspan = top_left_span
        tl_anchor = grid[0][0]
        if not tl_anchor:
            for rr in range(min(tl_rspan, len(grid))):
                for cc in range(min(tl_cspan, col_count)):
                    if grid[rr][cc]:
                        tl_anchor = grid[rr][cc]
                        break
                if tl_anchor:
                    break
        body_start = max(1, min(tl_rspan, len(grid) - 1))
        has_distinct_subheaders = any(
            grid[rr][cc] and grid[rr][cc] != tl_anchor
            for rr in range(1, min(max(tl_rspan, 2), len(grid) - 1))
            for cc in range(min(tl_cspan, col_count))
        )
        has_numeric_in_spanned_cols = any(
            bool(_FAST_NUMERIC_CELL_RE.match(grid[rr][cc]))
            for rr in range(body_start, len(grid))
            for cc in range(1, min(tl_cspan, col_count))
            if grid[rr][cc]
        )
        if tl_anchor and not has_distinct_subheaders and not has_numeric_in_spanned_cols:
            pure_corner_stub_width = tl_cspan

    # 1. Propagate merged-cell anchor values conservatively (never duplicate huge prose blocks):
    #    - Row 0 parent headers: propagate horizontally when short (<= 80 chars, cspan <= 6),
    #      EXCEPT pure corner stub blocks over non-numeric category columns (avoids "| 구분 | 구분 | 구분 |")
    #    - Body cells: propagate ONLY vertical rowspan of short category labels (<= 60 chars, rspan <= 10)
    if spans:
        for (r0, c0), span in spans.items():
            if span is None or span == (1, 1):
                continue
            rspan, cspan = span
            anchor_val = grid[r0][c0] if r0 < len(grid) and c0 < len(grid[r0]) else ""
            if not anchor_val:
                for rr in range(r0, min(r0 + rspan, len(grid))):
                    for cc in range(c0, min(c0 + cspan, col_count)):
                        if grid[rr][cc]:
                            anchor_val = grid[rr][cc]
                            break
                    if anchor_val:
                        break
            if not anchor_val:
                continue
            # Ensure anchor cell itself holds the value
            grid[r0][c0] = anchor_val
            if r0 == 0 and c0 == 0 and pure_corner_stub_width == cspan:
                # Clear non-anchor cells inside the 2D corner stub block
                for rr in range(r0, min(r0 + rspan, len(grid))):
                    for cc in range(c0, min(c0 + cspan, col_count)):
                        if (rr, cc) != (0, 0):
                            grid[rr][cc] = ""
            elif r0 < 7 and cspan > 1 and cspan <= 6 and len(anchor_val) <= 80:
                for rr in range(r0, min(r0 + rspan, len(grid))):
                    for cc in range(c0, min(c0 + cspan, col_count)):
                        if not grid[rr][cc]:
                            grid[rr][cc] = anchor_val
            elif rspan > 1 and cspan == 1 and rspan <= 10 and len(anchor_val) <= 60:
                for rr in range(r0 + 1, min(r0 + rspan, len(grid))):
                    if not grid[rr][c0]:
                        grid[rr][c0] = anchor_val

    # Follow verified header groups. Bound traversal on large forms.
    depth = 1
    for level in range(min(7, len(grid) - 2)):
        groups = [
            (c, span[1])
            for (r, c), span in spans.items()
            if r == level and span and 1 < span[1] <= 6
        ]
        if level >= 2 and not groups:
            break
        parent, child = grid[level], grid[level + 1]
        if not groups and (level or not any(not cell for cell in parent[1:])):
            break
        labels = [v for v in child if v]
        if len(labels) < max(2, col_count // 2) or any(len(v) > 80 for v in labels):
            break
        years = [v for v in child[1:] if v]
        year_header = (
            groups
            and child[0] in ("", parent[0])
            and len(set(years)) >= 2
            and all(re.fullmatch(r"(?:19|20)\d{2}년?", v) for v in years)
        )
        if not year_header and any(_FAST_NUMERIC_CELL_RE.match(v) for v in labels):
            break
        if level and child[0] not in ("", parent[0]):
            break
        if level == 0:
            for c in range(1, col_count):
                if (
                    child[c] == "%"
                    and not parent[c]
                    and re.search("증감|변동|change", parent[c - 1], re.I)
                ):
                    parent[c] = parent[c - 1]
        for c, width in groups:
            if level == 0 and c == 0 and pure_corner_stub_width == width:
                continue
            if len(parent[c]) <= 80:
                for k in range(c + 1, c + width):
                    parent[k] = parent[k] or parent[c]
        if not groups:
            start_col = max(1, pure_corner_stub_width) if level == 0 else 1
            for c in range(start_col, col_count):
                if not parent[c] and len(parent[c - 1]) <= 80:
                    parent[c] = parent[c - 1]
        depth += 1
    if header_paths is not None:
        header_paths.extend(
            list(dict.fromkeys(v for v in column if v))
            for column in zip(*grid[:depth], strict=True)
        )
    if depth > 1:
        header = [
            " / ".join(dict.fromkeys(v for v in column if v))
            for column in zip(*grid[:depth], strict=True)
        ]
        grid = [header, *grid[depth:]]
    # Expand synchronized lines after span propagation, before dropping columns.
    expanded = [grid[0]]
    for raw, row in zip(rows[depth:], grid[1:], strict=False):
        lines = [str(v or "").splitlines() for v in raw]
        if (
            len(lines) == col_count
            and col_count >= 3
            and len(lines[0]) > 1
            and len(set(lines[0])) == len(lines[0])
            and all(len(col) == len(lines[0]) for col in lines)
            and all(re.search("[가-힣A-Za-z]", v) for v in lines[0])
            and all(
                re.fullmatch(r"[△▲−+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?", v)
                for col in lines[1:]
                for v in col
            )
        ):
            expanded.extend(
                [_clean_cell(v) for v in parts] for parts in zip(*lines, strict=True)
            )
        else:
            expanded.append(row)
    grid = expanded

    # 3. Drop completely empty columns after flattening
    non_empty_rows = [row for row in grid if any(row)]
    if not non_empty_rows:
        return []
    keep_cols = [c for c in range(len(non_empty_rows[0])) if any(row[c] for row in non_empty_rows)]
    if not keep_cols:
        return []
    if len(keep_cols) < len(non_empty_rows[0]):
        non_empty_rows = [[row[c] for c in keep_cols] for row in non_empty_rows]
    return non_empty_rows


def _find_column_gutters(
    elements: list[tuple[float, float, float, float, str, str]],
    page_width: float,
) -> list[float]:
    """Detect 1 (2-column) or 2 (3-column) vertical gutters on a page.

    Supports symmetric 2-column, asymmetric 2-column, and 3-column layouts while
    ignoring full-width spanning bands and narrow edge stamps.
    """
    if page_width <= 0 or len(elements) < 4:
        return []

    narrow = [
        item
        for item in elements
        if 0.0 < (item[3] - item[1]) < page_width * 0.56
        and item[1] < page_width * 0.92
        and item[3] > page_width * 0.08
    ]
    if len(narrow) < 4:
        return []

    n_bins = 200
    lo_x = page_width * 0.22
    hi_x = page_width * 0.78
    step = (hi_x - lo_x) / n_bins
    if step <= 0:
        return []

    max_cross = max(0, int(len(narrow) * 0.04))
    open_xs: list[float] = []
    for idx in range(n_bins + 1):
        cx = lo_x + idx * step
        crossings = sum(1 for item in narrow if item[1] < cx - 2.0 and item[3] > cx + 2.0)
        if crossings <= max_cross:
            open_xs.append(cx)

    if not open_xs:
        return []

    # Group contiguous open x-positions into candidate gutter intervals
    intervals: list[tuple[float, float]] = []
    start = prev = open_xs[0]
    for cx in open_xs[1:]:
        if cx - prev > step * 1.5:
            intervals.append((start, prev))
            start = cx
        prev = cx
    intervals.append((start, prev))

    # Keep candidate gutter midpoints with clear separation
    candidates = [((a + b) * 0.5, b - a) for a, b in intervals if (b - a) >= max(2.0, page_width * 0.005)]
    if not candidates:
        return []

    def _bands_valid(cuts: list[float]) -> bool:
        tol = max(4.0, page_width * 0.01)
        buckets: list[list[tuple[float, float, float, float, str, str]]] = [
            [] for _ in range(len(cuts) + 1)
        ]
        for item in narrow:
            _y0, x0, _y1, x1, _k, _c = item
            if any(x0 < cut - tol and x1 > cut + tol for cut in cuts):
                continue
            mid = (x0 + x1) * 0.5
            col_idx = sum(1 for cut in cuts if mid > cut)
            buckets[col_idx].append(item)
        if any(len(b) < 2 for b in buckets):
            return False
        for a, b in zip(buckets, buckets[1:]):
            a_min, a_max = min(i[0] for i in a), max(i[2] for i in a)
            b_min, b_max = min(i[0] for i in b), max(i[2] for i in b)
            overlap = min(a_max, b_max) - max(a_min, b_min)
            min_span = max(1.0, min(a_max - a_min, b_max - b_min))
            if overlap <= 0.15 * min_span or overlap < 20.0:
                return False
        return True

    # Prefer a valid 3-column layout (2 gutters separated by >= 0.22 * page_width)
    best_pair: tuple[float, list[float]] | None = None
    for i in range(len(candidates)):
        for j in range(i + 1, len(candidates)):
            c1, w1 = candidates[i]
            c2, w2 = candidates[j]
            if (c2 - c1) < page_width * 0.22:
                continue
            if _bands_valid([c1, c2]):
                score = (w1 + w2) - abs((c1 / page_width) - 0.34) * 20.0 - abs((c2 / page_width) - 0.66) * 20.0
                if best_pair is None or score > best_pair[0]:
                    best_pair = (score, [c1, c2])
    if best_pair is not None:
        return best_pair[1]

    # Otherwise choose the best single gutter (2-column, symmetric or asymmetric)
    best_single: tuple[float, float] | None = None
    for c1, w1 in candidates:
        if not (page_width * 0.28 <= c1 <= page_width * 0.72):
            continue
        if _bands_valid([c1]):
            score = w1 - abs(c1 - page_width * 0.5) * 0.15
            if best_single is None or score > best_single[0]:
                best_single = (score, c1)
    if best_single is not None:
        return [best_single[1]]
    return []


def _order_page_elements(
    elements: list[tuple[float, float, float, float, str, str]],
    *,
    page_width: float,
    is_multicolumn: bool,
) -> list[tuple[float, float, float, float, str, str]]:
    """Sort elements in natural reading order (2-column and 3-column aware).

    Each item is ``(y0, x0, y1, x1, kind, content)``.
    On multi-column pages, full-width header bands come first, then column blocks
    left-to-right (top-to-bottom within each column), preserving any mid-page
    full-width dividers as horizontal bands, then bottom full-width bands.
    """
    if not elements:
        return []
    if page_width <= 0:
        return sorted(elements, key=lambda item: (round(item[0], 1), item[1]))

    cuts = _find_column_gutters(elements, page_width) if is_multicolumn else []
    if not is_multicolumn:
        return sorted(elements, key=lambda item: (round(item[0], 1), item[1]))
    if not cuts:
        cuts = [page_width * 0.5]

    tol = max(4.0, page_width * 0.01) if len(cuts) > 1 else page_width * 0.06
    columns: list[list[tuple[float, float, float, float, str, str]]] = [
        [] for _ in range(len(cuts) + 1)
    ]
    spanning: list[tuple[float, float, float, float, str, str]] = []

    for item in elements:
        _y0, x0, _y1, x1, _kind, _content = item
        if len(cuts) == 1:
            cut = cuts[0]
            if x1 <= cut + tol:
                columns[0].append(item)
            elif x0 >= cut - tol:
                columns[1].append(item)
            else:
                spanning.append(item)
        else:
            if any(x0 < cut - tol and x1 > cut + tol for cut in cuts):
                spanning.append(item)
            else:
                mid = (x0 + x1) * 0.5
                col_idx = sum(1 for cut in cuts if mid > cut)
                columns[col_idx].append(item)

    non_empty_cols = [col for col in columns if col]
    if len(non_empty_cols) < 2:
        return sorted(elements, key=lambda item: (round(item[0], 1), item[1]))

    col_top = min(min(i[0] for i in col) for col in non_empty_cols)
    col_bottom = max(max(i[2] for i in col) for col in non_empty_cols)

    top_span = sorted([i for i in spanning if i[0] <= col_top + 4.0], key=lambda i: (i[0], i[1]))
    mid_span = sorted(
        [i for i in spanning if col_top + 4.0 < i[0] < col_bottom - 4.0],
        key=lambda i: (i[0], i[1]),
    )
    bot_span = sorted([i for i in spanning if i[0] >= col_bottom - 4.0], key=lambda i: (i[0], i[1]))

    sorted_cols = [sorted(col, key=lambda i: (round(i[0], 1), i[1])) for col in non_empty_cols]

    # If a full-width element splits the page vertically in the middle, preserve bands.
    if mid_span:
        ordered: list[tuple[float, float, float, float, str, str]] = list(top_span)
        band_y = -1e9
        for divider in mid_span:
            div_y = divider[0]
            for col in sorted_cols:
                ordered.extend(i for i in col if band_y <= i[0] < div_y)
            ordered.append(divider)
            band_y = div_y
        for col in sorted_cols:
            ordered.extend(i for i in col if i[0] >= band_y)
        ordered.extend(bot_span)
        return ordered

    ordered = list(top_span)
    for col in sorted_cols:
        ordered.extend(col)
    ordered.extend(bot_span)
    return ordered


_FAST_LIST_LINE_RE = re.compile(r"^(?:[-*•·◦▪●■○◆▸►]\s*|\d+[.)]\s+)")
_NON_HEADING_PREFIX_RE = re.compile(r"^(?:[-*•·◦▪●■○◆▸►]|arXiv:\d|https?://|note\s*[-–:])", re.IGNORECASE)
_PURE_NUMBER_OR_PAGE_RE = re.compile(
    r"^(?:-?\s*\d+\s*-?|page\s+\d+(?:\s+of\s+\d+)?|version\s+[\d.]+\s+[a-z]-?\d+|updated\s+\d{1,2}/\d{2,4})$",
    re.IGNORECASE,
)
_CAPTION_LINE_RE = re.compile(r"^(?:<\s*(?:표|그림)\s*\d+|(?:표|그림|table|figure)\s*\d)", re.IGNORECASE)
_KOREAN_SECTION_HEADING_RE = re.compile(
    r"^(?:제\s*\d+\s*장|□\s*부록|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.\s+|\d+\.\d+(?:\.\d+)?\s+[가-힣A-Za-z])"
)
_DEHYPHEN_RE = re.compile(r"([^\W\d_]{2,})[-‐‑]\s+([^\W\d_]{2,})")


def _dehyphenate_join(lines: list[str]) -> str:
    if not lines:
        return ""
    joined = " ".join(lines).replace("\u00ad", "").strip()
    return _DEHYPHEN_RE.sub(r"\1\2", joined)


def _detect_running_furniture(ctx) -> set[str]:
    """Detect repeated top/bottom running headers & footers across >= 3 pages."""
    if ctx.page_count < 3:
        return set()
    page_hits: dict[str, int] = Counter()
    for page_idx in range(ctx.page_count):
        prof = ctx.page_profiles[page_idx]
        top_cut = prof.height * 0.12
        bot_cut = prof.height * 0.88
        seen_on_page: set[str] = set()
        blocks = ctx.page_blocks[page_idx] if page_idx < len(ctx.page_blocks) else ()
        for block in blocks:
            for line in block.lines:
                _x0, y0, _x1, y1 = line.bbox
                if y0 <= top_cut or y1 >= bot_cut:
                    norm = " ".join(line.text.split()).lower()
                    if norm and len(norm) <= 100 and norm not in seen_on_page:
                        seen_on_page.add(norm)
                        page_hits[norm] += 1
    min_pages = max(3, int(ctx.page_count * 0.4))
    return {text for text, cnt in page_hits.items() if cnt >= min_pages}


def _is_page_margin_footer(
    text: str,
    y0: float,
    y1: float,
    page_height: float,
    running_furniture: set[str] | frozenset[str],
    page_index: int,
) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    in_margin = (y0 <= page_height * 0.10) or (y1 >= page_height * 0.85)
    if not in_margin:
        return False
    if _PURE_NUMBER_OR_PAGE_RE.match(stripped):
        return True
    norm = " ".join(stripped.split()).lower()
    if norm in running_furniture and page_index > 1:
        return True
    return False


def _infer_heading_level(
    text: str,
    max_font_size: float,
    is_bold: bool,
    body_font_size: float,
    heading_size_ranks: list[float],
    toc_level_map: dict[str, int],
    *,
    running_furniture: set[str] | frozenset[str] = frozenset(),
) -> int:
    stripped = text.strip()
    if not stripped or len(stripped) > 120:
        return 0
    if _TABLE_LABEL_LINE_RE.match(stripped) or _CAPTION_LINE_RE.match(stripped):
        return 0
    if _NON_HEADING_PREFIX_RE.match(stripped):
        return 0
    if _PURE_NUMBER_OR_PAGE_RE.match(stripped):
        return 0
    if _FAST_LIST_LINE_RE.match(stripped) and max_font_size < body_font_size * 1.08:
        return 0
    if stripped.endswith((".", "다.", "요.", "함.", "됨.")) and max_font_size < body_font_size * 1.15:
        return 0

    norm_key = " ".join(stripped.split()).lower()
    if norm_key in running_furniture:
        return 0
    if norm_key in toc_level_map:
        return toc_level_map[norm_key]

    # Rank-based typography heading level (works regardless of absolute pt scale)
    if max_font_size >= body_font_size * 1.08 and heading_size_ranks:
        best_rank = min(
            range(len(heading_size_ranks)),
            key=lambda idx: abs(heading_size_ranks[idx] - max_font_size),
        )
        return min(best_rank + 1, 6)

    # Numbered / structured Korean & technical section headings (even when font lacks bold flag)
    if len(stripped) <= 75 and _KOREAN_SECTION_HEADING_RE.match(stripped):
        if stripped.startswith(("제", "□")):
            return 1
        first_tok = stripped.split()[0].rstrip(".")
        depth = first_tok.count(".") + 1
        return min(max(depth, 1), 4)

    if is_bold and len(stripped) <= 75 and _FAST_SECTION_HEADING_RE.match(stripped):
        depth = stripped.split()[0].rstrip(".").count(".") + 1
        return min(max(depth, 1), 4)
    return 0


def _merge_same_line_fragments(lines: list[object]) -> list[tuple[tuple[float, float, float, float], str, float, bool]]:
    """Merge horizontally adjacent fragments on the same visual line (e.g. '1' + 'Introduction')."""
    if not lines:
        return []
    ordered = sorted(lines, key=lambda ln: (round((ln.bbox[1] + ln.bbox[3]) * 0.5 / 3.0), ln.bbox[0]))
    merged: list[tuple[tuple[float, float, float, float], str, float, bool]] = []
    for ln in ordered:
        x0, y0, x1, y1 = ln.bbox
        cy = (y0 + y1) * 0.5
        if merged:
            px0, py0, px1, py1 = merged[-1][0]
            pcy = (py0 + py1) * 0.5
            h_gap = x0 - px1
            # Merge short section-number prefix ("1", "2.1", "A.") with its heading title on the same baseline
            prev_text = merged[-1][1]
            same_baseline = abs(cy - pcy) <= 3.5 and abs(ln.max_font_size - merged[-1][2]) <= 2.5
            if same_baseline and -2.0 <= h_gap <= 32.0 and len(prev_text) <= 12 and re.match(r"^(?:\d+(?:\.\d+)*\.?|[A-Z]\.)$", prev_text):
                new_bbox = (min(px0, x0), min(py0, y0), max(px1, x1), max(py1, y1))
                merged[-1] = (
                    new_bbox,
                    f"{prev_text} {ln.text}",
                    max(merged[-1][2], ln.max_font_size),
                    merged[-1][3] or ln.is_bold,
                )
                continue
        merged.append((ln.bbox, ln.text, ln.max_font_size, ln.is_bold))
    return merged


def _merge_consecutive_prose_elements(
    ordered: list[tuple[float, float, float, float, str, object]],
    *,
    page_width: float,
    body_font_size: float,
) -> list[tuple[float, float, float, float, str, object]]:
    """Merge consecutive single-line prose blocks (common in Korean HWP->PDF reports)
    into clean natural paragraphs while preserving captions, lists, headings, and tables.
    """
    if len(ordered) <= 1:
        return ordered
    result: list[tuple[float, float, float, float, str, object]] = []
    max_v_gap = max(12.0, body_font_size * 1.15)
    for item in ordered:
        y0, x0, y1, x1, kind, payload = item
        if kind != "text" or not isinstance(payload, str):
            result.append(item)
            continue
        if (
            result
            and result[-1][4] == "text"
            and isinstance(result[-1][5], str)
        ):
            py0, px0, py1, px1, _pkind, prev_text = result[-1]
            v_gap = y0 - py1
            prev_is_caption = bool(_CAPTION_LINE_RE.match(prev_text.strip()))
            curr_is_caption = bool(_CAPTION_LINE_RE.match(payload.strip()))
            same_left = abs(x0 - px0) <= 22.0
            # Previous line should span past the middle of the column/page (wrapped line, not a short title)
            prev_looks_wrapped = (px1 - px0) >= min(page_width * 0.42, 240.0) or not prev_text.rstrip().endswith((".", "다.", "요.", "?", "!"))
            if (
                not prev_is_caption
                and not curr_is_caption
                and -2.0 <= v_gap <= max_v_gap
                and same_left
                and prev_looks_wrapped
            ):
                merged_text = _dehyphenate_join([prev_text, payload])
                result[-1] = (
                    min(py0, y0),
                    min(px0, x0),
                    max(py1, y1),
                    max(px1, x1),
                    "text",
                    merged_text,
                )
                continue
        result.append(item)
    return result


class FastPdfParserAdapter(ParserAdapter):
    """Zero-JVM native PyMuPDF parser with heading inference, merged-cell flattening,
    multi-page table stitching, Korean/LaTeX paragraph reconstruction, borderless table
    recovery, multi-column reading order, and geometry-grounded Document IR emission.

    Reads 100% from the shared single-pass ``PdfDocumentContext`` — zero redundant
    ``fitz.open()``, ``get_text()``, ``get_drawings()``, or ``find_tables()`` calls.
    """

    name = "fast-pdf"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        from parsing_agent.table_ir import build_2d_table_structure

        if not _is_pdf_source(source):
            return []

        ctx = get_pdf_context(source.path)
        body_font_size = ctx.body_font_size
        heading_size_ranks = list(ctx.heading_size_ranks)
        running_furniture = _detect_running_furniture(ctx)

        toc_level_map: dict[str, int] = {}
        for level, title, _page in ctx.toc:
            key = " ".join(title.split()).lower()
            if key and key not in toc_level_map:
                toc_level_map[key] = min(max(level, 1), 6)

        table_regions: list[dict[str, object]] = []
        table_label_pages: dict[str, int] = {}
        table_label_positions: dict[str, dict[str, int]] = {}
        global_table_index = 0
        merged_cell_table_count = 0
        borderless_table_count = 0
        stitched_table_count = 0
        multicolumn_pages: list[int] = []
        from parsing_agent import learned_layout

        layout_pages = learned_layout.load(source.path, config.learned_layout_dir)
        ranked_pages = []
        separated_notes = []
        region_trace = []
        heavy_pages: list[int] = list(ctx.heavy_page_numbers)
        prev_heading_level = 0

        # Track structured document stream across pages so continuation tables can be stitched cleanly.
        # Each entry is a mutable dict representing a page marker or grounded element.
        doc_stream: list[dict[str, object]] = []
        last_table_entry: dict[str, object] | None = None

        for page_index in range(1, ctx.page_count + 1):
            profile = ctx.page_profiles[page_index - 1]
            page_rect = fitz.Rect(0.0, 0.0, profile.width, profile.height)
            if profile.is_multicolumn:
                multicolumn_pages.append(page_index)

            elements: list[tuple[float, float, float, float, str, object]] = []
            table_rects: list[fitz.Rect] = []
            table_rows_for_dedupe: list[list[list[object]]] = []
            page_table_index = 0

            from parsing_agent.panel_layout import (
                normalize_box_form_rows,
                recover_panel,
                split_unit,
            )

            ocr_regions = source.ocr_regions.get(page_index, [])
            page_blocks = corrected_blocks(ctx.page_blocks[page_index - 1], ocr_regions)
            for region in ocr_regions:
                if region["reason"] in {"sparse_image", "uncovered_image", "outlines"}:
                    x, y, right, bottom = region["bbox"]
                    elements.append((y, x, bottom, right, "text", region["text"]))
            if not elements and not ctx.get_page_ruled_tables(page_index):
                panel = recover_panel(
                    page_blocks, page_index, config.panel_row_tolerance
                )
                if panel:
                    if ctx.page_count > 1:
                        doc_stream.append({"kind": "page_marker", "page": page_index})
                    doc_stream.extend(panel)
                    last_table_entry = None
                    table_regions.extend(
                        {k: v for k, v in t.items() if k != "rows"}
                        for t in panel
                        if t["kind"] == "table"
                    )
                    continue
            # 1. Ruled tables from single-pass PdfDocumentContext
            for raw_table in ctx.get_page_ruled_tables(page_index):
                cached_tbl = corrected_table(raw_table, ocr_regions)
                rect = fitz.Rect(cached_tbl.bbox)
                page_table_index += 1
                global_table_index += 1
                if cached_tbl.has_spanning_cells:
                    merged_cell_table_count += 1
                    if page_index not in heavy_pages:
                        heavy_pages.append(page_index)

                header_paths: list[list[str]] = []
                normalized_rows = _flatten_merged_table_rows(
                    cached_tbl.rows,
                    cached_tbl.cells,
                    cached_tbl.row_count,
                    cached_tbl.col_count,
                    header_paths=header_paths,
                )
                if not normalized_rows:
                    continue
                box_form_rows = normalize_box_form_rows(normalized_rows)
                is_box_form = box_form_rows is not None
                if is_box_form:
                    normalized_rows = box_form_rows
                    header_paths = [[h] for h in normalized_rows[0]]
                links = []
                if (
                    config.period_model
                    and config.layout_first_table_format.lower() == "markdown"
                ):
                    normalized_rows, links = resolve_periods(
                        cached_tbl, normalized_rows
                    )
                structure_2d = build_2d_table_structure(
                    normalized_rows if is_box_form else cached_tbl.rows,
                    [] if is_box_form else cached_tbl.cells,
                    len(normalized_rows) if is_box_form else cached_tbl.row_count,
                    len(normalized_rows[0]) if is_box_form else cached_tbl.col_count,
                    provenance="box_form" if is_box_form else "vector_ruled",
                )
                col_cnt = max((len(r) for r in normalized_rows), default=cached_tbl.col_count)
                table_rects.append(rect)
                table_rows_for_dedupe.append(normalized_rows)
                tbbox_list = [float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1)]
                table_payload: dict[str, object] = {
                    "kind": "table",
                    "table_id": f"p{page_index}-t{page_table_index}",
                    "page": page_index,
                    "pages": [page_index],
                    "bbox": tbbox_list,
                    "page_bboxes": {page_index: tbbox_list},
                    "rows": normalized_rows,
                    "raw_rows": cached_tbl.rows,
                    "source_cells": physical_cells(raw_table),
                    "header_paths": header_paths if not links and len(header_paths) == col_cnt else [],
                    "cells": cached_tbl.cells,
                    "raw_row_count": cached_tbl.row_count,
                    "col_count": col_cnt,
                    "has_spanning_cells": cached_tbl.has_spanning_cells,
                    "label": cached_tbl.label_text,
                    "extraction_mode": "merged_flattened" if cached_tbl.has_spanning_cells else "structured",
                    "cells_2d": structure_2d["cells_2d"],
                    "column_paths": structure_2d["column_paths"],
                    "row_paths": structure_2d["row_paths"],
                    "provenance": "vector_ruled",
                }
                elements.append((rect.y0, rect.x0, rect.y1, rect.x1, "table", table_payload))
                region: dict[str, object] = {
                    "table_id": table_payload["table_id"],
                    "page": page_index,
                    "bbox": list(cached_tbl.bbox),
                    "row_count": len(normalized_rows),
                    "col_count": col_cnt,
                    "extraction_mode": table_payload["extraction_mode"],
                    "has_spanning_cells": cached_tbl.has_spanning_cells,
                }
                if links:
                    for item in (table_payload, region):
                        item.update(
                            period_columns=links,
                            extraction_mode="period_columns",
                            section_paths=section_paths(normalized_rows),
                        )
                if cached_tbl.label_text:
                    region["label"] = cached_tbl.label_text
                    table_label_pages.setdefault(cached_tbl.label_text, page_index)
                    pos = {"page": page_index, "region_index": page_table_index, "global_index": global_table_index}
                    table_label_positions.setdefault(cached_tbl.label_text, pos)
                    if cached_tbl.label_number:
                        table_label_pages.setdefault(cached_tbl.label_number, page_index)
                        table_label_positions.setdefault(cached_tbl.label_number, pos)
                table_regions.append(region)

            # 2. Borderless tables from single-pass PdfDocumentContext
            for bt in ctx.get_page_borderless_tables(page_index):
                bt_rect = fitz.Rect(bt.bbox)
                if not bt.rows:
                    continue
                page_table_index += 1
                global_table_index += 1
                borderless_table_count += 1
                col_cnt = max((len(r) for r in bt.rows), default=0)
                table_rects.append(bt_rect)
                table_rows_for_dedupe.append(bt.rows)
                bt_prov = "monthly" if bt.monthly else "borderless"
                bt_struct = build_2d_table_structure(
                    bt.rows,
                    [],
                    len(bt.rows),
                    col_cnt,
                    provenance=bt_prov,
                    explicit_header_rows={0},
                )
                bt_bbox = [
                    float(bt_rect.x0),
                    float(bt_rect.y0),
                    float(bt_rect.x1),
                    float(bt_rect.y1),
                ]
                bt_payload: dict[str, object] = {
                    "kind": "table",
                    "table_id": f"p{page_index}-t{page_table_index}",
                    "page": page_index,
                    "pages": [page_index],
                    "bbox": bt_bbox,
                    "page_bboxes": {page_index: bt_bbox},
                    "rows": bt.rows,
                    "raw_rows": bt.rows,
                    "cells": [],
                    "raw_row_count": len(bt.rows),
                    "col_count": col_cnt,
                    "has_spanning_cells": False,
                    "label": None,
                    "extraction_mode": bt_prov,
                    "provenance": bt_prov,
                    "cells_2d": bt_struct["cells_2d"],
                    "column_paths": bt_struct["column_paths"],
                    "row_paths": bt_struct["row_paths"],
                }
                elements.append((bt_rect.y0, bt_rect.x0, bt_rect.y1, bt_rect.x1, "table", bt_payload))
                table_regions.append(
                    {
                        "table_id": bt_payload["table_id"],
                        "page": page_index,
                        "bbox": bt_payload["bbox"],
                        "row_count": len(bt.rows),
                        "col_count": col_cnt,
                        "extraction_mode": "monthly" if bt.monthly else "borderless",
                    }
                )

            # 3. Cached text blocks: filter tables & running footers, merge same-line fragments
            cached_blocks = page_blocks
            all_lines = [line for block in cached_blocks for line in block.lines]
            notes = margin_notes(all_lines, profile.height, body_font_size)
            regions = layout_pages.get(str(page_index), [])
            if regions:
                notes.update(
                    learned_layout.furniture(
                        all_lines, regions, profile.height, body_font_size
                    )
                )
            page_non_table_lines: list[object] = []
            for block in cached_blocks:
                rect = fitz.Rect(block.bbox)
                if _is_noise_margin_block(
                    rect,
                    page_rect,
                    config.layout_first_skip_top_margin,
                    config.layout_first_skip_bottom_margin,
                ):
                    continue
                # Filter strictly at the line/span level (not whole-block level) so captions,
                # unit annotations, and adjacent column lines grouped into the same PyMuPDF block survive!
                for line in block.lines:
                    line_rect = fitz.Rect(line.bbox)
                    if table_rects:
                        drop_line, _, _ = _should_drop_text_block_for_table_overlap(line_rect, table_rects)
                        if drop_line:
                            continue
                    if id(line) in notes:
                        separated_notes.append(
                            {
                                "page": page_index,
                                "bbox": list(line.bbox),
                                "text": line.text,
                            }
                        )
                        continue
                    if _is_page_margin_footer(
                        line.text,
                        line_rect.y0,
                        line_rect.y1,
                        profile.height,
                        running_furniture,
                        page_index,
                    ):
                        continue
                    page_non_table_lines.append(line)

            cuts = gutters(page_non_table_lines, profile.width)
            if cuts and not profile.is_multicolumn:
                multicolumn_pages.append(page_index)
            merged_lines = _merge_same_line_fragments(page_non_table_lines)
            for line_bbox, line_text, max_size, is_bold in merged_lines:
                line_rect = fitz.Rect(line_bbox)
                if _looks_like_duplicate_table_header(
                    line_text, table_rows_for_dedupe, line_rect, table_rects
                ):
                    continue
                h_level = _infer_heading_level(
                    line_text,
                    max_size,
                    is_bold,
                    body_font_size,
                    heading_size_ranks,
                    toc_level_map,
                    running_furniture=running_furniture,
                )
                if (
                    h_level
                    and regions
                    and not is_bold
                    and line_text.lower() not in toc_level_map
                    and learned_layout.inside_paragraph(line_bbox, regions)
                ):
                    h_level = 0
                if h_level > 0:
                    if prev_heading_level > 0 and h_level > prev_heading_level + 1:
                        h_level = prev_heading_level + 1
                    elif prev_heading_level == 0 and h_level >= 4:
                        h_level = 1
                    prev_heading_level = h_level
                    elements.append(
                        (
                            line_rect.y0,
                            line_rect.x0,
                            line_rect.y1,
                            line_rect.x1,
                            "heading",
                            {"level": h_level, "text": line_text},
                        )
                    )
                elif _FAST_LIST_LINE_RE.match(line_text):
                    elements.append(
                        (
                            line_rect.y0,
                            line_rect.x0,
                            line_rect.y1,
                            line_rect.x1,
                            "list",
                            line_text,
                        )
                    )
                else:
                    elements.append(
                        (
                            line_rect.y0,
                            line_rect.x0,
                            line_rect.y1,
                            line_rect.x1,
                            "text",
                            line_text,
                        )
                    )

            if config.region_ocr and profile.image_boxes:
                from parsing_agent.region_routing import route_images

                elements.extend(
                    route_images(
                        source.path,
                        profile,
                        all_lines,
                        table_rects + [fitz.Rect(r["bbox"]) for r in ocr_regions],
                        config,
                        region_trace,
                    )
                )

            for element in list(elements):
                if element[4] != "table":
                    continue
                payload = element[5]
                if config.layout_first_table_format.lower() == "markdown" and "period_columns" not in payload:
                    raw = payload["raw_rows"]
                    relation = project(payload["rows"])
                    if raw and any("단위" in str(v) or "unit" in str(v).lower() for v in raw[0]):
                        original = project([[_clean_cell(v) for v in r] for r in raw])
                        if original.caption:
                            relation = original
                    if relation.operations:
                        payload.pop("header_paths", None)
                        payload["rows"] = relation.rows
                        payload["col_count"] = len(relation.rows[0])
                        payload["table_operations"] = list(relation.operations)
                        payload["unit_caption"] = relation.caption
                        continue
                split = split_unit(payload["rows"], page_blocks, payload["bbox"])
                if split:
                    unit, payload["rows"] = split
                    payload.pop("header_paths", None)
                    payload["table_operations"] = ["split_unit"]
                    if not any(e[4] == "text" and unit.text in e[5] for e in elements):
                        x, y, x1, y1 = unit.bbox
                        elements.append((y, x, y1, x1, "text", unit.text))
            ordered = (
                order_bands(elements, cuts)
                if cuts
                else _order_page_elements(
                    elements,
                    page_width=profile.width,
                    is_multicolumn=profile.is_multicolumn,
                )
            )
            if regions:
                ranked = learned_layout.rank(ordered, regions)
                if ranked != ordered:
                    ranked_pages.append(page_index)
                ordered = ranked
            ordered = _merge_consecutive_prose_elements(
                ordered,
                page_width=profile.width,
                body_font_size=body_font_size,
            )

            # Check if the first element on this page continues the last table from the previous page!
            page_marker_added = False
            for idx_el, (y0, x0, y1, x1, kind, payload) in enumerate(ordered):
                if (
                    idx_el == 0
                    and kind == "table"
                    and isinstance(payload, dict)
                    and last_table_entry is not None
                    and not payload.get("table_operations")
                    and not last_table_entry.get("table_operations")
                    and "period_columns" not in last_table_entry
                    and "period_columns" not in payload
                    and config.layout_first_merge_multipage_tables
                    and last_table_entry["pages"][-1] == page_index - 1
                    and last_table_entry["col_count"] == payload["col_count"]
                    and y0 <= profile.height * 0.22
                    and not payload.get("label")
                ):
                    new_rows = list(payload["rows"])
                    prev_header = last_table_entry["rows"][0] if last_table_entry["rows"] else []
                    prev_header_norm = [_clean_cell(c).lower() for c in prev_header]
                    first_new_norm = [_clean_cell(c).lower() for c in new_rows[0]] if new_rows else []
                    is_repeated_header = bool(first_new_norm) and first_new_norm == prev_header_norm
                    # Only stitch if it's NOT a brand-new spanned-header table (unless repeating the same header)
                    if is_repeated_header or not payload["has_spanning_cells"]:
                        rows_to_append = new_rows[1:] if is_repeated_header else new_rows
                        last_table_entry["rows"].extend(rows_to_append)
                        last_table_entry.setdefault("source_cells", []).extend(payload.get("source_cells", []))
                        last_table_entry["pages"].append(page_index)
                        page_bboxes = dict(last_table_entry.get("page_bboxes") or {})
                        if payload.get("bbox"):
                            page_bboxes[page_index] = list(payload["bbox"])
                        last_table_entry["page_bboxes"] = page_bboxes
                        appended_row_paths = list(payload.get("row_paths") or [])
                        if not is_repeated_header and payload.get("rows"):
                            # First row of payload was a data row treated as header in 1-page view
                            first_r = [str(c).strip() for c in payload["rows"][0] if str(c).strip()]
                            appended_row_paths = ([first_r[:1]] if first_r else [[]]) + appended_row_paths
                        if isinstance(last_table_entry.get("row_paths"), list):
                            last_table_entry["row_paths"].extend(appended_row_paths)
                        stitched_table_count += 1
                        continue

                if not page_marker_added and ctx.page_count > 1:
                    doc_stream.append({"kind": "page_marker", "page": page_index})
                    page_marker_added = True

                if kind == "table" and isinstance(payload, dict):
                    doc_stream.append(payload)
                    last_table_entry = payload
                elif kind == "heading" and isinstance(payload, dict):
                    doc_stream.append(
                        {
                            "kind": "heading",
                            "page": page_index,
                            "bbox": [float(x0), float(y0), float(x1), float(y1)],
                            "level": payload["level"],
                            "text": payload["text"],
                        }
                    )
                    last_table_entry = None
                else:
                    doc_stream.append(
                        {
                            "kind": kind,
                            "page": page_index,
                            "bbox": [float(x0), float(y0), float(x1), float(y1)],
                            "text": str(payload),
                        }
                    )
                    last_table_entry = None

        # Render final Markdown and compact IR elements from unified doc_stream
        content_parts: list[str] = []
        ir_elements: list[dict[str, object]] = []
        for entry in doc_stream:
            kind = entry["kind"]
            if kind == "page_marker":
                content_parts.append(f"<!-- page {entry['page']} -->")
                continue
            if kind == "heading":
                lvl = int(entry["level"])
                txt = str(entry["text"])
                content_parts.append(f"{'#' * lvl} {txt}")
                ir_elements.append(
                    {
                        "kind": "heading",
                        "page": entry["page"],
                        "bbox": entry["bbox"],
                        "level": lvl,
                        "text": txt,
                    }
                )
            elif kind == "table":
                rows = entry["rows"]
                if (
                    config.layout_first_table_format.lower() == "html"
                    and entry.get("has_spanning_cells")
                    and len(entry.get("pages", [])) == 1
                ):
                    rendered = _rows_to_html(
                        entry["raw_rows"],
                        cells=entry["cells"],
                        row_count=entry["raw_row_count"],
                        col_count=entry["col_count"],
                    )
                else:
                    rendered = _rows_to_markdown(rows)
                if rendered:
                    if entry.get("unit_caption"):
                        content_parts.append(str(entry["unit_caption"]))
                    content_parts.append(rendered)
                    ir_elements.append(
                        {
                            "kind": "table",
                            "table_id": entry["table_id"],
                            **{
                                k: entry[k]
                                for k in ("source_cells", "unit_caption", "table_operations", "header_paths")
                                if entry.get(k)
                            },
                            **(
                                {
                                    "period_columns": entry["period_columns"],
                                    "section_paths": entry["section_paths"],
                                }
                                if "period_columns" in entry
                                else {}
                            ),
                            "page": entry["page"],
                            "pages": list(entry["pages"]),
                            "bbox": entry["bbox"],
                            "page_bboxes": entry.get("page_bboxes"),
                            "headers": list(rows[0]) if rows else [],
                            "rows": [list(r) for r in rows[1:]]
                            if len(rows) > 1
                            else [],
                            "row_count": len(rows),
                            "col_count": entry["col_count"],
                            "has_spanning_cells": bool(entry.get("has_spanning_cells")),
                            "label": entry.get("label"),
                            "cells_2d": entry.get("cells_2d") or [],
                            "column_paths": entry.get("column_paths") or [
                                [p.strip() for p in str(h).split(" / ") if p.strip()]
                                for h in (rows[0] if rows else ())
                            ],
                            "row_paths": entry.get("row_paths") or [],
                            "provenance": entry.get("provenance") or entry.get("extraction_mode"),
                            "text": rendered,
                        }
                    )
            else:
                txt = str(entry["text"])
                content_parts.append(txt)
                ir_elements.append(
                    {
                        "kind": kind,
                        "page": entry["page"],
                        "bbox": entry["bbox"],
                        "text": txt,
                    }
                )

        content = "\n\n".join(part for part in content_parts if part.strip())
        if not content.strip():
            return []
        return [
            ParseCandidate(
                parser_name=self.name,
                content=content,
                format_name="md",
                metadata={
                    "page_count": ctx.page_count,
                    "table_count": len(table_regions),
                    "merged_cell_table_count": merged_cell_table_count,
                    "borderless_table_count": borderless_table_count,
                    "stitched_table_count": stitched_table_count,
                    "borderless_tables_already_applied": True,
                    "multicolumn_pages": multicolumn_pages,
                    "margin_notes": separated_notes,
                    "learned_order_pages": ranked_pages,
                    "region_routes": region_trace,
                    "heavy_pages": sorted(set(heavy_pages)),
                    "layout_engine": "pymupdf-fast",
                    "table_regions": table_regions,
                    "table_label_pages": table_label_pages,
                    "table_label_positions": table_label_positions,
                    "table_format": "markdown",
                    "ir_elements": ir_elements,
                    "ir_content_sha256": hashlib.sha256(content.encode()).hexdigest(),
                },
                source_path=source.path,
            )
        ]


def build_default_parser_registry() -> ParserRegistry:
    return ParserRegistry(
        [
            FastPdfParserAdapter(),
            LayoutFirstPdfParserAdapter(),
            OpenDataLoaderPdfParserAdapter(),
            LocalTextParserAdapter(),
            ExtractedSourceTextParserAdapter(),
            HwpParserAdapter(),
            DocxParserAdapter(),
            PptxParserAdapter(),
            XlsxParserAdapter(),
            OdtParserAdapter(),
            CsvParserAdapter(),
            HtmlParserAdapter(),
            DataParserAdapter(),
            XmlParserAdapter(),
            DoclingPdfParserAdapter(),
        ]
    )
