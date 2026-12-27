from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from html.parser import HTMLParser
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter
from typing import Any
from urllib import request

from parsing_agent.config import WorkflowConfig
from parsing_agent.filetype import is_image, is_pdf
from parsing_agent.llm_usage import record_llm_call
from parsing_agent.table_relations import repair_markdown

SUPPORTED_OCR_PROVIDERS = frozenset({"auto", "apple-vision", "tesseract", "surya", "caspian", "vlm"})

_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_ALNUM_RE = re.compile(r"[0-9A-Za-z\uac00-\ud7a3]")
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_HTML_TABLE_RE = re.compile(r"<table\b[^>]*>.*?</table>", re.DOTALL | re.IGNORECASE)
_OTSL_TOKEN_RE = re.compile(r"<(fcel|ecel|lcel|ucel|xcel|nl)>")
_CHANDRA_HTML_PROMPT = (
    "OCR this image to HTML. Use colspan and rowspan attributes to match table structure. "
    "Maintain consistent formatting with the image, including spacing, indentation, "
    "subscripts/superscripts, and special characters. Join lines together properly into "
    "paragraphs using <p>...</p> tags. Reading order should be correct and natural."
)

_VLM_OCR_SYSTEM_PROMPT = """You are a high-accuracy document OCR transcription engine.
Return strict JSON with this schema:
{
  "markdown": "full transcribed document in clean Markdown",
  "confidence": 0.0,
  "illegible_count": 0,
  "notes": ["short note"]
}
Rules:
- Transcribe all legible text, headers, labels, numbers, dates, units, and dosages accurately.
- Render tables as valid Markdown tables preserving headers and numeric columns.
- NEVER guess, invent, or hallucinate unreadable handwriting or blurred text; mark genuinely unreadable spans as [illegible] and increment illegible_count for each span.
- Set confidence between 0.0 and 1.0 reflecting actual legibility of the entire image.
- Do not include prose outside the JSON object."""


@dataclass(slots=True)
class OcrResult:
    applied: bool
    provider: str
    text: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, Path] = field(default_factory=dict)


class _TextHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag in {"br", "p", "div", "tr", "li", "table", "thead", "tbody"}:
            self._parts.append("\n")
        if tag in {"td", "th"}:
            self._parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "div", "tr", "li", "table"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        stripped = data.strip()
        if stripped:
            self._parts.append(stripped)

    def text(self) -> str:
        return _normalize_text("\n".join(self._parts))


class _TableMarkdownParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._rows: list[list[str]] = []
        self._current_row: list[str] | None = None
        self._current_cell: list[str] | None = None
        self._current_colspan = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "tr":
            self._current_row = []
            return
        if tag in {"td", "th"} and self._current_row is not None:
            self._current_cell = []
            self._current_colspan = _positive_int(_attr_value(attrs, "colspan"), default=1)
            return
        if self._current_cell is None:
            return
        if tag == "br":
            self._current_cell.append(" ")
        elif tag == "li":
            self._current_cell.append("- ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"td", "th"} and self._current_row is not None and self._current_cell is not None:
            cell_text = _normalize_inline_text(" ".join(self._current_cell))
            self._current_row.append(cell_text)
            for _ in range(max(0, self._current_colspan - 1)):
                self._current_row.append("")
            self._current_cell = None
            self._current_colspan = 1
            return
        if tag == "tr" and self._current_row is not None:
            if any(cell.strip() for cell in self._current_row):
                self._rows.append(self._current_row)
            self._current_row = None

    def handle_data(self, data: str) -> None:
        if self._current_cell is not None and data.strip():
            self._current_cell.append(data.strip())

    def markdown(self) -> str:
        if not self._rows:
            return ""
        column_count = max(len(row) for row in self._rows)
        rows = [row + [""] * (column_count - len(row)) for row in self._rows]
        header = rows[0]
        body = rows[1:]
        markdown_rows = [
            _markdown_table_row(header),
            _markdown_table_row(["---"] * column_count),
        ]
        markdown_rows.extend(_markdown_table_row(row) for row in body)
        return "\n".join(markdown_rows)


def should_run_ocr(
    *,
    media_type: str,
    path: Path,
    extracted_text: str | None,
    config: WorkflowConfig,
) -> bool:
    if not config.ocr_enabled:
        return False
    if config.ocr_provider.strip().lower() not in SUPPORTED_OCR_PROVIDERS:
        return False
    # 이미지 입력은 OCR이 유일한 텍스트 경로이므로 길이 기준 없이 항상 실행한다.
    if is_image(media_type, path):
        return True
    if not is_pdf(media_type, path):
        return False
    from parsing_agent.pdf_ocr import plan

    targets = plan(path, config)
    if targets is not None:
        return bool(targets)
    return len((extracted_text or "").strip()) < config.ocr_min_text_characters


def run_ocr(
    *,
    input_path: Path,
    output_dir: Path,
    config: WorkflowConfig,
    page_count: int | None = None,
    extracted_text: str | None = None,
) -> OcrResult:
    provider = config.ocr_provider.strip().lower()
    if provider == "surya":
        return run_surya_ocr(
            input_path=input_path,
            output_dir=output_dir,
            config=config,
            page_count=page_count,
            extracted_text=extracted_text,
        )
    if provider == "tesseract":
        return run_tesseract_ocr(
            input_path=input_path,
            output_dir=output_dir,
            config=config,
            page_count=page_count,
            extracted_text=extracted_text,
        )
    if provider == "apple-vision":
        return run_apple_vision_ocr(
            input_path=input_path,
            output_dir=output_dir,
            config=config,
            page_count=page_count,
            extracted_text=extracted_text,
        )
    if provider == "caspian":
        return _run_caspian_with_optional_vlm(
            input_path=input_path,
            output_dir=output_dir,
            config=config,
            page_count=page_count,
            extracted_text=extracted_text,
        )
    if provider == "vlm":
        return run_vlm_ocr(
            input_path=input_path,
            output_dir=output_dir,
            config=config,
            page_count=page_count,
            extracted_text=extracted_text,
        )
    if provider == "auto":
        return _run_auto_ocr(
            input_path=input_path,
            output_dir=output_dir,
            config=config,
            page_count=page_count,
            extracted_text=extracted_text,
        )
    return OcrResult(
        applied=False,
        provider=provider,
        metadata={
            "applied": False,
            "provider": provider,
            "reason": "unsupported_provider",
        },
    )


def _run_auto_ocr(
    *,
    input_path: Path,
    output_dir: Path,
    config: WorkflowConfig,
    page_count: int | None = None,
    extracted_text: str | None = None,
) -> OcrResult:
    """Try available local OCR backends in priority order, escalating to VLM if low confidence."""
    attempts: list[dict[str, Any]] = []
    local_result: OcrResult | None = None

    local_candidates: list[tuple[str, bool]] = [
        ("apple-vision", _is_ocrmac_available()),
        ("tesseract", shutil.which(config.ocr_tesseract_command) is not None),
        ("surya", shutil.which(config.ocr_command) is not None),
    ]

    for backend_name, available in local_candidates:
        if not available:
            continue
        if backend_name == "apple-vision":
            result = run_apple_vision_ocr(
                input_path=input_path,
                output_dir=output_dir,
                config=config,
                page_count=page_count,
                extracted_text=extracted_text,
            )
        elif backend_name == "tesseract":
            result = run_tesseract_ocr(
                input_path=input_path,
                output_dir=output_dir,
                config=config,
                page_count=page_count,
                extracted_text=extracted_text,
            )
        else:
            result = run_surya_ocr(
                input_path=input_path,
                output_dir=output_dir,
                config=config,
                page_count=page_count,
                extracted_text=extracted_text,
            )
        attempts.append(
            {
                "provider": backend_name,
                "applied": result.applied,
                "ocr_mean_confidence": result.metadata.get("ocr_mean_confidence"),
                "error": result.metadata.get("error"),
            }
        )
        if result.applied and (result.text or "").strip():
            local_result = result
            break

    needs_vlm = False
    if local_result is None:
        needs_vlm = True
    else:
        conf = local_result.metadata.get("ocr_mean_confidence")
        low_ratio = local_result.metadata.get("ocr_low_confidence_word_ratio")
        if isinstance(conf, (int, float)) and float(conf) < config.ocr_min_confidence:
            needs_vlm = True
        if isinstance(low_ratio, (int, float)) and float(low_ratio) > config.ocr_max_low_conf_word_ratio:
            needs_vlm = True

    if needs_vlm and config.ocr_vlm_escalation_enabled:
        has_vlm_endpoint = bool(config.judge_api_key or config.ocr_vlm_base_url)
        if has_vlm_endpoint:
            rotation = int(local_result.metadata.get("ocr_rotation_degrees", 0)) if local_result else 0
            vlm_result = run_vlm_ocr(
                input_path=input_path,
                output_dir=output_dir,
                config=config,
                page_count=page_count,
                extracted_text=extracted_text,
                rotation_degrees=rotation,
            )
            attempts.append(
                {
                    "provider": "vlm",
                    "applied": vlm_result.applied,
                    "ocr_mean_confidence": vlm_result.metadata.get("ocr_mean_confidence"),
                    "error": vlm_result.metadata.get("error"),
                }
            )
            if vlm_result.applied and (vlm_result.text or "").strip():
                vlm_result.metadata["auto_attempts"] = attempts
                if local_result is not None:
                    vlm_result.metadata["escalated_from"] = local_result.provider
                    vlm_result.metadata["local_ocr_mean_confidence"] = local_result.metadata.get(
                        "ocr_mean_confidence"
                    )
                return vlm_result
        elif local_result is not None:
            local_result.metadata["vlm_escalation_recommended"] = True
            local_result.metadata["vlm_escalation_skipped_reason"] = "missing_api_key_or_local_vlm_url"

    if local_result is not None:
        local_result.metadata["auto_attempts"] = attempts
        return local_result

    message = "No available OCR backend succeeded (checked apple-vision, tesseract, surya, vlm)."
    if not config.ocr_fail_open:
        raise RuntimeError(message)
    return OcrResult(
        applied=False,
        provider="auto",
        metadata={
            "applied": False,
            "provider": "auto",
            "reason": "no_backend_available",
            "error": message,
            "auto_attempts": attempts,
            "input_text_characters": len(extracted_text or ""),
            "page_count": page_count,
        },
    )


def _is_ocrmac_available() -> bool:
    return importlib.util.find_spec("ocrmac") is not None


@lru_cache(maxsize=8)
def available_tesseract_languages(tesseract_cmd: str = "tesseract") -> frozenset[str]:
    if shutil.which(tesseract_cmd) is None:
        return frozenset()
    try:
        completed = subprocess.run(
            [tesseract_cmd, "--list-langs"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if completed.returncode != 0:
            return frozenset()
        langs: set[str] = set()
        for line in completed.stdout.splitlines():
            token = line.strip()
            if not token or token.lower().startswith("list of available"):
                continue
            langs.add(token)
        return frozenset(langs)
    except Exception:
        return frozenset()


def _resolve_tesseract_languages(requested: str, tesseract_cmd: str) -> str:
    installed = available_tesseract_languages(tesseract_cmd)
    if not installed:
        return requested or "eng"
    parts = [part.strip() for part in requested.split("+") if part.strip()]
    kept = [part for part in parts if part in installed]
    if kept:
        return "+".join(kept)
    if "eng" in installed:
        return "eng"
    return sorted(installed)[0]


def parse_tesseract_tsv(tsv_text: str) -> dict[str, Any]:
    """Parse Tesseract TSV output into structured text and word-level confidence statistics."""
    lines = tsv_text.splitlines()
    if not lines:
        return {
            "text": "",
            "word_count": 0,
            "block_count": 0,
            "mean_confidence": 0.0,
            "median_confidence": 0.0,
            "low_confidence_word_ratio": 1.0,
            "alnum_ratio": 0.0,
            "hangul_high_conf_chars": 0,
            "latin_high_conf_chars": 0,
            "orientation_score": 0.0,
            "words": [],
        }

    header = lines[0].split("\t")
    idx = {name: i for i, name in enumerate(header)}
    required = ("level", "block_num", "par_num", "line_num", "conf", "text")
    if not all(col in idx for col in required):
        return {
            "text": "",
            "word_count": 0,
            "block_count": 0,
            "mean_confidence": 0.0,
            "median_confidence": 0.0,
            "low_confidence_word_ratio": 1.0,
            "alnum_ratio": 0.0,
            "hangul_high_conf_chars": 0,
            "latin_high_conf_chars": 0,
            "orientation_score": 0.0,
            "words": [],
        }

    paragraphs: dict[tuple[int, int], dict[int, list[str]]] = {}
    confidences: list[float] = []
    words_out: list[dict[str, Any]] = []
    alnum_chars = 0
    non_space_chars = 0
    hangul_high_conf = 0
    latin_high_conf = 0
    orientation_score = 0.0

    for raw_line in lines[1:]:
        cols = raw_line.split("\t")
        if len(cols) <= idx["text"]:
            continue
        if cols[idx["level"]] != "5":
            continue
        word = cols[idx["text"]].strip()
        if not word:
            continue
        try:
            conf_raw = float(cols[idx["conf"]])
        except ValueError:
            continue
        if conf_raw < 0:
            continue
        try:
            block_num = int(cols[idx["block_num"]])
            par_num = int(cols[idx["par_num"]])
            line_num = int(cols[idx["line_num"]])
        except ValueError:
            block_num, par_num, line_num = 1, 1, 1

        conf_norm = max(0.0, min(1.0, conf_raw / 100.0))
        confidences.append(conf_norm)
        paragraphs.setdefault((block_num, par_num), {}).setdefault(line_num, []).append(word)

        alnum_in_word = len(_ALNUM_RE.findall(word))
        alnum_chars += alnum_in_word
        non_space_chars += len(word)
        if conf_raw >= 60.0:
            hangul_high_conf += len(_HANGUL_RE.findall(word))
            latin_high_conf += len(_LATIN_RE.findall(word))
        if conf_raw >= 30.0 and alnum_in_word >= 2:
            orientation_score += conf_norm * min(alnum_in_word, 10)

        word_entry: dict[str, Any] = {"text": word, "conf": round(conf_norm, 4)}
        if all(k in idx for k in ("left", "top", "width", "height")) and len(cols) > idx["height"]:
            try:
                word_entry["bbox"] = [
                    int(cols[idx["left"]]),
                    int(cols[idx["top"]]),
                    int(cols[idx["width"]]),
                    int(cols[idx["height"]]),
                ]
            except ValueError:
                pass
        words_out.append(word_entry)

    paragraph_texts: list[str] = []
    for key in sorted(paragraphs):
        line_map = paragraphs[key]
        joined_lines = [" ".join(line_map[ln]) for ln in sorted(line_map) if line_map[ln]]
        if joined_lines:
            paragraph_texts.append("\n".join(joined_lines))

    text = _normalize_text("\n\n".join(paragraph_texts))
    word_count = len(confidences)
    mean_conf = (sum(confidences) / word_count) if word_count else 0.0
    median_conf = statistics.median(confidences) if word_count else 0.0
    low_conf_ratio = (sum(1 for c in confidences if c < 0.60) / word_count) if word_count else 1.0
    alnum_ratio = (alnum_chars / non_space_chars) if non_space_chars else 0.0

    return {
        "text": text,
        "word_count": word_count,
        "block_count": len(paragraph_texts),
        "mean_confidence": round(mean_conf, 4),
        "median_confidence": round(median_conf, 4),
        "low_confidence_word_ratio": round(low_conf_ratio, 4),
        "alnum_ratio": round(alnum_ratio, 4),
        "hangul_high_conf_chars": hangul_high_conf,
        "latin_high_conf_chars": latin_high_conf,
        "orientation_score": round(orientation_score, 3),
        "words": words_out,
    }


def _render_image_variant(
    input_path: Path,
    dest_path: Path,
    *,
    rotation_degrees: int = 0,
    max_dimension: int = 2400,
) -> tuple[int, int]:
    """Render an image via PyMuPDF with optional clockwise rotation and downscaling (zero PIL dep)."""
    import fitz

    from parsing_agent.pdf_context import _FITZ_LOCK

    with _FITZ_LOCK:
        with fitz.open(str(input_path)) as doc:
            page = doc[0]
            w = float(page.rect.width)
            h = float(page.rect.height)
            longest = max(w, h, 1.0)
            scale = min(1.0, float(max_dimension) / longest) if max_dimension > 0 else 1.0
            matrix = fitz.Matrix(scale, scale)
            if rotation_degrees % 360 != 0:
                matrix = matrix.prerotate(rotation_degrees % 360)
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            pix.save(str(dest_path))
            return int(pix.width), int(pix.height)


def _run_tesseract_tsv(
    image_path: Path,
    *,
    tesseract_cmd: str,
    languages: str,
    timeout_seconds: int,
    single_thread: bool = False,
    page_segmentation: int = 6,
) -> dict[str, Any]:
    env = dict(os.environ)
    if single_thread:
        env["OMP_THREAD_LIMIT"] = "1"
    completed = subprocess.run(
        [
            tesseract_cmd,
            str(image_path),
            "stdout",
            "-l",
            languages,
            "--psm",
            str(page_segmentation),
            "tsv",
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        env=env,
    )
    if completed.returncode != 0:
        raise RuntimeError(_preview(completed.stderr or completed.stdout or "Tesseract OCR failed."))
    return parse_tesseract_tsv(completed.stdout)


def _detect_best_image_orientation(
    input_path: Path,
    *,
    tesseract_cmd: str,
    languages: str,
    timeout_seconds: int,
) -> tuple[int, dict[str, Any]]:
    """Probe downscaled 0/90/180/270° variants to detect upside-down or sideways photos rapidly."""
    probe_timeout = max(10, min(timeout_seconds, 45))
    with TemporaryDirectory(prefix="parsing_agent_orient_") as tmp_dir:
        tmp = Path(tmp_dir)
        probe_0 = tmp / "rot_0.png"
        _render_image_variant(input_path, probe_0, rotation_degrees=0, max_dimension=900)
        stats_0 = _run_tesseract_tsv(
            probe_0,
            tesseract_cmd=tesseract_cmd,
            languages=languages,
            timeout_seconds=probe_timeout,
            single_thread=False,
        )
        # Fast-path: upright crisp image -> skip testing rotated orientations
        if (
            stats_0["word_count"] >= 12
            and stats_0["mean_confidence"] >= 0.85
            and stats_0["alnum_ratio"] >= 0.65
        ):
            return 0, stats_0

        # Prepare remaining 3 rotated probes under fitz lock, then OCR them in parallel
        other_paths: list[tuple[int, Path]] = []
        for angle in (90, 180, 270):
            target = tmp / f"rot_{angle}.png"
            _render_image_variant(input_path, target, rotation_degrees=angle, max_dimension=900)
            other_paths.append((angle, target))

        results: dict[int, dict[str, Any]] = {0: stats_0}

        def _probe(item: tuple[int, Path]) -> tuple[int, dict[str, Any]]:
            ang, path = item
            try:
                return ang, _run_tesseract_tsv(
                    path,
                    tesseract_cmd=tesseract_cmd,
                    languages=languages,
                    timeout_seconds=probe_timeout,
                    single_thread=True,
                )
            except Exception:
                return ang, parse_tesseract_tsv("")

        with ThreadPoolExecutor(max_workers=3) as pool:
            for ang, st in pool.map(_probe, other_paths):
                results[ang] = st

    best_angle = max(
        results.keys(),
        key=lambda ang: (
            results[ang]["orientation_score"],
            results[ang]["mean_confidence"],
            results[ang]["word_count"],
        ),
    )
    return best_angle, results[best_angle]


def _choose_effective_languages(requested_langs: str, probe_stats: dict[str, Any] | None) -> str:
    """Avoid Hangul hallucinations on pure-Latin handwriting when kor+eng is requested."""
    if not probe_stats:
        return requested_langs
    parts = [p.strip() for p in requested_langs.split("+") if p.strip()]
    if "kor" in parts and "eng" in parts:
        if probe_stats.get("hangul_high_conf_chars", 0) == 0 and probe_stats.get("latin_high_conf_chars", 0) >= 12:
            return "eng"
    return requested_langs


def _scan_render_settings(page):
    """Avoid magnifying a full-page raster just because its PDF media box is large."""
    longest = max(page.rect.width, page.rect.height)
    scale = 200 / 72
    if longest * scale <= 3200:
        return scale, 6
    images = page.get_image_info()
    if len(images) == 1:
        image = images[0]
        x, y, r, b = image["bbox"]
        if (r - x) * (b - y) >= 0.90 * page.rect.get_area() and not page.get_text(
            "words"
        ):
            pixels = max(image["width"], image["height"])
            # Large scans often contain multiple independent text regions.
            return min(3200, max(1800, pixels)) / longest, 3
    return scale, 6


def _apply_scan_preprocess_file(img_path: Path, config: WorkflowConfig) -> dict[str, Any]:
    if not getattr(config, "scan_preprocess_enabled", True):
        return {}
    try:
        from PIL import Image
        from parsing_agent.vision_preprocess import preprocess_scan_image

        with Image.open(img_path) as im:
            cleaned, meta = preprocess_scan_image(
                im,
                remove_red_stamps=True,
                deskew=True,
            )
            if meta.skew_angle_deg or meta.red_stamp_pixels_masked:
                cleaned.save(img_path)
                return {
                    "deskew_degrees": meta.skew_angle_deg,
                    "red_stamp_pixels_masked": meta.red_stamp_pixels_masked,
                }
    except Exception:
        return {}
    return {}


def _read_scan(path, mode, command, languages, timeout):
    """Keep one time budget per page, including the optional single-block retry."""
    start = monotonic()
    stats = _run_tesseract_tsv(
        path,
        tesseract_cmd=command,
        languages=languages,
        timeout_seconds=timeout,
        page_segmentation=mode,
    )
    if mode != 3 or (stats["word_count"] >= 30 and stats["mean_confidence"] >= 0.60):
        return stats, mode
    remaining = int(timeout - (monotonic() - start))
    if remaining < 1:
        return stats, mode
    try:
        retry = _run_tesseract_tsv(
            path, tesseract_cmd=command, languages=languages, timeout_seconds=remaining
        )
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return stats, mode
    if retry["text"] and (
        not stats["text"]
        or retry["orientation_score"] > stats["orientation_score"] * 1.15
    ):
        return retry, 6
    return stats, mode


def run_tesseract_ocr(
    *,
    input_path: Path,
    output_dir: Path,
    config: WorkflowConfig,
    page_count: int | None = None,
    extracted_text: str | None = None,
) -> OcrResult:
    started = perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    tesseract_cmd = config.ocr_tesseract_command

    if shutil.which(tesseract_cmd) is None:
        message = f"Tesseract executable '{tesseract_cmd}' was not found on PATH."
        if not config.ocr_fail_open:
            raise RuntimeError(message)
        return OcrResult(
            applied=False,
            provider="tesseract",
            metadata={
                "applied": False,
                "provider": "tesseract",
                "error": message,
                "elapsed_ms": _elapsed_ms(started),
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )

    try:
        resolved_langs = _resolve_tesseract_languages(config.ocr_languages, tesseract_cmd)
        rotation_degrees = 0

        if is_pdf("", input_path):
            import fitz

            from parsing_agent.pdf_context import _FITZ_LOCK

            word_review = []
            modes: list[int] = []
            page_texts: list[str] = []
            all_words: list[dict[str, Any]] = []
            all_confs: list[float] = []
            total_blocks = 0
            with TemporaryDirectory(prefix="parsing_agent_pdf_ocr_") as tmp_dir:
                tmp = Path(tmp_dir)
                rendered_pages: list[tuple[int, Path, int]] = []
                with _FITZ_LOCK:
                    with fitz.open(str(input_path)) as doc:
                        max_pages = min(doc.page_count, 40)
                        for idx in range(max_pages):
                            img_path = tmp / f"page_{idx + 1}.png"
                            page = doc[idx]
                            scale, mode = _scan_render_settings(page)
                            page.get_pixmap(
                                matrix=fitz.Matrix(scale, scale), alpha=False
                            ).save(str(img_path))
                            rendered_pages.append((idx + 1, img_path, mode))
                for p_no, img_path, mode in rendered_pages:
                    _apply_scan_preprocess_file(img_path, config)
                    st, selected = _read_scan(
                        img_path,
                        mode,
                        tesseract_cmd,
                        resolved_langs,
                        config.ocr_timeout_seconds,
                    )
                    if config.scan_recognizer and (
                        "eng" in resolved_langs.split("+")
                        or "kor" in resolved_langs.split("+")
                    ):
                        from parsing_agent.scan_recognition import recognize

                        try:
                            st = recognize(
                                img_path,
                                st,
                                config.scan_recognizer,
                                config.scan_gate,
                                language=resolved_langs,
                            )
                            word_review.append(
                                {
                                    "page": p_no,
                                    "retried": st.get("word_retries", 0),
                                    "changed": st.get("word_changes", 0),
                                }
                            )
                        except Exception as error:  # noqa: BLE001 - optional inference failure
                            if not config.ocr_fail_open:
                                raise
                            word_review.append(
                                {"page": p_no, "error": type(error).__name__}
                            )
                    modes.append(selected)
                    if st["text"]:
                        page_texts.append(f"<!-- page {p_no} -->\n\n{st['text']}")
                    total_blocks += st["block_count"]
                    all_words.extend(st["words"])
                    all_confs.extend(w["conf"] for w in st["words"])
            text = "\n\n".join(page_texts).strip()
            word_count = len(all_confs)
            mean_conf = round(sum(all_confs) / word_count, 4) if word_count else 0.0
            median_conf = round(statistics.median(all_confs), 4) if word_count else 0.0
            low_conf_ratio = (
                round(sum(1 for c in all_confs if c < 0.60) / word_count, 4) if word_count else 1.0
            )
            stats_summary: dict[str, Any] = {
                "ocr_page_count": len(rendered_pages),
                "ocr_segmentation_modes": modes,
                "ocr_word_review": word_review,
                "ocr_block_count": total_blocks,
                "ocr_word_count": word_count,
                "ocr_mean_confidence": mean_conf,
                "ocr_median_confidence": median_conf,
                "ocr_low_confidence_word_ratio": low_conf_ratio,
                "ocr_rotation_degrees": 0,
                "ocr_languages": resolved_langs,
            }
            raw_payload: dict[str, Any] = {"pages": len(rendered_pages), "words": all_words[:500]}
        else:
            probe_stats: dict[str, Any] | None = None
            if config.ocr_auto_rotate:
                rotation_degrees, probe_stats = _detect_best_image_orientation(
                    input_path,
                    tesseract_cmd=tesseract_cmd,
                    languages=resolved_langs,
                    timeout_seconds=config.ocr_timeout_seconds,
                )
            effective_langs = _choose_effective_languages(resolved_langs, probe_stats)

            with TemporaryDirectory(prefix="parsing_agent_img_ocr_") as tmp_dir:
                target_image = input_path
                if rotation_degrees != 0:
                    target_image = Path(tmp_dir) / f"rotated_{rotation_degrees}.png"
                    _render_image_variant(
                        input_path,
                        target_image,
                        rotation_degrees=rotation_degrees,
                        max_dimension=2400,
                    )
                else:
                    # Downscale ultra-large camera photos (>2400px) to speed up Tesseract & improve LSTM accuracy
                    try:
                        import fitz
                        from parsing_agent.pdf_context import _FITZ_LOCK

                        with _FITZ_LOCK:
                            with fitz.open(str(input_path)) as doc:
                                rect = doc[0].rect
                                needs_resize = max(rect.width, rect.height) > 2400
                        if needs_resize:
                            target_image = Path(tmp_dir) / "normalized_0.png"
                            _render_image_variant(
                                input_path,
                                target_image,
                                rotation_degrees=0,
                                max_dimension=2400,
                            )
                    except Exception:
                        target_image = input_path

                if getattr(config, "scan_preprocess_enabled", True):
                    if target_image == input_path:
                        prep_copy = Path(tmp_dir) / f"prep_{input_path.name}"
                        shutil.copyfile(input_path, prep_copy)
                        if _apply_scan_preprocess_file(prep_copy, config):
                            target_image = prep_copy
                    else:
                        _apply_scan_preprocess_file(target_image, config)

                tsv_stats = _run_tesseract_tsv(
                    target_image,
                    tesseract_cmd=tesseract_cmd,
                    languages=effective_langs,
                    timeout_seconds=config.ocr_timeout_seconds,
                )

            text = tsv_stats["text"]
            stats_summary = {
                "ocr_page_count": 1,
                "ocr_block_count": tsv_stats["block_count"],
                "ocr_word_count": tsv_stats["word_count"],
                "ocr_mean_confidence": tsv_stats["mean_confidence"],
                "ocr_median_confidence": tsv_stats["median_confidence"],
                "ocr_low_confidence_word_ratio": tsv_stats["low_confidence_word_ratio"],
                "ocr_alnum_ratio": tsv_stats["alnum_ratio"],
                "ocr_rotation_degrees": rotation_degrees,
                "ocr_languages": effective_langs,
            }
            raw_payload = {
                "rotation_degrees": rotation_degrees,
                "languages": effective_langs,
                "words": tsv_stats["words"][:500],
            }

        elapsed_ms = _elapsed_ms(started)
        raw_artifact_path = output_dir / "ocr_raw.json"
        text_artifact_path = output_dir / "ocr_text.md"
        summary_artifact_path = output_dir / "ocr_summary.json"

        metadata = {
            "applied": bool(text.strip()),
            "provider": "tesseract",
            "elapsed_ms": elapsed_ms,
            "input_text_characters": len(extracted_text or ""),
            "output_text_characters": len(text),
            "page_count": page_count,
            **stats_summary,
        }
        raw_artifact_path.write_text(json.dumps(raw_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        text_artifact_path.write_text(text, encoding="utf-8")
        summary_artifact_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")

        return OcrResult(
            applied=bool(text.strip()),
            provider="tesseract",
            text=text,
            metadata=metadata,
            artifacts={
                "ocr_raw": raw_artifact_path,
                "ocr_text": text_artifact_path,
                "ocr_summary": summary_artifact_path,
            },
        )
    except Exception as exc:
        elapsed_ms = _elapsed_ms(started)
        if not config.ocr_fail_open:
            raise
        return OcrResult(
            applied=False,
            provider="tesseract",
            metadata={
                "applied": False,
                "provider": "tesseract",
                "error": _preview(str(exc)),
                "elapsed_ms": elapsed_ms,
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )


def run_apple_vision_ocr(
    *,
    input_path: Path,
    output_dir: Path,
    config: WorkflowConfig,
    page_count: int | None = None,
    extracted_text: str | None = None,
) -> OcrResult:
    """Run macOS Apple Vision OCR via optional `ocrmac` package (graceful fail-open if absent)."""
    started = perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    if not _is_ocrmac_available():
        message = "Apple Vision OCR requires optional 'ocrmac' package on macOS."
        if not config.ocr_fail_open:
            raise RuntimeError(message)
        return OcrResult(
            applied=False,
            provider="apple-vision",
            metadata={
                "applied": False,
                "provider": "apple-vision",
                "reason": "ocrmac_not_installed",
                "error": message,
                "elapsed_ms": _elapsed_ms(started),
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )

    try:
        from ocrmac import ocrmac  # type: ignore[import-not-found]

        def _recognize_single(img_path: Path) -> tuple[list[str], list[float], list[dict[str, Any]]]:
            annotations = ocrmac.OCR(
                str(img_path),
                recognition_level="accurate",
                language_preference=["ko-KR", "en-US"],
            ).recognize()
            # Preserve Apple Vision's native reading order (works cleanly for both upright and 90/270° rotated photos!)
            lines_out: list[str] = []
            confs_out: list[float] = []
            raw_out: list[dict[str, Any]] = []
            for item in annotations:
                txt = str(item[0]).strip()
                if not txt:
                    continue
                conf = max(0.0, min(1.0, float(item[1]))) if len(item) >= 2 else 1.0
                lines_out.append(txt)
                confs_out.append(conf)
                entry: dict[str, Any] = {"text": txt, "conf": round(conf, 4)}
                if len(item) >= 3 and isinstance(item[2], (list, tuple)):
                    entry["bbox"] = [round(float(v), 4) for v in item[2]]
                raw_out.append(entry)
            return lines_out, confs_out, raw_out

        confs: list[float] = []
        raw_items: list[dict[str, Any]] = []
        total_lines = 0
        ocr_pages = 1

        if is_pdf("", input_path):
            import fitz
            from parsing_agent.pdf_context import _FITZ_LOCK

            page_texts: list[str] = []
            with TemporaryDirectory(prefix="parsing_agent_vision_pdf_") as tmp_dir:
                tmp = Path(tmp_dir)
                rendered_pages: list[tuple[int, Path]] = []
                with _FITZ_LOCK:
                    with fitz.open(str(input_path)) as doc:
                        max_pages = min(doc.page_count, 40)
                        mat = fitz.Matrix(200.0 / 72.0, 200.0 / 72.0)
                        for idx in range(max_pages):
                            img_path = tmp / f"page_{idx + 1}.png"
                            doc[idx].get_pixmap(matrix=mat, alpha=False).save(str(img_path))
                            rendered_pages.append((idx + 1, img_path))
                ocr_pages = len(rendered_pages)
                for p_no, img_path in rendered_pages:
                    p_lines, p_confs, p_raw = _recognize_single(img_path)
                    p_body = _normalize_text("\n".join(p_lines))
                    if p_body:
                        page_texts.append(f"<!-- page {p_no} -->\n\n{p_body}")
                    total_lines += len(p_lines)
                    confs.extend(p_confs)
                    raw_items.extend(p_raw)
            text = "\n\n".join(page_texts).strip()
        else:
            lines, confs, raw_items = _recognize_single(input_path)
            total_lines = len(lines)
            text = _normalize_text("\n".join(lines))

        word_count = len(text.split())
        mean_conf = round(sum(confs) / len(confs), 4) if confs else 0.0
        # Apple Vision emits 0.5 for uncertain/handwritten lines and ~1.0 for clean print
        low_conf_ratio = round(sum(1 for c in confs if c < 0.75) / len(confs), 4) if confs else 1.0
        elapsed_ms = _elapsed_ms(started)

        raw_artifact_path = output_dir / "ocr_raw.json"
        text_artifact_path = output_dir / "ocr_text.md"
        summary_artifact_path = output_dir / "ocr_summary.json"
        metadata = {
            "applied": bool(text.strip()),
            "provider": "apple-vision",
            "elapsed_ms": elapsed_ms,
            "input_text_characters": len(extracted_text or ""),
            "output_text_characters": len(text),
            "page_count": page_count,
            "ocr_page_count": ocr_pages,
            "ocr_block_count": total_lines,
            "ocr_word_count": word_count,
            "ocr_mean_confidence": mean_conf,
            "ocr_low_confidence_word_ratio": low_conf_ratio,
            "ocr_rotation_degrees": 0,
            "ocr_languages": "ko-KR+en-US",
        }
        raw_artifact_path.write_text(json.dumps(raw_items, ensure_ascii=False, indent=2), encoding="utf-8")
        text_artifact_path.write_text(text, encoding="utf-8")
        summary_artifact_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        return OcrResult(
            applied=bool(text.strip()),
            provider="apple-vision",
            text=text,
            metadata=metadata,
            artifacts={
                "ocr_raw": raw_artifact_path,
                "ocr_text": text_artifact_path,
                "ocr_summary": summary_artifact_path,
            },
        )
    except Exception as exc:
        elapsed_ms = _elapsed_ms(started)
        if not config.ocr_fail_open:
            raise
        return OcrResult(
            applied=False,
            provider="apple-vision",
            metadata={
                "applied": False,
                "provider": "apple-vision",
                "error": _preview(str(exc)),
                "elapsed_ms": elapsed_ms,
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )


def _post_vlm_response(
    *,
    url: str,
    api_key: str,
    payload: dict[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = request.Request(
        url=url,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    started = monotonic()
    try:
        with request.urlopen(req, timeout=timeout_seconds) as response:
            response_payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        record_llm_call(
            stage="vlm_ocr",
            model=payload.get("model"),
            duration_ms=int((monotonic() - started) * 1000),
            ok=False,
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    record_llm_call(
        stage="vlm_ocr",
        model=payload.get("model"),
        duration_ms=int((monotonic() - started) * 1000),
        ok=True,
        response_payload=response_payload,
    )
    return response_payload


def _extract_vlm_output_text(response_payload: dict[str, Any]) -> str:
    def _clean(value: str) -> str:
        return _THINK_RE.sub("", value).strip()

    output_text = response_payload.get("output_text")
    if isinstance(output_text, str) and _clean(output_text):
        return _clean(output_text)
    # OpenAI /chat/completions format (used by Ollama, vLLM, MLX-VLM local servers)
    choices = response_payload.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            msg = first.get("message")
            if isinstance(msg, dict) and isinstance(msg.get("content"), str) and _clean(msg["content"]):
                return _clean(msg["content"])
    parts: list[str] = []
    for item in response_payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict) and content.get("type") == "output_text":
                txt = content.get("text")
                if isinstance(txt, str) and _clean(txt):
                    parts.append(_clean(txt))
    return "\n".join(parts).strip()


def _html_tables_to_markdown(text: str) -> str:
    def _convert(match: re.Match[str]) -> str:
        parser = _TableMarkdownParser()
        parser.feed(match.group(0))
        md = parser.markdown()
        return md if md else match.group(0)

    return _HTML_TABLE_RE.sub(_convert, text)


def _otsl_to_markdown(text: str) -> str:
    """Convert PaddleOCR-VL / Docling OTSL table tokens into a Markdown pipe table."""
    if "<fcel>" not in text and "<ecel>" not in text:
        return text
    raw_rows: list[list[tuple[str, str]]] = [[]]
    tokens = list(_OTSL_TOKEN_RE.finditer(text))
    for i, match in enumerate(tokens):
        tag = match.group(1)
        if tag == "nl":
            if raw_rows[-1]:
                raw_rows.append([])
            continue
        start = match.end()
        end = tokens[i + 1].start() if i + 1 < len(tokens) else len(text)
        val = _normalize_inline_text(text[start:end]) if tag == "fcel" else ""
        raw_rows[-1].append((tag, val))
    rows = [r for r in raw_rows if r]
    if not rows:
        return text
    ncols = max(len(r) for r in rows)
    grid_rows: list[list[str]] = []
    for r_idx, row in enumerate(rows):
        out_row: list[str] = []
        for c_idx in range(ncols):
            if c_idx >= len(row):
                out_row.append("")
                continue
            tag, val = row[c_idx]
            if tag == "fcel":
                out_row.append(val)
            else:
                out_row.append("")
        if any(cell.strip() for cell in out_row):
            grid_rows.append(out_row)
    if not grid_rows:
        return text
    md_rows = [
        _markdown_table_row(grid_rows[0]),
        _markdown_table_row(["---"] * ncols),
    ]
    md_rows.extend(_markdown_table_row(r) for r in grid_rows[1:])
    return "\n".join(md_rows)


def _unwrap_chandra_html(text: str) -> str:
    """Convert Chandra HTML blocks and tables into clean Markdown text."""
    with_md_tables = _html_tables_to_markdown(text)
    if not re.search(r"<(?:div|p|br|h[1-4]|ul|ol|li|b|strong|i|em)\b", with_md_tables, re.IGNORECASE):
        return with_md_tables

    class _BlockUnwrapper(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.parts: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            del attrs
            t = tag.lower()
            if t in {"h1", "h2", "h3", "h4"}:
                self.parts.append("\n\n" + "#" * int(t[1]) + " ")
            elif t in {"p", "div"}:
                self.parts.append("\n\n")
            elif t == "br":
                self.parts.append("\n")
            elif t == "li":
                self.parts.append("\n- ")

        def handle_endtag(self, tag: str) -> None:
            if tag.lower() in {"p", "div", "h1", "h2", "h3", "h4"}:
                self.parts.append("\n")

        def handle_data(self, data: str) -> None:
            self.parts.append(data)

    parser = _BlockUnwrapper()
    parser.feed(with_md_tables)
    return re.sub(r"\n{3,}", "\n\n", "".join(parser.parts)).strip()


def _parse_vlm_ocr_json(raw_text: str) -> dict[str, Any]:
    cleaned = _THINK_RE.sub("", raw_text).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {"markdown": cleaned, "confidence": 0.75, "illegible_count": cleaned.lower().count("[illegible]")}


def run_caspian_ocr(
    *,
    input_path: Path,
    output_dir: Path,
    config: WorkflowConfig,
    page_count: int | None = None,
    extracted_text: str | None = None,
) -> OcrResult:
    """Run opt-in local CPU ONNX Caspian OCR Mini on an image or PDF."""
    from parsing_agent.caspian_ocr import is_caspian_available, read_path_with_caspian

    started = perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    if not is_caspian_available():
        message = (
            "Optional backend 'caspian' requires pulse-caspian-ocr "
            "(install via: pip install git+https://github.com/Pulse-Software-Corp/caspian-ocr-mini.git)."
        )
        if not config.ocr_fail_open:
            raise RuntimeError(message)
        return OcrResult(
            applied=False,
            provider="caspian",
            metadata={
                "applied": False,
                "provider": "caspian",
                "reason": "caspian_not_installed",
                "error": message,
                "elapsed_ms": _elapsed_ms(started),
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )

    try:
        precision = config.caspian_precision
        threads = config.caspian_threads
        page_texts: list[str] = []
        all_words: list[dict[str, Any]] = []
        ocr_page_count = 1
        if input_path.suffix.lower() == ".pdf":
            import fitz
            from PIL import Image

            with TemporaryDirectory(prefix="parsing_agent_caspian_pdf_") as tmp_dir:
                with fitz.open(input_path) as doc:
                    ocr_page_count = len(doc)
                    for idx, page in enumerate(doc, start=1):
                        png_path = Path(tmp_dir) / f"page_{idx}.png"
                        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                        pix.save(str(png_path))
                        with Image.open(png_path) as img:
                            w, h = img.size
                            if max(w, h) > 1800:
                                scale = 1800 / max(w, h)
                                img = img.resize(
                                    (int(w * scale), int(h * scale)),
                                    Image.Resampling.LANCZOS,
                                )
                                img.save(png_path)
                        page_res = read_path_with_caspian(
                            png_path, precision=precision, threads=threads
                        )
                        txt = _normalize_text(page_res["text"])
                        if ocr_page_count > 1:
                            page_texts.append(f"<!-- page {idx} -->\n\n{txt}" if txt else f"<!-- page {idx} -->")
                        elif txt:
                            page_texts.append(txt)
                        all_words.extend(page_res["words"])
        else:
            res = read_path_with_caspian(
                input_path, precision=precision, threads=threads
            )
            txt = _normalize_text(res["text"])
            if txt:
                page_texts.append(txt)
            all_words.extend(res["words"])

        full_text = "\n\n".join(p for p in page_texts if p.strip()).strip()
        confs = [float(w.get("confidence", 0.0)) for w in all_words]
        mean_conf = round(sum(confs) / len(confs), 4) if confs else 0.0
        low_ratio = (
            round(sum(1 for c in confs if c < 0.70) / len(confs), 4)
            if confs
            else 1.0
        )
        word_count = len(all_words) or len(full_text.split())
        elapsed_ms = _elapsed_ms(started)
        applied = bool(full_text)

        raw_artifact_path = output_dir / "ocr_raw.json"
        text_artifact_path = output_dir / "ocr_text.md"
        summary_artifact_path = output_dir / "ocr_summary.json"
        metadata = {
            "applied": applied,
            "provider": "caspian",
            "precision": precision,
            "elapsed_ms": elapsed_ms,
            "input_text_characters": len(extracted_text or ""),
            "output_text_characters": len(full_text),
            "page_count": page_count or ocr_page_count,
            "ocr_page_count": ocr_page_count,
            "ocr_block_count": len([p for p in full_text.split("\n\n") if p.strip()]),
            "ocr_word_count": word_count,
            "ocr_mean_confidence": mean_conf,
            "ocr_low_confidence_word_ratio": low_ratio,
            "ocr_illegible_count": 0,
        }
        raw_artifact_path.write_text(
            json.dumps({"word_count": word_count, "mean_confidence": mean_conf}, indent=2),
            encoding="utf-8",
        )
        text_artifact_path.write_text(full_text, encoding="utf-8")
        summary_artifact_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return OcrResult(
            applied=applied,
            provider="caspian",
            text=full_text,
            metadata=metadata,
            artifacts={
                "ocr_raw": raw_artifact_path,
                "ocr_text": text_artifact_path,
                "ocr_summary": summary_artifact_path,
            },
        )
    except Exception as exc:
        elapsed_ms = _elapsed_ms(started)
        if not config.ocr_fail_open:
            raise
        return OcrResult(
            applied=False,
            provider="caspian",
            metadata={
                "applied": False,
                "provider": "caspian",
                "error": _preview(str(exc)),
                "elapsed_ms": elapsed_ms,
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )


def _run_caspian_with_optional_vlm(
    *,
    input_path: Path,
    output_dir: Path,
    config: WorkflowConfig,
    page_count: int | None = None,
    extracted_text: str | None = None,
) -> OcrResult:
    """Run Caspian OCR Mini first and auto-escalate low-confidence pages to VLM if configured."""
    local_result = run_caspian_ocr(
        input_path=input_path,
        output_dir=output_dir,
        config=config,
        page_count=page_count,
        extracted_text=extracted_text,
    )
    conf = local_result.metadata.get("ocr_mean_confidence")
    low_ratio = local_result.metadata.get("ocr_low_confidence_word_ratio")
    needs_vlm = (
        not local_result.applied
        or not (local_result.text or "").strip()
        or (isinstance(conf, (int, float)) and float(conf) < config.ocr_min_confidence)
        or (isinstance(low_ratio, (int, float)) and float(low_ratio) > config.ocr_max_low_conf_word_ratio)
    )
    if needs_vlm and config.ocr_vlm_escalation_enabled:
        has_vlm_endpoint = bool(config.judge_api_key or config.ocr_vlm_base_url)
        if has_vlm_endpoint:
            vlm_result = run_vlm_ocr(
                input_path=input_path,
                output_dir=output_dir,
                config=config,
                page_count=page_count,
                extracted_text=extracted_text,
            )
            if vlm_result.applied and (vlm_result.text or "").strip():
                vlm_result.metadata["escalated_from"] = "caspian"
                vlm_result.metadata["local_ocr_mean_confidence"] = conf
                vlm_result.metadata["local_ocr_low_confidence_word_ratio"] = low_ratio
                return vlm_result
        else:
            local_result.metadata["vlm_escalation_recommended"] = True
            local_result.metadata["vlm_escalation_skipped_reason"] = "missing_api_key_or_local_vlm_url"
    return local_result


def run_vlm_ocr(
    *,
    input_path: Path,
    output_dir: Path,
    config: WorkflowConfig,
    page_count: int | None = None,
    extracted_text: str | None = None,
    rotation_degrees: int = 0,
) -> OcrResult:
    """Escalate difficult handwritten/photo documents to an OpenAI-compatible Vision LLM."""
    started = perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    use_local_chat = bool(config.ocr_vlm_base_url)
    api_key = config.judge_api_key or ("local" if use_local_chat else None)
    if not api_key:
        message = "VLM OCR requires OPENAI_API_KEY or PARSING_AGENT_OCR_VLM_BASE_URL."
        if not config.ocr_fail_open:
            raise RuntimeError(message)
        return OcrResult(
            applied=False,
            provider="vlm",
            metadata={
                "applied": False,
                "provider": "vlm",
                "reason": "missing_api_key",
                "error": message,
                "elapsed_ms": _elapsed_ms(started),
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )

    try:
        with TemporaryDirectory(prefix="parsing_agent_vlm_ocr_") as tmp_dir:
            png_path = Path(tmp_dir) / "vlm_input.png"
            if input_path.suffix.lower() == ".pdf":
                import fitz
                from PIL import Image

                with fitz.open(input_path) as doc:
                    page = doc[0]
                    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                    pix.save(str(png_path))
                with Image.open(png_path) as img:
                    w, h = img.size
                    if max(w, h) > 1800:
                        scale = 1800 / max(w, h)
                        img = img.resize(
                            (int(w * scale), int(h * scale)),
                            Image.Resampling.LANCZOS,
                        )
                        img.save(png_path)
                image_bytes = png_path.read_bytes()
                mime = "image/png"
            else:
                try:
                    _render_image_variant(
                        input_path,
                        png_path,
                        rotation_degrees=rotation_degrees,
                        max_dimension=1800,
                    )
                    image_bytes = png_path.read_bytes()
                    mime = "image/png"
                except Exception:
                    image_bytes = input_path.read_bytes()
                    mime = "image/jpeg" if input_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"

        data_url = f"data:{mime};base64,{base64.b64encode(image_bytes).decode('ascii')}"
        model = config.ocr_vlm_model or config.judge_model or "gpt-4.1-mini"
        model_lower = model.lower()
        is_glm_ocr = "glm-ocr" in model_lower
        is_lighton = "lightonocr" in model_lower
        is_paddle_vl = "paddleocr-vl" in model_lower
        is_chandra = "chandra" in model_lower
        if use_local_chat:
            base = (config.ocr_vlm_base_url or "").rstrip("/")
            url = f"{base}/chat/completions"
            if is_glm_ocr:
                messages = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Text Recognition:"},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    }
                ]
            elif is_lighton:
                messages = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": data_url}},
                            {"type": "text", "text": "Convert this document into markdown text."},
                        ],
                    }
                ]
            elif is_paddle_vl:
                messages = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": data_url}},
                            {"type": "text", "text": "OCR:"},
                        ],
                    }
                ]
            elif is_chandra:
                messages = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": data_url}},
                            {"type": "text", "text": _CHANDRA_HTML_PROMPT},
                        ],
                    }
                ]
            else:
                messages = [
                    {"role": "system", "content": _VLM_OCR_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Transcribe this document image accurately into JSON."},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    },
                ]
            payload: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "temperature": 0.0,
                "max_tokens": 4096,
            }
        else:
            url = f"{config.judge_base_url.rstrip('/')}/responses"
            payload = {
                "model": model,
                "input": [
                    {
                        "role": "system",
                        "content": [{"type": "input_text", "text": _VLM_OCR_SYSTEM_PROMPT}],
                    },
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": "Transcribe this document image accurately into JSON."},
                            {"type": "input_image", "image_url": data_url},
                        ],
                    },
                ],
            }
        response_payload = _post_vlm_response(
            url=url,
            api_key=api_key,
            payload=payload,
            timeout_seconds=config.ocr_vlm_timeout_seconds,
        )
        raw_text = _extract_vlm_output_text(response_payload)
        if is_glm_ocr:
            converted = _html_tables_to_markdown(_otsl_to_markdown(raw_text))
            parsed = {
                "markdown": converted,
                "confidence": 0.85 if converted.strip() else 0.0,
                "illegible_count": converted.lower().count("[illegible]"),
                "notes": ["glm-ocr direct text recognition"],
            }
        elif is_lighton:
            converted = _html_tables_to_markdown(raw_text)
            parsed = {
                "markdown": converted,
                "confidence": 0.90 if converted.strip() else 0.0,
                "illegible_count": converted.lower().count("[illegible]"),
                "notes": ["lightonocr direct markdown"],
            }
        elif is_paddle_vl:
            converted = _html_tables_to_markdown(_otsl_to_markdown(raw_text))
            parsed = {
                "markdown": converted,
                "confidence": 0.88 if converted.strip() else 0.0,
                "illegible_count": converted.lower().count("[illegible]"),
                "notes": ["paddleocr-vl direct ocr"],
            }
        elif is_chandra:
            converted = _unwrap_chandra_html(raw_text)
            parsed = {
                "markdown": converted,
                "confidence": 0.90 if converted.strip() else 0.0,
                "illegible_count": converted.lower().count("[illegible]"),
                "notes": ["chandra html-to-markdown"],
            }
        else:
            parsed = _parse_vlm_ocr_json(raw_text)
            md_val = str(parsed.get("markdown") or "")
            if "<fcel>" in md_val or "<ecel>" in md_val:
                md_val = _otsl_to_markdown(md_val)
            if "<table" in md_val.lower():
                md_val = _html_tables_to_markdown(md_val)
            parsed["markdown"] = md_val
        markdown = _normalize_text(str(parsed.get("markdown") or ""))
        markdown, table_ops = repair_markdown(markdown)
        confidence = parsed.get("confidence")
        mean_conf = max(0.0, min(1.0, float(confidence))) if isinstance(confidence, (int, float)) else 0.75
        illegible_count = int(parsed.get("illegible_count") or markdown.lower().count("[illegible]"))
        word_count = len(markdown.split())
        elapsed_ms = _elapsed_ms(started)

        raw_artifact_path = output_dir / "ocr_raw.json"
        text_artifact_path = output_dir / "ocr_text.md"
        summary_artifact_path = output_dir / "ocr_summary.json"
        metadata = {
            "applied": bool(markdown.strip()),
            "provider": "vlm",
            **({"table_operations": table_ops} if table_ops else {}),
            "model": model,
            "elapsed_ms": elapsed_ms,
            "input_text_characters": len(extracted_text or ""),
            "output_text_characters": len(markdown),
            "page_count": page_count,
            "ocr_page_count": 1,
            "ocr_block_count": len([p for p in markdown.split("\n\n") if p.strip()]),
            "ocr_word_count": word_count,
            "ocr_mean_confidence": round(mean_conf, 4),
            "ocr_low_confidence_word_ratio": 0.0 if illegible_count == 0 else round(
                min(1.0, illegible_count / max(word_count, 1)), 4
            ),
            "ocr_illegible_count": illegible_count,
            "ocr_rotation_degrees": rotation_degrees,
            "notes": parsed.get("notes") if isinstance(parsed.get("notes"), list) else [],
        }
        raw_artifact_path.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
        text_artifact_path.write_text(markdown, encoding="utf-8")
        summary_artifact_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        return OcrResult(
            applied=bool(markdown.strip()),
            provider="vlm",
            text=markdown,
            metadata=metadata,
            artifacts={
                "ocr_raw": raw_artifact_path,
                "ocr_text": text_artifact_path,
                "ocr_summary": summary_artifact_path,
            },
        )
    except Exception as exc:
        elapsed_ms = _elapsed_ms(started)
        if not config.ocr_fail_open:
            raise
        return OcrResult(
            applied=False,
            provider="vlm",
            metadata={
                "applied": False,
                "provider": "vlm",
                "error": _preview(str(exc)),
                "elapsed_ms": elapsed_ms,
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )


def run_surya_ocr(
    *,
    input_path: Path,
    output_dir: Path,
    config: WorkflowConfig,
    page_count: int | None = None,
    extracted_text: str | None = None,
) -> OcrResult:
    started = perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    command = _surya_command(input_path=input_path, output_dir=output_dir, config=config)

    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=config.ocr_timeout_seconds,
        )
        elapsed_ms = _elapsed_ms(started)
        if completed.returncode != 0:
            message = _preview(completed.stderr or completed.stdout or "Surya OCR failed.")
            if not config.ocr_fail_open:
                raise RuntimeError(message)
            return OcrResult(
                applied=False,
                provider="surya",
                metadata={
                    "applied": False,
                    "provider": "surya",
                    "error": message,
                    "elapsed_ms": elapsed_ms,
                    "input_text_characters": len(extracted_text or ""),
                    "page_count": page_count,
                },
            )

        raw_result_path = _find_surya_result_json(output_dir)
        if raw_result_path is None:
            message = "Surya OCR completed but no result JSON was found."
            if not config.ocr_fail_open:
                raise RuntimeError(message)
            return OcrResult(
                applied=False,
                provider="surya",
                metadata={
                    "applied": False,
                    "provider": "surya",
                    "error": message,
                    "elapsed_ms": elapsed_ms,
                    "input_text_characters": len(extracted_text or ""),
                    "page_count": page_count,
                },
            )

        result_json = json.loads(raw_result_path.read_text(encoding="utf-8"))
        text = extract_text_from_surya_result(result_json)
        stats = summarize_surya_result(result_json)

        raw_artifact_path = output_dir / "ocr_raw.json"
        if raw_result_path.resolve() != raw_artifact_path.resolve():
            shutil.copy2(raw_result_path, raw_artifact_path)
        text_artifact_path = output_dir / "ocr_text.md"
        summary_artifact_path = output_dir / "ocr_summary.json"

        metadata = {
            "applied": True,
            "provider": "surya",
            "elapsed_ms": elapsed_ms,
            "input_text_characters": len(extracted_text or ""),
            "output_text_characters": len(text),
            "page_count": page_count,
            **stats,
        }
        text_artifact_path.write_text(text, encoding="utf-8")
        summary_artifact_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return OcrResult(
            applied=True,
            provider="surya",
            text=text,
            metadata=metadata,
            artifacts={
                "ocr_raw": raw_artifact_path,
                "ocr_text": text_artifact_path,
                "ocr_summary": summary_artifact_path,
            },
        )
    except subprocess.TimeoutExpired as exc:
        elapsed_ms = _elapsed_ms(started)
        message = f"Surya OCR timed out after {config.ocr_timeout_seconds}s."
        if not config.ocr_fail_open:
            raise RuntimeError(message) from exc
        return OcrResult(
            applied=False,
            provider="surya",
            metadata={
                "applied": False,
                "provider": "surya",
                "error": message,
                "elapsed_ms": elapsed_ms,
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )
    except Exception as exc:
        elapsed_ms = _elapsed_ms(started)
        if not config.ocr_fail_open:
            raise
        return OcrResult(
            applied=False,
            provider="surya",
            metadata={
                "applied": False,
                "provider": "surya",
                "error": _preview(str(exc)),
                "elapsed_ms": elapsed_ms,
                "input_text_characters": len(extracted_text or ""),
                "page_count": page_count,
            },
        )


def extract_text_from_surya_result(result_json: Any) -> str:
    pages = _page_items(result_json)
    page_texts: list[str] = []
    for index, page in enumerate(pages, start=1):
        lines = _extract_text_items(page)
        page_body = _normalize_text("\n".join(lines))
        if page_body:
            page_texts.append(f"<!-- page {index} -->\n\n{page_body}")
    if page_texts:
        return "\n\n".join(page_texts).strip()
    return _normalize_text("\n".join(_extract_text_items(result_json)))


def summarize_surya_result(result_json: Any) -> dict[str, Any]:
    page_count = len(_page_items(result_json))
    block_count = 0
    table_block_count = 0
    confidences: list[float] = []

    for item in _walk(result_json):
        if not isinstance(item, dict):
            continue
        if _looks_like_text_block(item):
            block_count += 1
            block_type = str(
                item.get("type")
                or item.get("label")
                or item.get("block_type")
                or item.get("layout_label")
                or ""
            ).lower()
            html = str(item.get("html") or "")
            if "table" in block_type or "<table" in html.lower():
                table_block_count += 1
        confidence = item.get("confidence") or item.get("score")
        if isinstance(confidence, (int, float)):
            confidences.append(float(confidence))

    summary: dict[str, Any] = {
        "ocr_page_count": page_count or None,
        "ocr_block_count": block_count,
        "ocr_table_block_count": table_block_count,
    }
    if confidences:
        summary["ocr_mean_confidence"] = sum(confidences) / len(confidences)
    return summary


def _surya_command(*, input_path: Path, output_dir: Path, config: WorkflowConfig) -> list[str]:
    return [config.ocr_command, str(input_path), "--output_dir", str(output_dir)]


def _find_surya_result_json(output_dir: Path) -> Path | None:
    preferred = [
        output_dir / "ocr_raw.json",
        output_dir / "results.json",
        output_dir / "result.json",
        output_dir / output_dir.name / "results.json",
    ]
    for path in preferred:
        if path.is_file():
            return path
    candidates = sorted(output_dir.rglob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def _page_items(result_json: Any) -> list[Any]:
    if isinstance(result_json, dict):
        for key in ("pages", "page_results", "results"):
            value = result_json.get(key)
            if isinstance(value, list):
                return value
        if result_json and all(isinstance(value, dict) for value in result_json.values()):
            return list(result_json.values())
        if result_json and all(isinstance(value, list) for value in result_json.values()):
            return [item for value in result_json.values() for item in value]
    if isinstance(result_json, list):
        return result_json
    return []


def _extract_text_items(value: Any) -> list[str]:
    items: list[str] = []
    for item in _walk(value):
        if not isinstance(item, dict):
            continue
        html = item.get("html")
        if isinstance(html, str) and html.strip():
            text = _html_to_text(html)
            if text:
                items.append(text)
            continue
        for key in ("text", "content", "markdown"):
            text = item.get(key)
            if isinstance(text, str) and text.strip():
                items.append(_normalize_text(text))
                break
    return _dedupe_adjacent(items)


def _walk(value: Any):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _looks_like_text_block(item: dict[str, Any]) -> bool:
    return any(isinstance(item.get(key), str) and item.get(key, "").strip() for key in ("html", "text", "content"))


def _html_to_text(html: str) -> str:
    if "<table" in html.lower():
        table_markdown = _html_table_to_markdown(html)
        if table_markdown:
            return table_markdown
    parser = _TextHtmlParser()
    parser.feed(html)
    return parser.text()


def _html_table_to_markdown(html: str) -> str:
    parser = _TableMarkdownParser()
    parser.feed(html)
    return parser.markdown()


def _markdown_table_row(cells: list[str]) -> str:
    return "| " + " | ".join(_escape_markdown_table_cell(cell) for cell in cells) + " |"


def _escape_markdown_table_cell(cell: str) -> str:
    return _normalize_inline_text(cell).replace("|", "\\|")


def _normalize_inline_text(text: str) -> str:
    return " ".join(text.split())


def _attr_value(attrs: list[tuple[str, str | None]], name: str) -> str | None:
    for key, value in attrs:
        if key.lower() == name:
            return value
    return None


def _positive_int(value: str | None, *, default: int) -> int:
    try:
        parsed = int(value) if value is not None else default
    except (TypeError, ValueError):
        return default
    return max(1, parsed)


def _normalize_text(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.splitlines()]
    compacted: list[str] = []
    previous_blank = False
    for line in lines:
        blank = not line
        if blank and previous_blank:
            continue
        compacted.append(line)
        previous_blank = blank
    return "\n".join(compacted).strip()


def _dedupe_adjacent(items: list[str]) -> list[str]:
    deduped: list[str] = []
    previous: str | None = None
    for item in items:
        if item and item != previous:
            deduped.append(item)
        previous = item
    return deduped


def _elapsed_ms(started: float) -> int:
    return int((perf_counter() - started) * 1000)


def _preview(text: str, limit: int = 500) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return f"{normalized[: limit - 3]}..."
