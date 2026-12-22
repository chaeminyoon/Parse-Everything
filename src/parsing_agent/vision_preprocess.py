"""Lightweight scan preprocessing for document and table crops (pure PIL + optional NumPy).

Addresses the top three real-world Korean/enterprise scan failure modes before TATR / OCR:
1. ``deskew_image``: Projection-variance skew estimation within ``[-max_angle, +max_angle]``
   (coarse-to-fine search) with exact inverse ``unrotate_bbox`` mapping back to source page coordinates.
2. ``suppress_red_stamps``: Selective HSV/RGB red-channel masking that removes overlapping Korean/Asian
   official seals (직인/도장) while preserving dark ink strokes underneath or intersecting the seal.
3. ``normalize_spaced_hangul_label``: Repairs artificially spaced Hangul table headers/stubs
   (e.g. ``"공 유 수 면"`` -> ``"공유수면"``, ``"사 업 비 (백만원)"`` -> ``"사업비 (백만원)"``) without
   altering legitimate multi-word Korean phrases.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Sequence

_HANGUL_SYLLABLE_RE = re.compile(r"^[가-힣]$")
_SPACED_HANGUL_RUN_RE = re.compile(r"(?<![가-힣])(?:[가-힣]\s+){1,7}[가-힣](?![가-힣])")
_PAREN_SPLIT_RE = re.compile(r"(\([^)]*\)|\[[^\]]*\])")

# Common 1-syllable standalone Korean particles/nouns that can legitimately appear separated
_STANDALONE_1SYL_STOP = frozenset({"외", "및", "중", "내", "등", "총", "각", "전", "후", "상", "하"})


@dataclass(frozen=True)
class PreprocessMeta:
    skew_angle_deg: float = 0.0
    red_stamp_pixels_masked: int = 0
    original_size: tuple[int, int] = (0, 0)
    center: tuple[float, float] = (0.0, 0.0)


def normalize_spaced_hangul_label(text: str) -> str:
    """Collapse uniform inter-character Hangul spacing common in HWP/official table headers.

    Examples:
      - ``"공 유 수 면"`` -> ``"공유수면"``
      - ``"사 업 규 모 (㎡)"`` -> ``"사업규모 (㎡)"``
      - ``"구 분"`` -> ``"구분"``
      - ``"부산 북항 1단계"`` -> ``"부산 북항 1단계"`` (unchanged)
    """
    if not text or " " not in text:
        return text

    def _replace_run(match: re.Match[str]) -> str:
        raw = match.group(0)
        tokens = raw.split()
        if len(tokens) < 2 or not all(_HANGUL_SYLLABLE_RE.match(t) for t in tokens):
            return raw
        # Avoid joining if a middle token is a conjunction like "및" or "외" (e.g. "갑 및 을")
        if len(tokens) >= 3 and any(t in {"및", "외", "대", "겸"} for t in tokens[1:-1]):
            return raw
        if len(tokens) == 2 and (tokens[0] in _STANDALONE_1SYL_STOP or tokens[1] in {"외", "등"}):
            return raw
        return "".join(tokens)

    parts = _PAREN_SPLIT_RE.split(text)
    rebuilt: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            # Inside parentheses, e.g. "(단 위 : 백 만 원)" -> "(단위 : 백만원)"
            rebuilt.append(_SPACED_HANGUL_RUN_RE.sub(_replace_run, part))
        else:
            rebuilt.append(_SPACED_HANGUL_RUN_RE.sub(_replace_run, part))
    return " ".join("".join(rebuilt).split())


def suppress_red_stamps(image, *, min_red_excess: int = 48, min_red_value: int = 115):
    """Mask red/vermilion official stamps (직인/인감) to white while keeping dark ink strokes.

    A pixel is classified as red stamp ink when:
      - ``R >= min_red_value``
      - ``R - max(G, B) >= min_red_excess``
      - ``G < 185`` and ``B < 185``
      - Luminance is not deep black ink (when black text overlaps a red seal, the overlap pixel
        becomes dark ``R < 95, G < 65, B < 65`` and is preserved!).
    Returns ``(cleaned_rgb_image, masked_pixel_count)``.
    """
    from PIL import Image

    rgb = image.convert("RGB")
    w, h = rgb.size
    if w < 8 or h < 8:
        return rgb, 0

    try:
        import numpy as np

        arr = np.asarray(rgb, dtype=np.int16)
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        max_gb = np.maximum(g, b)
        # Preserve dark overlapping ink strokes where all channels are dark
        not_dark_ink = (r > 95) | (max_gb > 55)
        red_mask = (
            (r >= min_red_value)
            & ((r - max_gb) >= min_red_excess)
            & (g < 190)
            & (b < 190)
            & not_dark_ink
        )
        count = int(red_mask.sum())
        if count < 12:
            return rgb, 0
        out = arr.astype(np.uint8).copy()
        out[red_mask] = (255, 255, 255)
        return Image.fromarray(out, mode="RGB"), count
    except ImportError:
        raw = bytearray(rgb.tobytes())
        count = 0
        for idx in range(0, len(raw), 3):
            rv, gv, bv = raw[idx], raw[idx + 1], raw[idx + 2]
            mgb = gv if gv >= bv else bv
            if (
                rv >= min_red_value
                and (rv - mgb) >= min_red_excess
                and gv < 190
                and bv < 190
                and (rv > 95 or mgb > 55)
            ):
                raw[idx] = 255
                raw[idx + 1] = 255
                raw[idx + 2] = 255
                count += 1
        if count < 12:
            return rgb, 0
        return Image.frombytes("RGB", (w, h), bytes(raw)), count


def _horizontal_projection_variance(gray_small) -> float:
    w, h = gray_small.size
    if w < 8 or h < 8:
        return 0.0
    try:
        import numpy as np

        ink = (np.asarray(gray_small) < 175).astype(np.float32)
        row_sums = ink.sum(axis=1)
        if float(row_sums.sum()) < 20.0:
            return 0.0
        diffs = np.diff(row_sums)
        return float((diffs * diffs).mean())
    except ImportError:
        data = gray_small.tobytes()
        row_sums: list[int] = []
        total = 0
        for y in range(h):
            base = y * w
            s = 0
            for x in range(w):
                if data[base + x] < 175:
                    s += 1
            row_sums.append(s)
            total += s
        if total < 20 or len(row_sums) < 2:
            return 0.0
        acc = 0.0
        for i in range(len(row_sums) - 1):
            d = float(row_sums[i + 1] - row_sums[i])
            acc += d * d
        return acc / (len(row_sums) - 1)


def estimate_skew_angle(image, *, max_angle: float = 12.0) -> float:
    """Estimate document skew angle in degrees (positive = needs CCW rotation by ``angle`` to deskew)."""
    from PIL import Image

    w, h = image.size
    if min(w, h) < 80:
        return 0.0
    scale = min(1.0, 480.0 / max(w, h))
    sw, sh = max(32, int(round(w * scale))), max(32, int(round(h * scale)))
    small = image.convert("L").resize((sw, sh), Image.Resampling.BILINEAR)
    # Crop 6% border margin to avoid scanner edge black bars dominating projection
    mx, my = int(sw * 0.06), int(sh * 0.06)
    if sw - 2 * mx >= 32 and sh - 2 * my >= 32:
        small = small.crop((mx, my, sw - mx, sh - my))

    base_score = _horizontal_projection_variance(small)
    if base_score <= 0.0:
        return 0.0

    best_angle = 0.0
    best_score = base_score
    # Coarse search: 1.5 deg steps
    angle = -max_angle
    while angle <= max_angle + 1e-6:
        if abs(angle) >= 0.4:
            rot = small.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=255)
            sc = _horizontal_projection_variance(rot)
            if sc > best_score:
                best_score = sc
                best_angle = angle
        angle += 1.5

    # Fine search around best_angle: 0.3 deg steps
    lo = max(-max_angle, best_angle - 1.5)
    hi = min(max_angle, best_angle + 1.5)
    angle = lo
    while angle <= hi + 1e-6:
        rot = small.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=255)
        sc = _horizontal_projection_variance(rot)
        if sc > best_score:
            best_score = sc
            best_angle = angle
        angle += 0.3

    # Only deskew when projection sharpness improves meaningfully (>= 8%) and angle >= 0.6 deg
    if abs(best_angle) < 0.6 or best_score < base_score * 1.08:
        return 0.0
    return round(best_angle, 2)


def deskew_image(image, *, max_angle: float = 12.0):
    """Deskew an image if tilted; returns ``(deskewed_image, angle_deg)``."""
    from PIL import Image

    angle = estimate_skew_angle(image, max_angle=max_angle)
    if abs(angle) < 0.6:
        return image, 0.0
    fill = (255, 255, 255) if image.mode == "RGB" else 255
    rotated = image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=fill)
    return rotated, angle


def unrotate_bbox(
    bbox: Sequence[float],
    angle_deg: float,
    size: tuple[int, int],
) -> list[float]:
    """Map an axis-aligned bbox from a deskewed image (rotated CCW by ``angle_deg``) back to original pixel coords."""
    if abs(angle_deg) < 1e-4:
        return [float(v) for v in bbox[:4]]
    x0, y0, x1, y1 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
    cx, cy = size[0] * 0.5, size[1] * 0.5
    # PIL Image.rotate(angle_deg) rotates CCW in screen coords (y-down):
    # x' - cx =  cos(a)*(x - cx) + sin(a)*(y - cy)
    # y' - cy = -sin(a)*(x - cx) + cos(a)*(y - cy)
    # Inverse (from rotated (x', y') back to original (x, y)):
    rad = math.radians(angle_deg)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    xs: list[float] = []
    ys: list[float] = []
    for px, py in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        dx, dy = px - cx, py - cy
        ox = cx + cos_a * dx - sin_a * dy
        oy = cy + sin_a * dx + cos_a * dy
        xs.append(min(max(0.0, ox), float(size[0])))
        ys.append(min(max(0.0, oy), float(size[1])))
    return [min(xs), min(ys), max(xs), max(ys)]


def preprocess_scan_image(
    image,
    *,
    remove_red_stamps: bool = True,
    deskew: bool = True,
    max_skew_angle: float = 12.0,
):
    """Apply red-stamp suppression + projection deskew and return ``(cleaned_image, PreprocessMeta)``."""
    w, h = image.size
    work = image.convert("RGB") if image.mode != "RGB" else image
    masked_px = 0
    if remove_red_stamps:
        work, masked_px = suppress_red_stamps(work)
    angle = 0.0
    if deskew:
        work, angle = deskew_image(work, max_angle=max_skew_angle)
    return work, PreprocessMeta(
        skew_angle_deg=angle,
        red_stamp_pixels_masked=masked_px,
        original_size=(w, h),
        center=(w * 0.5, h * 0.5),
    )
