"""Optional local CPU ONNX OCR backend backed by Caspian OCR Mini (`pulse-caspian-ocr`).

Strictly opt-in: never imported unless explicitly selected via ``ocr_provider="caspian"``
or ``image_table_ocr_backend="caspian"``. Note that Caspian OCR Mini model weights are
distributed under the Pulse Open-Weights Model License v1.2 (separate from Parse
Everything's MIT license).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from typing import Any

_CASPIAN_LOCK = threading.Lock()
_READERS: dict[tuple[str, int], Any] = {}


def is_caspian_available() -> bool:
    """Return True when the optional ``pulse_caspian_ocr`` package is importable."""
    return importlib.util.find_spec("pulse_caspian_ocr") is not None


def _get_reader(precision: str = "balanced", threads: int = 4) -> Any:
    key = (str(precision or "balanced"), max(1, int(threads)))
    with _CASPIAN_LOCK:
        reader = _READERS.get(key)
        if reader is None:
            from pulse_caspian_ocr import CaspianOCRMini

            reader = CaspianOCRMini(precision=key[0], threads=key[1])
            _READERS[key] = reader
        return reader


def _normalize_caspian_output(raw: dict[str, Any]) -> dict[str, Any]:
    pages = raw.get("pages") if isinstance(raw, dict) else None
    page_list = pages if isinstance(pages, list) else []
    page_texts: list[str] = []
    all_words: list[dict[str, Any]] = []
    confs: list[float] = []

    for page in page_list:
        if not isinstance(page, dict):
            continue
        text = str(page.get("text") or "").strip()
        if text:
            page_texts.append(text)
        for word in page.get("words") or ():
            if not isinstance(word, dict):
                continue
            w_text = str(word.get("text") or "").strip()
            if not w_text:
                continue
            conf = float(word.get("confidence", 0.0))
            confs.append(conf)
            entry: dict[str, Any] = {"text": w_text, "confidence": round(conf, 4)}
            bbox = word.get("bbox")
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                entry["bbox"] = [float(v) for v in bbox]
            all_words.append(entry)

    mean_conf = sum(confs) / len(confs) if confs else 0.0
    low_ratio = (
        sum(1 for c in confs if c < 0.70) / len(confs) if confs else 1.0
    )
    return {
        "text": "\n\n".join(page_texts).strip(),
        "words": all_words,
        "word_count": len(all_words),
        "mean_confidence": round(mean_conf, 4),
        "low_confidence_word_ratio": round(low_ratio, 4),
        "pages": page_list,
    }


def read_path_with_caspian(
    path: Path | str,
    *,
    precision: str = "balanced",
    threads: int = 4,
) -> dict[str, Any]:
    """Run Caspian OCR Mini on an image file path and return normalized text/words/confidence."""
    reader = _get_reader(precision=precision, threads=threads)
    with _CASPIAN_LOCK:
        raw = reader.read_file(str(path))
    return _normalize_caspian_output(raw)


def read_image_with_caspian(
    image: Any,
    *,
    precision: str = "balanced",
    threads: int = 4,
) -> dict[str, Any]:
    """Run Caspian OCR Mini on a PIL Image crop via a temporary PNG."""
    with TemporaryDirectory(prefix="pe_caspian_") as tmp_dir:
        png_path = Path(tmp_dir) / "crop.png"
        image.save(png_path)
        return read_path_with_caspian(
            png_path, precision=precision, threads=threads
        )


def read_table_words_with_caspian(
    crop: Any,
    *,
    precision: str = "balanced",
    threads: int = 4,
) -> list[tuple[float, float, str]]:
    """Return ``(center_x, center_y, text)`` tuples in crop pixel coordinates for TATR grid assignment."""
    result = read_image_with_caspian(crop, precision=precision, threads=threads)
    words: list[tuple[float, float, str]] = []
    for item in result["words"]:
        bbox = item.get("bbox")
        text = str(item.get("text") or "").strip()
        if bbox and len(bbox) == 4 and text:
            cx = 0.5 * (float(bbox[0]) + float(bbox[2]))
            cy = 0.5 * (float(bbox[1]) + float(bbox[3]))
            words.append((cx, cy, text))
    return words
