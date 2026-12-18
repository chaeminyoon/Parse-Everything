"""Content-hash result cache for zero-recompute repeated/batch document parsing.

Hashes source file bytes + relevant parsing/OCR configuration (SHA-256).
When enabled (``WorkflowConfig.result_cache_enabled=True`` or ``--cache`` CLI flag),
repeated documents return in <2ms with identical Markdown, IR, metrics, and HITL decision.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from parsing_agent.config import WorkflowConfig
from parsing_agent.ingestion import detect_media_type
from parsing_agent.models import (
    DocumentSource,
    DocumentSummary,
    EvaluationMetrics,
    ParseCandidate,
    WorkflowResult,
)
from parsing_agent.reporting import write_workflow_artifacts

_CACHE_SCHEMA_VERSION = "v1"


def compute_document_cache_key(input_path: Path, config: WorkflowConfig) -> str:
    """Return a deterministic SHA-256 hex digest for ``input_path`` + parsing config."""
    hasher = hashlib.sha256()
    hasher.update(_CACHE_SCHEMA_VERSION.encode("utf-8"))
    with input_path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            hasher.update(chunk)

    fingerprint = {
        "parser_names": list(config.parser_names),
        "output_format": config.output_format,
        "ocr_enabled": config.ocr_enabled,
        "ocr_provider": config.ocr_provider,
        "ocr_languages": config.ocr_languages,
        "ocr_auto_rotate": config.ocr_auto_rotate,
        "ocr_min_confidence": config.ocr_min_confidence,
        "min_total_score": config.min_total_score,
        "min_text_coverage": config.min_text_coverage,
        "max_repair_rounds": config.max_repair_rounds,
        "emit_document_ir": config.emit_document_ir,
        "extract_figures_enabled": config.extract_figures_enabled,
        "page_reparse_enabled": config.page_reparse_enabled,
        "has_judge_key": bool(config.judge_api_key),
        "judge_model": config.judge_model if config.judge_api_key else None,
        "ocr_vlm_base_url": config.ocr_vlm_base_url,
    }
    hasher.update(json.dumps(fingerprint, sort_keys=True).encode("utf-8"))
    return hasher.hexdigest()


def _cache_entry_path(cache_dir: Path, cache_key: str) -> Path:
    return cache_dir / f"{cache_key}.json"


def lookup_cached_result(
    input_path: Path,
    config: WorkflowConfig,
    output_dir: Path,
    *,
    run_id: str,
) -> tuple[WorkflowResult, dict[str, Path]] | None:
    """Return a hydrated ``(WorkflowResult, artifacts)`` if a valid cache entry exists."""
    if not config.result_cache_enabled or not input_path.is_file():
        return None
    cache_key = compute_document_cache_key(input_path, config)
    entry_path = _cache_entry_path(Path(config.result_cache_dir), cache_key)
    if not entry_path.is_file():
        return None
    try:
        payload = json.loads(entry_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("schema_version") != _CACHE_SCHEMA_VERSION:
        return None

    resolved_input = input_path.resolve()
    resolved_out = Path(output_dir)
    resolved_out.mkdir(parents=True, exist_ok=True)

    source = DocumentSource(
        path=resolved_input,
        media_type=str(payload.get("media_type") or detect_media_type(resolved_input)),
        size_bytes=resolved_input.stat().st_size,
        run_id=run_id,
        extracted_text=payload.get("extracted_text"),
        page_count=payload.get("page_count"),
        ocr_metadata=dict(payload.get("ocr_metadata") or {}),
        ocr_artifacts={},
        diagnostics=dict(payload.get("diagnostics") or {}),
    )
    cand_dict = payload.get("candidate") or {}
    candidate = ParseCandidate(
        parser_name=str(cand_dict.get("parser_name") or "cached"),
        content=str(cand_dict.get("content") or ""),
        format_name=str(cand_dict.get("format_name") or config.output_format),
        metadata=dict(cand_dict.get("metadata") or {}),
        source_path=resolved_input,
    )
    m_dict = payload.get("metrics") or {}
    metrics = EvaluationMetrics(
        text_coverage=float(m_dict.get("text_coverage", 0.0)),
        normalized_similarity=float(m_dict.get("normalized_similarity", 0.0)),
        structure_retention=float(m_dict.get("structure_retention", 0.0)),
        table_preservation=float(m_dict.get("table_preservation", 0.0)),
        empty_block_penalty=float(m_dict.get("empty_block_penalty", 0.0)),
        repetition_penalty=float(m_dict.get("repetition_penalty", 0.0)),
        total_score=float(m_dict.get("total_score", 0.0)),
        table_cell_similarity=m_dict.get("table_cell_similarity"),
        table_issues=list(m_dict.get("table_issues") or []),
        notes=list(m_dict.get("notes") or []),
    )
    sum_dict = payload.get("document_summary")
    summary = (
        DocumentSummary(
            file_name=resolved_input.name,
            media_type=source.media_type,
            page_count=source.page_count,
            overview=str(sum_dict.get("overview") or ""),
            stats=dict(sum_dict.get("stats") or {}),
        )
        if isinstance(sum_dict, dict)
        else None
    )
    report = dict(payload.get("report") or {})
    report.setdefault("monitoring", {})
    report["monitoring"]["cache_hit"] = True
    report["monitoring"]["cache_key"] = cache_key

    result = WorkflowResult(
        source=source,
        best_candidate=candidate,
        metrics=metrics,
        document_summary=summary,
        repairs=[],
        report=report,
    )

    ir_path: Path | None = None
    ir_dict = payload.get("document_ir")
    if config.emit_document_ir and isinstance(ir_dict, dict):
        ir_path = resolved_out / f"{resolved_input.stem}.ir.json"
        ir_path.write_text(json.dumps(ir_dict, ensure_ascii=False, indent=2), encoding="utf-8")

    artifacts = write_workflow_artifacts(result, resolved_out)
    if ir_path is not None and ir_path.exists():
        artifacts["document_ir"] = ir_path
    result.artifacts = {name: str(path) for name, path in artifacts.items()}
    return result, artifacts


def store_cached_result(
    input_path: Path,
    config: WorkflowConfig,
    result: WorkflowResult,
    *,
    ir_dict: dict[str, Any] | None = None,
) -> str | None:
    """Persist ``WorkflowResult`` into the content-hash cache directory."""
    if not config.result_cache_enabled or not input_path.is_file():
        return None
    cache_dir = Path(config.result_cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_key = compute_document_cache_key(input_path, config)
    entry_path = _cache_entry_path(cache_dir, cache_key)

    # Strip large non-JSON-friendly items from candidate metadata safely
    cand_meta = {
        k: v
        for k, v in (result.best_candidate.metadata or {}).items()
        if k != "ir_elements"
    }
    payload: dict[str, Any] = {
        "schema_version": _CACHE_SCHEMA_VERSION,
        "cache_key": cache_key,
        "media_type": result.source.media_type,
        "page_count": result.source.page_count,
        "extracted_text": result.source.extracted_text,
        "ocr_metadata": result.source.ocr_metadata,
        "diagnostics": result.source.diagnostics,
        "candidate": {
            "parser_name": result.best_candidate.parser_name,
            "content": result.best_candidate.content,
            "format_name": result.best_candidate.format_name,
            "metadata": cand_meta,
        },
        "metrics": {
            "text_coverage": result.metrics.text_coverage,
            "normalized_similarity": result.metrics.normalized_similarity,
            "structure_retention": result.metrics.structure_retention,
            "table_preservation": result.metrics.table_preservation,
            "empty_block_penalty": result.metrics.empty_block_penalty,
            "repetition_penalty": result.metrics.repetition_penalty,
            "total_score": result.metrics.total_score,
            "table_cell_similarity": result.metrics.table_cell_similarity,
            "table_issues": list(result.metrics.table_issues),
            "notes": list(result.metrics.notes),
        },
        "document_summary": (
            {
                "overview": result.document_summary.overview,
                "stats": dict(result.document_summary.stats),
            }
            if result.document_summary is not None
            else None
        ),
        "report": result.report,
        "document_ir": ir_dict,
    }
    tmp_path = entry_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(entry_path)
    return cache_key
