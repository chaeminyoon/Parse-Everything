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


@lru_cache(maxsize=1)
def _session(folder):
    import onnxruntime as ort

    ort.disable_telemetry_events()
    _validate(folder)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    model = ort.InferenceSession(
        str(folder / "rec.onnx"), options, providers=["CPUExecutionProvider"]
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


def _read(pixels, model, dictionary, padding):
    import numpy as np
    from PIL import Image

    z = np.pad(pixels, ((padding, padding), (4, 4)), constant_values=255)
    width = max(16, min(1024, round(48 * z.shape[1] / z.shape[0])))
    image = Image.fromarray(z).resize((width, 48), Image.Resampling.BILINEAR)
    tensor = np.tile(np.asarray(image, dtype=np.float32) / 127.5 - 1, (1, 3, 1, 1))
    return _decode(
        model.run(None, {model.get_inputs()[0].name: tensor})[0][0], dictionary
    )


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


def enrich(table, image, folder):
    """Run on image-only cells. Preserve both engines' evidence for review."""
    import numpy as np

    model, dictionary = _session(folder)
    pixels = np.asarray(image.convert("L"))
    updates = []
    for cell in table["cells"]:
        x, y, r, b = map(round, cell["bbox"])
        z = pixels[y + 3 : b - 2, x + 3 : r - 2]
        yy, xx = np.where(z < 190)
        if len(xx) < 5 or yy.max() - yy.min() < 3:
            continue
        region = z[yy.min() : yy.max() + 1, xx.min() : xx.max() + 1]
        value, confidence = _read(region, model, dictionary, 5)
        alternatives = [(value, confidence)]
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
            alternatives.append(_read(region, model, dictionary, 3))
        updates.append((cell, alternatives))
    headers = [
        max(opts, key=lambda pair: pair[1])[0] for c, opts in updates if c["row"] == 0
    ]
    financial = period_header(headers)
    amount_columns = set()
    if financial:
        for cell, options in updates:
            if cell["row"] == 0 and re.fullmatch(
                r"제\d+(?:\([당전]\))?기(?:말)?",
                compact(max(options, key=lambda p: p[1])[0]),
            ):
                amount_columns.update(
                    range(cell["column"], cell["column"] + cell["colspan"])
                )
    for cell, options in updates:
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
        cell["ocr"] = {
            "original": original,
            "alternatives": options,
            "selection": source,
        }
        cell["text"] = value
    table["cell_recognizer"] = {
        "repo": REPO,
        "revision": REVISION,
        "financial": financial,
    }
