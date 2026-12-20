"""Plan PDF OCR using page-local evidence, independently of the OCR backend."""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import math
import re
from tempfile import TemporaryDirectory
from time import monotonic
import unicodedata

import fitz

from parsing_agent.pdf_context import _FITZ_LOCK, get_pdf_context
from parsing_agent.table_relations import physical_cells


@dataclass(frozen=True)
class Target:
    page: int
    box: tuple
    reason: str
    cell: tuple | None = None


_FIGURE_CAPTION_RE = re.compile(
    r"^\s*(?:[<(\[【]?\s*(?:그림|도면|사진|fig(?:ure)?\.?)\s*\d)",
    re.IGNORECASE,
)


def _has_adjacent_figure_caption(rect: fitz.Rect, lines) -> bool:
    """Return True when an explicit figure/photo/map caption sits adjacent to ``rect``.

    Note: Table captions (``<표 1>``, ``Table 1``) do NOT match, so raster tables remain OCR targets.
    """
    for line in lines:
        if not _FIGURE_CAPTION_RE.match(line.text):
            continue
        lx0, ly0, lx1, ly1 = line.bbox
        horiz_overlap = min(rect.x1, lx1) - max(rect.x0, lx0)
        if horiz_overlap < -20.0:
            continue
        above_gap = rect.y0 - ly1
        below_gap = ly0 - rect.y1
        if -12.0 <= above_gap <= 52.0 or -12.0 <= below_gap <= 52.0:
            return True
    return False


def _captioned_figure_rects(image_boxes, lines, page_area: float) -> list[fitz.Rect]:
    """Identify captioned figures (including multi-panel sub-figures sharing one caption).

    Note: Table captions (``<표 1>``, ``Table 1``) do NOT match, so raster tables remain OCR targets.
    """
    candidates = [
        fitz.Rect(b)
        for b in image_boxes
        if not fitz.Rect(b).is_empty and fitz.Rect(b).get_area() < 0.85 * page_area
    ]
    captioned = [r for r in candidates if _has_adjacent_figure_caption(r, lines)]
    if not captioned or len(captioned) == len(candidates):
        return captioned
    changed = True
    while changed:
        changed = False
        for r in candidates:
            if r in captioned:
                continue
            for cf in captioned:
                h_ov = min(r.x1, cf.x1) - max(r.x0, cf.x0)
                v_ov = min(r.y1, cf.y1) - max(r.y0, cf.y0)
                v_gap = max(0.0, r.y0 - cf.y1, cf.y0 - r.y1)
                h_gap = max(0.0, r.x0 - cf.x1, cf.x0 - r.x1)
                if (h_ov > 20.0 and v_gap <= 40.0) or (v_ov > 20.0 and h_gap <= 40.0):
                    captioned.append(r)
                    changed = True
                    break
    return captioned


def damaged(text):
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return False
    bad = sum(c == "\ufffd" or unicodedata.category(c) in {"Co", "Cc"} for c in chars)
    return bad >= 2 and bad / len(chars) >= 0.25


def _targets(ctx, idx, threshold):
    profile = ctx.page_profiles[idx]
    page = profile.page_number
    lines = [line for b in ctx.page_blocks[idx] for line in b.lines if line.text.strip()]
    tables = ctx.get_page_ruled_tables(page)
    tables_have_text = any(
        str(cell or "").strip()
        for t in tables
        for row in t.rows
        for cell in row
    )
    if profile.outline_text and not tables_have_text:
        yield Target(page, (0, 0, profile.width, profile.height), "outlines")
    for line in lines:
        if damaged(line.text) and not any(fitz.Rect(t.bbox).intersects(line.bbox) for t in tables):
            yield Target(page, tuple(line.bbox), "damaged_text")
    area = max(1, profile.width * profile.height)
    figure_rects = _captioned_figure_rects(profile.image_boxes, lines, area)
    seen = []
    cells = {}
    for box in sorted(profile.image_boxes, key=lambda b: -fitz.Rect(b).get_area()):
        rect = fitz.Rect(box)
        if rect.is_empty or any((rect & other).get_area() >= rect.get_area() * 0.9 for other in seen):
            continue
        covered = [line for line in lines
                   if (rect & line.bbox).get_area() > fitz.Rect(line.bbox).get_area() * 0.5]
        if covered:
            # Keep native headers and page numbers outside the OCR crop.
            if profile.text_length >= threshold or rect.get_area() < 0.6 * area:
                continue
            if any(line.bbox[3] > profile.height * 0.12 and
                   line.bbox[1] < profile.height * 0.88 for line in covered):
                continue
            for line in covered:
                if line.bbox[3] <= profile.height * 0.12:
                    rect.y0 = max(rect.y0, line.bbox[3])
                else:
                    rect.y1 = min(rect.y1, line.bbox[1])
        overlaps = [t for t in tables if rect.intersects(t.bbox)]
        if overlaps:
            if len(overlaps) != 1:
                continue
            table = overlaps[0]
            if table.region_index not in cells:
                cells[table.region_index] = physical_cells(table)
            matches = [c for c in cells[table.region_index] if not c["text"].strip()
                       and fitz.Rect(c["bbox"]).contains(rect)]
            if len(matches) == 1 and min(rect.width, rect.height) >= 6:
                c = matches[0]
                cell = (table.region_index, c["row"], c["column"])
                # A multi-image cell may contain separate digits. Never accept
                # just the first fragment, and exclude grid lines from the crop.
                if len({tuple(b) for b in profile.image_boxes
                        if fitz.Rect(c["bbox"]).intersects(b)}) != 1:
                    continue
                yield Target(page, tuple(box), "empty_cell", cell)
                seen.append(fitz.Rect(c["bbox"]))
            continue
        if rect.get_area() < 0.05 * area:
            continue
        if any((rect & fr).get_area() >= 0.9 * rect.get_area() for fr in figure_rects):
            continue
        seen.append(rect)
        reason = "sparse_image" if profile.text_length < threshold else "uncovered_image"
        yield Target(page, tuple(rect), reason)


def plan(path, config):
    """None keeps the legacy route for PDFs the native reader cannot inspect."""
    if not config.ocr_enabled or config.ocr_min_text_characters <= 0:
        return ()
    try:
        ctx = get_pdf_context(path)
    except Exception:
        return None
    return tuple(t for i in range(ctx.page_count)
                 for t in _targets(ctx, i, config.ocr_min_text_characters))


def _render(doc, target, dest):
    with _FITZ_LOCK:
        page = doc[target.page - 1]
        clip = (fitz.Rect(target.box) * page.rotation_matrix) & page.rect
        if clip.is_empty:
            return False
        scale = min(4 if target.cell or target.reason == "damaged_text" else 200/72,
                    3200 / max(clip.width, clip.height))
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
        if pix.width < 2 or pix.height < 2 or pix.is_unicolor:
            return False
        pix.save(str(dest))
        return True


def _compact(text):
    return "".join(text.casefold().split())


def merge_text(ctx, accepted):
    pages = []
    for i, text in enumerate(ctx.page_texts, 1):
        pieces = accepted.get(i, [])
        if pieces:
            replacements = {tuple(p["bbox"]): p["text"] for p in pieces if p["reason"] == "damaged_text"}
            lines = [line for b in ctx.page_blocks[i-1] for line in b.lines]
            insertions = {}
            for piece in sorted(pieces, key=lambda p: (p["bbox"][1], p["bbox"][0])):
                if piece["reason"] == "damaged_text":
                    continue
                pos = next((j for j, line in enumerate(lines)
                            if line.bbox[1] >= piece["bbox"][3]), len(lines))
                insertions.setdefault(pos, []).append(piece["text"])
            parts = []
            for j, line in enumerate(lines):
                parts.extend(insertions.get(j, ()))
                parts.append(replacements.get(tuple(line.bbox), line.text))
            parts.extend(insertions.get(len(lines), ()))
            text = "\n".join(parts)
        pages.append(f"<!-- page {i} -->\n\n{text}" if ctx.page_count > 1 else text)
    return "\n\n".join(pages).strip()


def execute(path: Path, targets, output: Path, config, recognize):
    from parsing_agent.ocr import OcrResult

    start = monotonic()
    ctx = get_pdf_context(path)
    output.mkdir(parents=True, exist_ok=True)
    records, confidences, providers = [], [], set()
    accepted = {}
    # A page crop should not implicitly use a remote judge credential.
    if config.ocr_provider.strip().lower() == "auto":
        config = replace(config, judge_api_key=None)
    pdf_backend = config.ocr_provider.strip().lower() == "tesseract"
    if config.ocr_provider.strip().lower() == "auto" and not config.ocr_vlm_base_url:
        from parsing_agent.ocr import _is_ocrmac_available
        pdf_backend = not _is_ocrmac_available()
    totals = dict(ocr_illegible_count=0, ocr_block_count=0, ocr_word_count=0)
    ratios = []
    with _FITZ_LOCK:
        doc = fitz.open(path)
    try:
        with TemporaryDirectory() as tmp:
            for index, target in enumerate(targets[:40], 1):
                page = target.page
                row = dict(page=page, bbox=list(target.box), reason=target.reason,
                           status="empty", cell=target.cell)
                records.append(row)
                try:
                    image = Path(tmp) / f"region-{index}.png"
                    # Keep the scan-specific PDF segmentation and optional word
                    # recognizer for Tesseract on a full scanned page.
                    if (pdf_backend
                            and target.reason == "sparse_image"
                            and not ctx.page_texts[page-1].strip()
                            and len(ctx.page_profiles[page-1].image_boxes) == 1
                            and fitz.Rect(target.box).get_area() >= 0.9 *
                            ctx.page_profiles[page-1].width * ctx.page_profiles[page-1].height):
                        image = image.with_suffix(".pdf")
                        with _FITZ_LOCK, fitz.open() as one:
                            one.insert_pdf(doc, from_page=page-1, to_page=page-1)
                            one.save(image)
                    elif not _render(doc, target, image):
                        row["status"] = "blank"
                        continue
                    dest = output / f"page-{page}-region-{index}"
                    result = recognize(input_path=image, output_dir=dest, config=config,
                                       page_count=1, extracted_text="")
                    row["provider"] = result.provider
                    if not result.applied:
                        row.update(status="failed", error=result.metadata.get("error") or
                                   result.metadata.get("reason", "no_result"))
                        continue
                    value = re.sub(r"<!--\s*page\s+\d+\s*-->", "", result.text or "").strip()
                    if not value or damaged(value):
                        continue
                    confidence = result.metadata.get("ocr_mean_confidence")
                    if not isinstance(confidence, (int, float)) or not math.isfinite(confidence):
                        confidence = None
                    row["confidence"] = confidence
                    ratio = result.metadata.get("ocr_low_confidence_word_ratio") or 0
                    if target.reason == "damaged_text" and (confidence is None or
                            confidence < config.ocr_min_confidence or "\n" in value):
                        row["status"] = "review"
                        continue
                    if target.cell:
                        if (confidence is None or confidence < config.ocr_min_confidence
                                or ratio > config.ocr_max_low_conf_word_ratio
                                or "|" in value or "\n" in value or "<" in value):
                            row["status"] = "review"
                            continue
                    elif target.reason != "damaged_text" and _compact(value) in _compact(ctx.page_texts[page-1]):
                        row["status"] = "duplicate"
                        continue
                    if confidence is not None:
                        confidences.append(confidence)
                    for key in totals:
                        totals[key] += result.metadata.get(key) or 0
                    ratios.append(ratio)
                    providers.add(result.provider)
                    row["status"] = "accepted"
                    accepted.setdefault(page, []).append(dict(row, text=value))
                except Exception as exc:
                    if not config.ocr_fail_open:
                        raise
                    row.update(status="failed", error=type(exc).__name__)
    finally:
        with _FITZ_LOCK:
            doc.close()

    body = merge_text(ctx, accepted) if accepted else None
    provider = next(iter(providers)) if len(providers) == 1 else config.ocr_provider
    meta = dict(applied=bool(accepted), provider=provider, page_count=ctx.page_count,
                ocr_page_count=len(accepted), ocr_pages=sorted(accepted),
                regions=records, skipped_by_budget=len(targets)-len(records),
                elapsed_ms=round((monotonic()-start)*1000),
                input_text_characters=len(ctx.full_text), output_text_characters=len(body or ""))
    meta.update(totals)
    meta["ocr_low_confidence_word_ratio"] = max(ratios, default=0)
    meta["ocr_incomplete"] = bool(meta["skipped_by_budget"] or any(
        row["status"] in {"failed", "review", "empty"} for row in records))
    if confidences:
        meta["ocr_mean_confidence"] = sum(confidences) / len(confidences)
        meta["ocr_min_region_confidence"] = min(confidences)
    summary = output / "ocr_summary.json"
    summary.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    artifacts = {"ocr_summary": summary}
    if body:
        artifacts["ocr_text"] = output / "ocr_text.md"
        artifacts["ocr_text"].write_text(body, encoding="utf-8")
    return OcrResult(bool(accepted), provider, body, meta, artifacts), accepted


def corrected_blocks(blocks, regions):
    mapping = {tuple(r["bbox"]): r["text"] for r in regions if r["reason"] == "damaged_text"}
    if not mapping:
        return blocks
    return tuple(replace(block, lines=tuple(
        replace(line, text=mapping[tuple(line.bbox)]) if tuple(line.bbox) in mapping else line
        for line in block.lines)) for block in blocks)


def corrected_table(table, regions):
    changes = [r for r in regions if r["cell"] and r["cell"][0] == table.region_index]
    if not changes:
        return table
    rows = [list(r) for r in table.rows]
    for r in changes:
        _, i, j = r["cell"]
        if not str(rows[i][j] or "").strip():
            rows[i][j] = r["text"]
    return replace(table, rows=rows)
