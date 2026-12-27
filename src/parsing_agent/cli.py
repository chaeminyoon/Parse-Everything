from __future__ import annotations

import argparse
from pathlib import Path
import sys

from dotenv import find_dotenv, load_dotenv

from parsing_agent.config import WorkflowConfig
from parsing_agent.contact_structure import load_policy
from parsing_agent.filetype import is_image
from parsing_agent.ingestion import detect_media_type
from parsing_agent.workflow import WorkflowRunner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the parsing agent workflow.")
    parser.add_argument(
        "--contact-policy", type=Path, help="Optional Korean contact-table model JSON"
    )
    parser.add_argument(
        "--fixed-parser", action="store_true", help="Disable profile-based PDF routing"
    )
    parser.add_argument(
        "--vision-page-retry",
        action="store_true",
        help="Send only flagged PDF pages to the configured vision provider for a second pass.",
    )
    parser.add_argument("input_path", nargs="+", help="Path(s) to source document(s).")
    parser.add_argument(
        "--output-dir",
        default="outputs",
        help="Directory for workflow artifacts.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of concurrent workers when processing multiple documents.",
    )
    parser.add_argument(
        "--parser",
        action="append",
        dest="parsers",
        help="Parser adapter name to run. Repeat to run multiple parsers.",
    )
    parser.add_argument(
        "--judge-model",
        help="Optional LLM judge model name. Requires OPENAI_API_KEY or a compatible API key in the environment.",
    )
    parser.add_argument(
        "--judge-base-url",
        help="Optional OpenAI-compatible base URL for the LLM judge.",
    )
    parser.add_argument(
        "--judge-weight",
        type=float,
        default=WorkflowConfig().judge_weight,
        help="Blend weight for the LLM judge score between 0 and 1.",
    )
    parser.add_argument(
        "--min-total-score",
        type=float,
        default=WorkflowConfig().min_total_score,
        help="Minimum total score required to pass the quality gate.",
    )
    parser.add_argument(
        "--min-text-coverage",
        type=float,
        default=WorkflowConfig().min_text_coverage,
        help="Minimum text coverage required to pass the quality gate.",
    )
    parser.add_argument(
        "--max-hallucination-risk",
        type=float,
        default=WorkflowConfig().max_hallucination_risk,
        help="Optional maximum hallucination risk allowed when judge data is available.",
    )
    parser.add_argument(
        "--max-repair-rounds",
        type=int,
        default=WorkflowConfig().max_repair_rounds,
        help="Maximum number of repair and re-evaluation rounds per candidate.",
    )
    parser.add_argument(
        "--ocr",
        action="store_true",
        help="Enable OCR for images and selected PDF pages, regions and image-backed empty cells.",
    )
    parser.add_argument(
        "--region-vision",
        action="store_true",
        help="Retry uncertain OCR crops using the explicitly configured VLM base URL",
    )
    parser.add_argument(
        "--learned-layout-dir", help="Directory containing hash-bound layout files"
    )
    parser.add_argument(
        "--scan-recognizer",
        help="Local model root for PP-OCR retries with English Tesseract",
    )
    parser.add_argument("--scan-gate", help="Optional JSON word-selection weights")
    parser.add_argument(
        "--recover-tables",
        action="store_true",
        help="Retry sparse English image detections",
    )
    parser.add_argument(
        "--image-table-models",
        help="Local Table Transformer + PP-OCRv5 model directory for 2D raster/scan table recovery.",
    )
    parser.add_argument(
        "--image-table-ocr-lang",
        help="Optional OCR language override for image_tables (defaults to --ocr-languages).",
    )
    parser.add_argument(
        "--image-table-ocr-backend",
        choices=["default", "caspian", "vlm"],
        help="Optional cell OCR backend for image_tables (default: default; opt-in: caspian, vlm).",
    )
    parser.add_argument(
        "--region-ocr",
        action="store_true",
        help="Use local Tesseract for uncovered PDF image regions in fast-pdf.",
    )
    parser.add_argument(
        "--no-ocr",
        action="store_true",
        help="Disable OCR even when image inputs are passed.",
    )
    parser.add_argument(
        "--ocr-provider",
        choices=["auto", "apple-vision", "tesseract", "surya", "caspian", "vlm"],
        help="OCR backend to use (default: auto).",
    )
    parser.add_argument(
        "--ocr-languages",
        help="OCR language pack string for Tesseract (e.g., kor+eng, eng).",
    )
    parser.add_argument(
        "--ocr-vlm-base-url",
        help="Optional local OpenAI-compatible VLM server URL (e.g., http://localhost:8000/v1 for MLX-VLM / vLLM / Ollama).",
    )
    parser.add_argument(
        "--ocr-vlm-model",
        help="Optional VLM model name for --ocr-vlm-base-url (e.g., qwen3-vl:8b-instruct, glm-ocr).",
    )
    parser.add_argument(
        "--cache",
        action="store_true",
        help="Enable SHA-256 content-hash result caching for instant re-runs on repeated documents.",
    )
    parser.add_argument(
        "--langsmith-project",
        help="Optional LangSmith project name for this run.",
    )
    parser.add_argument(
        "--langsmith-tracing",
        action="store_true",
        help="Force-enable LangSmith tracing for this run.",
    )
    return parser


def _load_project_dotenv() -> None:
    dotenv_path = find_dotenv(usecwd=True)
    if dotenv_path:
        load_dotenv(dotenv_path=dotenv_path)


def _resolve_output_dir(input_path: Path, output_dir: Path) -> Path:
    for ancestor in input_path.parents:
        if ancestor.name.lower() != "data":
            continue
        relative_parent = input_path.parent.relative_to(ancestor)
        if not relative_parent.parts:
            return output_dir / input_path.stem
        return output_dir.joinpath(*relative_parent.parts, input_path.stem)
    return output_dir


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    _load_project_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        policy = load_policy(args.contact_policy) if args.contact_policy else {}
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(f"Invalid contact policy {exc}")
    input_paths = [Path(p) for p in args.input_path]
    base_config = WorkflowConfig()
    has_image_input = any(is_image(detect_media_type(p), p) for p in input_paths)
    ocr_enabled = (
        False
        if args.no_ocr
        else (args.ocr or base_config.ocr_enabled or has_image_input)
    )
    config = WorkflowConfig(
        learned_layout_dir=args.learned_layout_dir,
        scan_recognizer=args.scan_recognizer,
        scan_gate=args.scan_gate,
        recover_tables=args.recover_tables,
        image_table_models=args.image_table_models or base_config.image_table_models,
        image_table_ocr_lang=args.image_table_ocr_lang or base_config.image_table_ocr_lang,
        image_table_ocr_backend=args.image_table_ocr_backend or base_config.image_table_ocr_backend,
        region_ocr=(args.region_ocr or args.region_vision) and not args.no_ocr,
        region_vision=args.region_vision and not args.no_ocr,
        vision_page_retry=args.vision_page_retry and not args.no_ocr,
        dynamic_routing=not args.fixed_parser and not args.parsers,
        contact_policy=policy,
        parser_names=args.parsers or base_config.parser_names,
        ocr_enabled=ocr_enabled,
        ocr_provider=args.ocr_provider or base_config.ocr_provider,
        ocr_languages=args.ocr_languages or base_config.ocr_languages,
        ocr_vlm_base_url=args.ocr_vlm_base_url or base_config.ocr_vlm_base_url,
        ocr_vlm_model=args.ocr_vlm_model or base_config.ocr_vlm_model,
        result_cache_enabled=args.cache or base_config.result_cache_enabled,
        judge_model=args.judge_model
        if args.judge_model is not None
        else base_config.judge_model,
        judge_base_url=args.judge_base_url or base_config.judge_base_url,
        judge_weight=args.judge_weight,
        min_total_score=args.min_total_score,
        min_text_coverage=args.min_text_coverage,
        max_hallucination_risk=args.max_hallucination_risk,
        max_repair_rounds=args.max_repair_rounds,
        langsmith_project=args.langsmith_project or base_config.langsmith_project,
        langsmith_tracing=args.langsmith_tracing or base_config.langsmith_tracing,
    )
    runner = WorkflowRunner(config=config)
    if len(input_paths) == 1:
        resolved_output_dir = _resolve_output_dir(input_paths[0], Path(args.output_dir))
        runs = [runner.run(input_paths[0], output_dir=resolved_output_dir)]
    else:
        runs = runner.run_batch(input_paths, output_dir=Path(args.output_dir), max_workers=max(1, args.workers))

    for result, artifacts in runs:
        print(f"Best score: {result.metrics.total_score:.3f}")
        hitl = result.report.get("human_review_decision") or {}
        if hitl:
            reasons_text = f" reasons={','.join(hitl['review_reasons'])}" if hitl.get("review_reasons") else ""
            print(
                f"Decision: {hitl.get('decision', 'unknown')} "
                f"(confidence={hitl.get('confidence', 0.0):.3f}, priority={hitl.get('review_priority', 'none')}{reasons_text})"
            )
        for issue in result.report.get("verification", {}).get("invariants", {}).get("numeric_conflicts", [])[:5]:
            print(f"Page {issue.get('page', '?')} | {issue['row']} / {issue['column']} | "
                  f"reference={issue['expected']} output={issue['actual']}")
        if result.document_summary is not None:
            stats = result.document_summary.stats
            print(f"Document: {result.document_summary.file_name}")
            print(
                "Stats: "
                f"{stats.get('character_count', 0)} chars, "
                f"{stats.get('word_count', 0)} words, "
                f"{stats.get('line_count', 0)} lines"
            )
        if config.langsmith_tracing:
            project_name = config.langsmith_project or "default"
            print(f"LangSmith: enabled (project={project_name})")
        print(f"Output: {artifacts['parsed_output']}")
        print(f"Report: {artifacts['json_report']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
