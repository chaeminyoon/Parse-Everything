"""Optional Korean PP-OCRv5 recognition on ruled image cells, without PDF text."""

from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from pathlib import Path

from parsing_agent.period_columns import compact, period_header

REPO = "monkt/paddleocr-onnx"
REVISION = "7b02d0a30a07ba2b92ad1ff5a8941ae2c633de65"
FILES = {
    "rec.onnx": "322f140154c820fcb83c3d24cfe42c9ec70dd1a1834163306a7338136e4f1eaa",
    "dict.txt": "a88071c68c01707489baa79ebe0405b7beb5cca229f4fc94cc3ef992328802d7",
}
_GROUPED = re.compile(r"\d{1,3}(?:[.,]\d{3}){2,}")
_AMOUNT = re.compile(r"[-+−△]?(?:\d[\d,.]*|\(\d[\d,.]*\))")


ENGLISH_FILES = {
    "rec.onnx": "4e16deb22c4da6468bdca539b2cd3c8687825538b67109177c47d359ab994cd7",
    "dict.txt": "e025a66d31f327ba0c232e03f407ae8d105e1e709e7ccb3f408aa778c24e70d6",
}


def download(root, language="korean"):
    if language not in {"english", "korean"}:
        raise ValueError(language)
    from huggingface_hub import snapshot_download

    snapshot_download(
        REPO,
        revision=REVISION,
        local_dir=root,
        allow_patterns=[f"languages/{language}/{name}" for name in FILES],
    )
    _validate(Path(root) / "languages" / language)


def _validate(folder):
    for name, expected in (
        ENGLISH_FILES if folder.name == "english" else FILES
    ).items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Unexpected PP-OCRv5 file: {name}")


@lru_cache(maxsize=2)
def _session(folder):
    import os
    import onnxruntime as ort

    ort.disable_telemetry_events()
    _validate(folder)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    available = set(ort.get_available_providers())
    providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in available] or ["CPUExecutionProvider"]
    model = ort.InferenceSession(
        str(folder / "rec.onnx"), options, providers=providers
    )
    dictionary = [
        "",
        *(folder / "dict.txt").read_text(encoding="utf8").splitlines(),
        " ",
    ]
    if model.get_outputs()[0].shape[-1] != len(dictionary):
        raise ValueError("OCR dictionary mismatch")
    return model, dictionary


def _decode(probs, dictionary):
    ids = probs.argmax(-1)
    positions = [j for j, i in enumerate(ids) if i and (j == 0 or i != ids[j - 1])]
    if not positions:
        return "", 0.0
    return "".join(dictionary[ids[j]] for j in positions).strip(), round(
        sum(float(probs[j, ids[j]]) for j in positions) / len(positions), 4
    )


def _prepare_cell_tensor(pixels, padding):
    import numpy as np
    from PIL import Image

    z = np.pad(pixels, ((padding, padding), (4, 4)), constant_values=255)
    width = max(16, min(1024, round(48 * z.shape[1] / z.shape[0])))
    image = Image.fromarray(z).resize((width, 48), Image.Resampling.BILINEAR)
    return np.tile(np.asarray(image, dtype=np.float32) / 127.5 - 1, (3, 1, 1))


def _read(pixels, model, dictionary, padding):
    tensor = _prepare_cell_tensor(pixels, padding)[None, ...]
    return _decode(
        model.run(None, {model.get_inputs()[0].name: tensor})[0][0], dictionary
    )


def _read_batch(items, model, dictionary, *, chunk_size: int = 16):
    """Run unpadded single-crop ONNX inference concurrently across worker threads.

    PP-OCRv5 uses SVTR global width attention where right-padding heterogeneous
    widths into a single mini-batch both slows CPU inference and introduces
    padding hallucinations. Running unpadded single-crop calls across a thread
    pool preserves bit-for-bit single-crop accuracy while utilizing multiple cores.
    """
    import os
    from concurrent.futures import ThreadPoolExecutor

    if not items:
        return []
    if len(items) <= 2:
        return [_read(pix, model, dictionary, pad) for pix, pad in items]
    workers = min(6, os.cpu_count() or 4, len(items))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda item: _read(item[0], model, dictionary, item[1]), items))


def _format_amount(value):
    # Never infer the meaning of a lone decimal point.
    body = value.strip("()-+−△")
    if _GROUPED.fullmatch(body):
        return value.replace(".", ",")
    return value


def _choose(original, predictions, financial):
    best, score = max(predictions, key=lambda pair: pair[1])
    if not best or score < 0.65:
        return original, "fallback"
    if financial:
        previous = compact(original)
        candidate = _format_amount(compact(best))
        if _AMOUNT.fullmatch(candidate):
            if _AMOUNT.fullmatch(previous):
                if previous.startswith(("(", "-", "−", "△")) != candidate.startswith(
                    ("(", "-", "−", "△")
                ):
                    return original, "conflict"
                if previous.replace(",", ".") == candidate.replace(",", "."):
                    return _format_amount(previous), "agreement"
                if (
                    not all(
                        _format_amount(compact(text)) == candidate
                        for text, _ in predictions
                    )
                    or len(predictions) < 2
                ):
                    return original, "conflict"
            return candidate, "recognizer"
        if _AMOUNT.fullmatch(previous):
            return original, "fallback"
    if compact(original) == compact(best):
        return original, "agreement"
    return best, "recognizer"


def _ordinal(text):
    # A pipe at the beginning of a Roman list marker can also break Markdown.
    return re.sub(r"^\|[1I|]{0,2}(?=\.\s*[가-힣])", lambda m: "I" * len(m[0]), text)


def _wrapped_korean_lines(z):
    """Split multi-line cell crops into 2..6 horizontal baseline strips."""
    import numpy as np

    if z.shape[0] < 16 or z.shape[1] < 10:
        return []
    ink = z < min(188, float(np.median(z)) - 40)
    active = np.flatnonzero(ink.sum(1) >= 2)
    if not active.size:
        return []
    splits = np.where(np.diff(active) > 3)[0] + 1
    bands = [(int(g[0]), int(g[-1])) for g in np.split(active, splits) if g.size]
    if not 2 <= len(bands) <= 6:
        return []
    heights = [b - a + 1 for a, b in bands]
    if min(heights) < 6 or max(heights) > 2.4 * min(heights):
        return []
    strips = []
    for a, b in bands:
        xs = np.flatnonzero(ink[a : b + 1].any(0))
        if not xs.size or xs[-1] - xs[0] < max(4, (b - a) // 2):
            return []
        strips.append(z[a : b + 1, xs[0] : xs[-1] + 1])
    return strips


def enrich(table, image, folder):
    """Run on image-only cells (ruled, booktabs, or borderless). Preserve both engines' evidence."""
    import numpy as np
    from parsing_agent.vision_preprocess import normalize_spaced_hangul_label

    model, dictionary = _session(folder)
    pixels = np.asarray(image.convert("L"))
    h_img, w_img = pixels.shape[:2]
    cell_regions = []
    multiline_candidates: dict[int, list] = {}
    line_budget = 64
    for cell in table["cells"]:
        x, y, r, b = map(round, cell["bbox"])
        x0, y0 = max(0, x + 2), max(0, y + 2)
        x1, y1 = min(w_img, r - 1), min(h_img, b - 1)
        if x1 - x0 < 5 or y1 - y0 < 4:
            continue
        z = pixels[y0:y1, x0:x1]
        # Dark shaded header support (white/light text on dark cell background)
        if z.size and float(np.median(z)) < 126.0:
            z = 255 - z
        yy, xx = np.where(z < 190)
        if len(xx) < 5 or yy.max() - yy.min() < 3:
            continue
        region = z[yy.min() : yy.max() + 1, xx.min() : xx.max() + 1]
        idx_cur = len(cell_regions)
        cell_regions.append((cell, region))
        if line_budget > 0 and not cell.get("split_from_baselines"):
            strips = _wrapped_korean_lines(z)
            if strips and len(strips) <= line_budget:
                multiline_candidates[idx_cur] = strips
                line_budget -= len(strips)

    first_pass = _read_batch([(reg, 5) for _, reg in cell_regions], model, dictionary)
    retry_indices: list[int] = []
    for idx, ((cell, _), (value, confidence)) in enumerate(zip(cell_regions, first_pass, strict=True)):
        if (
            not cell["row"]
            or not cell["column"]
            or confidence < 0.94
            or (
                cell["text"]
                and compact(value).replace(".", ",")
                != compact(cell["text"]).replace(".", ",")
            )
        ):
            retry_indices.append(idx)

    retry_pass = _read_batch([(cell_regions[i][1], 3) for i in retry_indices], model, dictionary)
    retry_map = dict(zip(retry_indices, retry_pass, strict=True))

    # Batch multi-line strip recognition for wrapped cells
    flat_strips = []
    strip_owners: list[tuple[int, int]] = []
    for c_idx, strips in multiline_candidates.items():
        start_k = len(flat_strips)
        flat_strips.extend((s, 3) for s in strips)
        strip_owners.append((c_idx, len(strips)))
    strip_preds = _read_batch(flat_strips, model, dictionary) if flat_strips else []
    multiline_map: dict[int, tuple[str, float, list[tuple[str, float]]]] = {}
    cursor = 0
    for c_idx, cnt in strip_owners:
        reads = strip_preds[cursor : cursor + cnt]
        cursor += cnt
        if reads and all(t.strip() and sc >= 0.86 for t, sc in reads):
            joined_txt = " ".join(t.strip() for t, _ in reads)
            mean_sc = sum(sc for _, sc in reads) / len(reads)
            multiline_map[c_idx] = (joined_txt, mean_sc, reads)

    updates = []
    for idx, ((cell, _), first_pred) in enumerate(zip(cell_regions, first_pass, strict=True)):
        alternatives = [first_pred]
        if idx in retry_map:
            alternatives.append(retry_map[idx])
        if idx in multiline_map:
            m_txt, m_sc, _ = multiline_map[idx]
            if not re.search(r"\d", m_txt + str(cell.get("text") or "")) or m_sc >= 0.93:
                alternatives.append((m_txt, m_sc))
        updates.append((idx, cell, alternatives))
    headers = [
        max(opts, key=lambda pair: pair[1])[0] for _, c, opts in updates if c["row"] == 0
    ]
    financial = period_header(headers)
    amount_columns = set()
    if financial:
        for _, cell, options in updates:
            if cell["row"] == 0 and re.fullmatch(
                r"제\d+(?:\([당전]\))?기(?:말)?",
                compact(max(options, key=lambda p: p[1])[0]),
            ):
                amount_columns.update(
                    range(cell["column"], cell["column"] + cell["colspan"])
                )
    for idx, cell, options in updates:
        original = cell["text"]
        value, source = _choose(
            original, options, cell["column"] in amount_columns and cell["row"] > 0
        )
        if (
            financial
            and cell["column"] == 0
            and source == "recognizer"
            and _ordinal(value) != value
        ):
            value, source = _ordinal(value), "ordinal"
        if (cell["row"] == 0 or cell["column"] == 0) and value:
            norm_lbl = normalize_spaced_hangul_label(value)
            if norm_lbl != value:
                value = norm_lbl
        cell["ocr"] = {
            "original": original,
            "alternatives": options,
            "selection": source,
        }
        if idx in multiline_map and value == multiline_map[idx][0]:
            cell["ocr"]["lines"] = multiline_map[idx][2]
            cell["ocr"]["selection"] = "lines"
        cell["text"] = value
    table["cell_recognizer"] = {
        "repo": REPO,
        "revision": REVISION,
        "financial": financial,
    }


_HANGUL_RE = re.compile(r"[가-힣]")
_FUSED_MIXED_SCRIPT_RE = re.compile(r"[a-z][가-힣]|[가-힣][a-z]")
_MIXED_CASE_LATIN_WITH_HANGUL_RE = re.compile(r"\b[A-Z][a-z]{1,}\b")
_DIGIT_INSIDE_ALPHA_RE = re.compile(r"\b[A-Za-z]*\d+[a-z]{2,}\b|\b[a-z]{2,}\d+[A-Za-z]+\b")
_GARBLED_PUNCT_WORD_RE = re.compile(r"[A-Za-z]\)[A-Za-z\s]|[A-Za-z][{}][A-Za-z0-9]")


_STANDALONE_PIPE_I_RE = re.compile(r"(?<=[A-Za-z]\s)\|(?=\s[a-z])")
_LEADING_ZERO_INT_RE = re.compile(r"^0\d{2,}$")


def _cell_needs_vision_rescue(cell: dict, *, is_korean: bool) -> bool:
    txt = str(cell.get("text") or "").strip()
    comp = compact(txt)
    ocr_meta = cell.get("ocr")
    best_sc = 1.0
    if isinstance(ocr_meta, dict):
        alts = ocr_meta.get("alternatives") or []
        best_sc = max((float(sc) for _, sc in alts), default=0.0)
    if _LEADING_ZERO_INT_RE.fullmatch(comp) and best_sc < 0.70:
        return True
    if comp in {"-", "—", "–"} or _AMOUNT.fullmatch(comp):
        return False
    if not txt:
        return True
    if _STANDALONE_PIPE_I_RE.search(txt):
        return True
    if _FUSED_MIXED_SCRIPT_RE.search(txt):
        return True
    if is_korean and _HANGUL_RE.search(txt) and _MIXED_CASE_LATIN_WITH_HANGUL_RE.search(txt):
        return True
    if _DIGIT_INSIDE_ALPHA_RE.search(txt) or _GARBLED_PUNCT_WORD_RE.search(txt):
        return True
    if txt.count("(") != txt.count(")") or txt.count("[") != txt.count("]") or txt.count('"') % 2 == 1:
        return True
    if (
        (cell.get("header") or int(cell.get("row", 99)) <= 1)
        and isinstance(ocr_meta, dict)
        and ocr_meta.get("selection") == "original"
        and best_sc < 0.35
        and len(txt) >= 4
    ):
        return True
    if isinstance(ocr_meta, dict) and ocr_meta.get("selection") == "fallback":
        if best_sc < 0.55 and len(comp) <= 3 and not comp.isdigit():
            return True
    return False


def _run_apple_vision_on_crop(crop, *, is_korean: bool):
    import importlib.util
    from tempfile import TemporaryDirectory

    if importlib.util.find_spec("ocrmac") is None:
        return []
    try:
        from ocrmac import ocrmac  # type: ignore[import-not-found]

        langs = ["ko-KR", "en-US"] if is_korean else ["en-US", "ko-KR"]
        try:
            return ocrmac.OCR(
                crop,
                recognition_level="accurate",
                language_preference=langs,
            ).recognize()
        except (TypeError, ValueError):
            with TemporaryDirectory(prefix="pe_cell_vision_") as tmp:
                png_path = Path(tmp) / "crop.png"
                crop.save(png_path)
                return ocrmac.OCR(
                    str(png_path),
                    recognition_level="accurate",
                    language_preference=langs,
                ).recognize()
    except Exception:
        return []


def apple_vision_rescue(table: dict, crop, *, is_korean: bool = False) -> int:
    """Rescue noisy or empty table cells via a single macOS Apple Vision pass on ``crop``."""
    from parsing_agent.vision_preprocess import normalize_spaced_hangul_label

    cells = table.get("cells") or []
    targets = [c for c in cells if _cell_needs_vision_rescue(c, is_korean=is_korean)]
    if not targets:
        return 0

    annotations = _run_apple_vision_on_crop(crop, is_korean=is_korean)
    if not annotations:
        return 0

    w_px, h_px = crop.size
    boxes = []
    for item in annotations:
        if len(item) < 3 or not isinstance(item[2], (list, tuple)) or len(item[2]) < 4:
            continue
        txt = str(item[0] or "").strip()
        conf = float(item[1]) if item[1] is not None else 0.0
        if not txt or conf < 0.40:
            continue
        nx, ny_bot, nw, nh = (float(v) for v in item[2][:4])
        x0 = nx * w_px
        x1 = (nx + nw) * w_px
        y0 = (1.0 - (ny_bot + nh)) * h_px
        y1 = (1.0 - ny_bot) * h_px
        boxes.append((txt, conf, (x0 + x1) * 0.5, (y0 + y1) * 0.5, x0, x1))

    if not boxes:
        return 0

    rescued = 0
    for cell in targets:
        lx, ty, rx, by = cell["bbox"]
        cell_h = max(8.0, float(by - ty))
        cell_w = max(8.0, float(rx - lx))
        x_margin = max(10.0, cell_w * 0.25)
        inside = [
            (t, sc, cx, cy)
            for t, sc, cx, cy, bx0, bx1 in boxes
            if (lx - 2.0) <= cx <= (rx + 2.0)
            and (ty - 2.0) <= cy <= (by + 2.0)
            and bx0 >= (lx - x_margin)
            and bx1 <= (rx + x_margin)
        ]
        if not inside:
            continue
        band_step = max(8.0, cell_h * 0.38)
        inside.sort(key=lambda item: (round(item[3] / band_step), item[2]))
        cand = " ".join(t for t, _, _, _ in inside).strip()
        if not cand:
            continue
        if is_korean and (cell.get("row") == 0 or cell.get("column") == 0):
            cand = normalize_spaced_hangul_label(cand)
        prev = str(cell.get("text") or "").strip()
        if cand == prev:
            continue
        # For leading-zero numeric cells (e.g. "056"), accept Apple Vision ONLY if it restores a decimal point
        if _LEADING_ZERO_INT_RE.fullmatch(compact(prev)):
            cand_comp = compact(cand)
            if not (
                re.fullmatch(r"0?\.\d+", cand_comp)
                and cand_comp.lstrip("0").lstrip(".") == compact(prev).lstrip("0")
            ):
                continue
        mean_sc = round(sum(sc for _, sc, _, _ in inside) / len(inside), 4)
        ocr_info = cell.get("ocr")
        if not isinstance(ocr_info, dict):
            ocr_info = {"original": prev, "alternatives": []}
        else:
            ocr_info = dict(ocr_info)
        ocr_info["apple_vision"] = [cand, mean_sc]
        ocr_info["selection"] = "apple_vision"
        cell["ocr"] = ocr_info
        cell["text"] = cand
        rescued += 1
    return rescued


_PURE_DOT_LEADER_RE = re.compile(r"(?:\s*\.\s*){3,}$")
_LEADER_TAIL_RE = re.compile(r"\.{3,}(.*)$")
_HEADER_UNMATCHED_QUOTE_RE = re.compile(r"([A-Za-z])['\"`]+$")


def clean_scan_cell_text(text: str, *, is_header: bool = False) -> str:
    """Clean dotted-leader OCR hallucinations and unmatched trailing header footnote quotes."""
    if not text:
        return text
    cleaned = text.strip()
    if not cleaned:
        return ""

    # 1. Dotted-leader OCR noise (e.g. "Civilian labor force. ...0.0.0.ecececeeeeeeeeseess")
    m = _LEADER_TAIL_RE.search(cleaned)
    if m is not None:
        tail = m.group(1)
        tail_stripped = re.sub(r"[\s.]", "", tail.lower())
        if not any(ch in "123456789" for ch in tail_stripped) and set(tail_stripped) <= set("0ceos"):
            cleaned = cleaned[: m.start()].rstrip()
            if cleaned.endswith("."):
                cleaned = cleaned[:-1].rstrip()
    cleaned = _PURE_DOT_LEADER_RE.sub("", cleaned).rstrip()
    if cleaned.endswith(".") and re.search(r"[A-Za-z]{3,}\.$", cleaned):
        # Preserve intentional trailing period only if there was no leader stripped;
        # pure dot leader regex above already removed trailing runs >= 3 dots.
        pass

    # 2. Unmatched trailing footnote quote on headers (e.g. "Seasonally adjusted'" -> "Seasonally adjusted")
    if is_header and cleaned:
        unmatched_single = cleaned.endswith("'") and cleaned.count("'") % 2 == 1
        unmatched_double = cleaned.endswith('"') and cleaned.count('"') % 2 == 1
        unmatched_tick = cleaned.endswith("`") and cleaned.count("`") % 2 == 1
        if (unmatched_single or unmatched_double or unmatched_tick) and not (
            unmatched_single and re.search(r"[A-Za-z]s'$", cleaned)
        ):
            cleaned = _HEADER_UNMATCHED_QUOTE_RE.sub(r"\1", cleaned).rstrip()

    # 3. Standalone pipe misread as English pronoun "I" (e.g. "I thought | was infertile")
    cleaned = _STANDALONE_PIPE_I_RE.sub("I", cleaned)

    # 4. Stray space before closing paren after a digit (e.g. "0.86 (0.81 0.90 )" -> "0.86 (0.81 0.90)")
    cleaned = re.sub(r"(\d)\s+\)", r"\1)", cleaned)

    # 5. Leading/trailing vertical cell-border stroke artifacts (e.g. "|1" -> "1", "|" -> "")
    if not (
        cleaned.startswith("|")
        and cleaned.endswith("|")
        and len(cleaned.strip("|")) >= 1
    ):
        cleaned = re.sub(r"^[|│┃｜]+\s*|\s*[|│┃｜]+$", "", cleaned).strip()

    return cleaned
