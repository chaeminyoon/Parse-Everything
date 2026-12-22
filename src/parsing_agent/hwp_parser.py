"""Native lossless Korean Hangul (.hwpx OWPML & .hwp v5 OLE2) parsers with 2D TableIR grounding.

Zero external dependencies (pure Python ``zipfile``, ``xml.etree.ElementTree``, ``struct``, ``zlib``):
- ``.hwpx`` (KS X 6101 OWPML): Parses ``Contents/section*.xml`` paragraphs, outline headings, and
  ``<hp:tbl>`` 2D grids using explicit ``<hp:cellAddr colAddr rowAddr>`` + ``<hp:cellSpan colSpan rowSpan>``
  tags to emit 100% lossless ``cells_2d``, ``column_paths``, ``row_paths``, and flattened Markdown tables.
- ``.hwp`` (Hangul Word Processor 5.0 OLE Compound File): Parses CFBF sectors, MiniFAT/FAT streams,
  ``FileHeader`` compression flags, ``BodyText/Section*`` zlib record streams (``HWPTAG_PARA_TEXT``,
  ``HWPTAG_TABLE``, ``HWPTAG_LIST_HEADER`` 2D cell coordinates & spans), with ``PrvText`` fallback.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import struct
from typing import Any, Sequence
from xml.etree import ElementTree
import zipfile
import zlib

from parsing_agent.config import WorkflowConfig
from parsing_agent.interfaces import ParserAdapter
from parsing_agent.models import DocumentSource, ParseCandidate
from parsing_agent.table_ir import build_2d_table_structure
from parsing_agent.textutil import normalize_markdown_text, rows_to_markdown

_SECTION_XML_RE = re.compile(r"^Contents/section(\d+)\.xml$", re.IGNORECASE)
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_HWP_HEADING_NUM_RE = re.compile(
    r"^(?:제\s*\d+\s*[장절편]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.\s+\S|\d+\.\s+[가-힣A-Za-z]{2,}|\d+\.\d+(?:\.\d+)?\s+[가-힣A-Za-z])"
)

# HWP 5.0 Tag IDs (HWPTAG_BEGIN = 16)
_HWPTAG_PARA_HEADER = 66
_HWPTAG_PARA_TEXT = 67
_HWPTAG_LIST_HEADER = 72
_HWPTAG_CTRL_HEADER = 71
_HWPTAG_TABLE = 77


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _clean_text(text: str) -> str:
    return " ".join((text or "").split()).strip()


def build_2d_table_from_anchored_cells(
    anchored_cells: Sequence[tuple[int, int, int, int, str]],
    *,
    table_id: str,
    provenance: str,
    page: int | None = 1,
) -> tuple[list[list[str]], dict[str, Any]] | None:
    """Convert ``[(row, col, rowspan, colspan, text), ...]`` into ``(markdown_rows, ir_table_dict)``."""
    if not anchored_cells:
        return None
    max_r = max(r + max(1, rs) for r, _c, rs, _cs, _t in anchored_cells)
    max_c = max(c + max(1, cs) for _r, c, _rs, cs, _t in anchored_cells)
    if max_r <= 0 or max_c <= 0:
        return None

    raw_rows: list[list[object]] = [["" for _ in range(max_c)] for _ in range(max_r)]
    cells_flat: list[tuple[float, float, float, float] | None] = [None] * (max_r * max_c)
    source_cells: list[dict[str, Any]] = []

    for r0, c0, rspan_in, cspan_in, txt in anchored_cells:
        rspan = max(1, min(rspan_in, max_r - r0))
        cspan = max(1, min(cspan_in, max_c - c0))
        if not (0 <= r0 < max_r and 0 <= c0 < max_c):
            continue
        cleaned = _clean_text(txt)
        rect = (float(c0 * 100), float(r0 * 30), float((c0 + cspan) * 100), float((r0 + rspan) * 30))
        raw_rows[r0][c0] = cleaned
        source_cells.append(
            {
                "page": page or 1,
                "row": r0,
                "column": c0,
                "row_span": rspan,
                "col_span": cspan,
                "bbox": list(rect),
                "text": cleaned,
            }
        )
        for rr in range(r0, r0 + rspan):
            for cc in range(c0, c0 + cspan):
                cells_flat[rr * max_c + cc] = rect
                if (rr, cc) != (r0, c0):
                    raw_rows[rr][cc] = None

    for r in range(max_r):
        for c in range(max_c):
            if cells_flat[r * max_c + c] is None:
                cells_flat[r * max_c + c] = (
                    float(c * 100),
                    float(r * 30),
                    float((c + 1) * 100),
                    float((r + 1) * 30),
                )

    from parsing_agent.panel_layout import normalize_box_form_rows
    from parsing_agent.parsers import _flatten_merged_table_rows

    header_paths: list[list[str]] = []
    flat_rows = _flatten_merged_table_rows(
        raw_rows,
        cells_flat,
        max_r,
        max_c,
        header_paths=header_paths,
    )
    if not flat_rows:
        return None

    box_rows = normalize_box_form_rows(flat_rows)
    if box_rows is not None:
        flat_rows = box_rows
        structure = build_2d_table_structure(
            flat_rows,
            [],
            len(flat_rows),
            len(flat_rows[0]),
            provenance=f"{provenance}:box_form",
        )
        header_paths = [[h] for h in flat_rows[0]]
    else:
        structure = build_2d_table_structure(
            raw_rows,
            cells_flat,
            max_r,
            max_c,
            provenance=provenance,
        )

    rendered = rows_to_markdown(flat_rows)
    if not rendered:
        return None

    col_cnt = len(flat_rows[0]) if flat_rows else max_c
    ir_dict: dict[str, Any] = {
        "kind": "table",
        "table_id": table_id,
        "page": page,
        "pages": [page] if isinstance(page, int) else [],
        "bbox": None,
        "headers": list(flat_rows[0]),
        "rows": [list(r) for r in flat_rows[1:]],
        "row_count": len(flat_rows),
        "col_count": col_cnt,
        "has_spanning_cells": bool(structure["has_spanning_cells"]),
        "cells_2d": structure["cells_2d"],
        "column_paths": structure["column_paths"],
        "row_paths": structure["row_paths"],
        "header_paths": header_paths if len(header_paths) == col_cnt else structure["column_paths"],
        "source_cells": source_cells,
        "provenance": provenance,
        "text": rendered,
    }
    return flat_rows, ir_dict


# ---------------------------------------------------------------------------
# 1. HWPX (KS X 6101 OWPML ZIP + XML)
# ---------------------------------------------------------------------------


def _hwpx_collect_paragraph_text(p_elem: ElementTree.Element) -> tuple[str, list[ElementTree.Element]]:
    """Extract paragraph text from ``<hp:p>`` without descending into nested ``<hp:tbl>`` elements."""
    texts: list[str] = []
    nested_tables: list[ElementTree.Element] = []

    def _walk(node: ElementTree.Element) -> None:
        lname = _local_name(node.tag)
        if lname == "tbl":
            nested_tables.append(node)
            return
        if lname == "t":
            if node.text:
                texts.append(node.text)
            for child in node:
                cl = _local_name(child.tag)
                if cl in ("lineBreak", "tab"):
                    texts.append(" ")
                if child.tail:
                    texts.append(child.tail)
            return
        if lname in ("lineBreak", "tab"):
            texts.append(" ")
        for child in node:
            _walk(child)

    _walk(p_elem)
    return _clean_text("".join(texts)), nested_tables


def _hwpx_parse_table_cells(tbl_elem: ElementTree.Element) -> list[tuple[int, int, int, int, str]]:
    anchored: list[tuple[int, int, int, int, str]] = []
    occupied: set[tuple[int, int]] = set()
    r_fallback = 0
    for tr in tbl_elem:
        if _local_name(tr.tag) != "tr":
            continue
        c_fallback = 0
        for tc in tr:
            if _local_name(tc.tag) != "tc":
                continue
            r_addr: int | None = None
            c_addr: int | None = None
            r_span = 1
            c_span = 1
            cell_paras: list[str] = []
            for child in tc:
                cl = _local_name(child.tag)
                if cl == "cellAddr":
                    for k, v in child.attrib.items():
                        kl = _local_name(k)
                        if kl == "rowAddr" and str(v).isdigit():
                            r_addr = int(v)
                        elif kl == "colAddr" and str(v).isdigit():
                            c_addr = int(v)
                elif cl == "cellSpan":
                    for k, v in child.attrib.items():
                        kl = _local_name(k)
                        if kl == "rowSpan" and str(v).isdigit():
                            r_span = max(1, int(v))
                        elif kl == "colSpan" and str(v).isdigit():
                            c_span = max(1, int(v))
                elif cl == "subList":
                    for sub_child in child:
                        if _local_name(sub_child.tag) == "p":
                            ptxt, _ = _hwpx_collect_paragraph_text(sub_child)
                            if ptxt:
                                cell_paras.append(ptxt)
            if r_addr is None or c_addr is None:
                while (r_fallback, c_fallback) in occupied:
                    c_fallback += 1
                r_addr = r_fallback if r_addr is None else r_addr
                c_addr = c_fallback if c_addr is None else c_addr
            for rr in range(r_addr, r_addr + r_span):
                for cc in range(c_addr, c_addr + c_span):
                    occupied.add((rr, cc))
            c_fallback = c_addr + c_span
            anchored.append((r_addr, c_addr, r_span, c_span, " ".join(cell_paras)))
        r_fallback += 1
    return anchored


def _infer_korean_heading_level(text: str, p_elem: ElementTree.Element | None = None) -> int | None:
    if p_elem is not None:
        for k, v in p_elem.attrib.items():
            if _local_name(k) == "styleIDRef" and str(v).isdigit():
                # Common Hancom outline style IDs often map small integers when paired with outline prefix
                pass
    if len(text) > 95:
        return None
    if re.match(r"^제\s*\d+\s*[장편]\b", text) or re.match(r"^[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.\s+\S", text):
        return 1
    if re.match(r"^\d+\.\s+[가-힣A-Za-z]{2,}", text) and not text.endswith(("다.", "요.", "음.", "함.")):
        return 2
    if re.match(r"^\d+\.\d+(?:\.\d+)?\s+[가-힣A-Za-z]", text) and not text.endswith(("다.", "요.")):
        return 3
    return None


def parse_hwpx(path: Path) -> tuple[str, str, dict[str, Any]]:
    """Parse ``.hwpx`` archive into ``(markdown, plain_text, metadata_with_ir_elements)``."""
    md_parts: list[str] = []
    plain_parts: list[str] = []
    ir_elements: list[dict[str, Any]] = []
    stats = {"section_count": 0, "paragraph_count": 0, "heading_count": 0, "table_count": 0}

    with zipfile.ZipFile(path) as archive:
        section_files = sorted(
            (name for name in archive.namelist() if _SECTION_XML_RE.match(name)),
            key=lambda n: int(_SECTION_XML_RE.match(n).group(1)),  # type: ignore[union-attr]
        )
        stats["section_count"] = len(section_files)
        for sec_idx, sec_name in enumerate(section_files, start=1):
            root = ElementTree.fromstring(archive.read(sec_name))
            for child in root:
                lname = _local_name(child.tag)
                if lname == "p":
                    ptxt, nested_tbls = _hwpx_collect_paragraph_text(child)
                    if ptxt:
                        h_lvl = _infer_korean_heading_level(ptxt, child)
                        if h_lvl is not None:
                            md_line = f"{'#' * h_lvl} {ptxt}"
                            md_parts.append(md_line)
                            plain_parts.append(ptxt)
                            ir_elements.append(
                                {
                                    "kind": "heading",
                                    "page": sec_idx,
                                    "bbox": None,
                                    "level": h_lvl,
                                    "text": ptxt,
                                }
                            )
                            stats["heading_count"] += 1
                        else:
                            md_parts.append(ptxt)
                            plain_parts.append(ptxt)
                            ir_elements.append(
                                {
                                    "kind": "text",
                                    "page": sec_idx,
                                    "bbox": None,
                                    "text": ptxt,
                                }
                            )
                            stats["paragraph_count"] += 1
                    for tbl_el in nested_tbls:
                        stats["table_count"] += 1
                        tid = f"s{sec_idx}-t{stats['table_count']}"
                        built = build_2d_table_from_anchored_cells(
                            _hwpx_parse_table_cells(tbl_el),
                            table_id=tid,
                            provenance="hwpx_native",
                            page=sec_idx,
                        )
                        if built is not None:
                            flat_rows, ir_tbl = built
                            md_parts.append(ir_tbl["text"])
                            plain_parts.extend(" ".join(c for c in r if c) for r in flat_rows)
                            ir_elements.append(ir_tbl)
                elif lname == "tbl":
                    stats["table_count"] += 1
                    tid = f"s{sec_idx}-t{stats['table_count']}"
                    built = build_2d_table_from_anchored_cells(
                        _hwpx_parse_table_cells(child),
                        table_id=tid,
                        provenance="hwpx_native",
                        page=sec_idx,
                    )
                    if built is not None:
                        flat_rows, ir_tbl = built
                        md_parts.append(ir_tbl["text"])
                        plain_parts.extend(" ".join(c for c in r if c) for r in flat_rows)
                        ir_elements.append(ir_tbl)

    markdown = normalize_markdown_text("\n\n".join(p for p in md_parts if p.strip())).strip()
    plain = normalize_markdown_text("\n".join(p for p in plain_parts if p.strip())).strip()
    meta: dict[str, Any] = {
        **stats,
        "ir_elements": ir_elements,
        "ir_content_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
    }
    return markdown, plain, meta


# ---------------------------------------------------------------------------
# 2. HWP v5.0 (OLE2 Compound File Binary Format + zlib Tag Records)
# ---------------------------------------------------------------------------


class _MiniOleReader:
    """Minimal pure-Python MS-CFB (OLE2) stream reader for HWP 5.0 files."""

    _ENDOFCHAIN = 0xFFFFFFFE
    _FREESECT = 0xFFFFFFFF

    def __init__(self, data: bytes) -> None:
        if len(data) < 512 or data[:8] != _OLE_MAGIC:
            raise ValueError("Not a valid OLE2 Compound File")
        self._data = data
        sec_shift = struct.unpack_from("<H", data, 30)[0]
        mini_shift = struct.unpack_from("<H", data, 32)[0]
        self._sec_size = 1 << sec_shift
        self._mini_size = 1 << mini_shift
        num_fat = struct.unpack_from("<I", data, 44)[0]
        first_dir = struct.unpack_from("<I", data, 48)[0]
        self._mini_cutoff = struct.unpack_from("<I", data, 56)[0]
        first_minifat = struct.unpack_from("<I", data, 60)[0]
        num_minifat = struct.unpack_from("<I", data, 64)[0]
        first_difat = struct.unpack_from("<I", data, 68)[0]
        num_difat = struct.unpack_from("<I", data, 72)[0]

        difat = list(struct.unpack_from("<109I", data, 76))
        cur_difat = first_difat
        per_difat = (self._sec_size // 4) - 1
        for _ in range(num_difat):
            if cur_difat >= self._ENDOFCHAIN:
                break
            off = self._sec_offset(cur_difat)
            entries = struct.unpack_from(f"<{per_difat + 1}I", data, off)
            difat.extend(entries[:-1])
            cur_difat = entries[-1]

        fat: list[int] = []
        ints_per_sec = self._sec_size // 4
        for sec_id in difat[:num_fat]:
            if sec_id >= self._ENDOFCHAIN:
                continue
            off = self._sec_offset(sec_id)
            fat.extend(struct.unpack_from(f"<{ints_per_sec}I", data, off))
        self._fat = fat

        dir_bytes = self._read_chain(first_dir)
        self.entries: dict[str, tuple[int, int]] = {}
        root_start = self._ENDOFCHAIN
        root_size = 0
        raw_nodes: list[tuple[str, int, int, int, int, int]] = []
        for idx in range(0, len(dir_bytes), 128):
            chunk = dir_bytes[idx : idx + 128]
            if len(chunk) < 128:
                break
            name_len = struct.unpack_from("<H", chunk, 64)[0]
            obj_type = chunk[66]
            left_id, right_id, child_id = struct.unpack_from("<iii", chunk, 68)
            start_sec = struct.unpack_from("<I", chunk, 116)[0]
            size_lo = struct.unpack_from("<I", chunk, 120)[0]
            if self._sec_size >= 4096:
                size_lo = struct.unpack_from("<Q", chunk, 120)[0]
            name = chunk[: max(0, name_len - 2)].decode("utf-16le", errors="ignore") if name_len >= 2 else ""
            if obj_type == 5:
                root_start, root_size = start_sec, size_lo
            raw_nodes.append((name, obj_type, left_id, right_id, child_id, idx // 128))
            if obj_type == 2 and name:
                self.entries[name] = (start_sec, size_lo)

        # Traverse RB-tree children of storages so paths like "BodyText/Section0" are indexed
        node_meta = {
            idx // 128: (
                dir_bytes[idx : idx + max(0, struct.unpack_from("<H", dir_bytes, idx + 64)[0] - 2)].decode("utf-16le", errors="ignore"),
                dir_bytes[idx + 66],
                *struct.unpack_from("<iii", dir_bytes, idx + 68),
                struct.unpack_from("<I", dir_bytes, idx + 116)[0],
                struct.unpack_from("<I", dir_bytes, idx + 120)[0],
            )
            for idx in range(0, len(dir_bytes) - 127, 128)
        }

        def _walk_tree(node_id: int, prefix: str, visited: set[int]) -> None:
            if node_id < 0 or node_id in visited or node_id not in node_meta:
                return
            visited.add(node_id)
            nm, otype, lid, rid, cid, ssec, sz = node_meta[node_id]
            _walk_tree(lid, prefix, visited)
            full = f"{prefix}/{nm}" if prefix else nm
            if otype == 1 and cid >= 0:
                _walk_tree(cid, full, visited)
            elif otype == 2 and nm:
                self.entries[full] = (ssec, sz)
            _walk_tree(rid, prefix, visited)

        if 0 in node_meta and node_meta[0][4] >= 0:
            _walk_tree(node_meta[0][4], "", set())

        self._minifat: list[int] = []
        if num_minifat > 0 and first_minifat < self._ENDOFCHAIN:
            mf_bytes = self._read_chain(first_minifat)
            self._minifat = list(struct.unpack_from(f"<{len(mf_bytes) // 4}I", mf_bytes, 0))
        self._mini_stream = self._read_chain(root_start, root_size) if root_start < self._ENDOFCHAIN else b""

    def _sec_offset(self, sec_id: int) -> int:
        return (sec_id + 1) * self._sec_size

    def _read_chain(self, start_sec: int, max_size: int | None = None) -> bytes:
        out = bytearray()
        cur = start_sec
        seen: set[int] = set()
        while cur < self._ENDOFCHAIN and cur not in seen and cur < len(self._fat):
            seen.add(cur)
            off = self._sec_offset(cur)
            out.extend(self._data[off : off + self._sec_size])
            if max_size is not None and len(out) >= max_size:
                return bytes(out[:max_size])
            cur = self._fat[cur]
        return bytes(out[:max_size]) if max_size is not None else bytes(out)

    def _read_mini_chain(self, start_sec: int, size: int) -> bytes:
        out = bytearray()
        cur = start_sec
        seen: set[int] = set()
        while cur < self._ENDOFCHAIN and cur not in seen and cur < len(self._minifat):
            seen.add(cur)
            off = cur * self._mini_size
            out.extend(self._mini_stream[off : off + self._mini_size])
            if len(out) >= size:
                return bytes(out[:size])
            cur = self._minifat[cur]
        return bytes(out[:size])

    def read_stream(self, name: str) -> bytes | None:
        if name not in self.entries:
            return None
        start_sec, size = self.entries[name]
        if size == 0:
            return b""
        if size < self._mini_cutoff and self._mini_stream:
            return self._read_mini_chain(start_sec, size)
        return self._read_chain(start_sec, size)


def _decode_hwp5_para_text(payload: bytes) -> str:
    """Decode HWP 5.0 ``HWPTAG_PARA_TEXT`` UTF-16LE buffer, skipping 8-wchar control blocks."""
    chars: list[str] = []
    idx = 0
    limit = len(payload) - 1
    # Extended/Inline 16-byte (8 wchar) controls in HWP 5.0
    extended_controls = {1, 2, 3, 4, 5, 6, 7, 8, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23}
    while idx < limit:
        code = struct.unpack_from("<H", payload, idx)[0]
        if code in extended_controls:
            idx += 16
            continue
        if code in (9,):
            chars.append(" ")
            idx += 16
            continue
        if code in (10, 13):
            chars.append(" ")
            idx += 2
            continue
        if code < 32:
            idx += 2
            continue
        chars.append(chr(code))
        idx += 2
    return _clean_text("".join(chars))


def _iter_hwp5_records(stream: bytes):
    pos = 0
    n = len(stream)
    while pos + 4 <= n:
        hdr = struct.unpack_from("<I", stream, pos)[0]
        pos += 4
        tag_id = hdr & 0x3FF
        level = (hdr >> 10) & 0x3FF
        size = (hdr >> 20) & 0xFFF
        if size == 0xFFF:
            if pos + 4 > n:
                break
            size = struct.unpack_from("<I", stream, pos)[0]
            pos += 4
        if pos + size > n:
            break
        yield tag_id, level, stream[pos : pos + size]
        pos += size


def parse_hwp5(path: Path) -> tuple[str, str, dict[str, Any]]:
    """Parse binary HWP 5.0 OLE2 document into ``(markdown, plain_text, metadata)``."""
    raw = path.read_bytes()
    # HWPML / HWPX disguised with .hwp extension
    if zipfile.is_zipfile(path):
        return parse_hwpx(path)
    ole = _MiniOleReader(raw)
    fh = ole.read_stream("FileHeader") or b""
    compressed = bool(len(fh) >= 40 and (struct.unpack_from("<I", fh, 36)[0] & 0x01))
    encrypted = bool(len(fh) >= 40 and (struct.unpack_from("<I", fh, 36)[0] & 0x02))
    if encrypted:
        raise ValueError("Encrypted HWP 5.0 documents cannot be parsed without decryption key")

    section_names = sorted(
        (k for k in ole.entries if k.startswith("BodyText/Section")),
        key=lambda k: int(re.sub(r"\D+", "", k) or "0"),
    )
    md_parts: list[str] = []
    plain_parts: list[str] = []
    ir_elements: list[dict[str, Any]] = []
    stats = {"section_count": len(section_names), "paragraph_count": 0, "heading_count": 0, "table_count": 0}

    for sec_idx, sec_name in enumerate(section_names, start=1):
        sec_bytes = ole.read_stream(sec_name) or b""
        if not sec_bytes:
            continue
        if compressed:
            try:
                sec_bytes = zlib.decompress(sec_bytes, -15)
            except zlib.error:
                try:
                    sec_bytes = zlib.decompress(sec_bytes)
                except zlib.error:
                    continue

        active_table: dict[str, Any] | None = None

        def _flush_table() -> None:
            nonlocal active_table
            if active_table is None:
                return
            cells = active_table["cells"]
            active_table = None
            if not cells:
                return
            stats["table_count"] += 1
            tid = f"hwp-s{sec_idx}-t{stats['table_count']}"
            built = build_2d_table_from_anchored_cells(
                cells,
                table_id=tid,
                provenance="hwp5_native",
                page=sec_idx,
            )
            if built is not None:
                flat_rows, ir_tbl = built
                md_parts.append(ir_tbl["text"])
                plain_parts.extend(" ".join(c for c in r if c) for r in flat_rows)
                ir_elements.append(ir_tbl)

        for tag_id, level, payload in _iter_hwp5_records(sec_bytes):
            if active_table is not None and level <= active_table["base_level"] and tag_id == _HWPTAG_PARA_HEADER:
                _flush_table()

            if tag_id == _HWPTAG_TABLE and len(payload) >= 8:
                _flush_table()
                r_cnt, c_cnt = struct.unpack_from("<HH", payload, 4)
                active_table = {
                    "base_level": level - 1,
                    "row_count": r_cnt,
                    "col_count": c_cnt,
                    "cells": [],
                    "cur_cell": None,
                }
                continue

            if active_table is not None and tag_id == _HWPTAG_LIST_HEADER and len(payload) >= 16:
                # In HWP 5.0 table cell LIST_HEADER: common 8-byte list header (para_count:2, pad:2, attr:4)
                # followed by cell attributes: colAddr(H), rowAddr(H), colSpan(H), rowSpan(H) at offset 8 (or 6 in older rev)
                c_addr, r_addr, c_span, r_span = struct.unpack_from("<HHHH", payload, 8)
                if not (
                    0 <= c_addr < max(active_table["col_count"], 1)
                    and 0 <= r_addr < max(active_table["row_count"], 1)
                    and 1 <= c_span <= 64
                    and 1 <= r_span <= 500
                ):
                    c_addr, r_addr, c_span, r_span = struct.unpack_from("<HHHH", payload, 6)
                cell_entry = [int(r_addr), int(c_addr), max(1, int(r_span)), max(1, int(c_span)), ""]
                active_table["cells"].append(cell_entry)
                active_table["cur_cell"] = cell_entry
                continue

            if tag_id == _HWPTAG_PARA_TEXT:
                txt = _decode_hwp5_para_text(payload)
                if not txt:
                    continue
                if active_table is not None and active_table.get("cur_cell") is not None:
                    cur = active_table["cur_cell"]
                    cur[4] = f"{cur[4]} {txt}".strip() if cur[4] else txt
                else:
                    h_lvl = _infer_korean_heading_level(txt)
                    if h_lvl is not None:
                        md_parts.append(f"{'#' * h_lvl} {txt}")
                        plain_parts.append(txt)
                        ir_elements.append({"kind": "heading", "page": sec_idx, "bbox": None, "level": h_lvl, "text": txt})
                        stats["heading_count"] += 1
                    else:
                        md_parts.append(txt)
                        plain_parts.append(txt)
                        ir_elements.append({"kind": "text", "page": sec_idx, "bbox": None, "text": txt})
                        stats["paragraph_count"] += 1

        _flush_table()

    # Fallback to PrvText preview stream if BodyText yielded nothing
    if not md_parts:
        prv = ole.read_stream("PrvText")
        if prv:
            prv_txt = prv.decode("utf-16le", errors="ignore").replace("\r\n", "\n").strip()
            for ln in prv_txt.splitlines():
                cleaned = _clean_text(ln)
                if cleaned:
                    md_parts.append(cleaned)
                    plain_parts.append(cleaned)
                    ir_elements.append({"kind": "text", "page": 1, "bbox": None, "text": cleaned})

    markdown = normalize_markdown_text("\n\n".join(p for p in md_parts if p.strip())).strip()
    plain = normalize_markdown_text("\n".join(p for p in plain_parts if p.strip())).strip()
    meta = {
        **stats,
        "ir_elements": ir_elements,
        "ir_content_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
    }
    return markdown, plain, meta


def parse_hwp_any(path: Path) -> tuple[str, str, dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".hwpx" or zipfile.is_zipfile(path):
        return parse_hwpx(path)
    return parse_hwp5(path)


def extract_hwp_text(path: Path) -> str:
    return parse_hwp_any(path)[1]


class HwpParserAdapter(ParserAdapter):
    """Native lossless parser adapter for Korean ``.hwpx`` and ``.hwp`` documents."""

    name = "hwp-structured"

    def parse(self, source: DocumentSource, config: WorkflowConfig) -> list[ParseCandidate]:
        if source.path.suffix.lower() not in (".hwpx", ".hwp"):
            return []
        markdown, _, meta = parse_hwp_any(source.path)
        if not markdown.strip():
            return []
        return [
            ParseCandidate(
                parser_name=self.name,
                content=markdown,
                format_name=config.output_format,
                metadata={"media_type": source.media_type, **meta},
                source_path=source.path,
            )
        ]
