"""PDF figure & chart region extraction with caption matching and Markdown linking.

Extracts meaningful raster charts/maps/diagrams (ignoring tiny icons/logos) and
caption-anchored figure regions (``<그림 N>``, ``Figure N``), saves cropped PNGs
to ``<output_dir>/figures/``, and links them cleanly in Markdown and Document IR.
"""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import fitz

from parsing_agent.pdf_context import _FITZ_LOCK, get_pdf_context

_FIG_CAPTION_RE = re.compile(
    r"^\s*(?:<\s*그림\s*\d+(?:[.-]\d+)*\s*>|그림\s*\d+(?:[.-]\d+)*|figure\s*\d+(?:[.-]\d+)*|fig\.?\s*\d+(?:[.-]\d+)*)",
    re.IGNORECASE,
)


def _find_closest_caption(
    rect: fitz.Rect,
    captions: list[tuple[tuple[float, float, float, float], str]],
    used_indices: set[int],
) -> tuple[str | None, int | None]:
    best: tuple[float, int, str] | None = None
    for idx, ((cx0, cy0, cx1, cy1), text) in enumerate(captions):
        if idx in used_indices:
            continue
        # Caption may sit immediately below or above the figure within 120pt
        if cy0 >= rect.y1 - 15.0:
            gap = cy0 - rect.y1
        elif cy1 <= rect.y0 + 15.0:
            gap = rect.y0 - cy1
        else:
            continue
        if gap < -15.0 or gap > 120.0:
            continue
        h_overlap = min(rect.x1, cx1) - max(rect.x0, cx0)
        if h_overlap <= -40.0:
            continue
        score = abs(gap)
        if best is None or score < best[0]:
            best = (score, idx, text)
    if best is None:
        return None, None
    return best[2], best[1]


def extract_pdf_figures(
    pdf_path: Path,
    output_dir: Path,
    *,
    max_figures: int = 24,
    min_width: float = 90.0,
    min_height: float = 65.0,
    render_scale: float = 1.5,
) -> list[dict[str, Any]]:
    """Detect and crop meaningful figure/chart regions from a PDF into ``output_dir/figures/``."""
    if not pdf_path.exists() or max_figures <= 0:
        return []

    ctx = get_pdf_context(pdf_path)
    figures_dir = Path(output_dir) / "figures"
    extracted: list[dict[str, Any]] = []

    try:
        with _FITZ_LOCK, fitz.open(pdf_path) as document:
            for page_index in range(1, document.page_count + 1):
                if len(extracted) >= max_figures:
                    break
                profile = ctx.page_profiles[page_index - 1]
                blocks = ctx.page_blocks[page_index - 1] if page_index - 1 < len(ctx.page_blocks) else ()

                # Collect figure captions on this page from cached blocks (0 extra get_text!)
                captions: list[tuple[tuple[float, float, float, float], str]] = []
                for block in blocks:
                    for line in block.lines:
                        if _FIG_CAPTION_RE.match(line.text):
                            captions.append((line.bbox, line.text.strip()))

                if profile.image_block_count == 0 and not captions:
                    continue

                page = document.load_page(page_index - 1)
                page_rect = page.rect
                ruled_rects = [fitz.Rect(t.bbox) for t in ctx.get_page_ruled_tables(page_index)]

                # Find raster image bboxes directly via get_image_info (fast C call)
                image_rects: list[fitz.Rect] = []
                try:
                    for info in page.get_image_info(xrefs=False):
                        bbox = info.get("bbox")
                        if not bbox or len(bbox) < 4:
                            continue
                        r = fitz.Rect(bbox) & page_rect
                        if r.width >= min_width and r.height >= min_height:
                            # Skip full-page background watermarks (> 92% of page area)
                            if page_rect.get_area() > 0 and (r.get_area() / page_rect.get_area()) > 0.92:
                                continue
                            image_rects.append(r)
                except Exception:
                    pass

                # Deduplicate overlapping image rects on the same page
                merged_rects: list[fitz.Rect] = []
                for r in sorted(image_rects, key=lambda x: (x.y0, x.x0)):
                    merged = False
                    for i, existing in enumerate(merged_rects):
                        inter = existing & r
                        if not inter.is_empty and inter.get_area() / max(min(r.get_area(), existing.get_area()), 1.0) >= 0.6:
                            merged_rects[i] = existing | r
                            merged = True
                            break
                    if not merged:
                        merged_rects.append(r)

                used_captions: set[int] = set()
                fig_idx_on_page = 0
                for rect in merged_rects:
                    if len(extracted) >= max_figures:
                        break
                    # Skip if completely inside a ruled table
                    if any((rect & tr).get_area() / max(rect.get_area(), 1.0) >= 0.8 for tr in ruled_rects):
                        continue
                    caption, cap_idx = _find_closest_caption(rect, captions, used_captions)
                    if cap_idx is not None:
                        used_captions.add(cap_idx)

                    fig_idx_on_page += 1
                    figures_dir.mkdir(parents=True, exist_ok=True)
                    filename = f"p{page_index}_fig{fig_idx_on_page}.png"
                    out_file = figures_dir / filename
                    clip = fitz.Rect(
                        max(page_rect.x0, rect.x0 - 4.0),
                        max(page_rect.y0, rect.y0 - 4.0),
                        min(page_rect.x1, rect.x1 + 4.0),
                        min(page_rect.y1, rect.y1 + 4.0),
                    )
                    pix = page.get_pixmap(matrix=fitz.Matrix(render_scale, render_scale), clip=clip, alpha=False)
                    pix.save(out_file)
                    extracted.append(
                        {
                            "figure_id": f"p{page_index}-fig{fig_idx_on_page}",
                            "page": page_index,
                            "bbox": [round(clip.x0, 2), round(clip.y0, 2), round(clip.x1, 2), round(clip.y1, 2)],
                            "caption": caption,
                            "image_path": str(out_file),
                            "relative_path": f"figures/{filename}",
                        }
                    )
    except (OSError, RuntimeError):
        return extracted

    return extracted


def inject_figure_links_in_markdown(content: str, figures: list[dict[str, Any]]) -> str:
    """Attach cropped figure image links right next to matching captions in Markdown (idempotent)."""
    if not figures or not content.strip():
        return content

    lines = content.splitlines()
    injected = 0
    for fig in figures:
        rel_path = str(fig.get("relative_path") or "").strip()
        if not rel_path or rel_path in content:
            continue
        caption = str(fig.get("caption") or f"Figure (page {fig.get('page', 1)})").strip()
        img_line = f"![{caption}]({rel_path})"

        # Prefer inserting right after the exact caption line if present in Markdown
        placed = False
        if fig.get("caption"):
            cap_norm = " ".join(str(fig["caption"]).split()).lower()
            for idx, line in enumerate(lines):
                if " ".join(line.split()).lower() == cap_norm:
                    lines.insert(idx + 1, "")
                    lines.insert(idx + 2, img_line)
                    placed = True
                    injected += 1
                    break
        if not placed:
            # Otherwise insert near the end of that page's section (if page markers exist)
            page_num = fig.get("page")
            marker = f"<!-- page {page_num} -->"
            next_marker_prefix = "<!-- page "
            start_idx = next((i for i, l in enumerate(lines) if l.strip() == marker), None)
            if start_idx is not None:
                end_idx = next(
                    (i for i in range(start_idx + 1, len(lines)) if lines[i].strip().startswith(next_marker_prefix)),
                    len(lines),
                )
                lines.insert(end_idx, "")
                lines.insert(end_idx + 1, img_line)
                injected += 1
            elif page_num == 1:
                lines.extend(["", img_line])
                injected += 1

    if injected == 0:
        return content
    updated = "\n".join(lines)
    if content.endswith("\n"):
        updated += "\n"
    return updated
