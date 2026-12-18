"""Comprehensive 4-Criteria Before/After Benchmark for Parse-Everything.

Evaluates Legacy (opendataloader-pdf + naive quality_gate) vs Optimized
(fast-pdf + PdfDocumentContext + algorithmic/parallel speedups + Consistency
Verifier & HITL Decision Gate) across all 4 required criteria:

1. Unstructured Document Accurate Extraction (CER, WER, Zhang-Shasha TEDS, Heading F1,
   multi-column reading order, merged cells / multi-level headers, 100p stress test, batch speed).
2. Accuracy & Consistency Verification (numeric retention, header-numeric binding,
   reading-order consistency, table column consistency, TEDS-lite, rollback safety).
3. Automated Processing vs Human-in-the-Loop (HITL) Review Routing.
4. Accuracy, Auto-Processing (STP) Rate, False-Positive Reduction, & Human-vs-Auto Agreement.

Usage:
    uv run python benchmarks/run_four_criteria_eval.py
"""
from __future__ import annotations

import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from typing import Any

import fitz

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from benchmarks.independent_metrics import (
    compute_cer,
    compute_heading_tree_f1,
    compute_teds,
    compute_wer,
    markdown_to_plain_text,
)
from parsing_agent.config import WorkflowConfig
from parsing_agent.evaluation import DeterministicEvaluator
from parsing_agent.models import DocumentSource, ParseCandidate
from parsing_agent.pdf_context import clear_pdf_context_cache
from parsing_agent.verification import evaluate_verification_and_hitl_decision
from parsing_agent.workflow import WorkflowRunner


def _build_stress_100p_pdf(path: Path) -> None:
    doc = fitz.open()
    for i in range(1, 101):
        page = doc.new_page()
        y = 50
        page.insert_text((50, y), f"{(i // 10) + 1}.{(i % 10) + 1} Section {i} Analysis Report", fontsize=14)
        y += 24
        for p in range(12):
            page.insert_text(
                (50, y),
                f"Line {p} on page {i}: value={100 + i * 3 + p}, ratio={0.12 * p:.2f}%, station=ST-{i:03d}-{p}.",
                fontsize=9,
            )
            y += 14
        if i % 3 == 0:
            y += 8
            cols = [50, 170, 290, 410, 530]
            rows_y = [y + r * 18 for r in range(8)]
            for ry in rows_y:
                page.draw_line((cols[0], ry), (cols[-1], ry))
            for cx in cols:
                page.draw_line((cx, rows_y[0]), (cx, rows_y[-1]))
            for c_idx, h in enumerate(["Item", "Measure", "Threshold", "Remark"]):
                page.insert_text((cols[c_idx] + 4, rows_y[0] + 12), h, fontsize=8)
            for r_idx in range(1, 7):
                for c_idx, v in enumerate(
                    [f"P{i}-R{r_idx}", f"{i * 1.5 + r_idx:.2f}", f"{50 + r_idx}", "OK" if r_idx % 2 else "Check"]
                ):
                    page.insert_text((cols[c_idx] + 4, rows_y[r_idx] + 12), v, fontsize=8)
    doc.save(path)
    doc.close()


def _build_multicolumn_pdf(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 50), "1. Two Column Survey Summary", fontsize=16)
    # Left column cleanly within x=[50, 275], right column within x=[330, 555]
    page.insert_text((50, 110), "Left-1: Turbidity baseline 14.2 mg/L.", fontsize=9)
    page.insert_text((50, 145), "Left-2: Dissolved oxygen 7.8 mg/L.", fontsize=9)
    page.insert_text((50, 180), "Left-3: Silt curtain 320m deployed.", fontsize=9)
    page.insert_text((330, 110), "Right-1: Acoustic level 62.5 dB.", fontsize=9)
    page.insert_text((330, 145), "Right-2: Dredging schedule updated.", fontsize=9)
    page.insert_text((330, 180), "Right-3: Monthly audit passed OK.", fontsize=9)
    doc.save(path)
    doc.close()


def _build_merged_header_pdf(path: Path) -> None:
    """Create a PDF containing a bordered table with merged parent header (colspan) & rowspan."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 50), "1. Merged Header Water Quality Table", fontsize=15)
    page.insert_text((50, 80), "Table 1. Seasonal Measurement Results", fontsize=10)
    # Draw outer box and grid with merged top header over cols 1-2
    x = [50, 160, 290, 420, 540]
    y = [100, 125, 150, 175, 200]
    # Horizontal lines
    page.draw_line((x[0], y[0]), (x[4], y[0]))
    page.draw_line((x[1], y[1]), (x[3], y[1]))  # sub-header split only under merged cols 1-2
    for ry in y[2:]:
        page.draw_line((x[0], ry), (x[4], ry))
    # Vertical lines
    page.draw_line((x[0], y[0]), (x[0], y[4]))
    page.draw_line((x[1], y[0]), (x[1], y[4]))
    page.draw_line((x[2], y[1]), (x[2], y[4]))  # col 1-2 split starts below row 0!
    page.draw_line((x[3], y[0]), (x[3], y[4]))
    page.draw_line((x[4], y[0]), (x[4], y[4]))
    # Header text
    page.insert_text((x[0] + 8, y[0] + 28), "Station", fontsize=9)
    page.insert_text((x[1] + 70, y[0] + 17), "Water Quality", fontsize=9)
    page.insert_text((x[1] + 10, y[1] + 17), "SS (mg/L)", fontsize=9)
    page.insert_text((x[2] + 10, y[1] + 17), "DO (mg/L)", fontsize=9)
    page.insert_text((x[3] + 8, y[0] + 28), "Status", fontsize=9)
    # Data rows
    data = [
        ("ST-North", "12.4", "7.8", "Normal"),
        ("ST-South", "15.1", "7.4", "Caution"),
    ]
    for idx, row in enumerate(data):
        ry = y[2 + idx] + 17
        for c_idx, val in enumerate(row):
            page.insert_text((x[c_idx] + 8, ry), val, fontsize=9)
    doc.save(path)
    doc.close()


def _build_raster_trap_pdf(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 55), "1. Environmental Monitoring Appendix", fontsize=15)
    page.insert_text((50, 90), "All detailed laboratory measurements are contained in the scanned image below.", fontsize=10)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 400, 480), 0)
    pix.clear_with(235)
    page.insert_image(fitz.Rect(50, 130, 550, 730), pixmap=pix)
    doc.save(path)
    doc.close()


def _evaluate_false_positive_traps(workdir: Path) -> dict[str, Any]:
    """Compare Naive Quality Gate (Legacy) vs Consistency+HITL Gate (Optimized) on 6 defective/uncertain cases."""
    cfg = WorkflowConfig(judge_api_key=None, judge_weight=0.0, langsmith_tracing=False, ocr_enabled=False)
    evaluator = DeterministicEvaluator(cfg, judge=None)

    trap_cases: list[dict[str, Any]] = []

    # Trap 1: Real raster-heavy PDF (text coverage = 1.0, yet tables trapped in image!)
    raster_pdf = workdir / "trap_raster.pdf"
    _build_raster_trap_pdf(raster_pdf)
    clear_pdf_context_cache(raster_pdf)
    res_raster, _ = WorkflowRunner(
        config=WorkflowConfig(
            parser_names=["fast-pdf"],
            judge_api_key=None,
            judge_weight=0.0,
            langsmith_tracing=False,
            ocr_enabled=False,
            judge_feedback_log_path=str(workdir / "jf_trap.jsonl"),
        )
    ).run(raster_pdf, workdir / "trap_raster_out")
    trap_cases.append(
        {
            "case": "raster_image_only_table_pdf",
            "legacy_auto_accept": bool(res_raster.report["quality_gate"]["passed"]),
            "optimized_auto_accept": bool(res_raster.report["human_review_decision"]["auto_processable"]),
            "reasons": res_raster.report["human_review_decision"]["review_reasons"],
        }
    )

    # Synthetic controlled defective candidates where old naive gate (total_score >= 0.70 & cov >= 0.70)
    # falsely auto-accepts broken extractions:
    synthetic_traps = [
        (
            "broken_header_numeric_binding",
            "# Water Quality Report\n\n| Station | SS (mg/L) | DO (mg/L) |\n| --- | --- | --- |\n| ST-1 | 12.4 | 7.8 |\n| ST-2 | 15.1 | 7.4 |\n",
            "# Water Quality Report\n\n| Station | | 12.4 |\n| --- | --- | --- |\n| ST-1 | 12.4 | 7.8 |\n| ST-2 | 15.1 | 7.4 |\n",
        ),
        (
            "inconsistent_table_columns",
            "# Summary\n\nOverview text describing monitoring stations and compliance standards in detail.\n\n| Station | SS | DO | Status |\n| --- | --- | --- | --- |\n| ST-1 | 12.4 | 7.8 | OK |\n| ST-2 | 15.1 | 7.4 | OK |\n",
            "# Summary\n\nOverview text describing monitoring stations and compliance standards in detail.\n\n| Station | SS | DO | Status |\n| --- | --- | --- | --- |\n| ST-1 | 12.4 | 7.8 |\n| ST-2 | 15.1 | 7.4 | OK | Extra |\n",
        ),
        (
            "numeric_corruption_drop",
            "# Compliance Summary\n\nThe environmental assessment confirmed measurements across stations: turbidity 12.4 mg/L, dissolved oxygen 7.8 mg/L, salinity 33.2 psu, temperature 18.6 C, pH 8.1, and barrier length 320 m with full regulatory compliance.\n",
            "# Compliance Summary\n\nThe environmental assessment confirmed measurements across stations: turbidity mg/L, dissolved oxygen mg/L, salinity psu, temperature C, pH, and barrier length 320 m with full regulatory compliance.\n",
        ),
        (
            "multicolumn_reading_order_scramble",
            "# Survey\n\nAlpha block describes baseline turbidity measurements in the northern basin.\n\nBeta block describes dissolved oxygen stability across tidal cycles.\n\nGamma block describes silt curtain installation along the outer wall.\n\nDelta block describes acoustic monitoring of marine mammals nearby.\n\nEpsilon block describes final compliance sign-off by inspectors.\n",
            "# Survey\n\nEpsilon block describes final compliance sign-off by inspectors.\n\nGamma block describes silt curtain installation along the outer wall.\n\nAlpha block describes baseline turbidity measurements in the northern basin.\n\nDelta block describes acoustic monitoring of marine mammals nearby.\n\nBeta block describes dissolved oxygen stability across tidal cycles.\n",
        ),
    ]

    for case_name, src_text, cand_text in synthetic_traps:
        dummy_path = workdir / f"{case_name}.md"
        dummy_path.write_text(src_text, encoding="utf-8")
        source = DocumentSource(
            path=dummy_path,
            media_type="text/markdown",
            size_bytes=len(src_text.encode("utf-8")),
            run_id=case_name,
            extracted_text=src_text,
        )
        candidate = ParseCandidate(parser_name="fast-pdf", content=cand_text, format_name="md")
        metrics = evaluator.evaluate(source, candidate)
        gate_failures = []
        if metrics.total_score < cfg.min_total_score:
            gate_failures.append("total_score")
        if metrics.text_coverage < cfg.min_text_coverage:
            gate_failures.append("text_coverage")
        decision = evaluate_verification_and_hitl_decision(
            source, candidate, metrics, cfg, quality_gate_failures=gate_failures
        )
        trap_cases.append(
            {
                "case": case_name,
                "score": round(metrics.total_score, 3),
                "legacy_auto_accept": not gate_failures,
                "optimized_auto_accept": decision.auto_processable,
                "reasons": decision.review_reasons,
            }
        )

    legacy_fp = sum(1 for c in trap_cases if c["legacy_auto_accept"])
    opt_fp = sum(1 for c in trap_cases if c["optimized_auto_accept"])
    fp_reduction = ((legacy_fp - opt_fp) / legacy_fp * 100.0) if legacy_fp > 0 else 0.0
    return {
        "total_traps": len(trap_cases),
        "legacy_false_positives": legacy_fp,
        "legacy_fp_rate": round(legacy_fp / len(trap_cases) * 100.0, 1),
        "optimized_false_positives": opt_fp,
        "optimized_fp_rate": round(opt_fp / len(trap_cases) * 100.0, 1),
        "fp_reduction_pct": round(fp_reduction, 1),
        "cases": trap_cases,
    }


def main() -> int:
    gt_dir = ROOT_DIR / "benchmarks" / "gt_pdfs"
    spec = json.loads((gt_dir / "gt_spec.json").read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(prefix="pe-4criteria-") as tmp:
        workdir = Path(tmp)

        # --- 1. Criterion 1 & 4: 6 Independent GT PDFs (Legacy vs Optimized) ---
        results_by_mode: dict[str, dict[str, Any]] = {}
        for mode_name, parsers in [
            ("Legacy (opendataloader-pdf)", ["opendataloader-pdf", "layout-first-pdf", "text-fallback"]),
            ("Optimized (fast-pdf)", ["fast-pdf", "opendataloader-pdf", "layout-first-pdf", "text-fallback"]),
        ]:
            clear_pdf_context_cache()
            cfg = WorkflowConfig(
                parser_names=parsers,
                judge_api_key=None,
                judge_weight=0.0,
                langsmith_tracing=False,
                ocr_enabled=False,
                judge_feedback_log_path=str(workdir / f"jf_{mode_name[:3]}.jsonl"),
            )
            runner = WorkflowRunner(config=cfg)
            rows = []
            for doc in spec["documents"]:
                p = gt_dir / doc["filename"]
                t0 = time.perf_counter()
                res, _ = runner.run(p, workdir / f"{mode_name[:3]}_{p.stem}")
                dt = time.perf_counter() - t0
                md = res.best_candidate.content
                plain = markdown_to_plain_text(md)
                rows.append(
                    {
                        "filename": doc["filename"],
                        "seconds": dt,
                        "cer": compute_cer(doc["reference_text"], plain),
                        "wer": compute_wer(doc["reference_text"], plain),
                        "teds": compute_teds(doc["tables_html"], md),
                        "heading_f1": compute_heading_tree_f1([(int(l), str(t)) for l, t in doc["headings"]], md)["f1"],
                        "total_score": res.metrics.total_score,
                        "auto_accept": res.report["human_review_decision"]["auto_processable"],
                        "consistency": res.report["verification"]["consistency_score"],
                    }
                )
            teds_vals = [r["teds"] for r in rows if r["teds"] is not None]
            results_by_mode[mode_name] = {
                "total_seconds": round(sum(r["seconds"] for r in rows), 3),
                "median_ms": round(statistics.median(r["seconds"] for r in rows) * 1000, 1),
                "mean_cer": round(statistics.mean(r["cer"] for r in rows), 4),
                "mean_wer": round(statistics.mean(r["wer"] for r in rows), 4),
                "mean_teds": round(statistics.mean(teds_vals), 4),
                "mean_heading_f1": round(statistics.mean(r["heading_f1"] for r in rows), 4),
                "auto_accept_rate_pct": round(sum(1 for r in rows if r["auto_accept"]) / len(rows) * 100.0, 1),
                "mean_consistency": round(statistics.mean(r["consistency"] for r in rows), 4),
            }

        # --- 2. Batch Parallel Throughput (6 GT PDFs + dredging_plan.pdf) ---
        batch_pdfs = [gt_dir / d["filename"] for d in spec["documents"]] + [ROOT_DIR / "examples" / "dredging_plan.pdf"]
        clear_pdf_context_cache()
        t0 = time.perf_counter()
        batch_runs = WorkflowRunner(
            config=WorkflowConfig(
                parser_names=["fast-pdf", "opendataloader-pdf", "layout-first-pdf", "text-fallback"],
                judge_api_key=None,
                judge_weight=0.0,
                langsmith_tracing=False,
                ocr_enabled=False,
                judge_feedback_log_path=str(workdir / "jf_batch.jsonl"),
            )
        ).run_batch(batch_pdfs, workdir / "batch_out", max_workers=4)
        batch_seconds = round(time.perf_counter() - t0, 3)

        # --- 3. 100-page Stress Report PDF (Legacy vs Optimized) ---
        stress_pdf = workdir / "stress_100p.pdf"
        _build_stress_100p_pdf(stress_pdf)

        clear_pdf_context_cache()
        t0 = time.perf_counter()
        res_100_legacy, _ = WorkflowRunner(
            config=WorkflowConfig(
                parser_names=["opendataloader-pdf", "layout-first-pdf", "text-fallback"],
                judge_api_key=None,
                judge_weight=0.0,
                langsmith_tracing=False,
                ocr_enabled=False,
                min_total_score=0.95,
                judge_feedback_log_path=str(workdir / "jf_100_leg.jsonl"),
            )
        ).run(stress_pdf, workdir / "out_100_leg")
        t_100_legacy = round(time.perf_counter() - t0, 3)

        clear_pdf_context_cache()
        t0 = time.perf_counter()
        res_100_opt, _ = WorkflowRunner(
            config=WorkflowConfig(
                parser_names=["fast-pdf", "opendataloader-pdf", "layout-first-pdf", "text-fallback"],
                judge_api_key=None,
                judge_weight=0.0,
                langsmith_tracing=False,
                ocr_enabled=False,
                min_total_score=0.95,
                judge_feedback_log_path=str(workdir / "jf_100_opt.jsonl"),
            )
        ).run(stress_pdf, workdir / "out_100_opt")
        t_100_opt = round(time.perf_counter() - t0, 3)

        # --- 4. Structural Edge Cases (2-Column Reading Order + Merged-Cell Multi-Level Header) ---
        mc_pdf = workdir / "two_column.pdf"
        _build_multicolumn_pdf(mc_pdf)
        mh_pdf = workdir / "merged_header.pdf"
        _build_merged_header_pdf(mh_pdf)
        clear_pdf_context_cache()
        opt_runner = WorkflowRunner(
            config=WorkflowConfig(
                parser_names=["fast-pdf"],
                judge_api_key=None,
                judge_weight=0.0,
                langsmith_tracing=False,
                ocr_enabled=False,
                judge_feedback_log_path=str(workdir / "jf_edge.jsonl"),
            )
        )
        res_mc, _ = opt_runner.run(mc_pdf, workdir / "out_mc")
        mc_md = res_mc.best_candidate.content
        mc_order_ok = (
            mc_md.index("Left-1") < mc_md.index("Left-2") < mc_md.index("Left-3") < mc_md.index("Right-1")
        )
        res_mh, _ = opt_runner.run(mh_pdf, workdir / "out_mh")
        mh_md = res_mh.best_candidate.content
        mh_binding = res_mh.report["verification"]["header_numeric_binding"]

        # --- 5. False-Positive Reduction on Defective/Uncertain Traps ---
        traps = _evaluate_false_positive_traps(workdir)

        # --- 6. Repair Loop & Rollback Safety Verification ---
        from parsing_agent.models import RepairAction
        from parsing_agent.interfaces import CandidateRepairer

        class _RegressingRepairer(CandidateRepairer):
            def repair(self, source, candidate, metrics):
                return (
                    ParseCandidate(parser_name=candidate.parser_name, content="corrupted", format_name="md"),
                    [
                        RepairAction(
                            action_name="bad_patch",
                            description="Injects regression",
                            before_excerpt=candidate.content[:40],
                            after_excerpt="corrupted",
                        )
                    ],
                )

        rollback_doc = workdir / "rollback_check.md"
        rollback_doc.write_text(
            "# Monitoring Plan\n\n\n\nStation ST-1 recorded 12.4 mg/L suspended solids and 7.8 mg/L dissolved oxygen.\n",
            encoding="utf-8",
        )
        rb_res, _ = WorkflowRunner(
            config=WorkflowConfig(
                parser_names=["text-fallback"],
                judge_api_key=None,
                judge_weight=0.0,
                min_total_score=1.01,  # force repair attempt
                max_repair_rounds=1,
                langsmith_tracing=False,
                ocr_enabled=False,
                judge_feedback_log_path=str(workdir / "jf_rb.jsonl"),
            ),
            repairer=_RegressingRepairer(),
        ).run(rollback_doc, workdir / "out_rb")
        rollback_verified = (
            len(rb_res.report["monitoring"]["rollback_events"]) >= 1
            and "12.4 mg/L" in rb_res.best_candidate.content
        )

        # --- 7. Golden Human Labels Check (dredging_plan.pdf live comparison + pilot summary) ---
        dredging_pdf = ROOT_DIR / "examples" / "dredging_plan.pdf"
        dredging_label = json.loads((ROOT_DIR / "golden" / "labels" / "dredging_plan.json").read_text(encoding="utf-8"))
        dredging_human_overall = dredging_label["ratings"][0]["overall_quality"]
        dredging_res, _ = opt_runner.run(dredging_pdf, workdir / "out_dredging")

    report = {
        "gt_6_pdfs": results_by_mode,
        "batch_7_pdfs_parallel_seconds": batch_seconds,
        "batch_7_pdfs_auto_accept": sum(
            1 for res, _ in batch_runs if res.report["human_review_decision"]["auto_processable"]
        ),
        "stress_100p_pdf": {
            "historical_baseline_seconds": 10.471,
            "legacy_with_pdf_context_seconds": t_100_legacy,
            "legacy_score": round(res_100_legacy.metrics.total_score, 3),
            "optimized_fast_pdf_seconds": t_100_opt,
            "optimized_score": round(res_100_opt.metrics.total_score, 3),
            "speedup_vs_historical_baseline_x": round(10.471 / max(t_100_opt, 0.001), 2),
        },
        "structural_edge_cases": {
            "multicolumn_reading_order_preserved": mc_order_ok,
            "merged_header_table_preserved": ("Water Quality / SS (mg/L)" in mh_md and "Water Quality / DO (mg/L)" in mh_md),
            "merged_header_numeric_binding": mh_binding,
            "rollback_on_regression_verified": rollback_verified,
        },
        "human_vs_auto_alignment": {
            "dredging_plan_human_overall_out_of_5": dredging_human_overall,
            "dredging_plan_auto_score": round(dredging_res.metrics.total_score, 4),
            "dredging_plan_auto_decision": dredging_res.report["human_review_decision"]["decision"],
            "historical_golden_pilot_10docs_spearman_total_score": 0.69,
            "historical_golden_pilot_10docs_spearman_llm_judge": 0.73,
            "golden_labeled_docs_available": len(list((ROOT_DIR / "golden" / "labels").glob("*.json"))) - 2,
        },
        "false_positive_reduction": traps,
    }

    out_path = ROOT_DIR / "benchmarks" / "results" / "four_criteria_results.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
