"""Extraction consistency verification and Human-in-the-Loop (HITL) auto-processing gate.

Directly evaluates:
1. Numeric token retention & header-to-numeric binding inside tables.
2. Document reading-order monotonicity (multi-column / block scramble detection).
3. Table column structure & cell-level TEDS-lite grounding consistency.
4. Silent raster/image omission risk (prevents false auto-accept on figure-tables).
5. Automated decision routing: ``auto_accept`` vs ``human_review`` with priority & reasons.
"""
from __future__ import annotations

import re
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from parsing_agent.config import WorkflowConfig
from parsing_agent.evaluation import (
    _extract_markdown_table_blocks,
    calculate_table_structure_consistency,
    strip_markdown_decorations,
)
from parsing_agent.filetype import is_pdf_source
from parsing_agent.invariants import evaluate_domain_invariants
from parsing_agent.models import (
    DocumentSource,
    EvaluationMetrics,
    ParseCandidate,
    load_document_source_text,
)
from parsing_agent.numeric_cells import (
    numeric_conflicts,
    binding_metrics,
    page_binding_metrics,
)
from parsing_agent.revisions import NUMBER_RE as _NUMBER_RE
from parsing_agent.revisions import normalize_number as _normalize_number
from parsing_agent.table_metrics import Grid, parse_markdown_table_grid

_PURE_NUM_CELL_RE = re.compile(r"^[-+]?\d[\d,.]*(?:\s*[%a-zA-Z/°℃]+)?$")
_WS_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"\w+")
_PAGE_MARKER_RE = re.compile(r"^\s*<!--\s*page\s+\d+\s*-->\s*$")


def _norm(text: str) -> str:
    return _WS_RE.sub(" ", text.strip()).lower()


def calculate_numeric_retention(
    source_text: str, candidate_text: str, *, counts=None
) -> float:
    """Measure how faithfully numeric values from ``source_text`` survive in ``candidate_text``.

    Critical for quantitative / technical / environmental reports where dropping
    or splitting decimals corrupts downstream decisions.
    """
    src_nums = Counter(_normalize_number(m.group(0)) for m in _NUMBER_RE.finditer(source_text))
    if not src_nums:
        return 1.0
    cand_nums = (
        counts
        if counts is not None
        else Counter(
            _normalize_number(m.group(0)) for m in _NUMBER_RE.finditer(candidate_text)
        )
    )
    matched = sum(min(cnt, cand_nums[num]) for num, cnt in src_nums.items())
    return matched / sum(src_nums.values())


def _extract_table_header_numeric_pairs(grid: Grid) -> list[tuple[str, str]]:
    """Extract ``(col_header, normalized_number)`` pairs from a parsed table grid."""
    if len(grid) < 2:
        return []
    header = grid[0]
    pairs: list[tuple[str, str]] = []
    for row in grid[1:]:
        for col_idx, cell in enumerate(row):
            if not cell:
                continue
            nums = [_normalize_number(m.group(0)) for m in _NUMBER_RE.finditer(cell)]
            if not nums:
                continue
            col_header = _norm(header[col_idx]) if col_idx < len(header) else ""
            for num in nums:
                pairs.append((col_header, num))
    return pairs


def calculate_header_numeric_binding(
    candidate_text: str,
    reference_grids: list[Grid] | None = None,
    *, conflicts: list[dict] | None = None,
) -> dict[str, Any]:
    """Verify that numeric values inside tables stay bound to valid column headers.

    Detects two common failure modes:
    - **Unbound numeric cells**: numeric cell sits under an empty or purely numeric header
      (missing header / shifted column / lost multi-level header).
    - **Cross-grid binding drift**: when PDF reference grids exist, compares
      ``(header, number)`` multiset overlap against candidate tables.
    """
    table_blocks = _extract_markdown_table_blocks(candidate_text)
    cand_grids: list[Grid] = []
    for block in table_blocks:
        if block and block[0].strip().lower().startswith("<table"):
            continue
        grid = parse_markdown_table_grid(block)
        if len(grid) >= 2:
            cand_grids.append(grid)

    if not cand_grids:
        if reference_grids:
            # Source has ruled tables with numeric data, candidate has zero tables!
            ref_pairs = [p for g in reference_grids for p in _extract_table_header_numeric_pairs(g)]
            if ref_pairs:
                return {
                    "score": 0.0,
                    "bound_ratio": 0.0,
                    "reference_match_ratio": 0.0,
                    "numeric_cells_checked": 0,
                    "unbound_numeric_cells": len(ref_pairs),
                }
        return {
            "score": 1.0,
            "bound_ratio": 1.0,
            "reference_match_ratio": None,
            "numeric_cells_checked": 0,
            "unbound_numeric_cells": 0,
        }

    if conflicts is not None:
        conflicts.extend(numeric_conflicts(reference_grids or [], cand_grids))
    total_numeric = 0
    bound_numeric = 0
    cand_pair_counter: Counter[tuple[str, str]] = Counter()
    for grid in cand_grids:
        pairs = _extract_table_header_numeric_pairs(grid)
        for header_text, num in pairs:
            total_numeric += 1
            is_valid_header = bool(header_text) and not _PURE_NUM_CELL_RE.match(header_text)
            if is_valid_header:
                bound_numeric += 1
            cand_pair_counter[(header_text, num)] += 1

    bound_ratio = (bound_numeric / total_numeric) if total_numeric > 0 else 1.0

    ref_match_ratio: float | None = None
    if reference_grids:
        ref_pair_counter: Counter[tuple[str, str]] = Counter()
        for grid in reference_grids:
            if not grid:
                continue
            # Skip per-page continuation grids whose row 0 is a data row (contains numbers or long prose)
            row0 = grid[0]
            if any(_NUMBER_RE.search(cell) or len(cell) > 100 for cell in row0 if cell):
                continue
            for header_text, num in _extract_table_header_numeric_pairs(grid):
                if header_text and not _PURE_NUM_CELL_RE.match(header_text):
                    ref_pair_counter[(header_text, num)] += 1
        if ref_pair_counter:
            # Match exact (header, num) or substring-compatible header (for merged "Parent / Child" headers)
            cand_by_num: dict[str, list[str]] = {}
            for (h, n), cnt in cand_pair_counter.items():
                if h:
                    cand_by_num.setdefault(n, []).extend([h] * cnt)
            matched = 0
            total_ref = sum(ref_pair_counter.values())
            for (ref_h, num), cnt in ref_pair_counter.items():
                avail = cand_by_num.get(num, [])
                for _ in range(cnt):
                    hit_idx = None
                    for i, cand_h in enumerate(avail):
                        if ref_h == cand_h or ref_h in cand_h or cand_h in ref_h:
                            hit_idx = i
                            break
                    if hit_idx is not None:
                        avail.pop(hit_idx)
                        matched += 1
            ref_match_ratio = matched / total_ref

    score = bound_ratio if ref_match_ratio is None else min(bound_ratio, 0.5 * bound_ratio + 0.5 * ref_match_ratio)
    return {
        "score": round(max(0.0, min(1.0, score)), 4),
        "bound_ratio": round(bound_ratio, 4),
        "reference_match_ratio": round(ref_match_ratio, 4) if ref_match_ratio is not None else None,
        "numeric_cells_checked": total_numeric,
        "unbound_numeric_cells": total_numeric - bound_numeric,
    }


def _lis_length(seq: list[int]) -> int:
    tails: list[int] = []
    for val in seq:
        pos = bisect_left(tails, val)
        if pos == len(tails):
            tails.append(val)
        else:
            tails[pos] = val
    return len(tails)


def calculate_reading_order_consistency(
    source_text: str,
    candidate_text: str,
    *,
    max_anchors: int = 80,
) -> float:
    """Measure reading-order monotonicity between source and candidate using anchor LIS.

    Samples distinctive non-empty lines from the source, locates their first
    occurrence in the candidate, and computes ``LIS(positions) / len(positions)``.
    Multi-column scrambling or page/section inversion drops this score sharply.
    """
    src_lines = [
        _norm(line)
        for line in source_text.splitlines()
        if line.strip() and not _PAGE_MARKER_RE.match(line)
    ]
    # Keep distinctive lines (>= 3 tokens or >= 12 chars) to avoid noisy matches on "1", "OK", etc.
    distinctive = [
        line for line in src_lines if len(line) >= 12 or len(_WORD_RE.findall(line)) >= 3
    ]
    # Deduplicate keeping first occurrence
    seen: set[str] = set()
    unique_anchors: list[str] = []
    for line in distinctive:
        if line not in seen:
            seen.add(line)
            unique_anchors.append(line)

    if len(unique_anchors) < 3:
        return 1.0

    if len(unique_anchors) > max_anchors:
        step = (len(unique_anchors) - 1) / (max_anchors - 1)
        unique_anchors = [unique_anchors[int(round(i * step))] for i in range(max_anchors)]

    cand_plain = _norm(strip_markdown_decorations(candidate_text))
    if not cand_plain:
        return 0.0
    cand_delim = _WS_RE.sub(" ", cand_plain.replace(",", " ").replace("\t", " "))

    positions: list[int] = []
    for anchor in unique_anchors:
        # Match full anchor or its first 24 chars (handles line-wrapping merges cleanly)
        pos = cand_plain.find(anchor)
        if pos == -1 and len(anchor) > 24:
            pos = cand_plain.find(anchor[:24])
        if pos == -1 and ("," in anchor or "\t" in anchor):
            anchor_delim = _WS_RE.sub(" ", anchor.replace(",", " ").replace("\t", " ")).strip()
            pos = cand_delim.find(anchor_delim)
            if pos == -1 and len(anchor_delim) > 24:
                pos = cand_delim.find(anchor_delim[:24])
        if pos != -1:
            positions.append(pos)

    if len(positions) < 2:
        return 1.0 if len(unique_anchors) < 3 else (0.5 if positions else 0.0)

    return round(_lis_length(positions) / len(positions), 4)


@dataclass(slots=True)
class VerificationCheck:
    name: str
    passed: bool
    value: float | bool | int | None
    threshold: float | bool | int | None
    severity: str  # "info" | "warning" | "critical"
    detail: str


@dataclass(slots=True)
class HumanReviewDecision:
    decision: str  # "auto_accept" | "human_review"
    auto_processable: bool
    confidence: float
    review_priority: str  # "none" | "low" | "medium" | "high"
    review_reasons: list[str] = field(default_factory=list)
    consistency_score: float = 1.0
    numeric_retention: float = 1.0
    header_numeric_binding: float = 1.0
    reading_order_consistency: float = 1.0
    table_column_consistency: float = 1.0
    invariants: dict[str, Any] = field(default_factory=dict)
    checks: list[VerificationCheck] = field(default_factory=list)

    def to_verification_dict(self) -> dict[str, Any]:
        return {
            "consistency_score": round(self.consistency_score, 4),
            "numeric_retention": round(self.numeric_retention, 4),
            "header_numeric_binding": round(self.header_numeric_binding, 4),
            "reading_order_consistency": round(self.reading_order_consistency, 4),
            "table_column_consistency": round(self.table_column_consistency, 4),
            "invariants": dict(self.invariants),
            "checks": [
                {
                    "name": c.name,
                    "passed": c.passed,
                    "value": c.value,
                    "threshold": c.threshold,
                    "severity": c.severity,
                    "detail": c.detail,
                }
                for c in self.checks
            ],
        }

    def to_decision_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "auto_processable": self.auto_processable,
            "confidence": round(self.confidence, 4),
            "review_priority": self.review_priority,
            "review_reasons": list(self.review_reasons),
        }


def evaluate_verification_and_hitl_decision(
    source: DocumentSource,
    candidate: ParseCandidate,
    metrics: EvaluationMetrics,
    config: WorkflowConfig,
    *,
    quality_gate_failures: list[str],
    rollback_events: list[dict[str, Any]] | None = None,
    reference_grids: list[Grid] | None = None,
) -> HumanReviewDecision:
    """Run deterministic accuracy/consistency verification and decide auto_accept vs human_review."""
    try:
        source_text = load_document_source_text(source)
    except (OSError, ValueError):
        source_text = ""
    candidate_text = candidate.content or ""

    monthly, unresolved = [], []
    pages: list[int] = []
    if reference_grids is None and is_pdf_source(source) and source.path.exists():
        try:
            from parsing_agent.pdf_context import get_pdf_context

            ctx = get_pdf_context(source.path)
            if getattr(config, "domain_table_plugins_enabled", True) and "not seasonally adjusted" in source_text.lower():
                from parsing_agent.monthly_tables import monthly_evidence

                monthly, unresolved = monthly_evidence(ctx)
            tables = ctx.get_ruled_tables(
                max_pages=getattr(config, "table_cell_metric_max_pages", None)
            )
            reference_grids = []
            for tbl in tables:
                grid = tbl.normalized_grid
                if len(grid) >= 2 and max(map(len, grid)) >= 2:
                    reference_grids.append(grid)
                    pages.append(tbl.page_number)
        except Exception:
            reference_grids = None

    revision = candidate.revision
    counts = (
        revision.counts("numbers")
        if revision and revision.render() == candidate_text
        else None
    )
    numeric_retention = (
        calculate_numeric_retention(source_text, candidate_text, counts=counts)
        if source_text
        else 1.0
    )
    conflicts: list[dict] = []
    binding_info = calculate_header_numeric_binding(
        candidate_text, reference_grids=reference_grids, conflicts=conflicts
    )
    for conflict in conflicts:
        if pages:
            conflict["page"] = pages[conflict["reference_table"] - 1]
    header_binding = float(binding_info["score"])
    promoted_scan_table = (
        candidate.parser_name == "source-text"
        and int(candidate.metadata.get("promoted_image_tables_count") or 0) > 0
    )
    if promoted_scan_table:
        non_table_lines = [
            ln
            for ln in candidate_text.splitlines()
            if ln.strip() and not ln.strip().startswith("|")
        ]
        if len(non_table_lines) >= 4 and source_text:
            reading_order = calculate_reading_order_consistency(
                source_text, "\n".join(non_table_lines)
            )
        else:
            reading_order = 1.0
    else:
        reading_order = calculate_reading_order_consistency(source_text, candidate_text) if source_text else 1.0
    table_col_consistency = calculate_table_structure_consistency(candidate_text)

    checks: list[VerificationCheck] = []
    reasons: list[str] = []
    high_severity_hits = 0
    medium_severity_hits = 0

    def _add_check(
        name: str,
        passed: bool,
        value: Any,
        threshold: Any,
        severity: str,
        reason_code: str,
        detail: str,
    ) -> None:
        nonlocal high_severity_hits, medium_severity_hits
        checks.append(
            VerificationCheck(
                name=name,
                passed=passed,
                value=value,
                threshold=threshold,
                severity=severity,
                detail=detail,
            )
        )
        if not passed:
            if reason_code not in reasons:
                reasons.append(reason_code)
            if severity == "critical":
                high_severity_hits += 1
            elif severity == "warning":
                medium_severity_hits += 1

    if monthly or unresolved:
        from parsing_agent.monthly_tables import monthly_matches
        from parsing_agent.table_metrics import _extract_candidate_grids

        ok = not unresolved and monthly_matches(
            monthly, _extract_candidate_grids(candidate_text)
        )
        _add_check(
            "monthly_table_bindings",
            ok,
            int(ok),
            1,
            "critical",
            "monthly_table_mismatch",
            "Check seasonal adjustment, dates and every row against PDF coordinates.",
        )

    # 1. Core quality gate
    _add_check(
        "quality_gate",
        passed=not quality_gate_failures,
        value=round(metrics.total_score, 4),
        threshold=config.min_total_score,
        severity="critical",
        reason_code="quality_gate_failed",
        detail="Core quality gate passed" if not quality_gate_failures else f"Failed checks: {', '.join(quality_gate_failures)}",
    )

    # 2. Text coverage
    _add_check(
        "text_coverage",
        passed=metrics.text_coverage >= config.min_text_coverage,
        value=round(metrics.text_coverage, 4),
        threshold=config.min_text_coverage,
        severity="critical",
        reason_code="low_text_coverage",
        detail=f"Text token coverage={metrics.text_coverage:.3f}",
    )

    # 3. Numeric retention consistency
    min_numeric_retention = 0.85
    _add_check(
        "numeric_retention",
        passed=numeric_retention >= min_numeric_retention,
        value=round(numeric_retention, 4),
        threshold=min_numeric_retention,
        severity="critical",
        reason_code="low_numeric_retention",
        detail=f"Source numeric token retention={numeric_retention:.3f}",
    )

    # 4. Header-to-numeric table binding consistency
    min_header_binding = 0.75
    _add_check(
        "header_numeric_binding",
        passed=header_binding >= min_header_binding,
        value=round(header_binding, 4),
        threshold=min_header_binding,
        severity="critical",
        reason_code="broken_header_numeric_binding",
        detail=(
            f"Table header-numeric binding={header_binding:.3f} "
            f"(checked={binding_info['numeric_cells_checked']}, unbound={binding_info['unbound_numeric_cells']})"
        ),
    )

    if conflicts:
        _add_check(
            "numeric_cell_identity", passed=False, value=len(conflicts), threshold=0,
            severity="critical", reason_code="numeric_cell_mismatch",
            detail="; ".join(
                f"Table {c['reference_table']} / {c['row']} / {c['column']}: "
                f"{c['expected']} -> {c['actual']}" for c in conflicts[:5]
            ),
        )

    # 5. Table column structure consistency
    min_col_consistency = 0.90
    _add_check(
        "table_column_consistency",
        passed=table_col_consistency >= min_col_consistency,
        value=round(table_col_consistency, 4),
        threshold=min_col_consistency,
        severity="critical",
        reason_code="inconsistent_table_columns",
        detail=f"Markdown table column count consistency={table_col_consistency:.3f}",
    )

    # 6. Cell-level TEDS-lite grounding (when PDF ruled tables exist)
    if metrics.table_cell_similarity is not None:
        min_teds_lite = 0.75
        _add_check(
            "table_cell_grounding",
            passed=metrics.table_cell_similarity >= min_teds_lite,
            value=round(metrics.table_cell_similarity, 4),
            threshold=min_teds_lite,
            severity="critical",
            reason_code="low_table_cell_similarity",
            detail=f"TEDS-lite cell similarity vs PDF ruled grid={metrics.table_cell_similarity:.3f}",
        )

    # 7. Reading order consistency
    min_reading_order = 0.80
    _add_check(
        "reading_order_consistency",
        passed=reading_order >= min_reading_order,
        value=round(reading_order, 4),
        threshold=min_reading_order,
        severity="warning",
        reason_code="reading_order_error",
        detail=f"Monotonic reading order ratio={reading_order:.3f}",
    )

    # 8. Raster / image-heavy blindness trap check (prevents silent false auto-accept!)
    diagnostics = source.diagnostics or {}
    image_ratio = diagnostics.get("image_area_ratio")
    sampled_pages = max(int(diagnostics.get("sampled_pages") or 0), 1)
    blocks_per_page = (diagnostics.get("image_block_count") or 0) / sampled_pages
    raster_limit = getattr(config, "image_content_flag_ratio", 0.2)
    raster_clear = True
    if image_ratio is not None and (image_ratio >= raster_limit or blocks_per_page >= 5):
        raster_clear = False
    _add_check(
        "raster_blindness_guard",
        passed=raster_clear,
        value=round(float(image_ratio), 4) if image_ratio is not None else 0.0,
        threshold=raster_limit,
        severity="critical",
        reason_code="high_raster_image_content",
        detail=(
            "Low raster image risk"
            if raster_clear
            else f"Image area ratio={image_ratio:.0%}, blocks/page={blocks_per_page:.1f} (silent omission risk)"
        ),
    )

    # 9. Unresolved table issues (unless verified healthy by high TEDS-lite >= 0.85)
    teds_healthy = metrics.table_cell_similarity is not None and metrics.table_cell_similarity >= 0.85
    unresolved_tables = bool(metrics.table_issues) and not teds_healthy
    _add_check(
        "unresolved_table_issues",
        passed=not unresolved_tables,
        value=len(metrics.table_issues),
        threshold=0,
        severity="warning",
        reason_code="unresolved_table_issues",
        detail=(
            "No unresolved table issues"
            if not unresolved_tables
            else f"Unresolved table issues: {', '.join(metrics.table_issues)}"
        ),
    )

    # 10. Hallucination risk from LLM judge (if present)
    if metrics.judge_result is not None and metrics.judge_result.hallucination_risk is not None:
        h_limit = config.max_hallucination_risk if config.max_hallucination_risk is not None else 0.35
        h_risk = metrics.judge_result.hallucination_risk
        _add_check(
            "hallucination_risk",
            passed=h_risk <= h_limit,
            value=round(h_risk, 4),
            threshold=h_limit,
            severity="critical",
            reason_code="high_hallucination_risk",
            detail=f"Judge hallucination risk={h_risk:.3f}",
        )

    # 11. Empty or severely truncated output guard
    non_empty_ok = bool(candidate_text.strip()) and (
        not source_text.strip() or len(candidate_text.strip()) >= max(10, int(len(source_text.strip()) * 0.25))
    )
    _add_check(
        "output_completeness",
        passed=non_empty_ok,
        value=len(candidate_text.strip()),
        threshold=max(10, int(len(source_text.strip()) * 0.25)) if source_text.strip() else 1,
        severity="critical",
        reason_code="empty_or_truncated_output",
        detail=f"Candidate length={len(candidate_text.strip())} vs source={len(source_text.strip())}",
    )

    # 12. OCR confidence guard (prevents false auto-accept on handwritten / blurry / noisy OCR!)
    ocr_meta = source.ocr_metadata or {}
    ocr_clear = True
    ocr_conf_value: float | None = None
    ocr_low_ratio_value: float | None = None
    if ocr_meta.get("ocr_incomplete"):
        ocr_clear = False
        _add_check(
            "ocr_region_coverage",
            passed=False,
            value=0,
            threshold=1,
            severity="critical",
            reason_code="ocr_regions_unresolved",
            detail="Some PDF OCR regions failed, need review or exceeded the region budget.",
        )
    if ocr_meta.get("applied") is True:
        raw_conf = ocr_meta.get("ocr_mean_confidence")
        raw_low_ratio = ocr_meta.get("ocr_low_confidence_word_ratio")
        raw_word_count = ocr_meta.get("ocr_word_count")
        illegible_count = int(ocr_meta.get("ocr_illegible_count") or 0)
        min_ocr_conf = getattr(config, "ocr_min_confidence", 0.80)
        max_low_ratio = getattr(config, "ocr_max_low_conf_word_ratio", 0.25)

        ocr_fail_parts: list[str] = [] if ocr_clear else ["unresolved regions"]
        if isinstance(raw_conf, (int, float)):
            ocr_conf_value = max(0.0, min(1.0, float(raw_conf)))
            if ocr_conf_value < min_ocr_conf:
                ocr_clear = False
                ocr_fail_parts.append(f"mean_conf={ocr_conf_value:.1%}<{min_ocr_conf:.0%}")
        if isinstance(raw_low_ratio, (int, float)):
            ocr_low_ratio_value = max(0.0, min(1.0, float(raw_low_ratio)))
            if ocr_low_ratio_value > max_low_ratio:
                ocr_clear = False
                ocr_fail_parts.append(f"low_conf_words={ocr_low_ratio_value:.1%}>{max_low_ratio:.0%}")
        if illegible_count > 0:
            ocr_clear = False
            ocr_fail_parts.append(f"illegible_spans={illegible_count}")
        if isinstance(raw_word_count, int) and raw_word_count < 5:
            ocr_clear = False
            ocr_fail_parts.append(f"word_count={raw_word_count}<5")

        if ocr_conf_value is not None or not ocr_clear:
            _add_check(
                "ocr_confidence_guard",
                passed=ocr_clear,
                value=round(ocr_conf_value, 4) if ocr_conf_value is not None else 0.0,
                threshold=min_ocr_conf,
                severity="critical",
                reason_code="low_ocr_confidence",
                detail=(
                    f"OCR confidence healthy (mean={ocr_conf_value:.1%})"
                    if ocr_clear and ocr_conf_value is not None
                    else f"Low OCR reliability: {', '.join(ocr_fail_parts)}"
                ),
            )

    # 13. Domain invariant checks (table total arithmetic + clinical dosage/unit corruption)
    invariant_report = evaluate_domain_invariants(candidate_text)
    invariants_clear = bool(invariant_report["passed"])
    if not invariants_clear or invariant_report["table_sums_checked"] > 0 or invariant_report["detected_clinical"]:
        v_list = invariant_report["violations"]
        first_category = v_list[0]["category"] if v_list else "domain"
        reason_code = (
            "clinical_dosage_invariant_violation"
            if first_category == "clinical_dosage"
            else "table_arithmetic_invariant_violation"
        )
        _add_check(
            "domain_invariants",
            passed=invariants_clear,
            value=invariant_report["violation_count"],
            threshold=0,
            severity="critical",
            reason_code=reason_code,
            detail=(
                f"Domain invariants passed (table_sums={invariant_report['table_sums_passed']}/{invariant_report['table_sums_checked']}, clinical={invariant_report['detected_clinical']})"
                if invariants_clear
                else "; ".join(v["detail"] for v in v_list[:3])
            ),
        )

    if reference_grids is not None:
        from parsing_agent.table_metrics import _extract_candidate_grids

        invariant_report["numeric_binding"] = binding_metrics(
            reference_grids, _extract_candidate_grids(candidate_text)
        )

        invariant_report["page_numeric_binding"] = page_binding_metrics(
            reference_grids, pages, candidate_text
        )
        invariant_report["reference_table_count"] = len(reference_grids)
        invariant_report["reference_table_pages"] = sorted(set(pages))
    if conflicts:
        invariant_report["numeric_conflicts"] = conflicts
        invariant_report["passed"] = False
        invariants_clear = False

    # Composite consistency score
    consistency_components = [
        numeric_retention,
        header_binding,
        reading_order,
        table_col_consistency,
    ]
    if metrics.table_cell_similarity is not None:
        consistency_components.append(metrics.table_cell_similarity)
    consistency_score = sum(consistency_components) / len(consistency_components)

    # Calibrated confidence score
    rollback_penalty = 0.05 * min(len(rollback_events or []), 3)
    raster_penalty = 0.25 if not raster_clear else 0.0
    invariant_penalty = 0.20 if not invariants_clear else 0.0
    confidence = max(
        0.0,
        min(
            1.0,
            0.55 * metrics.total_score
            + 0.45 * consistency_score
            - rollback_penalty
            - raster_penalty
            - invariant_penalty,
        ),
    )
    # OCR-backed documents cannot exceed their actual OCR recognition confidence
    if ocr_conf_value is not None:
        ocr_penalty = 0.0
        if ocr_low_ratio_value is not None and ocr_low_ratio_value > 0.30:
            ocr_penalty = min(0.15, 0.25 * (ocr_low_ratio_value - 0.30))
        confidence = max(0.0, min(confidence, ocr_conf_value - ocr_penalty - invariant_penalty))

    # Auto-processing decision
    needs_review = bool(reasons) or confidence < 0.72
    if not needs_review:
        decision = "auto_accept"
        priority = "none"
    else:
        decision = "human_review"
        if high_severity_hits >= 2 or confidence < 0.55 or not raster_clear or not ocr_clear or not invariants_clear:
            priority = "high"
        elif high_severity_hits >= 1 or medium_severity_hits >= 2 or confidence < 0.72:
            priority = "medium"
        else:
            priority = "low"

    return HumanReviewDecision(
        decision=decision,
        auto_processable=not needs_review,
        confidence=confidence,
        review_priority=priority,
        review_reasons=reasons,
        consistency_score=consistency_score,
        numeric_retention=numeric_retention,
        header_numeric_binding=header_binding,
        reading_order_consistency=reading_order,
        table_column_consistency=table_col_consistency,
        invariants=invariant_report,
        checks=checks,
    )
