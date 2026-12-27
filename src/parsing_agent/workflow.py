"""LangGraph 오케스트레이션 — WorkflowRunner와 그래프 노드.

상태 모델은 workflow_state, 트레이스 요약은 tracing으로 분할됐고 여기서
재수출하므로 기존 import 경로는 그대로 동작한다.
"""
from __future__ import annotations

from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import re
from uuid import uuid4

from langsmith import Client, tracing_context
from langgraph.graph import END, START, StateGraph

from parsing_agent.borderless_tables import recover_borderless_tables_in_markdown
from parsing_agent.cache import lookup_cached_result, store_cached_result
from parsing_agent.config import WorkflowConfig
from parsing_agent.document_ir import build_document_ir
from parsing_agent.evaluation import DeterministicEvaluator
from parsing_agent.figures import extract_pdf_figures, inject_figure_links_in_markdown
from parsing_agent.filetype import is_image_source, is_pdf_source
from parsing_agent.format_parsers import STRUCTURED_SUFFIX_PARSERS
from parsing_agent.ingestion import build_document_source
from parsing_agent.judge import build_default_judge
from parsing_agent.interfaces import CandidateEvaluator, CandidateRepairer
from parsing_agent.llm_repair import build_default_targeted_text_repairer
from parsing_agent.llm_usage import llm_usage_summary, reset_llm_usage
from parsing_agent.monitoring import append_judge_feedback_record
from parsing_agent.models import (
    DocumentSource,
    DocumentSummary,
    EvaluationMetrics,
    ParseCandidate,
    RepairAction,
    WorkflowResult,
    load_document_source_text,
)
from parsing_agent.parsers import ParserRegistry, build_default_parser_registry
from parsing_agent.repair import (
    HeuristicRepairer,
    RepairTarget,
    apply_table_normalizations,
    identify_repair_targets,
)
from parsing_agent.page_reparse import reparse_problematic_pages, select_problematic_pages
from parsing_agent.revisions import synchronize
from parsing_agent.routing import route_document
from parsing_agent.reporting import write_workflow_artifacts
from parsing_agent.verification import evaluate_verification_and_hitl_decision
from parsing_agent.visual_repair import (
    OpenAIVisualTableRecoverer,
    _page_table_selector_from_label,
    replace_page_table_block,
    replace_table_block,
)
from parsing_agent.visual_repair import build_default_visual_table_recoverer

# 분할된 모듈 재수출 — 기존 import 경로(from parsing_agent.workflow import X) 유지
from parsing_agent.workflow_state import (  # noqa: F401
    RepairChunkResult,
    RepairChunkTask,
    RepairOutcome,
    RepairPlanStep,
    WorkflowState,
)
from parsing_agent.tracing import (  # noqa: F401
    _summarize_langsmith_payload,
    _summarize_ocr_metadata,
    _summarize_trace_collection,
)


_SUPPORT_PAGE_MARKER_RE = re.compile(r"^<!-- page (\d+) -->$")


_TABLE_REFERENCE_LINE_RE = re.compile(r"^\[Table reference:.*\]$")


_IMAGE_OMITTED_LINE_RE = re.compile(r"^\[Image block omitted:.*\]$")


class WorkflowRunner:
    def __init__(
        self,
        config: WorkflowConfig | None = None,
        parser_registry: ParserRegistry | None = None,
        evaluator: CandidateEvaluator | None = None,
        repairer: CandidateRepairer | None = None,
    ) -> None:
        self._config = config or WorkflowConfig()
        self._parser_registry = parser_registry or build_default_parser_registry()
        self._validate_configured_parsers()
        self._evaluator = evaluator or DeterministicEvaluator(self._config, judge=build_default_judge(self._config))
        self._repairer = repairer or HeuristicRepairer(
            visual_table_recoverer=build_default_visual_table_recoverer(self._config),
            text_repairer=build_default_targeted_text_repairer(self._config),
        )
        self._source_text_cache: dict[str, str] = {}
        self._candidate_content_cache: dict[str, str] = {}
        self._graph = self._build_graph()

    def run(
        self,
        input_path: Path,
        output_dir: Path,
        run_id: str | None = None,
    ) -> tuple[WorkflowResult, dict[str, Path]]:
        self._source_text_cache.clear()
        self._candidate_content_cache.clear()
        reset_llm_usage()
        resolved_input = Path(input_path)
        resolved_output_dir = Path(output_dir)
        effective_run_id = run_id or uuid4().hex
        if (
            self._config.result_cache_enabled
            and not self._config.image_table_models
            and not self._config.region_ocr
            and not self._config.learned_layout_dir
            and not self._config.scan_recognizer
        ):
            cached = lookup_cached_result(
                resolved_input,
                self._config,
                resolved_output_dir,
                run_id=effective_run_id,
            )
            if cached is not None:
                return cached
        source = self._externalize_source_text(
            build_document_source(
                resolved_input,
                run_id=effective_run_id,
                config=self._config,
                artifact_dir=resolved_output_dir / "ocr",
            )
        )
        trace_metadata = self._langsmith_metadata(source)
        invoke_config = {
            "run_name": "parsing-agent-workflow",
            "tags": ["parsing-agent-system", "langgraph"],
            "metadata": trace_metadata,
        }
        with tracing_context(
            enabled=self._config.langsmith_tracing,
            project_name=self._config.langsmith_project,
            tags=["parsing-agent-system", "langgraph"],
            metadata=trace_metadata,
            client=self._build_langsmith_client(),
        ):
            graph_state = self._graph.invoke({"source": source}, config=invoke_config)
        result = graph_state["result"]
        materialized_source = self._materialize_source_text(source)
        extracted_figures: list[dict[str, object]] = []
        if (
            self._config.extract_figures_enabled
            and is_pdf_source(materialized_source)
            and materialized_source.path.exists()
        ):
            extracted_figures = extract_pdf_figures(
                materialized_source.path,
                resolved_output_dir,
                max_figures=self._config.extract_figures_max_count,
            )
            if extracted_figures:
                linked_content = inject_figure_links_in_markdown(
                    result.best_candidate.content, extracted_figures
                )
                if linked_content != result.best_candidate.content:
                    # Figure links are presentation only. Native element coordinates
                    # are still valid and figures have their own IR entries.
                    metadata = dict(result.best_candidate.metadata)
                    if metadata.get("ir_elements"):
                        from hashlib import sha256

                        metadata["ir_content_sha256"] = sha256(
                            linked_content.encode()
                        ).hexdigest()
                    result.best_candidate = replace(
                        result.best_candidate, content=linked_content, metadata=metadata
                    )

        result.best_candidate = synchronize(result.best_candidate)
        result.report["revision"] = result.best_candidate.revision.report()
        if self._config.region_ocr:
            result.report["region_routes"] = result.best_candidate.metadata.get(
                "region_routes", []
            )
        ir_path: Path | None = None
        ir_dict: dict[str, object] | None = None
        # Local weights and OCR installations can change independently of the source.
        # Keep image hypotheses separate from the selected, scored candidate.
        image_path = None
        visual = None
        if self._config.image_table_models and (
            is_pdf_source(source) or is_image_source(source)
        ):
            from parsing_agent.image_tables import analyze

            try:
                effective_table_ocr_lang = self._config.image_table_ocr_lang or (
                    self._config.ocr_languages
                    if (self._config.ocr_enabled or is_image_source(source))
                    else None
                )
                visual = analyze(
                    source.path,
                    self._config.image_table_models,
                    max_pages=self._config.image_table_max_pages,
                    max_tables=self._config.image_table_max_tables,
                    ocr_lang=effective_table_ocr_lang,
                    recover=self._config.recover_tables,
                    ocr_backend=self._config.image_table_ocr_backend,
                    vlm_base_url=self._config.ocr_vlm_base_url,
                    vlm_model=self._config.ocr_vlm_model,
                    vlm_timeout=self._config.ocr_vlm_timeout_seconds,
                )
            except Exception as exc:  # Preserve the primary parse.
                result.report["image_tables"] = {
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "review_required": True,
                }
            else:
                resolved_output_dir.mkdir(parents=True, exist_ok=True)
                image_path = (
                    resolved_output_dir / f"{source.path.stem}.image-tables.json"
                )
                image_path.write_text(
                    json.dumps(visual, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                result.report["image_tables"] = {
                    "status": "completed",
                    "count": len(visual["tables"]),
                    "warnings": visual["warnings"],
                    "review_required": True,
                }
                # Promote verified 2D image/raster tables into best_candidate & DocumentIR
                # ONLY on genuine image inputs or PDF pages containing raster image blocks
                # that lack an overlapping vector table (keeps pure digital pages untouched).
                if self._config.image_table_inline_recovery and visual.get("tables"):
                    self._promote_verified_image_tables(materialized_source, result, visual)
        if self._config.emit_document_ir:
            doc_ir = build_document_ir(
                materialized_source,
                result.best_candidate,
                figures=extracted_figures,
            )
            ir_dict = doc_ir.to_dict()
            if visual is not None:
                ir_dict["image_tables"] = visual
            resolved_output_dir.mkdir(parents=True, exist_ok=True)
            ir_path = resolved_output_dir / f"{source.path.stem}.ir.json"
            ir_path.write_text(
                json.dumps(ir_dict, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            result.report["document_ir"] = doc_ir.summary_dict(ir_path=str(ir_path))
            result.report.setdefault("monitoring", {})
            result.report["monitoring"]["extracted_figures"] = {
                "count": len(extracted_figures),
                "paths": [str(f["image_path"]) for f in extracted_figures if f.get("image_path")],
            }

        expected_artifacts = self._artifact_paths(output_dir, source.path)
        result.artifacts = {name: str(path) for name, path in expected_artifacts.items()}
        feedback_log_path = append_judge_feedback_record(self._config, result)
        result.report.setdefault("monitoring", {})
        result.report["monitoring"]["judge_feedback_log_path"] = str(feedback_log_path)
        result.report["monitoring"]["llm_usage"] = llm_usage_summary()
        result.report["monitoring"]["cache_hit"] = False
        written_artifacts = write_workflow_artifacts(result, output_dir)
        artifacts = self._finalize_artifacts(written_artifacts, expected_artifacts)
        if image_path is not None:
            artifacts["image_tables"] = image_path
        if ir_path is not None and ir_path.exists():
            artifacts["document_ir"] = ir_path
        artifacts.update({name: Path(path) for name, path in result.source.ocr_artifacts.items()})
        result.artifacts = {name: str(path) for name, path in artifacts.items()}
        if (
            self._config.result_cache_enabled
            and not self._config.image_table_models
            and not self._config.region_ocr
            and not self._config.learned_layout_dir
            and not self._config.scan_recognizer
        ):
            store_cached_result(
                resolved_input,
                self._config,
                result,
                ir_dict=ir_dict,
            )
        return result, artifacts

    def run_batch(
        self,
        input_paths: list[Path],
        output_dir: Path,
        *,
        max_workers: int = 4,
    ) -> list[tuple[WorkflowResult, dict[str, Path]]]:
        """Process multiple documents concurrently using isolated per-document runners."""
        resolved_paths = [Path(p) for p in input_paths]
        # Keep existing names for unique stems, including names like report-2.
        reserved = {p.stem.casefold() for p in resolved_paths}
        used: set[str] = set()
        jobs = []
        for path in resolved_paths:
            name = path.stem
            if name.casefold() in used:
                number = 2
                while f"{name}-{number}".casefold() in reserved | used:
                    number += 1
                name = f"{name}-{number}"
            used.add(name.casefold())
            jobs.append((path, Path(output_dir) / name))
        if len(jobs) <= 1 or max_workers <= 1:
            return [self.run(*job) for job in jobs]

        def _run_one(job):
            runner = WorkflowRunner(config=self._config, parser_registry=self._parser_registry)
            return runner.run(*job)

        with ThreadPoolExecutor(max_workers=min(max_workers, len(jobs))) as pool:
            return list(pool.map(_run_one, jobs))

    def get_graph(self):
        return self._graph.get_graph()

    def _build_graph(self):
        graph = StateGraph(WorkflowState)
        graph.add_node("parse", self._parse_document_node)
        graph.add_node("evaluate", self._evaluate_candidate_node)
        graph.add_node("inspect", self._inspect_quality_issues_node)
        graph.add_node("route", self._route_repair_strategy_node)
        graph.add_node("repair", self._repair_candidate_node)
        graph.add_node("finalize", self._finalize_output_node)
        graph.add_edge(START, "parse")
        graph.add_edge("parse", "evaluate")
        graph.add_conditional_edges(
            "evaluate",
            self._route_after_evaluation,
            {
                "inspect": "inspect",
                "finalize": "finalize",
            },
        )
        graph.add_conditional_edges(
            "inspect",
            self._route_after_quality_inspection,
            {
                "route": "route",
            },
        )
        graph.add_conditional_edges(
            "route",
            self._route_after_repair_strategy,
            {
                "repair": "repair",
                "finalize": "finalize",
            },
        )
        graph.add_edge("repair", "evaluate")
        graph.add_edge("finalize", END)
        return graph.compile()

    def _parse_document_node(self, state: WorkflowState) -> WorkflowState:
        source = self._materialize_source_text(state["source"])
        base_parser_name = self._base_parser_name_for_source(source)
        route = route_document(source, base_parser_name, self._config)
        # The contact policy is calibrated for one table family, not the prose.
        contact_route = None
        contact_candidates = {}
        if route.reason == "contact_gold":
            contact_route = route.preferred
            route = route_document(
                source, base_parser_name, replace(self._config, contact_policy={})
            )
        preferred = (
            route.preferred
            if self._parser_registry.has(route.preferred)
            else base_parser_name
        )
        parse_errors: list[dict[str, str]] = []
        candidate: ParseCandidate | None = None
        chain = self._parser_fallback_chain(preferred)
        adaptive = route.reason == "short_ruled_compare" and preferred == "layout-first-pdf"
        if adaptive:
            chain = ["fast-pdf", preferred] + [name for name in chain if name not in ("fast-pdf", preferred)]
        comparisons = {}
        skipped = False
        best_rank = ()
        for parser_name in chain:
            if candidate is not None and parser_name not in ("fast-pdf", "layout-first-pdf"):
                break
            try:
                if contact_route and parser_name == "layout-first-pdf":
                    parsed_candidates = self._parser_registry.get(parser_name).parse(
                        source, replace(self._config, contact_policy={})
                    )
                else:
                    parsed_candidates = self._run_parsers(source, [parser_name])
            except Exception as exc:  # noqa: BLE001 - 개별 파서 실패는 다음 파서로 폴백한다
                parse_errors.append(
                    {"parser": parser_name, "error": f"{type(exc).__name__}: {exc}"}
                )
                continue
            if not parsed_candidates:
                parse_errors.append({"parser": parser_name, "error": "no_candidates_produced"})
                continue
            selected = self._select_base_candidate(source, parsed_candidates)
            if contact_route == parser_name:
                contact_candidates[parser_name] = selected.content
            if (
                preferred == "layout-first-pdf"
                and base_parser_name == "fast-pdf"
                and parser_name in ("layout-first-pdf", "fast-pdf")
            ):
                # Compare with local deterministic checks, never bill the judge for routing.
                try:
                    metrics = DeterministicEvaluator(self._config).evaluate(
                        source, selected
                    )
                    check = evaluate_verification_and_hitl_decision(
                        source,
                        selected,
                        metrics,
                        self._config,
                        quality_gate_failures=self._quality_gate_failures(metrics),
                    )
                    rank = (
                        check.auto_processable,
                        "low_numeric_retention" not in check.review_reasons,
                        metrics.total_score,
                        check.numeric_retention,
                    )
                    comparisons[parser_name] = list(rank)
                    if candidate is None:
                        candidate, best_rank = selected, rank
                    elif rank > best_rank and float(metrics.total_score) >= float(best_rank[2]) - 0.04:
                        candidate, best_rank = selected, rank
                    if parser_name == chain[0]:
                        if adaptive and (check.auto_processable or (
                            metrics.text_coverage >= 0.95 and check.numeric_retention >= 0.95
                            and (selected.metadata.get("table_count", 0) or metrics.total_score >= 0.70)
                            and "broken_header_numeric_binding" not in check.review_reasons
                            and "low_table_cell_similarity" not in check.review_reasons
                        )):
                            skipped = True
                            break
                        continue
                except Exception as exc:  # noqa: BLE001 - isolate individual parser failures
                    parse_errors.append({"parser": parser_name, "error": str(exc)})
                    continue
            elif candidate is None:
                candidate = selected
            break
        if candidate is None:
            error_summary = "; ".join(f"{item['parser']}: {item['error']}" for item in parse_errors)
            raise ValueError(f"All parsers failed for {source.path} ({error_summary})")
        if (
            contact_route in contact_candidates
            and contact_route != candidate.parser_name
        ):
            from parsing_agent.contact_structure import patch_roles

            content = patch_roles(
                candidate.content,
                contact_candidates[contact_route],
                self._config.contact_policy.get("links"),
            )
            if content != candidate.content:
                candidate = replace(
                    candidate,
                    content=content,
                    metadata={
                        **candidate.metadata,
                        "contact_role_source": contact_route,
                    },
                )
        candidate = synchronize(candidate)
        if self._config.langsmith_tracing:
            candidate = self._externalize_candidate_content(candidate)
        return {
            "candidate": candidate,
            "routing": {
                "profile": route.profile,
                "preferred": preferred,
                "features": route.features,
                "reason": route.reason,
                "selected": candidate.parser_name,
                "comparisons": comparisons,
                "skipped_layout": skipped,
            },
            "repairs": [],
            "accuracy_snapshots": [],
            "iteration_count": 0,
            "repair_plan_history": [],
            "repair_outcomes": [],
            "diagnosed_issues_history": [],
            "failed_visual_task_keys": [],
            "attempted_repair_routes": [],
            "visual_repair_rejections": [],
            "parse_errors": parse_errors,
        }

    def _parser_fallback_chain(self, base_parser_name: str) -> list[str]:
        chain = [base_parser_name]
        for name in [*self._config.parser_names, "text-fallback", "source-text"]:
            if name not in chain and self._parser_registry.has(name):
                chain.append(name)
        return chain

    def _evaluate_candidate_node(self, state: WorkflowState) -> WorkflowState:
        source = self._materialize_source_text(state["source"])
        current_candidate = synchronize(
            self._materialize_candidate_content(state["candidate"])
        )
        snapshots = list(state.get("accuracy_snapshots") or [])
        metrics = self._evaluator.evaluate(source, current_candidate)
        stage = "initial_evaluation" if int(state.get("iteration_count", 0)) == 0 else "post_repair_evaluation"
        snapshots.append(
            self._build_accuracy_snapshot(
                stage=stage,
                iteration=int(state.get("iteration_count", 0)),
                candidate=current_candidate,
                metrics=metrics,
                repair_targets=state.get("repair_targets") or [],
                repair_actions=[],
            )
        )
        snapshots[-1]["revision"] = current_candidate.revision.report()
        repair_outcomes = self._verify_repair_outcomes(
            outcomes=list(state.get("repair_outcomes") or []),
            metrics=metrics,
        )
        updates: WorkflowState = {
            "metrics": metrics,
            "accuracy_snapshots": snapshots,
            "repair_outcomes": repair_outcomes,
        }
        best_metrics = state.get("best_metrics")
        best_candidate = state.get("best_candidate")
        if best_metrics is None or best_candidate is None or metrics.total_score >= best_metrics.total_score:
            updates["best_candidate"] = state["candidate"]
            updates["best_metrics"] = metrics
        else:
            # 수리가 점수를 악화시킨 경우: 최고 성적 후보로 되돌려 다음
            # 라운드와 finalize가 악화된 결과 위에서 진행되지 않게 한다.
            rollback_events = list(state.get("rollback_events") or [])
            rollback_events.append(
                {
                    "iteration": int(state.get("iteration_count", 0)),
                    "stage": stage,
                    "regressed_score": float(metrics.total_score),
                    "restored_score": float(best_metrics.total_score),
                }
            )
            snapshots[-1] = {**snapshots[-1], "rolled_back": True}
            updates["candidate"] = best_candidate
            updates["metrics"] = best_metrics
            updates["rollback_events"] = rollback_events
        return updates

    def _route_after_evaluation(self, state: WorkflowState) -> str:
        metrics = state.get("metrics")
        iteration_count = int(state.get("iteration_count", 0))
        if metrics is not None and self._needs_candidate_repair(metrics, iteration_count):
            return "inspect"
        return "finalize"

    def _inspect_quality_issues_node(self, state: WorkflowState) -> WorkflowState:
        metrics = state.get("metrics")
        candidate = state.get("candidate")
        if metrics is None or candidate is None:
            return {"repair_targets": []}
        targets = identify_repair_targets(
            self._materialize_source_text(state["source"]),
            self._materialize_candidate_content(candidate),
            metrics,
        )
        history = list(state.get("diagnosed_issues_history") or [])
        history.append(
            {
                "iteration": int(state.get("iteration_count", 0)),
                "issues": [self._target_summary(target) for target in targets],
            }
        )
        return {"repair_targets": targets, "diagnosed_issues_history": history}

    def _route_after_quality_inspection(self, state: WorkflowState) -> str:
        return "route"

    def _route_repair_strategy_node(self, state: WorkflowState) -> WorkflowState:
        repair_targets = list(state.get("repair_targets") or [])
        iteration_count = int(state.get("iteration_count", 0))
        score_delta = self._latest_snapshot_score_delta(state)
        # 액션이 하나도 안 나온 no-op 스텝도 '시도됨'으로 집계해야
        # 같은 route를 헛돌지 않고 LLM 승격/스킵 판단이 가능하다.
        attempted_routes = set(state.get("attempted_repair_routes") or [])
        attempted_routes.update(
            action.route_name
            for action in state.get("repairs") or []
            if isinstance(action, RepairAction) and action.route_name
        )
        stalled = iteration_count >= 1 and score_delta is not None and score_delta < 0.01
        skipped_steps: list[RepairPlanStep] = []
        filtered_targets: list[RepairTarget] = []
        for target in repair_targets:
            if self._should_skip_repair_target(target, iteration_count, score_delta, attempted_routes):
                skipped_steps.append(
                    self._build_repair_plan_step(
                        strategy=self._repair_strategy_for_target(
                            target, stalled=stalled, attempted_routes=attempted_routes
                        ),
                        route_name=target.route_name,
                        targets=[target],
                        iteration_count=iteration_count,
                        score_delta=score_delta,
                        skip_reason="route_already_attempted_after_stalled_score",
                    )
                )
                continue
            filtered_targets.append(target)
        grouped_targets: dict[tuple[str, str], list[RepairTarget]] = {}
        for target in filtered_targets:
            strategy = self._repair_strategy_for_target(
                target, stalled=stalled, attempted_routes=attempted_routes
            )
            grouped_targets.setdefault((strategy, target.route_name), []).append(target)
        plan: list[RepairPlanStep] = []
        for strategy, route_name in sorted(
            grouped_targets,
            key=lambda item: (
                self._repair_strategy_priority(item[0], iteration_count, score_delta),
                item[1],
            ),
        ):
            step = self._build_repair_plan_step(
                strategy=strategy,
                route_name=route_name,
                targets=grouped_targets[(strategy, route_name)],
                iteration_count=iteration_count,
                score_delta=score_delta,
            )
            if step.skip_reason is None:
                plan.append(step)
            else:
                skipped_steps.append(step)
        plan_history = list(state.get("repair_plan_history") or [])
        plan_history.append(
            {
                "iteration": iteration_count,
                "score_delta": score_delta,
                "steps": [self._plan_step_summary(step) for step in [*plan, *skipped_steps]],
            }
        )
        return {"repair_plan": plan, "repair_plan_history": plan_history}

    def _route_after_repair_strategy(self, state: WorkflowState) -> str:
        if not state.get("repair_plan"):
            return "finalize"
        return "repair"

    def _repair_candidate_node(self, state: WorkflowState) -> WorkflowState:
        source = self._materialize_source_text(state["source"])
        metrics = state.get("metrics")
        candidate = state.get("candidate")
        if metrics is None or candidate is None:
            return {}
        materialized_candidate = self._materialize_candidate_content(candidate)
        repair_plan = list(state.get("repair_plan") or [])
        current_repairs = list(state.get("repairs") or [])
        current_outcomes = list(state.get("repair_outcomes") or [])
        failed_visual_task_keys = list(state.get("failed_visual_task_keys") or [])
        repaired_candidate = materialized_candidate
        actions: list[RepairAction] = []
        visual_targets: list[RepairTarget] = []
        attempted_repair_routes = list(state.get("attempted_repair_routes") or [])
        visual_repair_rejections = list(state.get("visual_repair_rejections") or [])

        def record_attempt(route_name: str) -> None:
            if route_name not in attempted_repair_routes:
                attempted_repair_routes.append(route_name)

        for step in repair_plan:
            if step.strategy == "visual_table_repair":
                visual_targets.extend(step.targets)
                record_attempt(step.route_name)
                continue
            if step.strategy == "llm_text_repair" and isinstance(self._repairer, HeuristicRepairer):
                record_attempt(f"llm:{step.route_name}")
                repaired_candidate, llm_actions = self._repairer.repair_llm_targets(
                    source,
                    repaired_candidate,
                    metrics,
                    list(step.targets),
                    max_targets=self._config.llm_text_repair_max_targets,
                )
                actions.extend(llm_actions)
                continue
            step_targets = list(step.targets)
            record_attempt(step.route_name)
            if isinstance(self._repairer, HeuristicRepairer):
                try:
                    repaired_candidate, heuristic_actions = self._repairer.repair_heuristics(
                        source,
                        repaired_candidate,
                        metrics,
                        targets=step_targets,
                    )
                except TypeError:
                    repaired_candidate, heuristic_actions = self._repairer.repair_heuristics(
                        source,
                        repaired_candidate,
                        metrics,
                    )
            else:
                repaired_candidate, heuristic_actions = self._repairer.repair(
                    source,
                    repaired_candidate,
                    metrics,
                )
            actions.extend(heuristic_actions)

        if visual_targets and isinstance(self._repairer, HeuristicRepairer):
            if (
                self._config.repair_fanout_enabled
                and self._should_plan_chunk_repairs(metrics)
            ):
                try:
                    chunk_tasks = self._repairer.plan_chunk_repairs(
                        source,
                        repaired_candidate,
                        metrics,
                        self._config.repair_fanout_max_tasks,
                        targets=visual_targets,
                    )
                except TypeError:
                    chunk_tasks = self._repairer.plan_chunk_repairs(
                        source,
                        repaired_candidate,
                        metrics,
                        self._config.repair_fanout_max_tasks,
                    )
                chunk_tasks = [
                    task
                    for task in chunk_tasks
                    if self._visual_task_key(
                        task.table_label,
                        task.page_number,
                        task.issue_types,
                    )
                    not in failed_visual_task_keys
                ]
                if chunk_tasks:
                    if len(chunk_tasks) > 1:
                        with ThreadPoolExecutor(max_workers=min(len(chunk_tasks), 4)) as pool:
                            futures = [
                                pool.submit(copy_context().run, self._repair_chunk_node, {
                                    "source": source, "task": task, "candidate": repaired_candidate,
                                })
                                for task in chunk_tasks
                            ]
                            chunk_outputs = [f.result()["repair_task_results"] for f in futures]
                        repair_task_results = [
                            result for batch in chunk_outputs for result in batch
                        ]
                    else:
                        repair_task_results = [
                            result
                            for task in chunk_tasks
                            for result in self._repair_chunk_node(
                                {
                                    "source": source,
                                    "task": task,
                                    "candidate": repaired_candidate,
                                }
                            )["repair_task_results"]
                        ]
                    for chunk_result in repair_task_results:
                        visual_repair_rejections.extend(chunk_result.rejections)
                    merged = self._merge_repair_chunks_node(
                        {
                            "candidate": repaired_candidate,
                            "pending_candidate": repaired_candidate,
                            "pending_actions": [],
                            "repair_tasks": [
                                RepairChunkTask(
                                    task_id=task.task_id,
                                    table_label=task.table_label,
                                    page_number=task.page_number,
                                    issue_types=task.issue_types,
                                    preferred_output_format=task.preferred_output_format,
                                )
                                for task in chunk_tasks
                            ],
                            "repair_task_results": repair_task_results,
                        }
                    )
                    failed_by_task_id = {
                        result.task_id
                        for result in repair_task_results
                        if result.candidate is None
                    }
                    for task in chunk_tasks:
                        if task.task_id not in failed_by_task_id:
                            continue
                        task_key = self._visual_task_key(
                            task.table_label,
                            task.page_number,
                            task.issue_types,
                        )
                        if task_key not in failed_visual_task_keys:
                            failed_visual_task_keys.append(task_key)
                    if merged:
                        repaired_candidate = self._materialize_candidate_content(merged["pending_candidate"])
                        actions.extend(list(merged.get("pending_actions") or []))
        elif visual_targets:
            repaired_candidate, visual_actions = self._repairer.repair(source, repaired_candidate, metrics)
            actions.extend(visual_actions)

        repaired_candidate = synchronize(
            repaired_candidate, materialized_candidate.revision
        )
        if self._config.langsmith_tracing:
            repaired_candidate = self._externalize_candidate_content(repaired_candidate)
        pending_outcomes = self._build_pending_repair_outcomes(
            actions=actions,
            metrics=metrics,
            repair_plan=repair_plan,
        )
        return {
            "candidate": repaired_candidate,
            "repairs": current_repairs + actions,
            "repair_outcomes": current_outcomes + pending_outcomes,
            "iteration_count": int(state.get("iteration_count", 0)) + 1,
            "repair_targets": [],
            "repair_plan": [],
            "failed_visual_task_keys": failed_visual_task_keys,
            "attempted_repair_routes": attempted_repair_routes,
            "visual_repair_rejections": visual_repair_rejections,
        }

    def _repair_chunk_node(self, state) -> WorkflowState:
        if not isinstance(self._repairer, HeuristicRepairer):
            return {
                "repair_task_results": [
                    RepairChunkResult(task_id=state["task"].task_id)
                ]
            }
        task = state["task"]
        rejections: list[dict[str, object]] = []
        try:
            try:
                result = self._repairer.apply_chunk_repair(
                    state["source"], state["candidate"], task, rejection_sink=rejections
                )
            except TypeError:
                result = self._repairer.apply_chunk_repair(state["source"], state["candidate"], task)
        except Exception as exc:  # noqa: BLE001 - 청크 하나의 실패가 나머지 수리를 막으면 안 된다
            rejections.append(
                {
                    "task_id": task.task_id,
                    "table_label": getattr(task, "table_label", None),
                    "page_number": getattr(task, "page_number", None),
                    "reason": "chunk_exception",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            result = None
        if result is None:
            return {
                "repair_task_results": [
                    RepairChunkResult(task_id=task.task_id, rejections=rejections)
                ]
            }
        candidate, action = result
        patch_label = candidate.metadata.get("repair_chunk_table_label")
        patch_markdown = candidate.metadata.get("repair_chunk_markdown")
        if isinstance(patch_label, str) and isinstance(patch_markdown, str):
            candidate = replace(candidate, content="")
        return {
            "repair_task_results": [
                RepairChunkResult(
                    task_id=task.task_id,
                    candidate=candidate,
                    action=action,
                )
            ]
        }

    def _merge_repair_chunks_node(self, state: WorkflowState) -> WorkflowState:
        tasks = {task.task_id: task for task in state.get("repair_tasks") or []}
        if not tasks:
            return {}
        current_candidate = self._materialize_candidate_content(
            state.get("pending_candidate") or state["candidate"]
        )
        pending_actions = list(state.get("pending_actions") or [])
        for result in sorted(
            (result for result in state.get("repair_task_results") or [] if result.task_id in tasks),
            key=lambda item: tasks[item.task_id].page_number,
        ):
            if result.candidate is None or result.action is None:
                continue
            patch_label = result.candidate.metadata.get("repair_chunk_table_label")
            patch_markdown = result.candidate.metadata.get("repair_chunk_markdown")
            if isinstance(patch_label, str) and isinstance(patch_markdown, str):
                if patch_label.startswith("__page_table__:"):
                    page_number, table_index = _page_table_selector_from_label(patch_label)
                    transformed_content = replace_table_block(
                        current_candidate.content,
                        patch_label,
                        patch_markdown,
                        candidate_metadata=current_candidate.metadata,
                    )
                    if transformed_content == current_candidate.content:
                        transformed_content = (
                            replace_page_table_block(
                                current_candidate.content,
                                page_number,
                                patch_markdown,
                                table_index=table_index,
                            )
                            if page_number is not None
                            else current_candidate.content
                        )
                else:
                    transformed_content = replace_table_block(
                        current_candidate.content,
                        patch_label,
                        patch_markdown,
                        candidate_metadata=current_candidate.metadata,
                    )
                current_candidate = replace(
                    current_candidate,
                    content=transformed_content,
                    repaired_from=current_candidate.repaired_from or current_candidate.parser_name,
                )
            else:
                current_candidate = result.candidate
            pending_actions.append(result.action)
        current_candidate = replace(
            current_candidate,
            metadata={
                **current_candidate.metadata,
                "repair_actions": [action.action_name for action in pending_actions],
                "repair_issue_types": [action.issue_type for action in pending_actions if action.issue_type is not None],
                "repair_routes": [action.route_name for action in pending_actions if action.route_name is not None],
            },
        )
        return {
            "pending_candidate": self._externalize_candidate_content(current_candidate)
            if self._config.langsmith_tracing
            else current_candidate,
            "pending_actions": pending_actions,
        }

    def _finalize_output_node(self, state: WorkflowState) -> WorkflowState:
        candidate = self._materialize_candidate_content(state["candidate"])
        metrics = state["metrics"]
        repairs = list(state.get("repairs") or [])
        post_loop_normalizations: list[str] = []
        if self._config.post_loop_normalization_enabled:
            normalized_content, post_loop_normalizations = apply_table_normalizations(candidate.content, revision=candidate.revision)
            if (
                is_pdf_source(state["source"])
                and state["source"].path.exists()
                and not candidate.metadata.get("borderless_tables_already_applied")
            ):
                normalized_content, recovered_count = recover_borderless_tables_in_markdown(
                    state["source"].path,
                    normalized_content,
                )
                if recovered_count > 0:
                    post_loop_normalizations.append("recover_borderless_tables")
            if post_loop_normalizations and normalized_content != candidate.content:
                metadata = dict(candidate.metadata)
                candidate = synchronize(
                    replace(candidate, content=normalized_content, metadata=metadata),
                    candidate.revision,
                )
                metrics = self._evaluator.evaluate(
                    self._materialize_source_text(state["source"]), candidate
                )
                metrics.notes.append("Re-evaluated final tables: " + ", ".join(post_loop_normalizations))
        materialized_source = self._materialize_source_text(state["source"])
        gate_failures = self._quality_gate_failures(metrics)
        rollback_events = list(state.get("rollback_events") or [])
        hitl_decision = evaluate_verification_and_hitl_decision(
            materialized_source,
            candidate,
            metrics,
            self._config,
            quality_gate_failures=gate_failures,
            rollback_events=rollback_events,
        )

        # 2-Stage Page-Targeted Partial Re-Parsing: only when HITL flags specific pages!
        page_reparse_report: dict[str, object] = {"attempted": False, "adopted": False, "pages": []}
        if (
            self._config.page_reparse_enabled
            and not hitl_decision.auto_processable
            and is_pdf_source(materialized_source)
            and materialized_source.path.exists()
        ):
            bad_pages = select_problematic_pages(
                materialized_source,
                candidate,
                metrics,
                hitl_decision,
                max_pages=self._config.page_reparse_max_pages,
            )
            if bad_pages:
                reparsed_candidate, meta = reparse_problematic_pages(
                    materialized_source,
                    candidate,
                    bad_pages,
                    self._config,
                )
                page_reparse_report = {**meta, "adopted": False, "before_score": round(metrics.total_score, 4)}
                if reparsed_candidate is not None:
                    reparsed_candidate = synchronize(
                        reparsed_candidate, candidate.revision
                    )
                    new_metrics = self._evaluator.evaluate(materialized_source, reparsed_candidate)
                    new_gate_failures = self._quality_gate_failures(new_metrics)
                    new_hitl = evaluate_verification_and_hitl_decision(
                        materialized_source,
                        reparsed_candidate,
                        new_metrics,
                        self._config,
                        quality_gate_failures=new_gate_failures,
                        rollback_events=rollback_events,
                    )
                    old_teds = metrics.table_cell_similarity or 0.0
                    new_teds = new_metrics.table_cell_similarity or 0.0
                    no_consistency_regression = (
                        new_hitl.header_numeric_binding >= hitl_decision.header_numeric_binding - 0.05
                        and len(new_hitl.review_reasons) <= len(hitl_decision.review_reasons)
                    )
                    # A lost row can hide a mismatch. Require the corrected
                    # cell to exist before adopting a replacement page.
                    from parsing_agent.numeric_cells import confirms_corrections
                    if not confirms_corrections(
                        hitl_decision.invariants.get("numeric_conflicts", []), reparsed_candidate.content
                    ):
                        no_consistency_regression = False
                    if "numeric_cell_mismatch" in new_hitl.review_reasons:
                        no_consistency_regression = False
                    improved = no_consistency_regression and (
                        new_metrics.total_score > metrics.total_score + 0.005
                        or (new_hitl.auto_processable and not hitl_decision.auto_processable and new_metrics.total_score >= metrics.total_score - 0.01)
                        or (new_teds > old_teds + 0.03 and new_metrics.total_score >= metrics.total_score - 0.01)
                    )
                    page_reparse_report["after_score"] = round(new_metrics.total_score, 4)
                    page_reparse_report["before_teds"] = round(old_teds, 4) if metrics.table_cell_similarity is not None else None
                    page_reparse_report["after_teds"] = round(new_teds, 4) if new_metrics.table_cell_similarity is not None else None
                    if improved:
                        candidate = reparsed_candidate
                        metrics = new_metrics
                        gate_failures = new_gate_failures
                        hitl_decision = new_hitl
                        page_reparse_report["adopted"] = True
                    else:
                        rollback_events.append(
                            {
                                "iteration": int(state.get("iteration_count", 0)),
                                "stage": "page_targeted_reparse",
                                "regressed_score": float(new_metrics.total_score),
                                "restored_score": float(metrics.total_score),
                            }
                        )
                        page_reparse_report["rolled_back"] = True

        # Stage 1 & Stage 2: System-One Jev Decision Gate + Targeted Crop VLM Escalation
        jev_report: dict[str, object] = {"applied": False}
        if getattr(self._config, "jev_enabled", True):
            from parsing_agent.jev_router import JevDecisionAdapter, apply_jev_rescue_to_hitl

            jev_adapter = JevDecisionAdapter(self._config)
            jev_verdict = jev_adapter.evaluate(
                materialized_source,
                candidate,
                metrics,
                hitl_decision,
            )
            if (
                not hitl_decision.auto_processable
                and jev_verdict.action == "repair_crop"
                and jev_verdict.repair_targets
                and self._visual_table_recoverer is not None
                and is_pdf_source(materialized_source)
                and materialized_source.path.exists()
            ):
                from parsing_agent.models import RepairTarget

                crop_targets = [
                    RepairTarget(
                        target_kind="table",
                        issue_type="jev_crop_escalation",
                        route_name="visual_table_recovery",
                        description=f"Jev crop score {t['jev_score']} below threshold",
                        page_number=int(t["page"]) if isinstance(t.get("page"), int) else 1,
                        bbox=tuple(float(v) for v in t["bbox"]),
                    )
                    for t in jev_verdict.repair_targets
                    if isinstance(t.get("bbox"), (list, tuple)) and len(t["bbox"]) == 4
                ]
                if crop_targets:
                    try:
                        v_cand, v_actions, _ = self._visual_table_recoverer.recover(
                            materialized_source,
                            candidate,
                            metrics,
                            crop_targets,
                        )
                    except Exception:
                        v_cand, v_actions = None, []
                    if v_cand is not None and v_cand.content != candidate.content:
                        v_cand = synchronize(v_cand, candidate.revision)
                        v_metrics = self._evaluator.evaluate(materialized_source, v_cand)
                        v_gate = self._quality_gate_failures(v_metrics)
                        v_hitl = evaluate_verification_and_hitl_decision(
                            materialized_source,
                            v_cand,
                            v_metrics,
                            self._config,
                            quality_gate_failures=v_gate,
                            rollback_events=rollback_events,
                        )
                        if (
                            v_hitl.numeric_retention >= hitl_decision.numeric_retention - 0.02
                            and v_metrics.total_score >= metrics.total_score - 0.01
                            and len(v_hitl.review_reasons) <= len(hitl_decision.review_reasons)
                        ):
                            candidate = v_cand
                            metrics = v_metrics
                            gate_failures = v_gate
                            hitl_decision = v_hitl
                            repairs.extend(v_actions)
                            jev_verdict = jev_adapter.evaluate(
                                materialized_source,
                                candidate,
                                metrics,
                                hitl_decision,
                            )

            if not hitl_decision.auto_processable and jev_verdict.action == "auto_accept":
                hitl_decision = apply_jev_rescue_to_hitl(hitl_decision, jev_verdict)
            jev_report = jev_verdict.to_dict()

        candidate = synchronize(candidate)
        summary = self._build_document_summary(
            state["source"], candidate.revision.render()
        )
        result = WorkflowResult(
            source=state["source"],
            best_candidate=candidate,
            metrics=metrics,
            document_summary=summary,
            repairs=repairs,
            report={
                "revision": candidate.revision.report(),
                "routing": state.get("routing", {}),
                "quality_gate": {
                    "passed": not gate_failures,
                    "selected_candidate_passed": not gate_failures,
                    "selected_candidate_failed_checks": gate_failures,
                },
                "verification": hitl_decision.to_verification_dict(),
                "human_review_decision": hitl_decision.to_decision_dict(),
                "page_reparse": page_reparse_report,
                "jev_decision": jev_report,
                "monitoring": {
                    "judge_grounding_pages": []
                    if metrics.judge_result is None
                    else metrics.judge_result.metadata.get("grounding_pages", []),
                    "used_chunk_repairs": any(
                        action.route_name == "recover_tables_from_pdf_image"
                        for action in repairs
                    ),
                    "image_caption_enrichment": {
                        "count": 0,
                        "paths": [],
                    },
                    "failed_visual_task_keys": list(
                        state.get("failed_visual_task_keys") or []
                    ),
                    "post_loop_normalizations": post_loop_normalizations,
                    "visual_repair_rejections": list(
                        state.get("visual_repair_rejections") or []
                    ),
                    "parse_errors": list(state.get("parse_errors") or []),
                    "rollback_events": rollback_events,
                },
                "diagnosed_issues": list(state.get("diagnosed_issues_history") or []),
                "repair_plan": list(state.get("repair_plan_history") or []),
                "repair_outcomes": [
                    self._repair_outcome_summary(outcome)
                    for outcome in list(state.get("repair_outcomes") or [])
                ],
                "skipped_repairs": self._skipped_repair_summaries(
                    list(state.get("repair_plan_history") or [])
                ),
                "accuracy_snapshots": list(state.get("accuracy_snapshots") or []),
            },
        )
        return {"result": result}

    def _target_summary(self, target: RepairTarget) -> dict[str, object]:
        return {
            "target_kind": target.target_kind,
            "issue_type": target.issue_type,
            "route_name": target.route_name,
            "description": target.description,
            "table_label": target.table_label,
            "page_number": target.page_number,
            "source_name": target.source_name,
            "severity": target.severity,
            "confidence": target.confidence,
            "source_excerpt": target.source_excerpt,
            "candidate_excerpt": target.candidate_excerpt,
            "bbox": target.bbox,
            "expected_gain": target.expected_gain,
            "estimated_cost": target.estimated_cost,
            "risk_level": target.risk_level,
            "repairability": target.repairability,
        }

    def _build_repair_plan_step(
        self,
        *,
        strategy: str,
        route_name: str,
        targets: list[RepairTarget],
        iteration_count: int,
        score_delta: float | None,
        skip_reason: str | None = None,
    ) -> RepairPlanStep:
        gain_fallback = {"visual_table_repair": 0.08, "llm_text_repair": 0.05}.get(strategy, 0.03)
        cost_fallback = {"visual_table_repair": 1.0, "llm_text_repair": 0.5}.get(strategy, 0.0)
        expected_gain = round(
            sum(
                target.expected_gain if target.expected_gain > 0 else gain_fallback
                for target in targets
            ),
            4,
        )
        estimated_cost = round(
            sum(
                target.estimated_cost if target.estimated_cost > 0 else cost_fallback
                for target in targets
            ),
            4,
        )
        risk_level = self._plan_risk_level(targets)
        priority = self._repair_strategy_priority(strategy, iteration_count, score_delta)
        confidence = max((target.confidence for target in targets), default=0.0)
        effective_skip_reason = skip_reason
        # 비용 게이트는 재수리 라운드에만 적용한다. 첫 라운드는 PRD의
        # inspect → route → repair 강제 경로를 보장해야 하므로 스킵하지 않는다.
        if (
            effective_skip_reason is None
            and iteration_count >= 1
            and estimated_cost > 0
            and expected_gain < 0.03
        ):
            effective_skip_reason = "expected_gain_below_cost_gate"
        if effective_skip_reason is None and risk_level == "high" and confidence < 0.4:
            effective_skip_reason = "low_confidence_high_risk_repair"
        return RepairPlanStep(
            strategy=strategy,
            route_name=route_name,
            targets=tuple(targets),
            priority=priority,
            expected_gain=expected_gain,
            estimated_cost=estimated_cost,
            risk_level=risk_level,
            max_attempts=1 if strategy == "heuristic" else self._config.repair_fanout_max_tasks,
            verification_rule=self._verification_rule_for_strategy(strategy),
            skip_reason=effective_skip_reason,
        )

    def _plan_risk_level(self, targets: list[RepairTarget]) -> str:
        levels = {target.risk_level for target in targets}
        if "high" in levels:
            return "high"
        if "medium" in levels:
            return "medium"
        return "low"

    def _verification_rule_for_strategy(self, strategy: str) -> str:
        if strategy == "visual_table_repair":
            return "table_preservation_or_score_improves"
        return "score_delta_non_negative"

    def _plan_step_summary(self, step: RepairPlanStep) -> dict[str, object]:
        return {
            "strategy": step.strategy,
            "route_name": step.route_name,
            "priority": step.priority,
            "expected_gain": step.expected_gain,
            "estimated_cost": step.estimated_cost,
            "risk_level": step.risk_level,
            "max_attempts": step.max_attempts,
            "verification_rule": step.verification_rule,
            "skip_reason": step.skip_reason,
            "targets": [self._target_summary(target) for target in step.targets],
        }

    def _metrics_summary(self, metrics: EvaluationMetrics) -> dict[str, float]:
        return {
            "text_coverage": float(metrics.text_coverage),
            "normalized_similarity": float(metrics.normalized_similarity),
            "structure_retention": float(metrics.structure_retention),
            "table_preservation": float(metrics.table_preservation),
            "empty_block_penalty": float(metrics.empty_block_penalty),
            "repetition_penalty": float(metrics.repetition_penalty),
            "total_score": float(metrics.total_score),
        }

    def _build_pending_repair_outcomes(
        self,
        *,
        actions: list[RepairAction],
        metrics: EvaluationMetrics,
        repair_plan: list[RepairPlanStep],
    ) -> list[RepairOutcome]:
        if not actions:
            return []
        verification_by_route = {
            step.route_name: step.verification_rule
            for step in repair_plan
        }
        before_metrics = self._metrics_summary(metrics)
        return [
            RepairOutcome(
                action_name=action.action_name,
                issue_type=action.issue_type,
                route_name=action.route_name,
                verification_rule=verification_by_route.get(
                    action.route_name or "",
                    "score_delta_non_negative",
                ),
                before_score=metrics.total_score,
                before_metrics=before_metrics,
            )
            for action in actions
        ]

    def _verify_repair_outcomes(
        self,
        *,
        outcomes: list[RepairOutcome],
        metrics: EvaluationMetrics,
    ) -> list[RepairOutcome]:
        after_metrics = self._metrics_summary(metrics)
        for outcome in outcomes:
            if outcome.verification_passed is not None:
                continue
            outcome.after_score = metrics.total_score
            outcome.after_metrics = after_metrics
            outcome.score_delta = round(metrics.total_score - outcome.before_score, 6)
            outcome.changed_metrics = {
                key: round(after_metrics[key] - outcome.before_metrics.get(key, 0.0), 6)
                for key in after_metrics
            }
            outcome.verification_passed = self._outcome_passed(outcome)
            if not outcome.verification_passed:
                outcome.failure_reason = "repair_did_not_improve_required_metric"
        return outcomes

    def _outcome_passed(self, outcome: RepairOutcome) -> bool:
        score_delta = outcome.score_delta if outcome.score_delta is not None else 0.0
        if outcome.verification_rule == "table_preservation_or_score_improves":
            table_delta = outcome.changed_metrics.get("table_preservation", 0.0)
            return table_delta > 0 or score_delta >= 0
        return score_delta >= 0

    def _repair_outcome_summary(self, outcome: RepairOutcome) -> dict[str, object]:
        return {
            "action_name": outcome.action_name,
            "issue_type": outcome.issue_type,
            "route_name": outcome.route_name,
            "verification_rule": outcome.verification_rule,
            "before_score": outcome.before_score,
            "after_score": outcome.after_score,
            "score_delta": outcome.score_delta,
            "changed_metrics": outcome.changed_metrics,
            "verification_passed": outcome.verification_passed,
            "failure_reason": outcome.failure_reason,
        }

    def _skipped_repair_summaries(
        self,
        repair_plan_history: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        skipped: list[dict[str, object]] = []
        for entry in repair_plan_history:
            steps = entry.get("steps")
            if not isinstance(steps, list):
                continue
            for step in steps:
                if not isinstance(step, dict) or not step.get("skip_reason"):
                    continue
                skipped.append(
                    {
                        "iteration": entry.get("iteration"),
                        "route_name": step.get("route_name"),
                        "strategy": step.get("strategy"),
                        "skip_reason": step.get("skip_reason"),
                        "targets": step.get("targets"),
                    }
                )
        return skipped

    def _run_parsers(self, source: DocumentSource, parser_names: list[str]) -> list[ParseCandidate]:
        candidates: list[ParseCandidate] = []
        for name in parser_names:
            candidates.extend(self._parser_registry.get(name).parse(source, self._config))
        return candidates

    def _base_parser_name_for_source(self, source: DocumentSource) -> str:
        suffix = source.path.suffix.lower()
        # Structured adapters win over the raw-text fallback (text/csv, text/html 등).
        structured_name = STRUCTURED_SUFFIX_PARSERS.get(suffix)
        if structured_name and self._parser_registry.has(structured_name):
            return structured_name
        # 이미지 입력은 인제스천의 OCR이 extracted_text를 채우고 source-text가 소비한다.
        if is_image_source(source) and self._parser_registry.has("source-text"):
            return "source-text"
        if source.media_type.startswith("text/") and self._parser_registry.has("text-fallback"):
            return "text-fallback"
        if suffix in {".md", ".markdown", ".txt"} and self._parser_registry.has("text-fallback"):
            return "text-fallback"
        return self._config.parser_names[0]

    def _build_accuracy_snapshot(
        self,
        *,
        stage: str,
        iteration: int,
        candidate: ParseCandidate,
        metrics: EvaluationMetrics,
        repair_targets: list[object],
        repair_actions: list[RepairAction],
    ) -> dict[str, object]:
        normalized_targets: list[dict[str, object]] = []
        for raw_target in repair_targets:
            target = raw_target
            if not isinstance(target, RepairTarget):
                continue
            normalized_targets.append(
                {
                    "target_kind": target.target_kind,
                    "issue_type": target.issue_type,
                    "route_name": target.route_name,
                    "description": target.description,
                    "table_label": target.table_label,
                    "page_number": target.page_number,
                    "source_name": target.source_name,
                    "severity": target.severity,
                    "confidence": target.confidence,
                    "expected_gain": target.expected_gain,
                    "estimated_cost": target.estimated_cost,
                    "risk_level": target.risk_level,
                    "repairability": target.repairability,
                    "source_excerpt": target.source_excerpt,
                    "candidate_excerpt": target.candidate_excerpt,
                    "bbox": target.bbox,
                }
            )
        return {
            "stage": stage,
            "iteration": iteration,
            "parser_name": candidate.parser_name,
            "format_name": candidate.format_name,
            "content": candidate.content,
            "metrics": {
                "text_coverage": metrics.text_coverage,
                "normalized_similarity": metrics.normalized_similarity,
                "structure_retention": metrics.structure_retention,
                "table_preservation": metrics.table_preservation,
                "empty_block_penalty": metrics.empty_block_penalty,
                "repetition_penalty": metrics.repetition_penalty,
                "llm_judge_score": metrics.llm_judge_score,
                "total_score": metrics.total_score,
                "table_issues": list(metrics.table_issues),
                "notes": list(metrics.notes),
                "issues": [
                    {
                        "issue_type": issue.issue_type,
                        "metric_name": issue.metric_name,
                        "severity": issue.severity,
                        "confidence": issue.confidence,
                        "description": issue.description,
                        "page_number": issue.page_number,
                        "table_label": issue.table_label,
                        "repairability": issue.repairability,
                    }
                    for issue in metrics.issues
                ],
            },
            "repair_targets": normalized_targets,
            "repair_actions": [
                {
                    "action_name": action.action_name,
                    "issue_type": action.issue_type,
                    "route_name": action.route_name,
                    "description": action.description,
                }
                for action in repair_actions
            ],
        }

    def _select_base_candidate(
        self,
        source: DocumentSource,
        candidates: list[ParseCandidate],
    ) -> ParseCandidate:
        for candidate in candidates:
            if not self._candidate_verification_failures(source, candidate):
                return candidate
        if candidates:
            return candidates[0]
        raise ValueError(f"No parse candidates produced for {source.path}")

    def _externalize_source_text(self, source: DocumentSource) -> DocumentSource:
        if source.extracted_text is None:
            return source
        self._source_text_cache[source.run_id] = source.extracted_text
        return replace(source, extracted_text=None)

    def _externalize_candidate_content(self, candidate: ParseCandidate) -> ParseCandidate:
        if not self._config.langsmith_tracing or not candidate.content:
            return candidate
        cache_key = str(candidate.metadata.get("content_cache_key") or uuid4().hex)
        self._candidate_content_cache[cache_key] = candidate.content
        return replace(
            candidate,
            content="",
            revision=None,
            metadata={
                **candidate.metadata,
                "content_cache_key": cache_key,
                "content_character_count": len(
                    self._candidate_content_cache[cache_key]
                ),
            },
        )

    def _materialize_candidate_content(self, candidate: ParseCandidate) -> ParseCandidate:
        if candidate.content or not self._config.langsmith_tracing:
            return candidate
        cache_key = candidate.metadata.get("content_cache_key")
        if not isinstance(cache_key, str):
            return candidate
        cached_content = self._candidate_content_cache.get(cache_key)
        if cached_content is None:
            return candidate
        return synchronize(replace(candidate, content=cached_content))

    def _materialize_source_text(self, source: DocumentSource) -> DocumentSource:
        if source.extracted_text is not None:
            return source
        extracted_text = self._source_text_cache.get(source.run_id)
        if extracted_text is None:
            return source
        return replace(source, extracted_text=extracted_text)

    def _llm_text_repair_available(self) -> bool:
        return (
            self._config.llm_text_repair_enabled
            and isinstance(self._repairer, HeuristicRepairer)
            and getattr(self._repairer, "_text_repairer", None) is not None
        )

    def _repair_strategy_for_target(
        self,
        target: RepairTarget,
        *,
        stalled: bool = False,
        attempted_routes: set[str] | frozenset[str] = frozenset(),
    ) -> str:
        if target.route_name == "recover_tables_from_pdf_image":
            return "visual_table_repair"
        if self._llm_text_repair_available():
            if target.repairability == "llm":
                return "llm_text_repair"
            # heuristic으로 이미 시도했는데 점수가 정체된 이슈는 LLM 수리로 승격한다.
            if (
                stalled
                and target.route_name in attempted_routes
                and f"llm:{target.route_name}" not in attempted_routes
            ):
                return "llm_text_repair"
        return "heuristic"

    def _repair_strategy_priority(
        self,
        strategy: str,
        iteration_count: int,
        score_delta: float | None,
    ) -> int:
        stalled = iteration_count >= 1 and score_delta is not None and score_delta < 0.01
        if stalled:
            if strategy == "visual_table_repair":
                return 0
            if strategy == "heuristic":
                return 1
            return 2
        if strategy == "heuristic":
            return 0
        return 1

    def _should_skip_repair_target(
        self,
        target: RepairTarget,
        iteration_count: int,
        score_delta: float | None,
        attempted_routes: set[str],
    ) -> bool:
        if target.route_name == "recover_tables_from_pdf_image":
            return False
        if iteration_count < 1 or score_delta is None or score_delta >= 0.01:
            return False
        if target.route_name not in attempted_routes:
            return False
        # heuristic이 정체됐어도 LLM 승격이 남아 있으면 스킵하지 않는다.
        if self._llm_text_repair_available() and f"llm:{target.route_name}" not in attempted_routes:
            return False
        return True

    def _latest_snapshot_score_delta(self, state: WorkflowState) -> float | None:
        raw_snapshots = state.get("accuracy_snapshots") or []
        if len(raw_snapshots) < 2:
            return None
        totals: list[float] = []
        for snapshot in raw_snapshots[-2:]:
            if not isinstance(snapshot, dict):
                return None
            metrics = snapshot.get("metrics")
            if not isinstance(metrics, dict):
                return None
            total_score = metrics.get("total_score")
            if not isinstance(total_score, (int, float)):
                return None
            totals.append(float(total_score))
        if len(totals) != 2:
            return None
        return totals[1] - totals[0]

    def _visual_task_key(
        self,
        table_label: str,
        page_number: int,
        issue_types: tuple[str, ...] | list[str] | None,
    ) -> str:
        normalized_issue_types = tuple(sorted(str(issue_type) for issue_type in (issue_types or ())))
        if normalized_issue_types:
            return f"{table_label}|{page_number}|{','.join(normalized_issue_types)}"
        return f"{table_label}|{page_number}|"

    def _needs_candidate_repair(self, metrics: EvaluationMetrics, iteration_count: int) -> bool:
        if self._config.max_repair_rounds <= 0 or iteration_count >= self._config.max_repair_rounds:
            return False
        return bool(self._quality_gate_failures(metrics)) or self._has_repairable_table_issues(metrics)

    def _has_repairable_table_issues(self, metrics: EvaluationMetrics) -> bool:
        return bool(metrics.table_issues)

    def _should_plan_chunk_repairs(self, metrics: EvaluationMetrics) -> bool:
        if not isinstance(self._repairer, HeuristicRepairer):
            return True
        if not isinstance(getattr(self._repairer, "_visual_table_recoverer", None), OpenAIVisualTableRecoverer):
            return True
        return metrics.text_coverage >= self._config.min_text_coverage

    def _candidate_verification_failures(
        self,
        source: DocumentSource,
        candidate: ParseCandidate,
    ) -> list[str]:
        if not self._is_usable_candidate(candidate):
            return ["empty_content"]
        if not is_pdf_source(source):
            return []
        if self._has_meaningful_pdf_content(candidate.content):
            return []
        return ["placeholder_only_content"]

    def _validate_configured_parsers(self) -> None:
        for name in self._config.parser_names:
            self._parser_registry.get(name)

    def _artifact_paths(self, output_dir: Path, source_path: Path) -> dict[str, Path]:
        resolved_output_dir = Path(output_dir)
        artifact_stem = source_path.stem
        output_suffix = self._normalized_output_suffix()
        return {
            "parsed_output": resolved_output_dir / f"{artifact_stem}.{output_suffix}",
            "json_report": resolved_output_dir / f"{artifact_stem}.json",
        }

    def _build_langsmith_client(self) -> Client | None:
        if not self._config.langsmith_tracing:
            return None
        if not any(
            (
                self._config.langsmith_api_key,
                self._config.langsmith_endpoint,
                self._config.langsmith_workspace_id,
            )
        ):
            return None
        return Client(
            api_key=self._config.langsmith_api_key,
            api_url=self._config.langsmith_endpoint,
            workspace_id=self._config.langsmith_workspace_id,
            # LangGraph state can contain parsed text and image data URLs. Replace
            # it with an operational summary before it leaves the process.
            hide_inputs=(
                _summarize_langsmith_payload
                if self._config.langsmith_hide_inputs
                else False
            ),
            hide_outputs=(
                _summarize_langsmith_payload
                if self._config.langsmith_hide_outputs
                else False
            ),
        )

    def _langsmith_metadata(self, source: DocumentSource) -> dict[str, object]:
        ocr_metadata = source.ocr_metadata or {}
        return {
            "source_filename": source.path.name,
            "source_size_bytes": source.size_bytes,
            "source_text_character_count": len(self._source_text_cache.get(source.run_id, "")),
            "media_type": source.media_type,
            "run_id": source.run_id,
            "page_count": source.page_count,
            "ocr_enabled": self._config.ocr_enabled,
            "ocr_provider": ocr_metadata.get("provider", self._config.ocr_provider),
            "ocr_applied": ocr_metadata.get("applied", False),
            "ocr_elapsed_ms": ocr_metadata.get("elapsed_ms"),
            "ocr_page_count": ocr_metadata.get("ocr_page_count") or ocr_metadata.get("page_count"),
            "ocr_block_count": ocr_metadata.get("ocr_block_count"),
            "ocr_table_block_count": ocr_metadata.get("ocr_table_block_count"),
            "ocr_mean_confidence": ocr_metadata.get("ocr_mean_confidence"),
            "ocr_output_text_characters": ocr_metadata.get("output_text_characters"),
            "trace_payload_policy": "summary_only",
            "parser_names": list(self._config.parser_names),
            "max_repair_rounds": self._config.max_repair_rounds,
            "repair_fanout_enabled": self._config.repair_fanout_enabled,
            "judge_multimodal_grounding_enabled": self._config.judge_multimodal_grounding_enabled,
            "min_total_score": self._config.min_total_score,
            "min_text_coverage": self._config.min_text_coverage,
        }

    def _normalized_output_suffix(self) -> str:
        suffix = self._config.output_format.strip().lstrip(".")
        return suffix or "txt"

    def _finalize_artifacts(
        self,
        written_artifacts: dict[str, Path],
        expected_artifacts: dict[str, Path],
    ) -> dict[str, Path]:
        finalized = dict(written_artifacts)
        actual_output_path = written_artifacts["parsed_output"]
        expected_output_path = expected_artifacts["parsed_output"]
        if actual_output_path != expected_output_path:
            expected_output_path.parent.mkdir(parents=True, exist_ok=True)
            if expected_output_path.exists():
                expected_output_path.unlink()
            actual_output_path.replace(expected_output_path)
            finalized["parsed_output"] = expected_output_path
        finalized["json_report"] = expected_artifacts["json_report"]
        return finalized

    def _quality_gate_failures(self, metrics: EvaluationMetrics) -> list[str]:
        failed_checks: list[str] = []
        if metrics.total_score < self._config.min_total_score:
            failed_checks.append("total_score")
        if metrics.text_coverage < self._config.min_text_coverage:
            failed_checks.append("text_coverage")
        hallucination_threshold = self._config.max_hallucination_risk
        hallucination_risk = None if metrics.judge_result is None else metrics.judge_result.hallucination_risk
        if (
            hallucination_threshold is not None
            and hallucination_risk is not None
            and hallucination_risk > hallucination_threshold
        ):
            failed_checks.append("hallucination_risk")
        return failed_checks

    def _content_preview(self, content: str, limit: int = 40) -> str:
        preview = " ".join(content.split())
        if len(preview) <= limit:
            return preview
        return preview[: limit - 3] + "..."

    def _has_meaningful_pdf_content(self, content: str) -> bool:
        for line in content.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if _SUPPORT_PAGE_MARKER_RE.match(stripped):
                continue
            if _TABLE_REFERENCE_LINE_RE.match(stripped):
                continue
            if _IMAGE_OMITTED_LINE_RE.match(stripped):
                continue
            return True
        return False

    def _build_document_summary(self, source: DocumentSource, selected_content: str) -> DocumentSummary:
        summary_text = self._summary_text(self._materialize_source_text(source), selected_content)
        return DocumentSummary(
            file_name=source.path.name,
            media_type=source.media_type,
            page_count=source.page_count,
            overview=self._content_preview(summary_text, limit=240),
            stats=self._content_stats(selected_content),
        )

    def _summary_text(self, source: DocumentSource, selected_content: str) -> str:
        try:
            return load_document_source_text(source)
        except (OSError, ValueError):
            return selected_content

    def _content_stats(self, content: str) -> dict[str, int]:
        lines = content.splitlines()
        return {
            "character_count": len(content),
            "word_count": len(content.split()),
            "line_count": len(lines),
            "heading_count": sum(1 for line in lines if line.lstrip().startswith("#")),
            "table_count": (sum(1 for line in lines if "|" in line) // 2) + content.lower().count("<table"),
        }

    def _is_usable_candidate(self, candidate: ParseCandidate) -> bool:
        return bool(candidate.content.strip())

    def _promote_verified_image_tables(
        self,
        source: DocumentSource,
        result: WorkflowResult,
        visual: dict[str, object],
    ) -> None:
        """Integrate verified 2D tables from ``image_tables`` into ``best_candidate`` & ``ir_elements``
        for image inputs or PDF pages containing raster blocks without an overlapping native table.
        """
        import fitz
        from hashlib import sha256
        from parsing_agent.pdf_context import cached_pdf_context
        from parsing_agent.table_ir import tatr_table_to_ir_payload
        from parsing_agent.textutil import rows_to_markdown

        raw_tables = visual.get("tables")
        if not isinstance(raw_tables, list) or not raw_tables:
            return

        is_img = is_image_source(source)
        ctx = cached_pdf_context(source.path) if is_pdf_source(source) and source.path.exists() else None
        existing_ir = list(result.best_candidate.metadata.get("ir_elements") or [])
        existing_table_rects_by_page: dict[int, list[fitz.Rect]] = {}
        for item in existing_ir:
            if isinstance(item, dict) and item.get("kind") == "table" and isinstance(item.get("bbox"), (list, tuple)) and len(item["bbox"]) == 4:
                p_no = int(item.get("page") or 1)
                existing_table_rects_by_page.setdefault(p_no, []).append(fitz.Rect(item["bbox"]))
        if ctx is not None:
            for rtbl in ctx.get_ruled_tables(max_pages=None):
                existing_table_rects_by_page.setdefault(rtbl.page_number, []).append(fitz.Rect(rtbl.bbox))

        promoted_md_by_page: dict[int, list[str]] = {}
        promoted_ir_by_page: dict[int, list[dict[str, object]]] = {}
        promoted_ir: list[dict[str, object]] = []

        for reg_idx, t_dict in enumerate(raw_tables, start=1):
            if not isinstance(t_dict, dict):
                continue
            page_no = int(t_dict.get("page") or 1)
            if not is_img:
                if ctx is None or not (1 <= page_no <= ctx.page_count):
                    continue
                prof = ctx.page_profiles[page_no - 1]
                if prof.image_block_count < 1 and prof.image_area_ratio < 0.05:
                    continue
            ir_payload = tatr_table_to_ir_payload(t_dict, page_number=page_no, region_index=reg_idx)
            if ir_payload is None:
                continue
            all_rows = [ir_payload["headers"], *ir_payload["rows"]] if ir_payload["headers"] else ir_payload["rows"]
            non_empty = sum(1 for r in all_rows for c in r if str(c).strip())
            if non_empty < 2:
                continue
            tbbox = ir_payload.get("bbox")
            if not is_img and isinstance(tbbox, list) and len(tbbox) == 4:
                cand_rect = fitz.Rect(tbbox)
                if any(
                    (cand_rect & ex_r).get_area() / max(min(cand_rect.get_area(), ex_r.get_area()), 1.0) >= 0.5
                    for ex_r in existing_table_rects_by_page.get(page_no, ())
                ):
                    continue
            md_table = rows_to_markdown(all_rows)
            if not md_table:
                continue
            ir_payload["text"] = md_table
            promoted_md_by_page.setdefault(page_no, []).append(md_table)
            promoted_ir_by_page.setdefault(page_no, []).append(ir_payload)
            promoted_ir.append(ir_payload)

        if not promoted_ir:
            return

        is_ocr_text_candidate = result.best_candidate.parser_name == "source-text"
        content = result.best_candidate.content
        if "<!-- page " in content:
            page_split_re = re.compile(r"(<!--\s*page\s+(\d+)\s*-->)")
            parts = page_split_re.split(content)
            rebuilt = [parts[0]]
            idx = 1
            while idx + 2 < len(parts):
                marker, p_str, body = parts[idx], parts[idx + 1], parts[idx + 2]
                p_num = int(p_str)
                extra_tables = promoted_md_by_page.get(p_num)
                if extra_tables:
                    if is_ocr_text_candidate:
                        replaced_body = self._replace_flat_ocr_table_lines(
                            body, extra_tables, promoted_ir_by_page.get(p_num, [])
                        )
                        rebuilt.append(f"{marker}\n\n{replaced_body.strip()}\n\n")
                    else:
                        rebuilt.append(f"{marker}{body.rstrip()}\n\n" + "\n\n".join(extra_tables) + "\n\n")
                else:
                    rebuilt.append(f"{marker}{body}")
                idx += 3
            new_content = "".join(rebuilt).strip() + ("\n" if content.endswith("\n") else "")
        else:
            all_md = [md for p_no in sorted(promoted_md_by_page) for md in promoted_md_by_page[p_no]]
            if is_ocr_text_candidate:
                new_content = self._replace_flat_ocr_table_lines(
                    content, all_md, promoted_ir
                ).strip() + ("\n" if content.endswith("\n") else "")
            else:
                new_content = (content.rstrip() + "\n\n" + "\n\n".join(all_md)).strip() + ("\n" if content.endswith("\n") else "")

        updated_ir = [*existing_ir, *promoted_ir]
        new_meta = {
            **result.best_candidate.metadata,
            "ir_elements": updated_ir,
            "ir_content_sha256": sha256(new_content.encode()).hexdigest(),
            "promoted_image_tables_count": len(promoted_ir),
        }
        result.best_candidate = synchronize(
            replace(result.best_candidate, content=new_content, metadata=new_meta)
        )
        result.best_candidate = replace(
            result.best_candidate,
            metadata={
                **result.best_candidate.metadata,
                "ir_elements": updated_ir,
                "ir_content_sha256": result.best_candidate.revision.digest,
            },
        )
        result.report["image_tables"]["promoted_to_mainline"] = len(promoted_ir)

        # Re-evaluate metrics, verification checks, and Jev decision on the promoted 2D candidate
        try:
            new_metrics = self._evaluator.evaluate(source, result.best_candidate)
            gate_failures = self._quality_gate_failures(new_metrics)
            hitl_decision = evaluate_verification_and_hitl_decision(
                source,
                result.best_candidate,
                new_metrics,
                self._config,
                quality_gate_failures=gate_failures,
            )
            if getattr(self._config, "jev_enabled", True):
                from parsing_agent.jev_router import JevDecisionAdapter, apply_jev_rescue_to_hitl

                jev_verdict = JevDecisionAdapter(self._config).evaluate(
                    source,
                    result.best_candidate,
                    new_metrics,
                    hitl_decision,
                )
                if not hitl_decision.auto_processable and jev_verdict.action == "auto_accept":
                    hitl_decision = apply_jev_rescue_to_hitl(hitl_decision, jev_verdict)
                result.report["jev_decision"] = jev_verdict.to_dict()
            result.metrics = new_metrics
            result.document_summary = self._build_document_summary(
                source, result.best_candidate.revision.render()
            )
            result.report["revision"] = result.best_candidate.revision.report()
            result.report["quality_gate"] = {
                "passed": not gate_failures,
                "selected_candidate_passed": not gate_failures,
                "selected_candidate_failed_checks": gate_failures,
            }
            result.report["verification"] = hitl_decision.to_verification_dict()
            result.report["human_review_decision"] = hitl_decision.to_decision_dict()
        except Exception:  # noqa: BLE001 - keep initial verification if re-eval fails
            pass

    @staticmethod
    def _replace_flat_ocr_table_lines(
        body: str,
        md_tables: list[str],
        ir_tables: list[dict[str, object]],
    ) -> str:
        """Replace flat OCR lines covered by promoted 2D ``ir_tables`` in-place without duplicating prose."""
        if not body.strip():
            return "\n\n".join(md_tables)
        caption_re = re.compile(
            r"^\s*(?:"
            r"(?:table|figure|fig\.?|<\s*표|\uD45C|<\s*그림|\uADF8\uB9BC)\s*[A-Za-z]?-?\d+"
            r"|\[(?:numbers|units|in\s+thousands|in\s+millions)[^\]]*\]"
            r"|\(\s*(?:단위|unit)[^)]*\)"
            r")",
            re.IGNORECASE,
        )
        token_re = re.compile(r"[0-9A-Za-z\uac00-\ud7a3]+")
        ocr_confusable_map = str.maketrans({"i": "1", "l": "1", "o": "0"})

        def _ocr_norm(text: str) -> str:
            return re.sub(r"[^0-9a-z\uac00-\ud7a3]+", "", text.lower()).translate(
                ocr_confusable_map
            )

        current_lines = body.splitlines()
        for md_tbl, ir_tbl in zip(md_tables, ir_tables):
            tbl_tokens: set[str] = set()
            header_compact_norm = "".join(
                _ocr_norm(str(h)) for h in (ir_tbl.get("headers") or [])
            )
            for row in [ir_tbl.get("headers") or [], *(ir_tbl.get("rows") or [])]:
                if not isinstance(row, (list, tuple)):
                    continue
                for cell in row:
                    for tok in token_re.findall(str(cell).lower()):
                        if len(tok) >= 2 or tok.isdigit():
                            tbl_tokens.add(tok)
            if not tbl_tokens:
                current_lines.extend(["", md_tbl])
                continue

            line_hits: list[bool] = []
            for ln in current_lines:
                stripped = ln.strip()
                if not stripped or stripped.startswith(("#", "|", "![")) or caption_re.match(stripped):
                    line_hits.append(False)
                    continue
                toks = [t for t in token_re.findall(stripped.lower()) if len(t) >= 2 or t.isdigit()]
                if not toks:
                    line_hits.append(False)
                    continue
                overlap = sum(1 for t in toks if t in tbl_tokens) / len(toks)
                line_hits.append(overlap >= 0.55)

            # Bridge single blank/noisy lines sandwiched between two table-hit lines
            bridged = list(line_hits)
            for idx in range(1, len(bridged) - 1):
                if not bridged[idx] and bridged[idx - 1] and bridged[idx + 1]:
                    stripped = current_lines[idx].strip()
                    if not stripped or (not stripped.startswith("#") and not caption_re.match(stripped) and len(stripped) <= 48):
                        bridged[idx] = True

            # Find longest contiguous span of bridged table lines
            best_span: tuple[int, int] | None = None
            idx = 0
            while idx < len(bridged):
                if not bridged[idx]:
                    idx += 1
                    continue
                end = idx
                real_hits = 0
                while end < len(bridged) and bridged[end]:
                    if line_hits[end]:
                        real_hits += 1
                    end += 1
                if real_hits >= 2 and (best_span is None or (end - idx) > (best_span[1] - best_span[0])):
                    best_span = (idx, end)
                idx = end

            if best_span is not None:
                s0, s1 = best_span
                absorbed = 0
                while s0 > 0 and absorbed < 2 and header_compact_norm:
                    prev = current_lines[s0 - 1].strip()
                    if (
                        not prev
                        or prev.startswith(("#", "|", "!["))
                        or caption_re.match(prev)
                    ):
                        break
                    prev_toks = [
                        t
                        for t in token_re.findall(prev.lower())
                        if len(t) >= 2 or t.isdigit()
                    ]
                    if not prev_toks or len(prev_toks) > 20:
                        break
                    fuzzy_hits = sum(
                        1
                        for t in prev_toks
                        if (tn := _ocr_norm(t))
                        and len(tn) >= 2
                        and tn in header_compact_norm
                    )
                    if fuzzy_hits / len(prev_toks) >= 0.55:
                        s0 -= 1
                        absorbed += 1
                    else:
                        break
                replacement = ["", *md_tbl.splitlines(), ""]
                current_lines = [*current_lines[:s0], *replacement, *current_lines[s1:]]
            else:
                current_lines.extend(["", *md_tbl.splitlines(), ""])

        joined = "\n".join(current_lines)
        return re.sub(r"\n{3,}", "\n\n", joined).strip()
