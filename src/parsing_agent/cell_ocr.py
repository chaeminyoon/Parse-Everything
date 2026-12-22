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
    options.intra_op_num_threads = max(1, min(4, os.cpu_count() or 1))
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
    """Run width-bucketed mini-batch ONNX inference across multiple cells in C++."""
    import numpy as np

    if not items:
        return []
    input_meta = model.get_inputs()[0]
    input_name = input_meta.name
    batch_dim = input_meta.shape[0] if input_meta.shape else 1
    dynamic_batch = not isinstance(batch_dim, int) or batch_dim != 1

    prepared = [(idx, _prepare_cell_tensor(pix, pad)) for idx, (pix, pad) in enumerate(items)]
    results: list[tuple[str, float]] = [("", 0.0)] * len(items)

    if not dynamic_batch:
        for idx, chw in prepared:
            out = model.run(None, {input_name: chw[None, ...]})[0][0]
            results[idx] = _decode(out, dictionary)
        return results

    # Sort by width so each mini-batch pads minimal right whitespace (1.0 in normalized [-1, 1])
    prepared.sort(key=lambda pair: pair[1].shape[-1])
    for start in range(0, len(prepared), chunk_size):
        batch_slice = prepared[start : start + chunk_size]
        max_w = max(chw.shape[-1] for _, chw in batch_slice)
        batch_tensor = np.ones((len(batch_slice), 3, 48, max_w), dtype=np.float32)
        for b_i, (_, chw) in enumerate(batch_slice):
            batch_tensor[b_i, :, :, : chw.shape[-1]] = chw
        try:
            probs_batch = model.run(None, {input_name: batch_tensor})[0]
            for b_i, (orig_idx, _) in enumerate(batch_slice):
                results[orig_idx] = _decode(probs_batch[b_i], dictionary)
        except Exception:
            for orig_idx, chw in batch_slice:
                out = model.run(None, {input_name: chw[None, ...]})[0][0]
                results[orig_idx] = _decode(out, dictionary)
    return results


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
