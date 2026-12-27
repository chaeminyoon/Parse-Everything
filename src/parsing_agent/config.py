from __future__ import annotations

from dataclasses import dataclass, field
import os


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(slots=True)
class WorkflowWeights:
    text_coverage: float = 0.35
    normalized_similarity: float = 0.35
    structure_retention: float = 0.15
    table_preservation: float = 0.15


@dataclass(slots=True)
class WorkflowConfig:
    parser_names: list[str] = field(
        default_factory=lambda: ["fast-pdf", "opendataloader-pdf", "layout-first-pdf", "text-fallback"]
    )
    ocr_enabled: bool = field(default_factory=lambda: _env_flag("PARSING_AGENT_OCR_ENABLED", False))
    ocr_provider: str = field(default_factory=lambda: os.getenv("PARSING_AGENT_OCR_PROVIDER", "auto"))
    ocr_min_text_characters: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_OCR_MIN_TEXT_CHARACTERS", "50"))
    )
    ocr_timeout_seconds: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_OCR_TIMEOUT_SECONDS", "900"))
    )
    ocr_fail_open: bool = field(default_factory=lambda: _env_flag("PARSING_AGENT_OCR_FAIL_OPEN", True))
    ocr_command: str = field(default_factory=lambda: os.getenv("PARSING_AGENT_OCR_COMMAND", "surya_ocr"))
    ocr_tesseract_command: str = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_OCR_TESSERACT_COMMAND", "tesseract")
    )
    ocr_languages: str = field(default_factory=lambda: os.getenv("PARSING_AGENT_OCR_LANGUAGES", "kor+eng"))
    ocr_auto_rotate: bool = field(default_factory=lambda: _env_flag("PARSING_AGENT_OCR_AUTO_ROTATE", True))
    ocr_min_confidence: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_OCR_MIN_CONFIDENCE", "0.80"))
    )
    ocr_max_low_conf_word_ratio: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_OCR_MAX_LOW_CONF_WORD_RATIO", "0.25"))
    )
    ocr_vlm_escalation_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_OCR_VLM_ESCALATION_ENABLED", True)
    )
    ocr_vlm_model: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_OCR_VLM_MODEL")
        or os.getenv("PARSING_AGENT_JUDGE_MODEL", "gpt-4.1-mini")
    )
    ocr_vlm_base_url: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_OCR_VLM_BASE_URL")
    )
    ocr_vlm_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_OCR_VLM_TIMEOUT_SECONDS", "60"))
    )
    caspian_precision: str = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_CASPIAN_PRECISION", "balanced")
    )
    caspian_threads: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_CASPIAN_THREADS", "4"))
    )
    result_cache_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_RESULT_CACHE_ENABLED", False)
    )
    result_cache_dir: str = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_RESULT_CACHE_DIR", ".parsing_agent_cache")
    )
    max_repair_rounds: int = 3
    output_format: str = "md"
    weights: WorkflowWeights = field(default_factory=WorkflowWeights)
    judge_weight: float = 0.25
    table_repair_gain_weight: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_TABLE_REPAIR_GAIN_WEIGHT", "0.15"))
    )
    min_total_score: float = 0.7
    min_text_coverage: float = 0.7
    max_hallucination_risk: float | None = None
    judge_prompt_tuning_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_JUDGE_PROMPT_TUNING_ENABLED", True)
    )
    judge_prompt_version: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_JUDGE_PROMPT_VERSION")
    )
    judge_system_prompt: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_JUDGE_SYSTEM_PROMPT")
    )
    judge_feedback_log_path: str = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_JUDGE_FEEDBACK_LOG_PATH", "judge_feedback.jsonl")
    )
    judge_feedback_log_max_records: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_JUDGE_FEEDBACK_LOG_MAX_RECORDS", "50"))
    )
    judge_multimodal_grounding_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_JUDGE_MULTIMODAL_GROUNDING_ENABLED", True)
    )
    judge_grounding_max_pages: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_JUDGE_GROUNDING_MAX_PAGES", "2"))
    )
    judge_model: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_JUDGE_MODEL", "gpt-4.1-mini")
    )
    judge_base_url: str = field(default_factory=lambda: os.getenv("PARSING_AGENT_JUDGE_BASE_URL", "https://api.openai.com/v1"))
    judge_api_key: str | None = field(default_factory=lambda: os.getenv("OPENAI_API_KEY"))
    judge_timeout_seconds: float = 60.0
    judge_max_retries: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_JUDGE_MAX_RETRIES", "2"))
    )
    judge_fail_open: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_JUDGE_FAIL_OPEN", True)
    )
    judge_max_source_characters: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_JUDGE_MAX_SOURCE_CHARACTERS", "20000"))
    )
    judge_max_candidate_characters: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_JUDGE_MAX_CANDIDATE_CHARACTERS", "20000"))
    )
    judge_evidence_segments: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_JUDGE_EVIDENCE_SEGMENTS", "6"))
    )
    judge_table_evidence_limit: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_JUDGE_TABLE_EVIDENCE_LIMIT", "5"))
    )
    post_loop_normalization_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_POST_LOOP_NORMALIZATION_ENABLED", True)
    )
    # 구조화 포맷(docx/pptx/csv/html/json/yaml)을 마크다운 형태가 아니라
    # 장식 제거 후 콘텐츠로 평가한다. 끄면 기존 형태 비교로 돌아간다.
    structured_content_evaluation_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_STRUCTURED_CONTENT_EVALUATION_ENABLED", True)
    )
    # 이미지 면적 비율이 이 값 이상이면 coverage를 저신뢰로 고지한다.
    # (벡터 다이어그램은 괘선 표와 기하로 구분되지 않아 이 신호에서 제외 — 골든 실측)
    image_content_flag_ratio: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_IMAGE_CONTENT_FLAG_RATIO", "0.2"))
    )
    # PDF 북마크(TOC) 제목 보존율을 구조 점수의 하한으로 쓴다.
    toc_structure_metric_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_TOC_STRUCTURE_METRIC_ENABLED", True)
    )
    # PDF 유사도를 마크다운 장식 제거 후 비교한다 — 표가 좋아질수록 문자열
    # 유사도가 나빠지는 역설(실측: 표 셀 0.44→0.85 개선에 sim 0.76→0.46 추락) 방지.
    pdf_content_similarity_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_PDF_CONTENT_SIMILARITY_ENABLED", True)
    )
    # 라벨 없는 PDF에서 표 보존율을 TEDS-lite(괘선 그리드 셀 유사도)로 대체한다.
    teds_table_fallback_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_TEDS_TABLE_FALLBACK_ENABLED", True)
    )
    table_cell_metric_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_TABLE_CELL_METRIC_ENABLED", True)
    )
    table_cell_metric_max_pages: int | None = field(
        default_factory=lambda: (
            int(os.getenv("PARSING_AGENT_TABLE_CELL_METRIC_MAX_PAGES", "0")) or None
        )
    )
    visual_table_recovery_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_VISUAL_TABLE_RECOVERY_ENABLED", True)
    )
    visual_table_recovery_model: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_VISUAL_TABLE_RECOVERY_MODEL")
        or "gpt-5-mini"
    )
    visual_table_recovery_timeout_seconds: float = 90.0
    visual_table_recovery_max_tables: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_VISUAL_TABLE_RECOVERY_MAX_TABLES", "1"))
    )
    llm_text_repair_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_LLM_TEXT_REPAIR_ENABLED", True)
    )
    llm_text_repair_model: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_LLM_TEXT_REPAIR_MODEL")
        or os.getenv("PARSING_AGENT_JUDGE_MODEL", "gpt-4.1-mini")
    )
    llm_text_repair_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_LLM_TEXT_REPAIR_TIMEOUT_SECONDS", "60"))
    )
    llm_text_repair_max_targets: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_LLM_TEXT_REPAIR_MAX_TARGETS", "3"))
    )
    llm_text_repair_min_confidence: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_LLM_TEXT_REPAIR_MIN_CONFIDENCE", "0.6"))
    )
    llm_text_repair_window_lines: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_LLM_TEXT_REPAIR_WINDOW_LINES", "60"))
    )
    repair_fanout_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_REPAIR_FANOUT_ENABLED", True)
    )
    repair_fanout_max_tasks: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_REPAIR_FANOUT_MAX_TASKS", "4"))
    )
    visual_table_detection_provider: str = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_VISUAL_TABLE_DETECTION_PROVIDER", "pymupdf")
    )
    visual_table_crop_padding: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_VISUAL_TABLE_CROP_PADDING", "8"))
    )
    layout_first_skip_top_margin: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_LAYOUT_FIRST_SKIP_TOP_MARGIN", "0"))
    )
    layout_first_skip_bottom_margin: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_LAYOUT_FIRST_SKIP_BOTTOM_MARGIN", "0"))
    )
    layout_first_table_format: str = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_LAYOUT_FIRST_TABLE_FORMAT", "markdown")
    )
    layout_first_merge_multipage_tables: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_LAYOUT_FIRST_MERGE_MULTIPAGE_TABLES", True)
    )
    layout_first_image_captioning_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_LAYOUT_FIRST_IMAGE_CAPTIONING_ENABLED", bool(os.getenv("OPENAI_API_KEY")))
    )
    layout_first_image_caption_model: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_LAYOUT_FIRST_IMAGE_CAPTION_MODEL")
        or os.getenv("PARSING_AGENT_JUDGE_MODEL", "gpt-4.1-mini")
    )
    layout_first_image_caption_max_blocks: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_LAYOUT_FIRST_IMAGE_CAPTION_MAX_BLOCKS", "3"))
    )
    layout_first_image_caption_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_LAYOUT_FIRST_IMAGE_CAPTION_TIMEOUT_SECONDS", "60"))
    )
    layout_first_image_crop_padding: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_LAYOUT_FIRST_IMAGE_CROP_PADDING", "4"))
    )
    post_selection_image_captioning_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_POST_SELECTION_IMAGE_CAPTIONING_ENABLED", True)
    )
    post_selection_image_caption_model: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_POST_SELECTION_IMAGE_CAPTION_MODEL")
        or os.getenv("PARSING_AGENT_JUDGE_MODEL", "gpt-4.1-mini")
    )
    post_selection_image_caption_max_images: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_POST_SELECTION_IMAGE_CAPTION_MAX_IMAGES", "3"))
    )
    post_selection_image_caption_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_POST_SELECTION_IMAGE_CAPTION_TIMEOUT_SECONDS", "60"))
    )
    langsmith_tracing: bool = field(default_factory=lambda: _env_flag("LANGSMITH_TRACING"))
    langsmith_project: str | None = field(default_factory=lambda: os.getenv("LANGSMITH_PROJECT"))
    langsmith_api_key: str | None = field(default_factory=lambda: os.getenv("LANGSMITH_API_KEY"))
    langsmith_endpoint: str | None = field(default_factory=lambda: os.getenv("LANGSMITH_ENDPOINT"))
    langsmith_workspace_id: str | None = field(default_factory=lambda: os.getenv("LANGSMITH_WORKSPACE_ID"))
    langsmith_hide_inputs: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_LANGSMITH_HIDE_INPUTS", True)
    )
    langsmith_hide_outputs: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_LANGSMITH_HIDE_OUTPUTS", True)
    )
    image_table_models: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_IMAGE_TABLE_MODELS") or None
    )
    image_table_max_pages: int = 5
    image_table_max_tables: int = 10
    image_table_ocr_lang: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_IMAGE_TABLE_OCR_LANG") or None
    )
    image_table_ocr_backend: str = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_IMAGE_TABLE_OCR_BACKEND", "default")
    )
    image_table_inline_recovery: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_IMAGE_TABLE_INLINE_RECOVERY", True)
    )
    domain_table_plugins_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_DOMAIN_TABLE_PLUGINS_ENABLED", True)
    )
    emit_document_ir: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_EMIT_DOCUMENT_IR", True)
    )
    extract_figures_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_EXTRACT_FIGURES_ENABLED", True)
    )
    extract_figures_max_count: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_EXTRACT_FIGURES_MAX_COUNT", "24"))
    )
    page_reparse_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_PAGE_REPARSE_ENABLED", True)
    )
    page_reparse_max_pages: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_PAGE_REPARSE_MAX_PAGES", "4"))
    )
    dynamic_routing: bool = True
    contact_policy: dict = field(default_factory=dict)
    routing_evidence: dict[str, dict[str, list[int]]] = field(default_factory=dict)
    routing_examples: dict = field(default_factory=dict)
    period_model: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_PERIOD_MODEL", False)
    )
    panel_row_tolerance: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_PANEL_TOLERANCE", "7"))
    )
    vision_page_retry: bool = False
    learned_layout_dir: str | None = None
    scan_recognizer: str | None = None
    scan_gate: str | None = None
    recover_tables: bool = False
    region_vision: bool = False
    region_ocr: bool = False
    region_ocr_limit: int = 8
    scan_preprocess_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_SCAN_PREPROCESS_ENABLED", True)
    )
    jev_enabled: bool = field(
        default_factory=lambda: _env_flag("PARSING_AGENT_JEV_ENABLED", True)
    )
    jev_provider: str = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_JEV_PROVIDER", "calibrated-local")
    )
    jev_base_url: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_JEV_BASE_URL") or None
    )
    jev_api_key: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_JEV_API_KEY") or None
    )
    jev_model: str = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_JEV_MODEL", "MiniCPM-OCR-Jev")
    )
    jev_accept_threshold: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_JEV_ACCEPT_THRESHOLD", "0.88"))
    )
    jev_repair_threshold: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_JEV_REPAIR_THRESHOLD", "0.55"))
    )
    jev_weights_path: str | None = field(
        default_factory=lambda: os.getenv("PARSING_AGENT_JEV_WEIGHTS_PATH") or None
    )
    jev_max_crops: int = field(
        default_factory=lambda: int(os.getenv("PARSING_AGENT_JEV_MAX_CROPS", "4"))
    )
    jev_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("PARSING_AGENT_JEV_TIMEOUT_SECONDS", "6.0"))
    )
