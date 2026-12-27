"""2-Stage Page-Targeted Partial Re-Parsing for defective/uncertain PDF pages.

Instead of re-parsing an entire 100-page document when only a few pages trigger
``human_review``, this module identifies ONLY the specific problematic pages
(e.g. pages with low cell-level TEDS-lite, raster/scanned pages, or reading-order
glitches), re-parses ONLY those pages with the best available local secondary
engine (Docling subset -> Apple Vision OCR -> PyMuPDF find_tables recovery),
splices the recovered pages back in, and lets the caller verify & rollback if
quality does not strictly improve.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
import sys
from typing import Any

import fitz

from parsing_agent.config import WorkflowConfig
from parsing_agent.docling_parser import DoclingPdfParserAdapter, docling_available
from parsing_agent.filetype import is_pdf_source
from parsing_agent.models import DocumentSource, EvaluationMetrics, ParseCandidate
from parsing_agent.pdf_context import _FITZ_LOCK, get_pdf_context
from parsing_agent.table_metrics import _extract_candidate_grids, teds_lite_best_offset
from parsing_agent.textutil import rows_to_markdown
from parsing_agent.verification import HumanReviewDecision

_PAGE_SPLIT_RE = re.compile(r"(<!--\s*page\s+(\d+)\s*-->)")


def select_problematic_pages(
    source: DocumentSource,
    candidate: ParseCandidate,
    metrics: EvaluationMetrics,
    decision: HumanReviewDecision,
    *,
    max_pages: int = 4,
) -> list[int]:
    """Select only the specific 1-based page numbers that caused ``human_review``."""
    if not is_pdf_source(source) or not source.path.exists() or decision.auto_processable:
        return []

    ctx = get_pdf_context(source.path)
    reasons = set(decision.review_reasons)
    ranked_pages: list[tuple[int, int]] = []  # (priority, page_num)
    seen: set[int] = set()

    def _add(priority: int, page_num: int) -> None:
        if 1 <= page_num <= ctx.page_count and page_num not in seen:
            seen.add(page_num)
            ranked_pages.append((priority, page_num))

    for conflict in decision.invariants.get("numeric_conflicts", []):
        if conflict.get("page"):
            _add(0, conflict["page"])

    # 1. Raster / scanned pages when raster blindness guard fired
    if "high_raster_image_content" in reasons:
        for prof in ctx.page_profiles:
            if "possible_scanned_page" in prof.heavy_reasons or "high_raster_content" in prof.heavy_reasons:
                _add(0, prof.page_number)

    # 2. Pages whose ruled tables scored poorly (< 0.80 TEDS-lite) against candidate tables
    if reasons & {"low_table_cell_similarity", "broken_header_numeric_binding", "inconsistent_table_columns"}:
        cand_grids = _extract_candidate_grids(candidate.content)
        for tbl in ctx.get_ruled_tables(max_pages=None):
            if len(tbl.normalized_grid) < 2:
                continue
            best = max((teds_lite_best_offset(tbl.normalized_grid, cg) for cg in cand_grids), default=0.0)
            if best < 0.80:
                _add(1, tbl.page_number)

    # 3. Multicolumn pages when reading_order_error fired
    if "reading_order_error" in reasons:
        for prof in ctx.page_profiles:
            if prof.is_multicolumn:
                _add(2, prof.page_number)

    ranked_pages.sort(key=lambda item: (item[0], item[1]))
    return [page_num for _, page_num in ranked_pages[: max(0, max_pages)]]


def _reconstruct_markdown_from_vision_annotations(
    annotations: list[Any],
    *,
    page_width: float,
    page_height: float,
) -> str | None:
    """Reconstruct structured 2D Markdown tables + reading-ordered prose from Apple Vision bbox spans."""
    from parsing_agent.borderless_tables import (
        _WordBox,
        _assign_words_to_bands,
        _build_visual_lines,
        _collect_candidate_runs,
        _compute_column_bands,
        _estimate_gutter_threshold,
        _group_words_into_lines,
        _passes_table_guards,
    )

    words: list[_WordBox] = []
    fallback_lines: list[str] = []
    for item in annotations:
        if not item:
            continue
        txt = str(item[0] or "").strip()
        if not txt:
            continue
        fallback_lines.append(txt)
        box = item[2] if len(item) >= 3 else None
        if isinstance(box, (list, tuple)) and len(box) == 4 and page_width > 0 and page_height > 0:
            nx, ny, nw, nh = float(box[0]), float(box[1]), float(box[2]), float(box[3])
            # Apple Vision normalized bbox uses bottom-left origin: convert to top-down PDF pt coords
            x0 = max(0.0, nx * page_width)
            x1 = min(page_width, (nx + nw) * page_width)
            y0 = max(0.0, (1.0 - (ny + nh)) * page_height)
            y1 = min(page_height, (1.0 - ny) * page_height)
            if x1 > x0 and y1 > y0:
                # Split multi-space OCR chunks proportionally so column projection sees individual cells
                chunks = [c for c in re.split(r"\s{2,}", txt) if c.strip()]
                if len(chunks) > 1:
                    total_chars = max(1, sum(len(c) for c in chunks))
                    cursor_x = x0
                    span_w = x1 - x0
                    for idx_c, ch in enumerate(chunks):
                        cw = span_w * (len(ch) / total_chars)
                        cx0 = cursor_x
                        cx1 = min(x1, cursor_x + cw * 0.92) if idx_c + 1 < len(chunks) else x1
                        if cx1 > cx0:
                            words.append(_WordBox(x0=cx0, y0=y0, x1=cx1, y1=y1, text=ch.strip()))
                        cursor_x += cw
                else:
                    words.append(_WordBox(x0=x0, y0=y0, x1=x1, y1=y1, text=txt))

    if len(words) < 6:
        return "\n\n".join(fallback_lines).strip() or None

    word_lines = _group_words_into_lines(words, y_tolerance=4.5)
    gutter = _estimate_gutter_threshold(word_lines)
    visual_lines = _build_visual_lines(word_lines, gutter)
    runs = _collect_candidate_runs(visual_lines)

    table_line_ids: set[int] = set()
    elements: list[tuple[float, str]] = []
    for run in runs:
        bands = _compute_column_bands(run, min_gap=8.0)
        if len(bands) < 2:
            continue
        t_rows = _assign_words_to_bands(run, bands)
        if len(bands) >= 3 and _passes_table_guards(t_rows, len(bands)):
            md_tbl = rows_to_markdown(t_rows)
            if md_tbl:
                elements.append((run[0].cy, md_tbl))
                for vl in run:
                    table_line_ids.add(id(vl))

    for vl in visual_lines:
        if id(vl) in table_line_ids:
            continue
        line_str = " ".join(w.text for w in vl.words).strip()
        if line_str:
            elements.append((vl.cy, line_str))

    elements.sort(key=lambda pair: pair[0])
    return "\n\n".join(item[1] for item in elements).strip() or None


def _ocr_page_with_apple_vision(pdf_path: Path, page_number: int) -> str | None:
    """Optional macOS Apple Vision OCR for a single raster/scanned page with 2D table layout recovery."""
    if sys.platform != "darwin":
        return None
    try:
        from ocrmac import ocrmac as ocrmac_mod
        from PIL import Image
    except Exception:
        return None
    try:
        with fitz.open(pdf_path) as doc:
            page = doc.load_page(page_number - 1)
            page_w, page_h = float(page.rect.width), float(page.rect.height)
            pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        annotations = ocrmac_mod.OCR(img, language_preference=["ko-KR", "en-US"]).recognize()
        return _reconstruct_markdown_from_vision_annotations(
            annotations, page_width=page_w, page_height=page_h
        )
    except Exception:
        return None


def _reparse_page_with_tatr(
    pdf_path: Path,
    page_number: int,
    config: WorkflowConfig,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Tier 2 local Table Transformer + batched cell OCR recovery for a single PDF page."""
    if not config.image_table_models or not config.image_table_inline_recovery:
        return None, []
    try:
        from parsing_agent.image_tables import analyze
        from parsing_agent.table_ir import tatr_table_to_ir_payload

        ocr_lang = config.image_table_ocr_lang or (config.ocr_languages if config.ocr_enabled else "kor+eng")
        visual = analyze(
            pdf_path,
            config.image_table_models,
            max_pages=1,
            max_tables=config.image_table_max_tables,
            ocr_lang=ocr_lang,
            pages=[page_number],
            ocr_backend=config.image_table_ocr_backend,
            vlm_base_url=config.ocr_vlm_base_url,
            vlm_model=config.ocr_vlm_model,
            vlm_timeout=config.ocr_vlm_timeout_seconds,
        )
    except Exception:
        return None, []

    ir_tables: list[dict[str, Any]] = []
    table_rects: list[fitz.Rect] = []
    elements: list[tuple[float, float, str]] = []
    for reg_idx, t_dict in enumerate(visual.get("tables") or (), start=1):
        ir_payload = tatr_table_to_ir_payload(t_dict, page_number=page_number, region_index=reg_idx)
        if ir_payload is None:
            continue
        all_rows = [ir_payload["headers"], *ir_payload["rows"]] if ir_payload["headers"] else ir_payload["rows"]
        non_empty = sum(1 for r in all_rows for c in r if str(c).strip())
        if non_empty < 2:
            continue
        md = rows_to_markdown(all_rows)
        if not md:
            continue
        ir_payload["text"] = md
        ir_tables.append(ir_payload)
        tbbox = ir_payload.get("bbox")
        if isinstance(tbbox, list) and len(tbbox) == 4:
            r = fitz.Rect(tbbox)
            table_rects.append(r)
            elements.append((r.y0, r.x0, md))
        else:
            elements.append((float(reg_idx * 100), 0.0, md))

    if not ir_tables:
        return None, []

    # Merge with surviving non-overlapping digital text blocks on the same page
    try:
        with fitz.open(pdf_path) as doc:
            page = doc.load_page(page_number - 1)
            for block in page.get_text("blocks"):
                if (block[6] if len(block) > 6 else 0) != 0:
                    continue
                txt = " ".join(str(block[4] or "").split()).strip()
                if not txt:
                    continue
                r = fitz.Rect(block[:4])
                if any((r & tr).get_area() / max(r.get_area(), 1.0) >= 0.55 for tr in table_rects):
                    continue
                elements.append((r.y0, r.x0, txt))
    except Exception:
        pass

    elements.sort(key=lambda item: (round(item[0], 1), item[1]))
    return ("\n\n".join(item[2] for item in elements).strip() or None), ir_tables


def _reparse_page_with_find_tables(pdf_path: Path, page_number: int) -> str | None:
    """Secondary single-page recovery using PyMuPDF's native ``page.find_tables()``."""
    from parsing_agent.parsers import _flatten_merged_table_rows

    try:
        context = get_pdf_context(pdf_path)
        with _FITZ_LOCK, fitz.open(pdf_path) as doc:
            page = doc.load_page(page_number - 1)
            elements: list[tuple[float, float, str]] = []
            table_rects: list[fitz.Rect] = []
            if hasattr(page, "find_tables"):
                for tbl in context.native_tables(page):
                    if not getattr(tbl, "bbox", None):
                        continue
                    rows = tbl.extract() or []
                    if not rows:
                        continue
                    col_cnt = getattr(tbl, "col_count", None) or max(len(r) for r in rows)
                    cells = list(getattr(tbl, "cells", ()) or ())
                    cleaned = _flatten_merged_table_rows(rows, cells, len(rows), col_cnt)
                    if len(cleaned) >= 2:
                        md = rows_to_markdown(cleaned)
                        if md:
                            r = fitz.Rect(tbl.bbox)
                            table_rects.append(r)
                            elements.append((r.y0, r.x0, md))
            for block in page.get_text("blocks"):
                if (block[6] if len(block) > 6 else 0) != 0:
                    continue
                txt = " ".join(str(block[4] or "").split()).strip()
                if not txt:
                    continue
                r = fitz.Rect(block[:4])
                if any((r & tr).get_area() / max(r.get_area(), 1.0) >= 0.6 for tr in table_rects):
                    continue
                elements.append((r.y0, r.x0, txt))
            elements.sort(key=lambda item: (round(item[0], 1), item[1]))
            return "\n\n".join(item[2] for item in elements).strip() or None
    except Exception:
        return None


def _replace_page_sections(content: str, replacements: dict[int, str], *, page_count: int) -> str:
    """Splice re-parsed page bodies back into ``<!-- page N -->`` sections."""
    if not replacements:
        return content
    if page_count == 1 and 1 in replacements and "<!-- page " not in content:
        return replacements[1]

    parts = _PAGE_SPLIT_RE.split(content)
    if len(parts) < 3:
        return content
    # parts layout: [prefix, marker1, pnum1, body1, marker2, pnum2, body2, ...]
    rebuilt: list[str] = [parts[0]]
    idx = 1
    while idx + 2 < len(parts):
        marker, pnum_str, body = parts[idx], parts[idx + 1], parts[idx + 2]
        pnum = int(pnum_str)
        if pnum in replacements and replacements[pnum].strip():
            rebuilt.append(f"{marker}\n\n{replacements[pnum].strip()}\n\n")
        else:
            rebuilt.append(f"{marker}{body}")
        idx += 3
    return "".join(rebuilt).strip() + ("\n" if content.endswith("\n") else "")


def vision_retry(path, number, config, source_text):
    """Opt-in raster transcription. Discard uncertain or numerically inconsistent output."""
    from collections import Counter
    from tempfile import TemporaryDirectory
    from parsing_agent.ocr import run_vlm_ocr

    if not config.vision_page_retry or not (
        config.judge_api_key or config.ocr_vlm_base_url
    ):
        return None
    with TemporaryDirectory() as folder:
        image = Path(folder) / "page.png"
        with _FITZ_LOCK, fitz.open(path) as doc:
            page = doc[number - 1]
            scale = min(2, 1800 / max(page.rect.width, page.rect.height))
            page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).save(
                str(image)
            )
        result = run_vlm_ocr(
            input_path=image, output_dir=Path(folder), config=config, page_count=1
        )
        text = (result.text or "").strip()
        is_scanned_page = not (source_text or "").strip()
        min_conf = (
            max(0.75, min(0.85, config.ocr_min_confidence))
            if is_scanned_page
            else 0.9
        )
        if (
            not result.applied
            or not text
            or _PAGE_SPLIT_RE.search(text)
            or result.metadata.get("ocr_illegible_count")
            or result.metadata.get("ocr_mean_confidence", 0) < min_conf
        ):
            return None

        def quantities(value):
            return Counter(re.findall(r"[+−-]?\d+(?:,\d{3})*(?:\.\d+)?%?", value))

        if not is_scanned_page and quantities(text) != quantities(source_text):
            return None
        return text


def reparse_problematic_pages(
    source: DocumentSource,
    candidate: ParseCandidate,
    page_numbers: list[int],
    config: WorkflowConfig,
) -> tuple[ParseCandidate | None, dict[str, Any]]:
    """Run targeted secondary-engine re-parsing on ONLY ``page_numbers``."""
    if not page_numbers or not is_pdf_source(source) or not source.path.exists():
        return None, {"attempted": False, "pages": [], "engine": None}

    ctx = get_pdf_context(source.path)
    replacements: dict[int, str] = {}
    engine_used: str | None = None

    if config.vision_page_retry:
        for number in page_numbers[: config.page_reparse_max_pages]:
            if not 1 <= number <= ctx.page_count:
                continue
            try:
                retry = vision_retry(
                    source.path, number, config, ctx.page_texts[number - 1]
                )
            except (RuntimeError, OSError, ValueError):
                retry = None
            if retry:
                replacements[number] = retry
                engine_used = "vision-page"
    # Engine priority 1: Local Table Transformer + batched Cell OCR (Tier 2) when models are configured
    # (Skip on pure OCR ``source-text`` candidates where page-level native blocks are absent;
    # ``WorkflowRunner._promote_verified_image_tables`` promotes 2D tables in-place once while keeping OCR prose.)
    tatr_ir_by_page: dict[int, list[dict[str, Any]]] = {}
    if (
        not replacements
        and config.image_table_models
        and config.image_table_inline_recovery
        and candidate.parser_name != "source-text"
    ):
        for page_num in page_numbers:
            tatr_md, tatr_irs = _reparse_page_with_tatr(source.path, page_num, config)
            if tatr_md and tatr_irs:
                replacements[page_num] = tatr_md
                tatr_ir_by_page[page_num] = tatr_irs
                engine_used = "tatr-image-tables-subset"

    # Engine priority 2: IBM Docling subset PDF conversion (when installed)
    if not replacements and docling_available():
        adapter = DoclingPdfParserAdapter()
        for page_num in page_numbers:
            cands = adapter.parse(source, config, page_numbers=[page_num])
            if cands and cands[0].content.strip():
                replacements[page_num] = cands[0].content.strip()
                engine_used = "docling-subset"

    # Engine priority 2: macOS Apple Vision OCR for raster-heavy pages (when ocrmac installed)
    if not replacements:
        for page_num in page_numbers:
            prof = ctx.page_profiles[page_num - 1]
            if "possible_scanned_page" in prof.heavy_reasons or "high_raster_content" in prof.heavy_reasons:
                ocr_text = _ocr_page_with_apple_vision(source.path, page_num)
                if ocr_text:
                    replacements[page_num] = ocr_text
                    engine_used = "apple-vision-ocr"

    # Engine priority 3: PyMuPDF native find_tables single-page recovery — only on pages
    # where fast-pdf found NO ruled table despite drawings being present (avoids wasting
    # 40ms/page re-scanning already-extracted vector tables).
    if not replacements:
        for page_num in page_numbers:
            prof = ctx.page_profiles[page_num - 1]
            if prof.has_ruled_drawings and not ctx.get_page_ruled_tables(page_num):
                recovered = _reparse_page_with_find_tables(source.path, page_num)
                if recovered:
                    replacements[page_num] = recovered
                    engine_used = "pymupdf-find-tables-page"

    if not replacements:
        return None, {"attempted": True, "pages": list(page_numbers), "engine": engine_used, "replaced_pages": []}

    updated_content = _replace_page_sections(candidate.content, replacements, page_count=ctx.page_count)
    if updated_content == candidate.content:
        return None, {"attempted": True, "pages": list(page_numbers), "engine": engine_used, "replaced_pages": []}

    new_metadata = {
        **candidate.metadata,
        "page_reparse_engine": engine_used,
        "page_reparse_pages": sorted(replacements),
    }
    if tatr_ir_by_page and isinstance(new_metadata.get("ir_elements"), list):
        kept_ir = [
            el
            for el in new_metadata["ir_elements"]
            if not (isinstance(el, dict) and el.get("kind") == "table" and el.get("page") in tatr_ir_by_page)
        ]
        for p_irs in tatr_ir_by_page.values():
            kept_ir.extend(p_irs)
        new_metadata["ir_elements"] = kept_ir

    updated_candidate = replace(
        candidate,
        content=updated_content,
        repaired_from=candidate.repaired_from or candidate.parser_name,
        metadata=new_metadata,
    )
    return updated_candidate, {
        "attempted": True,
        "pages": list(page_numbers),
        "engine": engine_used,
        "replaced_pages": sorted(replacements),
    }
