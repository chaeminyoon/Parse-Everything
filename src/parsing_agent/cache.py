"""Content-hash result cache for zero-recompute repeated/batch document parsing.

Hashes source file bytes + relevant parsing/OCR configuration (SHA-256).
When enabled (``WorkflowConfig.result_cache_enabled=True`` or ``--cache`` CLI flag),
repeated documents reuse the saved result and materialize its artifacts.
"""
from __future__ import annotations

from dataclasses import asdict
from uuid import uuid4
import hashlib
import json
from pathlib import Path
from typing import Any

from parsing_agent.config import WorkflowConfig
from parsing_agent.llm_usage import llm_usage_summary
from parsing_agent.figures import extract_pdf_figures
from parsing_agent.ingestion import detect_media_type
from parsing_agent.models import (
    EvaluationIssue, JudgeResult, RepairAction,
    DocumentSource,
    DocumentSummary,
    EvaluationMetrics,
    ParseCandidate,
    WorkflowResult,
)
from parsing_agent.revisions import synchronize
from parsing_agent.reporting import write_workflow_artifacts

_CACHE_SCHEMA_VERSION = "v6"  # All-page verification and geometry-based reading order.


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

    fingerprint = asdict(config)
    for key in list(fingerprint):
        if key.endswith("_api_key"):
            fingerprint[key] = bool(fingerprint[key])
    fingerprint["suffix"] = input_path.suffix.casefold()
    fingerprint["mime"] = detect_media_type(input_path)
    hasher.update(json.dumps(fingerprint, sort_keys=True, default=str).encode("utf-8"))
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
        repaired_from=cand_dict.get("repaired_from"),
    )
    candidate = synchronize(candidate)
    m_dict = payload.get("metrics") or {}
    if m_dict.get("judge_result"):
        m_dict["judge_result"] = JudgeResult(**m_dict["judge_result"])
    m_dict["issues"] = [EvaluationIssue(**item) for item in m_dict.get("issues", [])]
    metrics = EvaluationMetrics(**m_dict)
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

    monitoring = report["monitoring"]
    monitoring["llm_usage"] = llm_usage_summary()
    monitoring["judge_feedback_log_path"] = config.judge_feedback_log_path
    if monitoring.get("extracted_figures", {}).get("count"):
        figures = extract_pdf_figures(resolved_input, resolved_out, max_figures=config.extract_figures_max_count)
        if len(figures) != monitoring["extracted_figures"]["count"]:
            return None
        monitoring["extracted_figures"]["paths"] = [f["image_path"] for f in figures]
        for fig in (payload.get("document_ir") or {}).get("figures", []):
            if fig.get("relative_path"):
                fig["image_path"] = str(resolved_out / fig["relative_path"])

    result = WorkflowResult(
        source=source,
        best_candidate=candidate,
        metrics=metrics,
        document_summary=summary,
        repairs=[RepairAction(**a) for a in payload["repairs"]],
        report=report,
    )

    ir_path: Path | None = None
    ir_dict = payload.get("document_ir")
    if config.emit_document_ir and isinstance(ir_dict, dict):
        ir_path = resolved_out / f"{resolved_input.stem}.ir.json"
        ir_dict["source_file"] = resolved_input.name
        report["document_ir"]["ir_path"] = str(ir_path)
        ir_path.write_text(json.dumps(ir_dict, ensure_ascii=False, indent=2), encoding="utf-8")

    result.artifacts = {
        "parsed_output": str(resolved_out / f"{resolved_input.stem}.{candidate.format_name.lstrip('.')}"),
        "json_report": str(resolved_out / f"{resolved_input.stem}.json"),
    }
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
    # OCR artifacts and untracked figures require a fresh materialization.
    if result.source.ocr_artifacts or (not config.emit_document_ir and config.extract_figures_enabled):
        return None
    snapshots = [
        {**item, "content": Path(item["markdown_path"]).read_text(encoding="utf-8")}
        for item in result.report.get("accuracy_snapshots", [])
    ]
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
            "repaired_from": result.best_candidate.repaired_from,
        },
        "metrics": asdict(result.metrics),
        "repairs": [asdict(a) for a in result.repairs],
        "document_summary": (
            {
                "overview": result.document_summary.overview,
                "stats": dict(result.document_summary.stats),
            }
            if result.document_summary is not None
            else None
        ),
        "report": {**result.report, "accuracy_snapshots": snapshots},
        "document_ir": ir_dict,
    }
    tmp_path = entry_path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(entry_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return cache_key
