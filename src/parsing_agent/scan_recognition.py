"""Bounded PP-OCR word retries and a trainable, optional selection head."""

import json
import math
import re
from difflib import SequenceMatcher
from pathlib import Path


def features(a, p, b, q):
    return (
        1.0,
        p,
        q,
        len(a) / 10,
        len(b) / 10,
        abs(len(a) - len(b)) / 10,
        SequenceMatcher(None, a.lower(), b.lower()).ratio(),
        float(a.isalpha()),
        float(b.isalpha()),
        float(" " in b),
    )


def predict(weights, x):
    return 1 / (
        1
        + math.exp(
            -max(-40, min(40, sum(a * b for a, b in zip(weights, x, strict=True))))
        )
    )


def load_gate(path):
    if not path:
        return None
    obj = json.loads(Path(path).read_text(encoding="utf8"))
    weights = obj["weights"]
    if (
        obj["version"] != 1
        or len(weights) != 10
        or not all(math.isfinite(x) for x in weights)
    ):
        raise ValueError("Invalid gate")
    return weights


def apply_predictions(stats, options, gate=None, *, language="eng"):
    words = stats["words"]
    if stats["text"].split() != [w["text"] for w in words]:
        return stats
    allow_korean = "kor" in str(language or "").split("+")
    revised = list(words)
    edits = 0
    for j, (alt, q) in options.items():
        w = words[j]
        raw, p = w["text"], w["conf"]
        if (
            raw == alt
            or len(alt) < 2
            or q <= 0.90
            or any(c.isdigit() for c in raw + alt)
        ):
            continue
        if (
            (not allow_korean and not alt.isascii())
            or not any(c.isalpha() for c in alt)
            or "<" in alt
            or ">" in alt
        ):
            continue
        if gate is None:
            accept = q > p + 0.13
        else:
            accept = predict(gate, features(raw, p, alt, q)) >= 0.65
        if accept:
            edits += 1
            revised[j] = {**w, "text": alt, "original": raw, "recognizer_score": q}
    tokens = iter(revised)
    text = re.sub(r"\S+", lambda m: next(tokens)["text"], stats["text"])
    if options:
        text = re.sub(r"(?<=[a-z])-[ \t]*\n[ \t]*(?=[a-z])", "", text)
    return {
        **stats,
        "words": revised,
        "text": text,
        "word_retries": len(options),
        "word_changes": edits,
    }


def propose(image, stats, folder, *, language="eng"):
    import numpy as np
    from PIL import Image

    from parsing_agent.cell_ocr import _read_batch, _session

    root = Path(folder)
    kor_dir = root / "languages/korean"
    eng_dir = root / "languages/english"
    use_kor = "kor" in str(language or "").split("+") and (kor_dir / "rec.onnx").exists()
    model, dictionary = _session(kor_dir if use_kor else eng_dir)
    indices = []
    crops = []
    with Image.open(image) as source:
        if source.width * source.height > 16000000:
            return {}
        pixels = np.asarray(source.convert("RGB")).mean(2).astype("uint8")
    for j, w in enumerate(stats["words"]):
        if len(indices) >= 96:
            break
        if w["conf"] >= 0.9 or not w.get("bbox"):
            continue
        x, y, width, height = w["bbox"]
        if min(width, height) < 6 or width / height > 18 or height / width > 2:
            continue
        crop = pixels[max(0, y - 2) : y + height + 2, max(0, x - 2) : x + width + 2]
        if crop.size:
            indices.append(j)
            crops.append(crop)
    if not crops:
        return {}
    preds = _read_batch(crops, model, dictionary, 3)
    return dict(zip(indices, preds, strict=True))


def recognize(image, stats, folder, gate_path=None, *, language="eng"):
    return apply_predictions(
        stats,
        propose(image, stats, folder, language=language),
        load_gate(gate_path),
        language=language,
    )
