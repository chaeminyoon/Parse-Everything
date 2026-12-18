"""Deterministic domain invariant verification (beyond self-referential text matching).

Catches silent OCR / parsing corruptions that string-similarity metrics miss:
1. Table arithmetic invariants: verifies Total / Subtotal (합계 / 소계 / 총계) rows
   against the sum of their preceding body cells.
2. Clinical / prescription dosage & regimen invariants: detects unit corruption
   (e.g. ``30mg`` misread as ``30078`` before ``Tablet``/``Capsule``) and implausible
   dosages so high-stakes medical errors never silently ``auto_accept``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from parsing_agent.evaluation import _extract_markdown_table_blocks
from parsing_agent.table_metrics import parse_markdown_table_grid

_TOTAL_ROW_RE = re.compile(
    r"^(?:합\s*계|총\s*계|총\s*합|소\s*계|계|total|grand\s+total|sub\s*total|sum)\b",
    re.IGNORECASE,
)
_SKIP_COL_HEADER_RE = re.compile(
    r"(?:%|비율|점유율|구성비|율|평균|mean|avg|average|rate|ratio|증감|변화|단가|unit|연도|year|번호|no\.?|id|date|일자|코드|code|순번|순위|rank|비고|note|remark|표준편차|std)",
    re.IGNORECASE,
)
_STRICT_NUM_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
_DATE_OR_RANGE_RE = re.compile(r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|~|\d+\s*[-–]\s*\d+|%)")

_CLINICAL_SIGNALS_RE = re.compile(
    r"(?:처방전|prescription|복약지도|질병분류기호|조제|처방의사|dosage|refills|"
    r"capsule|tablet|syrup|ointment|sachet|1일\s*\d+\s*회|1회\s*\d+\s*(?:정|캡슐|포)|"
    r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|ml|iu)\b)",
    re.IGNORECASE,
)
# Bare 4-6 digit number immediately before a dosage form without a unit (e.g. "Ambroxol 30078 Tablet")
_CORRUPTED_DOSAGE_RE = re.compile(
    r"(?<![-/:\d])(?P<num>\d{4,6})\s+(?P<form>tablet|tablets|capsule|capsules|cap|tab|syrup|cream|ointment|sachet|정|캡슐)\b",
    re.IGNORECASE,
)
# Implausible single-unit mg dosage (> 5000mg)
_IMPLAUSIBLE_MG_RE = re.compile(r"(?<![\d.])(?P<num>\d{4,6}(?:\.\d+)?)\s*mg\b", re.IGNORECASE)
# Garbled slash-ratio inside a Korean regimen column right before "1일 N회" (e.g. "| 18/19 | 1일 3회")
_GARBLED_REGIMEN_RE = re.compile(r"\|\s*(?P<tok>\d{2,3}/\d{2,3})\s*\|\s*1\s*일\s*\d+\s*회")


@dataclass(slots=True)
class InvariantViolation:
    category: str  # "table_arithmetic" | "clinical_dosage"
    code: str
    severity: str  # "warning" | "critical"
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "code": self.code,
            "severity": self.severity,
            "detail": self.detail,
            "evidence": dict(self.evidence),
        }


def _parse_strict_number(cell: str) -> float | None:
    cleaned = cell.strip()
    if not cleaned or _DATE_OR_RANGE_RE.search(cleaned):
        return None
    # Strip optional leading currency symbols (₩, $, €, £)
    cleaned = re.sub(r"^[₩$€£]\s*", "", cleaned)
    if not _STRICT_NUM_RE.match(cleaned):
        return None
    try:
        return float(cleaned.replace(",", ""))
    except ValueError:
        return None


def _extract_plain_pipe_grids(candidate_text: str) -> list[list[list[str]]]:
    """Extract grids from OCR pipe-delimited lines that lack a Markdown ``| --- |`` separator."""
    grids: list[list[list[str]]] = []
    current: list[list[str]] = []
    for raw_line in candidate_text.splitlines():
        stripped = raw_line.strip()
        if stripped.count("|") >= 2 and not re.match(r"^\|?[\s:-]+(?:\|[\s:-]+)+\|?$", stripped):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if not current or len(cells) == len(current[0]):
                current.append(cells)
                continue
        if len(current) >= 4:
            grids.append(current)
        current = []
        if stripped.count("|") >= 2 and not re.match(r"^\|?[\s:-]+(?:\|[\s:-]+)+\|?$", stripped):
            current = [[c.strip() for c in stripped.strip("|").split("|")]]
    if len(current) >= 4:
        grids.append(current)
    return grids


def check_table_arithmetic_invariants(candidate_text: str) -> dict[str, Any]:
    """Verify Total / Subtotal rows inside Markdown or OCR pipe-delimited tables."""
    blocks = _extract_markdown_table_blocks(candidate_text)
    grids: list[list[list[str]]] = []
    for block in blocks:
        if not block or block[0].strip().lower().startswith("<table"):
            continue
        grid = parse_markdown_table_grid(block)
        if len(grid) >= 4:
            grids.append(grid)
    if not grids:
        grids = _extract_plain_pipe_grids(candidate_text)

    checked_sums = 0
    passed_sums = 0
    violations: list[InvariantViolation] = []

    for table_idx, grid in enumerate(grids, start=1):

        headers = grid[0]
        body_rows = grid[1:]
        segment_start = 0

        for row_idx, row in enumerate(body_rows):
            if not row:
                continue
            row_label = " ".join(row[0].split()).strip()
            if not _TOTAL_ROW_RE.match(row_label):
                continue

            segment = body_rows[segment_start:row_idx]
            is_grand_total = bool(re.match(r"^(?:총\s*계|총\s*합|합\s*계|grand\s+total|total)\b", row_label, re.IGNORECASE))
            # If previous segment was already reset by a subtotal, a grand total sums either all non-total rows
            if is_grand_total and segment_start > 0:
                segment = [
                    r for r in body_rows[:row_idx]
                    if r and not _TOTAL_ROW_RE.match(" ".join(r[0].split()).strip())
                ]

            if len(segment) >= 2:
                for col_idx in range(1, min(len(row), len(headers))):
                    col_header = " ".join(headers[col_idx].split()).strip()
                    if col_header and _SKIP_COL_HEADER_RE.search(col_header):
                        continue
                    actual = _parse_strict_number(row[col_idx])
                    if actual is None:
                        continue

                    col_vals: list[float] = []
                    non_numeric_body = False
                    for srow in segment:
                        if col_idx >= len(srow):
                            continue
                        cell_txt = srow[col_idx].strip()
                        if not cell_txt or cell_txt in {"-", "—", "–", "N/A", "n/a"}:
                            continue
                        val = _parse_strict_number(cell_txt)
                        if val is None:
                            non_numeric_body = True
                            break
                        col_vals.append(val)

                    if non_numeric_body or len(col_vals) < 2:
                        continue

                    expected = sum(col_vals)
                    # Skip if total row is clearly an average (mean) rather than a sum
                    mean_val = expected / len(col_vals)
                    tol = max(0.05, 0.015 * max(abs(expected), abs(actual), 1.0))
                    if abs(actual - mean_val) <= tol and abs(actual - expected) > tol:
                        continue

                    checked_sums += 1
                    if abs(actual - expected) <= tol:
                        passed_sums += 1
                    else:
                        rel_err = abs(actual - expected) / max(abs(expected), 1.0)
                        violations.append(
                            InvariantViolation(
                                category="table_arithmetic",
                                code="table_sum_mismatch",
                                severity="critical",
                                detail=(
                                    f"Table #{table_idx} col '{col_header or col_idx}' row '{row_label}': "
                                    f"sum={expected:g} != reported={actual:g} (err={rel_err:.1%})"
                                ),
                                evidence={
                                    "table_index": table_idx,
                                    "row_label": row_label,
                                    "col_header": col_header,
                                    "expected_sum": round(expected, 4),
                                    "actual_value": round(actual, 4),
                                    "relative_error": round(rel_err, 4),
                                },
                            )
                        )
            segment_start = row_idx + 1

    return {
        "checked_sums": checked_sums,
        "passed_sums": passed_sums,
        "violations": violations,
    }


def check_prescription_invariants(candidate_text: str) -> dict[str, Any]:
    """Detect dosage/unit corruption on medical prescription documents."""
    signals = {m.group(0).lower() for m in _CLINICAL_SIGNALS_RE.finditer(candidate_text)}
    is_clinical = len(signals) >= 2
    if not is_clinical:
        return {"detected_clinical": False, "violations": []}

    violations: list[InvariantViolation] = []
    for line in candidate_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        for match in _CORRUPTED_DOSAGE_RE.finditer(stripped):
            num_val = int(match.group("num"))
            # Ignore calendar years (1900-2099)
            if 1900 <= num_val <= 2099:
                continue
            violations.append(
                InvariantViolation(
                    category="clinical_dosage",
                    code="corrupted_dosage_unit",
                    severity="critical",
                    detail=(
                        f"Suspicious unitless dosage '{match.group(0)}' "
                        "(likely OCR unit corruption such as 'mg' misread as digits)"
                    ),
                    evidence={"match": match.group(0), "line": stripped[:140]},
                )
            )
        for match in _IMPLAUSIBLE_MG_RE.finditer(stripped):
            mg_val = float(match.group("num"))
            if mg_val > 5000.0:
                violations.append(
                    InvariantViolation(
                        category="clinical_dosage",
                        code="implausible_dosage_mg",
                        severity="critical",
                        detail=f"Implausible single-unit dosage '{match.group(0)}' (>5000mg)",
                        evidence={"match": match.group(0), "line": stripped[:140]},
                    )
                )
        for match in _GARBLED_REGIMEN_RE.finditer(stripped):
            violations.append(
                InvariantViolation(
                    category="clinical_dosage",
                    code="garbled_regimen_token",
                    severity="critical",
                    detail=f"Garbled dosage regimen token '{match.group('tok')}' before daily frequency",
                    evidence={"token": match.group("tok"), "line": stripped[:140]},
                )
            )

    return {"detected_clinical": True, "violations": violations}


def evaluate_domain_invariants(candidate_text: str) -> dict[str, Any]:
    """Run all deterministic domain invariant checks on extracted Markdown."""
    table_res = check_table_arithmetic_invariants(candidate_text)
    rx_res = check_prescription_invariants(candidate_text)
    all_violations: list[InvariantViolation] = [
        *table_res["violations"],
        *rx_res["violations"],
    ]
    return {
        "passed": len(all_violations) == 0,
        "table_sums_checked": table_res["checked_sums"],
        "table_sums_passed": table_res["passed_sums"],
        "detected_clinical": rx_res["detected_clinical"],
        "violation_count": len(all_violations),
        "violations": [v.to_dict() for v in all_violations],
    }
