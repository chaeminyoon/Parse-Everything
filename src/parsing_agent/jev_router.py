"""System-One Jev Decision Router & Crop Quality Evaluator (Stage 1 Gate).

Implements a fast, non-generative probabilistic decision layer between:
- Stage 0: 0ms deterministic mathematical invariants (table sums, numeric retention, raster trap)
- Stage 1: ``JevDecisionAdapter`` scoring localized ``(page, bbox)`` crops / document state
           into a calibrated probability ``score in [0, 1]`` and typed action:
           ``"auto_accept"`` | ``"repair_crop"`` | ``"human_review"``
- Stage 2: Generative crop-level VLM HTML 2D table repair (only on crops Jev rejects)

Supported ``jev_provider`` backends:
- ``"calibrated-local"``: 0ms offline logistic System-One head over 10 structural/numeric evidence
  features (with optional JSON weight loading via ``jev_weights_path``).
- ``"minicpm-ocr-jev"``: Multimodal crop evaluator over an OpenAI-compatible vision endpoint
  scoring ``(crop_image_png, candidate_markdown) -> score in [0, 1]`` (``max_tokens=20``).
- ``"typesafe-jev"``: Typed-question HTTP decision model (supports TypeSafe Jev ``state + questions``
  JSON protocol and OpenAI ``/chat/completions`` strict schema fallback).
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field, replace
import json
import math
from pathlib import Path
import re
from typing import Any, Sequence
from urllib import request

from parsing_agent.config import WorkflowConfig
from parsing_agent.filetype import is_pdf_source
from parsing_agent.models import (
    DocumentSource,
    EvaluationMetrics,
    ParseCandidate,
)
from parsing_agent.verification import HumanReviewDecision

# Hard mathematical / safety invariants that a probabilistic router must NEVER override.
HARD_INVARIANT_REASONS: frozenset[str] = frozenset(
    {
        "empty_or_truncated_output",
        "table_arithmetic_invariant_violation",
        "clinical_dosage_invariant_violation",
        "numeric_cell_mismatch",
        "high_raster_image_content",
        "high_hallucination_risk",
        "ocr_regions_unresolved",
        "low_ocr_confidence",
        "monthly_table_mismatch",
    }
)

# Soft heuristic flags prone to over-rejecting valid complex/multi-column/form documents.
RESCUABLE_SOFT_REASONS: frozenset[str] = frozenset(
    {
        "quality_gate_failed",
        "reading_order_error",
        "unresolved_table_issues",
    }
)

# Default calibrated logistic weights over the 10-dim evidence vector:
# [bias, coverage, num_ret, hdr_bind, col_cons, table_grounding, read_order, total_score, clean_blocks, non_rep]
DEFAULT_JEV_WEIGHTS: tuple[float, ...] = (
    -6.35,
    2.40,
    2.95,
    1.85,
    1.35,
    1.15,
    0.55,
    1.10,
    0.45,
    0.45,
)

_SCORE_NUM_RE = re.compile(r"(?:1(?:\.0+)?|0?\.\d+)")


@dataclass(frozen=True, slots=True)
class JevCropScore:
    region_id: str
    kind: str
    page: int | None
    bbox: list[float] | None
    score: float
    provider: str
    needs_repair: bool


@dataclass(slots=True)
class JevVerdict:
    applied: bool
    provider: str
    score: float
    action: str  # "auto_accept" | "repair_crop" | "human_review"
    rescued: bool = False
    rescued_reasons: list[str] = field(default_factory=list)
    blocked_hard_reasons: list[str] = field(default_factory=list)
    crop_scores: list[JevCropScore] = field(default_factory=list)
    repair_targets: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "provider": self.provider,
            "score": round(self.score, 4),
            "action": self.action,
            "rescued": self.rescued,
            "rescued_reasons": list(self.rescued_reasons),
            "blocked_hard_reasons": list(self.blocked_hard_reasons),
            "crop_scores": [
                {
                    "region_id": c.region_id,
                    "kind": c.kind,
                    "page": c.page,
                    "bbox": c.bbox,
                    "score": round(c.score, 4),
                    "provider": c.provider,
                    "needs_repair": c.needs_repair,
                }
                for c in self.crop_scores
            ],
            "repair_targets": list(self.repair_targets),
        }


def load_jev_weights(path: str | Path | None) -> tuple[float, ...]:
    if not path:
        return DEFAULT_JEV_WEIGHTS
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    weights = tuple(float(w) for w in data["weights"])
    if len(weights) != 10 or not all(math.isfinite(w) for w in weights):
        raise ValueError("Jev weights must contain 10 finite floats")
    return weights


def extract_jev_features(
    metrics: EvaluationMetrics,
    hitl: HumanReviewDecision,
) -> tuple[float, ...]:
    table_ground = (
        float(metrics.table_cell_similarity)
        if metrics.table_cell_similarity is not None
        else float(metrics.table_preservation)
    )
    return (
        1.0,
        max(0.0, min(1.0, float(metrics.text_coverage))),
        max(0.0, min(1.0, float(hitl.numeric_retention))),
        max(0.0, min(1.0, float(hitl.header_numeric_binding))),
        max(0.0, min(1.0, float(hitl.table_column_consistency))),
        max(0.0, min(1.0, table_ground)),
        max(0.0, min(1.0, float(hitl.reading_order_consistency))),
        max(0.0, min(1.0, float(metrics.total_score))),
        max(0.0, min(1.0, 1.0 - float(metrics.empty_block_penalty))),
        max(0.0, min(1.0, 1.0 - float(metrics.repetition_penalty))),
    )


def calibrated_logistic_score(
    features: Sequence[float],
    weights: Sequence[float] = DEFAULT_JEV_WEIGHTS,
) -> float:
    logit = sum(f * w for f, w in zip(features, weights, strict=True))
    clamped = max(-40.0, min(40.0, logit))
    return 1.0 / (1.0 + math.exp(-clamped))


def _collect_suspect_regions(
    candidate: ParseCandidate,
    max_crops: int,
) -> list[dict[str, Any]]:
    ir_elements = candidate.metadata.get("ir_elements") or []
    tables = [
        el
        for el in ir_elements
        if isinstance(el, dict)
        and el.get("kind") == "table"
        and isinstance(el.get("bbox"), (list, tuple))
        and len(el["bbox"]) == 4
    ]
    if tables:
        # Prioritize tables with spanning cells or fewer columns/empty slots first
        ranked = sorted(
            tables,
            key=lambda t: (not bool(t.get("has_spanning_cells")), int(t.get("row_count") or 0)),
        )
        return ranked[: max(1, max_crops)]
    paras = [
        el
        for el in ir_elements
        if isinstance(el, dict)
        and isinstance(el.get("bbox"), (list, tuple))
        and len(el["bbox"]) == 4
        and str(el.get("text") or "").strip()
    ]
    return paras[: max(1, max_crops)]


def _render_pdf_bbox_data_url(pdf_path: Path, page_number: int, bbox: Sequence[float]) -> str | None:
    try:
        import fitz
        from parsing_agent.pdf_context import _FITZ_LOCK

        with _FITZ_LOCK, fitz.open(pdf_path) as doc:
            if not (1 <= page_number <= doc.page_count):
                return None
            page = doc[page_number - 1]
            clip = fitz.Rect(float(bbox[0]) - 6, float(bbox[1]) - 6, float(bbox[2]) + 6, float(bbox[3]) + 6) & page.rect
            if clip.is_empty:
                return None
            scale = min(2.8, 1800.0 / max(clip.width, clip.height, 1.0))
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
            b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
            return f"data:image/png;base64,{b64}"
    except Exception:
        return None


def _parse_probability_from_payload(payload: Any) -> float | None:
    if isinstance(payload, (int, float)) and not isinstance(payload, bool):
        val = float(payload)
        return val / 100.0 if 1.0 < val <= 100.0 else max(0.0, min(1.0, val))
    if isinstance(payload, dict):
        # TypeSafe Jev response style: {"answers": {"parse_valid": {"value": 0.94, "confidence": 0.96}}}
        answers = payload.get("answers") or payload.get("decisions")
        if isinstance(answers, dict):
            pv = answers.get("parse_valid") or answers.get("score")
            if isinstance(pv, dict) and isinstance(pv.get("value"), (int, float)):
                return max(0.0, min(1.0, float(pv["value"])))
            if isinstance(pv, (int, float)):
                return max(0.0, min(1.0, float(pv)))
        for key in ("score", "correctness", "probability", "confidence"):
            if isinstance(payload.get(key), (int, float)):
                val = float(payload[key])
                return val / 100.0 if 1.0 < val <= 100.0 else max(0.0, min(1.0, val))
        # OpenAI /chat/completions wrapper
        choices = payload.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message") if isinstance(choices[0], dict) else None
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, str):
                content_str = content.strip()
                try:
                    return _parse_probability_from_payload(json.loads(content_str))
                except json.JSONDecodeError:
                    m = _SCORE_NUM_RE.search(content_str)
                    if m:
                        return max(0.0, min(1.0, float(m.group(0))))
    return None


def _post_json(url: str, payload: dict[str, Any], api_key: str | None, timeout: float) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class JevDecisionAdapter:
    """System-One decision gate for fast rescue vs. crop-VLM repair vs. human review."""

    def __init__(
        self,
        config: WorkflowConfig,
        *,
        transport: Any | None = None,
    ) -> None:
        self._config = config
        self._transport = transport or _post_json
        self._weights = load_jev_weights(getattr(config, "jev_weights_path", None))

    def _score_crop_minicpm(
        self,
        image_data_url: str,
        region_markdown: str,
        base_url: str,
    ) -> float | None:
        endpoint = base_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint = f"{endpoint}/chat/completions"
        payload = {
            "model": getattr(self._config, "jev_model", None) or "MiniCPM-OCR-Jev",
            "temperature": 0.0,
            "max_tokens": 20,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": image_data_url}},
                        {
                            "type": "text",
                            "text": (
                                "Evaluate OCR/table parsing fidelity from 0.00 to 1.00. "
                                'Reply ONLY JSON {"score": <0.00..1.00>}:\n'
                                + region_markdown[:2500]
                            ),
                        },
                    ],
                }
            ],
        }
        api_key = getattr(self._config, "jev_api_key", None) or "local"
        timeout = float(getattr(self._config, "jev_timeout_seconds", 8.0))
        resp = self._transport(endpoint, payload, api_key, timeout)
        return _parse_probability_from_payload(resp)

    def _score_state_typesafe(
        self,
        state_summary: dict[str, Any],
        base_url: str,
    ) -> float | None:
        endpoint = base_url.rstrip("/")
        api_key = getattr(self._config, "jev_api_key", None) or "local"
        timeout = float(getattr(self._config, "jev_timeout_seconds", 6.0))
        if endpoint.endswith("/decide"):
            payload = {
                "model": getattr(self._config, "jev_model", None) or "jev-1",
                "state": state_summary,
                "questions": {
                    "parse_valid": {
                        "type": "score",
                        "description": "Probability [0..1] that the parsed document tables and text preserve all source values without structural corruption.",
                    },
                    "action": {
                        "type": "choice",
                        "options": ["auto_accept", "repair_crop", "human_review"],
                    },
                },
            }
        else:
            if not endpoint.endswith("/chat/completions"):
                endpoint = f"{endpoint}/chat/completions"
            payload = {
                "model": getattr(self._config, "jev_model", None) or "jev-1",
                "temperature": 0.0,
                "max_tokens": 24,
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            'Return ONLY JSON {"score": <0.00..1.00>, "action": "auto_accept"|"repair_crop"|"human_review"} '
                            "for this document verification state:\n"
                            + json.dumps(state_summary, ensure_ascii=False)
                        ),
                    }
                ],
            }
        resp = self._transport(endpoint, payload, api_key, timeout)
        return _parse_probability_from_payload(resp)

    def evaluate(
        self,
        source: DocumentSource,
        candidate: ParseCandidate,
        metrics: EvaluationMetrics,
        hitl: HumanReviewDecision,
    ) -> JevVerdict:
        provider = str(getattr(self._config, "jev_provider", "calibrated-local") or "calibrated-local").strip().lower()
        accept_thresh = float(getattr(self._config, "jev_accept_threshold", 0.88))
        repair_thresh = float(getattr(self._config, "jev_repair_threshold", 0.55))
        max_crops = int(getattr(self._config, "jev_max_crops", 4))

        reasons_set = set(hitl.review_reasons or ())
        hard_hits = sorted(reasons_set & HARD_INVARIANT_REASONS)
        if hitl.numeric_retention < 0.85 and "low_numeric_retention" not in hard_hits:
            hard_hits.append("low_numeric_retention")
        if metrics.text_coverage < 0.85 and "low_text_coverage" not in hard_hits:
            hard_hits.append("low_text_coverage")

        features = extract_jev_features(metrics, hitl)
        local_score = calibrated_logistic_score(features, self._weights)

        suspects = _collect_suspect_regions(candidate, max_crops=max_crops)
        crop_scores: list[JevCropScore] = []
        base_url = getattr(self._config, "jev_base_url", None) or (
            getattr(self._config, "ocr_vlm_base_url", None) if provider == "minicpm-ocr-jev" else None
        )

        effective_provider = provider
        final_score = local_score

        if provider == "minicpm-ocr-jev" and base_url and is_pdf_source(source) and source.path.is_file() and suspects:
            remote_scores: list[float] = []
            for idx, el in enumerate(suspects, start=1):
                pg = int(el.get("page") or (el.get("pages") or [1])[0])
                bbox = list(el["bbox"])
                reg_id = str(el.get("table_id") or f"p{pg}-r{idx}")
                data_url = _render_pdf_bbox_data_url(source.path, pg, bbox)
                sc: float | None = None
                if data_url:
                    try:
                        sc = self._score_crop_minicpm(data_url, str(el.get("text") or ""), base_url)
                    except Exception:
                        sc = None
                if sc is None:
                    sc = local_score
                    crop_prov = "calibrated-local-fallback"
                else:
                    remote_scores.append(sc)
                    crop_prov = "minicpm-ocr-jev"
                crop_scores.append(
                    JevCropScore(
                        region_id=reg_id,
                        kind=str(el.get("kind") or "region"),
                        page=pg,
                        bbox=bbox,
                        score=sc,
                        provider=crop_prov,
                        needs_repair=sc < accept_thresh,
                    )
                )
            if remote_scores:
                # Conservative aggregation: minimum crop score governs table safety
                final_score = 0.65 * min(remote_scores) + 0.35 * local_score
            else:
                effective_provider = "calibrated-local"
        elif provider == "typesafe-jev" and base_url:
            state_payload = {
                "media_type": source.media_type,
                "page_count": source.page_count,
                "review_reasons": list(hitl.review_reasons),
                "features": {
                    "text_coverage": round(metrics.text_coverage, 4),
                    "numeric_retention": round(hitl.numeric_retention, 4),
                    "header_numeric_binding": round(hitl.header_numeric_binding, 4),
                    "table_column_consistency": round(hitl.table_column_consistency, 4),
                    "table_cell_similarity": metrics.table_cell_similarity,
                    "reading_order_consistency": round(hitl.reading_order_consistency, 4),
                    "total_score": round(metrics.total_score, 4),
                },
                "excerpt": candidate.content[:1600],
            }
            try:
                remote_sc = self._score_state_typesafe(state_payload, base_url)
            except Exception:
                remote_sc = None
            if remote_sc is not None:
                final_score = 0.70 * remote_sc + 0.30 * local_score
            else:
                effective_provider = "calibrated-local"
        else:
            effective_provider = "calibrated-local"
            for idx, el in enumerate(suspects, start=1):
                pg = int(el.get("page") or (el.get("pages") or [1])[0]) if (el.get("page") or el.get("pages")) else None
                crop_scores.append(
                    JevCropScore(
                        region_id=str(el.get("table_id") or f"r{idx}"),
                        kind=str(el.get("kind") or "region"),
                        page=pg,
                        bbox=list(el["bbox"]) if el.get("bbox") else None,
                        score=local_score,
                        provider="calibrated-local",
                        needs_repair=local_score < accept_thresh,
                    )
                )

        # Build localized repair targets for any table/region needing Stage 2 VLM repair
        repair_targets = [
            {
                "region_id": cs.region_id,
                "kind": cs.kind,
                "page": cs.page,
                "bbox": cs.bbox,
                "jev_score": round(cs.score, 4),
            }
            for cs in crop_scores
            if cs.needs_repair and cs.bbox is not None
        ]

        # Decision policy:
        # 1. Hard invariant failures NEVER auto-accept; route to repair_crop if table-related & repairable, else human_review
        if hard_hits:
            table_repairable = any(
                r in {"broken_header_numeric_binding", "inconsistent_table_columns", "low_table_cell_similarity"}
                for r in reasons_set
            )
            action = "repair_crop" if (table_repairable and repair_targets) else "human_review"
            return JevVerdict(
                applied=True,
                provider=effective_provider,
                score=final_score,
                action=action,
                rescued=False,
                blocked_hard_reasons=hard_hits,
                crop_scores=crop_scores,
                repair_targets=repair_targets,
            )

        # 2. Only soft heuristic flags remain (or already clean):
        non_soft = reasons_set - RESCUABLE_SOFT_REASONS
        if not non_soft and final_score >= accept_thresh:
            return JevVerdict(
                applied=True,
                provider=effective_provider,
                score=final_score,
                action="auto_accept",
                rescued=not hitl.auto_processable,
                rescued_reasons=sorted(reasons_set),
                crop_scores=crop_scores,
                repair_targets=[],
            )

        if final_score >= repair_thresh and repair_targets:
            return JevVerdict(
                applied=True,
                provider=effective_provider,
                score=final_score,
                action="repair_crop",
                rescued=False,
                crop_scores=crop_scores,
                repair_targets=repair_targets,
            )

        return JevVerdict(
            applied=True,
            provider=effective_provider,
            score=final_score,
            action="human_review",
            rescued=False,
            crop_scores=crop_scores,
            repair_targets=repair_targets,
        )


def apply_jev_rescue_to_hitl(
    hitl: HumanReviewDecision,
    verdict: JevVerdict,
) -> HumanReviewDecision:
    """Promote a soft-flagged HumanReviewDecision to ``auto_accept`` when Jev approves with 0 hard violations."""
    if hitl.auto_processable or verdict.action != "auto_accept" or verdict.blocked_hard_reasons:
        return hitl
    return replace(
        hitl,
        decision="auto_accept",
        auto_processable=True,
        confidence=round(max(hitl.confidence, verdict.score), 4),
        review_priority="none",
        review_reasons=[],
    )
