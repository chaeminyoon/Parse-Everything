"""Local decisions in page coordinates. Keep the chosen backend separate from evidence."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RegionRoute:
    backend: str
    reason: str

    def trace(self):
        return {"backend": self.backend, "reason": self.reason}


def table_route(native_words, language, english_recognizer):
    if native_words:
        return RegionRoute("pdf", "native_words_inside_detection")
    if not language:
        return RegionRoute("structure", "ocr_disabled")
    langs = {part.strip() for part in str(language).split("+") if part.strip()}
    if "eng" in langs and "kor" not in langs and english_recognizer:
        return RegionRoute("english_cells", "raster_with_recognizer")
    return RegionRoute("tesseract", "no_native_words_inside_detection")


def image_route(box, page_area, protected):
    if box.width < 60 or box.height < 20 or box.get_area() < 0.01 * page_area:
        return RegionRoute("skip", "small_image")
    if any(box.intersects(rect) for rect in protected):
        return RegionRoute("preserve", "existing_text_or_table")
    return RegionRoute("tesseract", "uncovered_image")


def needs_review(stats, config):
    return (
        not stats["text"].strip()
        or stats["mean_confidence"] < config.ocr_min_confidence
        or stats["low_confidence_word_ratio"] > config.ocr_max_low_conf_word_ratio
        or "<!--" in stats["text"]
    )


def retry_crop(target, folder, stats, config):
    """Opt-in only. Never use the judge's credentials or an implicit provider."""
    import re
    from dataclasses import replace
    from difflib import SequenceMatcher

    from parsing_agent.ocr import run_vlm_ocr

    if not config.region_vision or not needs_review(stats, config):
        return stats
    if not config.ocr_vlm_base_url:
        return {**stats, "vision": "not_configured"}
    raw = stats["text"].strip()
    if not raw:
        return {**stats, "vision": "no_evidence"}
    response = run_vlm_ocr(
        input_path=target,
        output_dir=folder,
        config=replace(config, judge_api_key=None),
        page_count=1,
    )
    text = (response.text or "").strip()
    score = response.metadata.get("ocr_mean_confidence", 0)

    def numbers(value):
        return re.findall(r"[(]?[+−-]?\d+(?:[.,]\d+)*%?[)]?", value)

    if (
        not response.applied
        or not text
        or score < max(0.92, config.ocr_min_confidence)
        or response.metadata.get("ocr_illegible_count")
        or "<" in text
        or "![" in text
        or "[illegible]" in text.lower()
        or numbers(text) != numbers(raw)
        or len(text) > 2 * len(raw)
        or SequenceMatcher(None, raw.casefold(), text.casefold()).ratio() < 0.6
    ):
        return {**stats, "vision": "rejected"}
    return {**stats, "vision": "accepted", "text": text, "vision_confidence": score}


def read_crop(path, number, box, config):
    from pathlib import Path
    from tempfile import TemporaryDirectory

    import fitz

    from parsing_agent.ocr import _read_scan, _resolve_tesseract_languages
    from parsing_agent.pdf_context import _FITZ_LOCK

    command = config.ocr_tesseract_command
    languages = _resolve_tesseract_languages(config.ocr_languages, command)
    with TemporaryDirectory() as tmp:
        target = Path(tmp) / "region.png"
        with _FITZ_LOCK, fitz.open(path) as doc:
            page = doc[number - 1]
            clip = box * page.rotation_matrix & page.rect
            if clip.is_empty:
                raise ValueError("Empty raster clip")
            scale = min(3, 2400 / max(clip.width, clip.height))
            page.get_pixmap(
                clip=clip, matrix=fitz.Matrix(scale, scale), alpha=False
            ).save(str(target))
        stats, mode = _read_scan(
            target, 3, command, languages, config.ocr_timeout_seconds
        )
        return retry_crop(target, Path(tmp), stats, config), mode


def route_images(path, profile, lines, tables, config, trace):
    """Return accepted raster text in the unrotated coordinate frame of native lines."""
    import subprocess

    import fitz

    protected = [fitz.Rect(line.bbox) for line in lines] + list(tables)
    accepted = []
    for bbox in profile.image_boxes:
        box = fitz.Rect(bbox)
        route = image_route(box, profile.width * profile.height, protected)
        event = {"page": profile.page_number, "bbox": list(box), **route.trace()}
        if route.backend != "tesseract":
            event["status"] = "skipped"
            trace.append(event)
            continue
        if sum(t["backend"] == "tesseract" for t in trace) >= config.region_ocr_limit:
            trace.append({**event, "backend": "skip", "status": "budget_exhausted"})
            break
        trace.append(event)
        try:
            stats, mode = read_crop(path, profile.page_number, box, config)
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
            if not config.ocr_fail_open:
                raise
            event.update(status="error", error_type=type(exc).__name__)
            continue
        text = stats["text"].strip()
        event.update(confidence=stats["mean_confidence"], segmentation=mode)
        if "vision" in stats:
            event["vision"] = stats["vision"]
        if stats.get("vision") == "accepted":
            event.update(
                selected="vision", vision_confidence=stats["vision_confidence"]
            )
        elif needs_review(stats, config):
            event["status"] = "rejected"
            continue
        event["status"] = "accepted"
        accepted.append((box.y0, box.x0, box.y1, box.x1, "text", text))
        protected.append(box)
    return accepted
