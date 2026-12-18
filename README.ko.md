<p align="center">
  <a href="README.md">English</a> | <a href="README.ko.md">한국어</a>
</p>

<h1 align="center">Parse Everything</h1>

<p align="center">파싱 결과를 스스로 채점하고, 고칠 가치가 있는 것만 수리하며, 점수가 떨어지면 롤백하는 문서 파싱 워크플로우</p>

<p align="center">
  <a href="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml"><img src="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue.svg" alt="Python 3.11+">
</p>

기존 단일 파서(opendataloader, PyMuPDF 계열)에 한국 환경영향평가 보고서(50~200페이지)를 입력하면 다중 페이지 표, 병합 셀, 장절 헤딩이 자주 깨집니다. Parse Everything은 파서를 갈아끼우는 대신 파싱 결과를 평가하고, 이슈 유형에 따라 수리 전략을 라우팅하며, 점수가 하락하면 이전 최고 후보로 자동 롤백하는 LangGraph 상태 머신입니다.

## 핵심 기능

- **초고속 단일 패스 네이티브 PDF 엔진 (`fast-pdf`)**: PyMuPDF 1회 패스([pdf_context.py](src/parsing_agent/pdf_context.py), [fast_vector_tables.py](src/parsing_agent/fast_vector_tables.py))로 텍스트·선분을 추출하며 BFS 병합 셀(`rowspan`/`colspan`) 평탄화, 다단 읽기 순서 복원, 머리글·바닥글 제거, 페이지 경계 표 병합을 수행합니다(기존 대비 **21~35배 속도 향상**).
- **정확성·일관성 검증 및 HITL 자동 처리 게이트**: 13개 결정적 검증([verification.py](src/parsing_agent/verification.py), [invariants.py](src/parsing_agent/invariants.py))—수치 보존율, 표 헤더-숫자 바인딩, 읽기 순서 LIS, TEDS-lite 셀 근거, 래스터 맹점 가드, OCR 신뢰도 가드, **도메인 불변식(표 합계 산술 검산 · 처방전 용량/단위 이상 탐지)**—을 통해 `auto_accept` vs `human_review`(우선순위·사유 포함)를 자동 판정합니다.
- **다중 백엔드 OCR 및 2단계 VLM 에스컬레이션**: `auto` 체인으로 macOS Apple Vision(`ocrmac`) → Tesseract(병렬 0/90/180/270° 자동 회전 + TSV 단어 신뢰도) → Surya → VLM(OpenAI 또는 `--ocr-vlm-base-url` 로컬 MLX-VLM / vLLM / Ollama)을 지원합니다.
- **반복 품질 루프 및 결함 페이지 타겟 재파싱**: `parse -> evaluate -> inspect -> route -> repair` 루프와 점수·일관성 하락 시 자동 롤백, 그리고 문제 페이지만 선별해 재파싱하는 2단계 복구([page_reparse.py](src/parsing_agent/page_reparse.py))를 제공합니다.
- **구조화 Document IR · 그림 크롭 · 콘텐츠 해시 캐시**: `(page, bbox, parent_heading_id)` 좌표 근거와 표 `header_numeric_pairs`가 담긴 `<문서>.ir.json`([document_ir.py](src/parsing_agent/document_ir.py)), PDF 그림/차트 자동 크롭(`figures/`, [figures.py](src/parsing_agent/figures.py)), `--workers` 멀티파일 병렬 처리, SHA-256 `--cache`([cache.py](src/parsing_agent/cache.py), 재실행 **73~128배 가속**)를 지원합니다.
- **교차 파서 융합 및 PDF 북마크(TOC) 복원**: `fast-pdf`, `opendataloader-pdf`, `layout-first-pdf`, 선택적 `docling` 후보를 융합하고 문서 목차 트리로 누락 헤딩을 복구합니다.
- **통합 다중 포맷 및 키리스(Keyless) 모드**: PDF, `.docx`, `.pptx`, `.xlsx`, `.odt`, `.csv`, `.html`, `.json`, `.yaml`, `.xml`, 이미지 파일을 API 키 없이 오프라인으로 처리하며, 필요 시 LLM/VLM 수리로 승격할 수 있습니다.

## 동작 방식 및 수리 전략

```mermaid
graph LR
    A[parse] --> B[evaluate]
    B -->|게이트 실패| C[inspect]
    B -->|통과| F[finalize]
    C --> D[route]
    D -->|수리 계획| E[repair]
    D -->|고칠 게 없음| F
    E -->|재평가| B
```

노드 간 계약은 전부 `TypedDict`/dataclass로 구조화되어 judge의 자유 서술 문장이 라우팅을 좌우하지 않습니다.

| 노드 | 출력 |
|---|---|
| `parse` | `candidate`, `parse_errors` |
| `evaluate` | `metrics` (`table_issues` enum, `table_cell_similarity`), `rollback_events` |
| `inspect` | `repair_targets` (`issue_type`, `route_name`, `severity`, `confidence`) |
| `route` | `repair_plan` (`strategy`, `expected_gain`, `estimated_cost`, `skip_reason`) |
| `repair` | `repairs`, `attempted_repair_routes`, `visual_repair_rejections` |

### 비용 단계별 수리 전략

| 상황 | 전략 | 비용 |
|---|---|---|
| 중복 줄, 빈 줄, 잘린 문장 | 휴리스틱 정규화 | 무료 |
| 휴리스틱 시도 후 점수 정체 | LLM 텍스트 수리 (라인 윈도우 + 원문 근거) | LLM 1회 / 이슈 |
| 본문 누락 (`coverage < 0.72`) | LLM 텍스트 수리 직행 | LLM 1회 / 이슈 |
| 표 파손 (병합 셀, 다중 페이지, 헤더 누락) | 비전 표 재구성 (페이지 crop + 다음 페이지 상단) | Vision 1회 / 표 |

비전 패치는 골든셋 사람 라벨에서 발견된 환각 사례를 바탕으로 3중 방어를 둡니다: 대상 페이지에 라벨이 없으면 문서 전체에서 재탐색하고, 앵커가 없으면 crop을 건너뛰며, 재구성 셀의 절반 이상이 원문 텍스트 레이어에 없으면 `content_mismatch`로 거부합니다.

## 아키텍처

```mermaid
graph TB
    subgraph 오케스트레이션
        LG[LangGraph StateGraph<br/>조건부 엣지 루프, TypedDict 상태]
    end
    subgraph LLM
        HTTP[OpenAI 호환 REST<br/>urllib 직접 호출 + 자체 재시도]
        HTTP --> J[judge]
        HTTP --> T[텍스트 수리]
        HTTP --> V[표 재구성]
    end
    subgraph 문서처리
        ODL[파서 풀<br/>opendataloader · layout-first · docling]
        FITZ[PyMuPDF]
        OCR[Surya OCR]
    end
    subgraph 관측
        LS[LangSmith 트레이싱]
        USE[llm_usage 비용 집계]
    end
    LG --> HTTP
    LG --> ODL
    LG --> FITZ
    LG --> OCR
    LG -.-> LS
    HTTP -.-> USE
```

| 레이어 | 선택 | 역할 |
|---|---|---|
| 오케스트레이션 | LangGraph | 6개 노드 상태 머신, 조건부 엣지 루프, 롤백 가드, `TypedDict` 계약 |
| LLM / VLM 호출 | OpenAI 호환 REST (`urllib`) | judge·텍스트 수리·표 비전·VLM OCR 통합 호출 및 비용 집계 (클라우드 및 로컬 `--ocr-vlm-base-url`) |
| PDF 처리 | PyMuPDF 단일 패스 컨텍스트 (`pdf_context.py`) | 텍스트/선분 공유 추출, BFS 벡터 병합표, TEDS-lite 그리드, 그림 크롭, crop |
| 파서 풀 | `fast-pdf`, `opendataloader-pdf`, `layout-first-pdf`, `docling`(옵션) | 어댑터 레지스트리 기반 교차 파서 융합 및 결함 페이지 재파싱 |
| 검증 및 IR | `verification.py`, `invariants.py`, `document_ir.py`, `cache.py` | 13개 일관성·불변식 검증, HITL 게이트, bbox 근거 IR, SHA-256 캐시 |
| OCR | `auto` (`apple-vision` / `tesseract` / `surya` / `vlm`) | 0/90/180/270° 자동 회전, 단어 신뢰도 집계, 저신뢰 VLM 에스컬레이션 |
| 트레이싱 | LangSmith | 문서 원문 없이 노드 입출력 구조화 요약만 기록 |
| 테스트 | `pytest` (328개), `uv`, GitHub Actions | API 키 없이 오프라인 실행 |

## 벤치마크

### 1. 통제 손상 시나리오에서의 수리 루프 효과

1라운드 점수는 수리 전 기본 파서 출력입니다.

| 시나리오 | 기본 파서 | 루프 종료 |
|---|---:|---:|
| 노이즈 문서 (중복 헤딩, 잘린 문장, 깨진 표) | 0.862 | 0.981 |
| 본문 절반 누락 | 0.406 | 0.930 |
| 고장난 수리기 주입 | 0.862 | 0.862 (롤백 차단) |

### 2. 오픈소스 파서 비교 (실제 환경영향평가 PDF 3종, 2026-07-02)

2026-07-13 교차 파서 융합 및 TOC 복원 반영 이전 기준, 동일 결정적 메트릭으로 측정한 결과입니다.

| 엔진 | 평균 | 협의내용 문서 | 사업개요 문서 | 대상지역 문서 | 시간 / 문서 |
|---|---:|---:|---:|---:|---:|
| **Parse-Everything** | **0.732** | **0.812** | 0.630 | 0.755 | 186~260s |
| [markitdown](https://github.com/microsoft/markitdown) | 0.666 | 0.785 | **0.680** | 0.531 | 0.1~1.4s |
| [docling](https://github.com/docling-project/docling) | 0.657 | 0.783 | 0.426 | **0.761** | 5~77s |
| [opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf) | 0.655 | 0.744 | 0.583 | 0.638 | 1.1~5.3s |
| [pymupdf4llm](https://github.com/pymupdf/pymupdf4llm) | 0.358 | 0.405 | 0.000 | 0.669 | 0.7~16.5s |

문서별 1위는 서로 다르지만 단발 파서는 구조가 엇나가면 `0.000`까지 무너질 수 있습니다. Parse-Everything은 최저 점수 바닥(`0.630`)을 높여 평균 `0.732`로 가장 안정적입니다. `186~260s`는 표 정확도가 속도보다 중요한 배치 오프라인 환경영향평가 적재용 풀 LLM+비전 루프 기준 시간입니다.

### 3. 지연시간 vs 품질 트레이드오프 (키리스 융합·TOC vs 풀 루프, 2026-07-13)

교차 파서 융합, TOC 복원, 그리고 이미 건강한 표(`TEDS ≥ 0.8`)에 대한 비전 수리 게이트를 적용한 뒤에는 일반 문서가 키리스 모드로 수 초 내에 처리되며, 손상된 한국어 도메인 PDF에서만 풀 루프가 추가 이득을 냅니다([benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md)).

| 문서 | 키리스 점수 (시간) | 풀 루프 점수 (시간) | 해석 |
|---|---:|---:|---|
| NOAA NDBC 가이드 (TOC 19개) | **0.856** (`3.2s`) | 0.855 (`273s`) | LLM 호출 없이 융합+TOC만으로 상한 도달 |
| NOAA CO-OPS 사양서 (8p) | **0.765** (`2.8s`) | 0.761 (`126s`, 게이트 전 `731s`) | TEDS 게이트로 점수 손실 없이 실행 시간 `5.8배` 단축 |
| 화성진안 EIA 요약문 (31p) | 0.719 (`4.0s`) | **0.817** (`389s`) | 복잡한 한국어 도메인 표에서 LLM/비전 풀 루프가 `+0.098` 기여 |
| KIOST 국가보고서 (117p) | 0.714 (`27s`) | — | 무수리로 완주 |

재현: `uv sync --extra bench --extra bench-docling && uv run python benchmarks/run_head_to_head.py data/*.pdf`

### 4. 외부 Ground-Truth 벤치마크 (CER / WER / 정식 TEDS / Heading Tree F1)

자체 채점기 편향을 배제하기 위해 [benchmarks/independent_metrics.py](benchmarks/independent_metrics.py)는 `src/parsing_agent`와 완전히 분리된 외부 지표(Levenshtein 기반 CER/WER, Zhang-Shasha 트리 편집 거리 기반 정식 `TEDS`, 순서 보존 `(level, text)` Heading Tree F1)를 구현합니다. [benchmarks/build_gt_pdfs.py](benchmarks/build_gt_pdfs.py)로 생성한 결정적 GT PDF 6종(중첩 헤딩 기술 사양서, 한영 혼합 보고서, 괘선 표, 무괘선 공백 표, 2페이지 분할 표, 혼합 2표 보고서)에서 측정한 결과는 다음과 같습니다.

| 엔진 | Mean CER ↓ | Mean WER ↓ | Mean TEDS (표 4종) ↑ | Mean Heading F1 ↑ | Median Time (s) |
|---|---:|---:|---:|---:|---:|
| **Parse-Everything (keyless)** | **0.0016** | **0.0061** | **1.0000** | **0.7694** | 0.71 |
| [opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf) | 0.0137 | 0.0184 | 0.5881 | **0.7694** | 0.28 |
| [pymupdf4llm](https://github.com/pymupdf/pymupdf4llm) | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 0.15 |
| [markitdown](https://github.com/microsoft/markitdown) | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 0.09 |

핵심 관찰([benchmarks/results/independent_gt_results.md](benchmarks/results/independent_gt_results.md)):
- **최저 텍스트 오류 및 공동 최고 헤딩 복원**: `Parse-Everything (keyless)`가 최저 CER(`0.0016`)·WER(`0.0061`)과 공동 최고 Heading F1(`0.7694`)을 기록했습니다(`markitdown`은 `#` 헤딩 미생성으로 `0.0000`).
- **다중페이지 분할 표 복구**: `05_multipage_split_table.pdf`에서 `merge_split_tables`가 반복 헤더를 정리해 `TEDS 1.0000`, `CER/WER 0.0000`을 달성한 반면 `opendataloader-pdf`(`0.3525`), `pymupdf4llm`(`0.3525`), `markitdown`(`0.2342`)은 분할된 상태에 머물렀습니다.
- **키리스 무괘선 표 복구**: `04_borderless_table.pdf`에서 1D 수평 공백 투영 기반 복구(`borderless_tables.py`)가 `docling` 없이도 `1.0000` TEDS(`0.0000` CER/WER)를 달성해 `pymupdf4llm`(`0.8600`), `markitdown`(`0.8214`), `opendataloader-pdf`(`0.0000`)를 앞서며 평균 TEDS `1.0000`을 기록했습니다.

재현: `uv sync --extra bench && uv run python benchmarks/run_independent_eval.py`

### 5. 사람 라벨 골든 파일럿 ([golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md))

실제 문서 10건 사람 라벨 파일럿(단일 평가자, 방향성 검증)에서 `llm_judge_score`(`ρ=+0.73, p=0.018`)와 `total_score`(`ρ=+0.69, p=0.027`)는 종합 품질과 유의미한 양의 상관을 보였지만, `text_coverage`(`ρ=+0.09`, 이미지 속 텍스트 미포착)와 `structure_retention`(`ρ=−0.33`, 순서 깨짐에도 `0.85+` 포화)의 맹점이 확인되었습니다.

이 발견을 바탕으로 [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md)의 6가지 구조 개선과 함께 `structure_retention`의 헤딩 순서 역전·계층 건너뜀(`H1 -> H4`)·평탄화·중복 헤딩 감점을 반영했습니다.
1. `merge_split_tables`: 페이지 경계 분할 표 병합 및 반복 헤더 강등.
2. 저신뢰 래스터 플래그: 래스터 면적 `>= 20%` 또는 이미지 블록 `>= 5개/페이지` 시 경고 기록.
3. `docling` TableFormer 폴백: 괘선 그리드 부재 시 시각 모델 기준 그리드(`extract_reference_grids`) 공급.
4. `remove_plain_table_remnants`: 표 인접 평문 잔재 중복 제거.
5. 한국어 그림표 OCR (`mac-ocr`): macOS 환경에서 Apple Vision(`ocrmac`) 백엔드로 깨짐 해소.
6. 벡터 다이어그램 판정: 흐름도(`Figure`)는 표로 강제 변환하지 않도록 종결.

### 6. 확장 실문서 42종 종합 검증 (고속 엔진 · 불변식 · 다중 포맷 · OCR · 캐시)

Apple M5 키리스 환경에서 [benchmarks/run_expanded_validation.py](benchmarks/run_expanded_validation.py)와 [benchmarks/run_four_criteria_eval.py](benchmarks/run_four_criteria_eval.py)로 측정한 결과입니다. 전체 문서별 상세 표는 **[benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)**([JSON](benchmarks/results/expanded_validation_results.json))에서 확인할 수 있습니다.

| 검증 스위트 | 케이스 수 | 속도 / 처리량 | 정확도 / 품질 지표 | HITL / 안전성 판정 |
|---|---:|---|---|---|
| **실제 공개 PDF** (7개 도메인 178p: 한국 EIA/재해, NOAA, arXiv *Transformer*/*BERT*/*Docling*, 미국 IRS 1040, NIST AI RMF·SP 800-218) | 10 | 콜드 `19.10s` · 4워커 `13.22s` (`13.5 p/s`) · **`--cache` `91.9ms` (207.8배, 최대 477.7배↑)** | 평균 점수 `0.859`, 커버리지 **`97.1%`**, 수치 보존 **`94.7%`**, IR 표 `62개`, 헤더-수치 쌍 `3,292개`, 그림 크롭 `20개` | `5건 auto_accept` / `5건 human_review` (IRS 1040 체크박스 양식 등 정확히 격리) |
| **오피스 & 구조화 포맷** (`.docx`, `.xlsx`, `.pptx`, `.odt`, `.csv` cp949, `.html`, `.yaml`, `.xml`) | 8 | 평균 **`2.89ms`** | 평균 점수 **`0.972`**, 커버리지 **`100.0%`** | **`8 / 8` `auto_accept`** (자동처리율 `100%`) |
| **이미지 & 실제 카메라 사진** (Wikimedia 실제 사진 6종: 처방전·영수증·송장·1868 원장 + 회전/합계 함정 3종) | 9 | Apple Vision **`0.17~2.06s`** (Tesseract 대비 최대 **7.8배↑**) | 270° 회전 한·영 처방전 **`0.63s`**, 신뢰도 `100%`, **오타 0개**; 스페인 송장 `100%`, 1868 원장 `98.0%` | 손글씨·도트영수증·고딕체 및 Tesseract `30mg→30078`·합계 오류 송장(`91.3%` 신뢰도) 전부 `human_review (high)` 차단 |
| **적대적 오탐 & 불변식 함정** | 8 | 체크당 `< 5ms` | 래스터 맹점, 헤더 바인딩, 읽기 순서, 표 합계 검산, 처방전 용량 단위, OCR 자기비교 함정 | **`8 / 8` 적발 (오탐률 `0.0%`)** |
| **외부 Ground-Truth PDF** (`independent_metrics.py`) | 6 | 합계 **`0.097s`** (중앙값 **`15.1ms`**, 기존 `2.052s` 대비 **21.2배↑**) | CER **`0.0000`**, WER **`0.0000`**, 정식 TEDS **`1.0000`**, Heading F1 **`0.9333`** (`0.7694 → 0.9333`) | `6 / 6` 검증 통과 |
| **100페이지 표 밀집 스트레스 PDF** | 1 | **콜드 `0.156s` (`640.2 p/s`)** · **`--cache` `18.15ms`** | 표 합계 산술 불변식 **`270 / 270`** 전수 검산 통과 | `auto_accept` |

재현: `uv run python benchmarks/run_four_criteria_eval.py` 및 `uv run python benchmarks/run_expanded_validation.py --mode core`

## 빠른 예시 및 포맷 지원

```console
$ uv run parsing-agent examples/dredging_plan.pdf
Best score: 0.901
Document: dredging_plan.pdf
Stats: 137 chars, 24 words, 10 lines
Output: outputs/dredging_plan.md
Report: outputs/dredging_plan.json
```

`outputs/dredging_plan.md` (전문):

```markdown
# 제5장 저감방안

공사 시 발생하는 부유사 확산을 저감하기 위하여 오탁방지막을 설치한다. 설치 구간과 규격은 아래 표와 같다.

|구간|연장(m)|형식|
|---|---|---|
|북측 호안|320|고정식|
|남측 개구부|180|이동식|
```

<details>
<summary>미리보기: 실제 공개 문서 파싱 (화성진안 EIA PDF · NOAA XLSX) — 전체 12종 예시·갤러리는 docs/EXAMPLES.ko.md 참고</summary>

**PDF — 화성진안 환경영향평가 요약문 (0.719 키리스 / 0.817 풀 루프)**

<img src="docs/images/formats/pdf_original.jpg" width="460" alt="사업지구 위치도와 현황 사진이 실린 요약문 페이지">

**XLSX — NOAA 어업 모니터링 (0.931)**

<img src="docs/images/formats/xlsx_original.jpg" width="680" alt="NOAA 모니터링 스프레드시트 첫 시트">

6종 CLI 무편집 실행(`PDF`, `CSV cp949`, `DOCX`, `HTML`, `YAML`, `XLSX`, `XML`, `ODT`)과 6개 실문서 비교 갤러리: **[docs/EXAMPLES.ko.md](docs/EXAMPLES.ko.md)**

</details>

## 설치 및 사용법

Python 3.11+와 [uv](https://docs.astral.sh/uv/)가 필요합니다.

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev
# macOS에서 Apple Vision Neural Engine OCR 활성화:
uv sync --extra dev --extra mac-ocr

export OPENAI_API_KEY=sk-...   # 선택. 미설정 시 키리스 결정적 모드로 실행
uv run parsing-agent 문서.pdf --output-dir outputs/run-1
# 멀티파일 병렬 처리 + SHA-256 콘텐츠 해시 캐시:
uv run parsing-agent docs/*.pdf --workers 4 --cache
# 이미지·처방전 OCR (이미지 입력 시 OCR 자동 활성; 선택적 로컬 VLM 서버 연결):
uv run --extra mac-ocr parsing-agent photo.jpg --ocr-vlm-base-url http://localhost:8000/v1

uv run --extra dev pytest
```

문서마다 `<문서>.md`, `<문서>.ir.json`(bbox 근거 Document IR 및 표 `header_numeric_pairs`), `<문서>.json`(점수 궤적, 일관성·불변식 검증, `human_review_decision`, 수리 계획, 롤백 이벤트, 토큰 사용량), 그리고 `figures/` 크롭 이미지를 출력합니다. 비-PDF 구조화 포맷은 마크다운 장식을 제거한 콘텐츠 기준으로 평가(`PARSING_AGENT_STRUCTURED_CONTENT_EVALUATION_ENABLED`, 기본 활성)하므로 헤딩·표 복원이 감점으로 이어지지 않습니다.

## 한계와 주의사항

- **자체 채점기 편향 및 기준 텍스트 한계**: `run_head_to_head.py`는 Parse-Everything 내부 메트릭 기준 비교이며, 중립 검증은 [benchmarks/independent_metrics.py](benchmarks/independent_metrics.py)와 [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md)에서 수행합니다. `structure_retention`은 순서 역전·계층 건너뜀(`H1 -> H4`)·평탄화·중복을 감점하도록 보강됐으나, `text_coverage`는 여전히 `pypdf` 추출 텍스트를 기준으로 삼습니다(저신뢰 래스터 경고로 보완).
- **무괘선 표 복원 범위**: 키리스 기하 복구(`borderless_tables.py`)는 공백 정렬된 3열 이상 무괘선 표(`04_borderless_table.pdf` `TEDS 1.0000`)를 복원하며, 2열·여러 줄 래핑 무괘선 표나 래스터 표는 `--extra bench-docling` 또는 비전 수리 루프가 필요합니다.
- **루프 후 정규화**: 수리가 남긴 표 잔재 제거, 병합 셀 빈 열 복제, 분할 표 병합은 현 결정적 채점기가 일부 정규화를 감점할 수 있어 채점 루프 밖에서 무손실 후처리로 실행합니다.
- **북마크 없는 대형 PDF**: 100쪽 이상이면서 PDF 북마크(TOC)가 없는 문서(`kiost_2030`, 260p)에서는 구조 보존(`0.348`)이 병목으로 남습니다.

## 프로젝트 구조 및 로드맵

```text
src/parsing_agent/
├── cli.py / config.py / cache.py  # CLI 진입점, PARSING_AGENT_* 설정 및 SHA-256 캐시
├── workflow.py / workflow_state.py # LangGraph 상태 머신, 롤백, 배치, 타입 계약
├── pdf_context.py / fast_vector_tables.py # 단일 패스 PyMuPDF 컨텍스트 및 BFS 벡터 표
├── parsers.py / borderless_tables.py / docling_parser.py / fusion.py / page_reparse.py
├── format_parsers.py / ocr.py     # 오피스/웹/데이터 어댑터 및 다중 OCR (Vision/Tesseract/Surya/VLM)
├── evaluation.py / verification.py / invariants.py / judge.py / table_metrics.py / toc.py
├── document_ir.py / figures.py    # 좌표 근거 Document IR (<문서>.ir.json) 및 그림 크롭
├── repair.py / llm_repair.py / visual_repair.py / visual_tasks.py / visual_tables.py
└── reporting.py / tracing.py / llm_usage.py / monitoring.py / filetype.py / textutil.py
benchmarks/   golden/   tests/   docs/EXAMPLES.ko.md
```

- [x] 고속 네이티브 PDF 엔진(`fast-pdf`), 오피스/웹/데이터 다중 포맷 및 다중 백엔드 OCR(`apple-vision`, `tesseract`, `surya`, `vlm`)
- [x] 결정적 일관성 검증, 도메인 불변식(표 합계·처방전 용량), HITL 게이트, Document IR 및 콘텐츠 해시 캐시

## 라이선스

[MIT](LICENSE)
