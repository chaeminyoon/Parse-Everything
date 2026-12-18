<p align="right">
  <a href="README.md">English</a> · <a href="README.ko.md">한국어</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/showcase/hero_dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/images/showcase/hero_light.svg">
    <img alt="Parse Everything — 자기 실수를 스스로 잡는 문서 파싱 엔진" src="docs/images/showcase/hero_light.svg" width="100%">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml"><img src="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Tests-328%20passed-2ea44f.svg" alt="328 Tests Passed">
  <img src="https://img.shields.io/badge/Mode-Offline%20Keyless%20%7C%20Optional%20VLM-1f2937.svg" alt="Offline Keyless or Optional VLM">
</p>

<p align="center">
  <a href="#3초-만에-보는-차이">실제 결과</a> ·
  <a href="#30초-빠른-시작">빠른 시작</a> ·
  <a href="#벤치마크">벤치마크</a> ·
  <a href="#복잡한-실전-pdf-파싱-사례">복잡한 PDF</a> ·
  <a href="#동작-구조">아키텍처</a> ·
  <a href="#지원-포맷-및-cli">CLI</a>
</p>

---

## 3초 만에 보는 차이

대부분의 파서는 재무표 숫자가 빠져 `100 + 200 + 300 != 900`이 되거나, 2단 논문 순서가 뒤섞이거나, OCR이 `Ambroxol 30mg`을 `Ambroxol 30078`로 잘못 읽고도 **신뢰도 90.5%로 조용히 통과**시킵니다.

**Parse Everything은 깨진 결과가 RAG 벡터 DB나 업무 시스템에 들어가기 전에 스스로 멈춥니다.**

<p align="center">
  <img src="docs/images/showcase/card_rx_hook.png" alt="270도 회전 처방전: Tesseract 30mg->30078 오인식을 도메인 불변식이 차단 vs Apple M5 Vision 0.57초 무편집 출력 자동 승인" width="100%">
</p>

<p align="center">
  <img src="docs/images/showcase/card_real_rx_photo.png" alt="실제 구겨진 손글씨 처방전 사진(Wikimedia): Tesseract와 Apple M5 Vision 무편집 출력 비교 및 안전한 human_review 격리" width="100%">
</p>

**이런 팀을 위해 만들었습니다:**
- **RAG · AI 엔지니어**: 병합 표 깨짐, 2단 본문 뒤섞임, 출처 없는 청킹에 지친 팀 (`<문서>.ir.json` bbox 좌표 근거 + `figures/` 자동 크롭).
- **금융 · 의료 · 공공 문서 자동화 팀**: 숫자 하나(`30mg -> 30078`, 합계 불일치)가 치명적이어서 위험 문서만 정확히 `human_review`로 걸러내야 하는 팀.
- **로컬 · 보안 우선 팀**: 페이지당 API 과금 없이 오프라인 `15.1 ms` PDF 파싱과 Apple Vision / 로컬 VLM OCR을 쓰고 싶은 팀.

---

## 30초 빠른 시작

Python 3.11+와 [uv](https://docs.astral.sh/uv/)만 있으면 됩니다. **API 키 없이 100% 오프라인으로 동작합니다.**

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev
# macOS: 사진·스캔본용 Apple Vision Neural Engine OCR 활성화
uv sync --extra dev --extra mac-ocr
```

### CLI 실행

```bash
# 1. PDF 파싱 -> .md, .ir.json, .json, figures/ 자동 생성
uv run parsing-agent examples/dredging_plan.pdf --output-dir outputs/demo

# 2. 폴더 단위 4워커 병렬 처리 + SHA-256 콘텐츠 해시 캐시
uv run parsing-agent docs/*.pdf --workers 4 --cache

# 3. 처방전·영수증 등 카메라 사진 파싱 (이미지 입력 시 OCR 자동 활성)
uv run --extra mac-ocr parsing-agent photo.jpg

# 4. 저신뢰 손글씨만 로컬 VLM(MLX-VLM / vLLM / Ollama) 또는 OpenAI로 자동 에스컬레이션
uv run --extra mac-ocr parsing-agent photo.jpg --ocr-vlm-base-url http://localhost:8000/v1
```

### Python API

```python
from pathlib import Path
from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner

runner = WorkflowRunner(WorkflowConfig(result_cache_enabled=True))
result, artifacts = runner.run(Path("examples/dredging_plan.pdf"), Path("outputs/demo"))

markdown = result.best_candidate.content
decision = result.report["human_review_decision"]  # {"decision": "auto_accept", "confidence": 1.0, ...}
ir_path = artifacts["document_ir"]                 # outputs/demo/dredging_plan.ir.json
```

---

## 벤치마크

### markitdown보다 6배 빠르고, 표 정확도는 TEDS 1.000, 오탐은 0%

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/showcase/benchmark_chart.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/images/showcase/benchmark_chart_light.svg">
    <img alt="Parse Everything 속도 및 정식 TEDS 표 정확도 비교 차트" src="docs/images/showcase/benchmark_chart_light.svg" width="100%">
  </picture>
</p>

`src/` 코드와 분리된 독립 외부 지표([benchmarks/independent_metrics.py](benchmarks/independent_metrics.py))로 6종 Ground-Truth PDF를 측정한 결과입니다.

| 엔진 | Mean CER (낮을수록 우수) | Mean WER (낮을수록 우수) | 정식 TEDS (높을수록 우수) | Heading F1 (높을수록 우수) | 중앙 소요 시간 |
|---|---:|---:|---:|---:|---:|
| **Parse Everything (`fast-pdf`, 오프라인)** | **0.0000** | **0.0000** | **1.0000** | **0.9333** | **15.1 ms** |
| [markitdown](https://github.com/microsoft/markitdown) | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 90 ms (`6.0배` 느림) |
| [pymupdf4llm](https://github.com/pymupdf/pymupdf4llm) | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 150 ms (`9.9배` 느림) |
| [opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf) | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 280 ms (`18.5배` 느림) |

### 6개 모달리티 · 실전 42종 종합 검증

Apple M5 오프라인 키리스 환경 실측 — 42개 개별 문서 전체 결과는 **[benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)**([원본 JSON](benchmarks/results/expanded_validation_results.json)) 참고:

| 검증 스위트 | 케이스 | 속도 / 처리량 | 추출 품질 & 구조 | HITL / 안전성 결과 |
|---|---:|---|---|---|
| **실제 공개 PDF** *(178p: 한국 EIA/재해, NOAA, arXiv Transformer/BERT/Docling, 미국 IRS 1040, NIST AI RMF·SP 800-218)* | 10 | 콜드 `19.1 s` · 4워커 `13.2 s` (`13.5 p/s`) · **`--cache` `91.9 ms` (208배, 최대 478배↑)** | 평균 점수 `0.859`, 커버리지 **`97.1%`**, 수치 보존 **`94.7%`**, IR 표 `62개`, 헤더-수치 쌍 `3,292개`, 그림 `20개` | `5건 auto_accept` / `5건 human_review` *(IRS 1040 체크박스 양식 등 정직하게 격리)* |
| **오피스 & 구조화 데이터** *(`.docx`, `.xlsx`, `.pptx`, `.odt`, `.csv` cp949, `.html`, `.yaml`, `.xml`)* | 8 | 평균 **`2.89 ms`** | 평균 점수 **`0.972`**, 커버리지 **`100.0%`** | **`8 / 8` `auto_accept`** (자동처리율 `100%`) |
| **카메라 사진 & 스캔** *(Wikimedia 실제 사진 6종 + 회전/합계 함정 3종)* | 9 | Apple Vision **`0.17~2.06 s`** *(Tesseract 대비 최대 **7.8배↑**)* | 270도 회전 한·영 처방전 **`0.63 s` / 100% / 오타 0개**, 스페인 송장 `100%`, 1868 원장 `98.0%` | 손글씨·도트영수증·고딕체 및 Tesseract `30mg->30078`·합계 오류 송장(`91.3%` 신뢰도) 전부 `human_review (high)` 차단 |
| **적대적 오탐 함정** *(래스터 맹점, 헤더 유실, 읽기 순서, 합계 불일치, 처방전 용량 손상, OCR 자기비교)* | 8 | 체크당 `< 5 ms` | 구조 + 도메인 불변식 가드 | **`8 / 8` 적발 (오탐률 `0.0%`)** |
| **100페이지 표 스트레스 PDF** | 1 | **콜드 `0.156 s` (`640.2 p/s`)** · **`--cache` `18.1 ms`** | 표 합계 산술 불변식 **`270 / 270`** 전수 통과 | `auto_accept` |

<details>
<summary>상세 벤치마크 및 사람 라벨 파일럿 기록 (EIA 비교, LLM 풀 루프 트레이드오프, Spearman 상관 검증)</summary>

- **42종 전체 문서별 상세 결과표**: [benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)
- **키리스 융합 vs LLM+비전 풀 루프 트레이드오프** (NOAA, 화성진안 31p EIA, KIOST 117p): [benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md) — 건강한 표(`TEDS >= 0.8`) 비전 게이트로 실행 시간 `5.8배` 단축, 손상된 한국어 EIA 표에서는 `+0.098` 품질 향상 유지.
- **사람 라벨 골든 파일럿** (실제 문서 10건): [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md) — LLM judge `ρ=+0.73`, 종합 점수 `ρ=+0.69` 상관 검증.
- **실제 문서 CLI 예시 및 갤러리 (12종)**: [docs/EXAMPLES.ko.md](docs/EXAMPLES.ko.md)

</details>

---

## 복잡한 실전 PDF 파싱 사례

일반 파서에서 다단 병합 헤더가 사라지거나, 다중페이지 표가 끊기거나, 내장 차트가 통째로 누락되는 실제 PDF의 파싱 결과입니다.

<p align="center">
  <img src="docs/images/showcase/card_coops_table.png" alt="NOAA CO-OPS 12페이지 사양서: 2단 병합 헤더 평탄화 및 5페이지 분할 표를 0.56초 만에 1개 표로 병합" width="100%">
</p>

<p align="center">
  <img src="docs/images/showcase/card_kr_report.png" alt="한국어 24페이지 HWP 변환 PDF: TEDS 1.000 표 추출 및 내장 차트 자동 크롭 (0.315초)" width="100%">
</p>

<details>
<summary>실제 생성된 원문 Markdown 및 Document IR JSON 발췌 보기</summary>

**`<표 5>` + 자동 링크된 차트 (`coastal-hazard-report-sample.md` 무편집 발췌)**
```markdown
<표 5> 읍면동별 위험도 순위

| 순위 | 지역 | 격자 수 | 평균 등급 | 고위험 격자 수 | 고위험 비율(%) |
| --- | --- | --- | --- | --- | --- |
| 1 | 남천2동 | 56 | 3.25 | 12 | 21.4 |
| 2 | 민락동 | 172 | 3.13 | 28 | 16.3 |
| 3 | 광안2동 | 66 | 3.15 | 10 | 15.2 |
| 4 | 남천1동 | 70 | 3.1 | 6 | 8.6 |

<그림 4> 지역별 고위험 격자 비율 상위

![<그림 4> 지역별 고위험 격자 비율 상위](figures/p11_fig1.png)
```

**좌표 근거 Document IR (`<문서>.ir.json` 발췌)**
```json
{
  "schema_version": "1.0",
  "stats": { "table_count": 15, "figure_count": 7, "header_numeric_pairs": 366 },
  "tables": [
    {
      "table_id": "p11_t1",
      "page": 11,
      "headers": ["순위", "지역", "격자 수", "평균 등급", "고위험 격자 수", "고위험 비율(%)"],
      "header_numeric_pairs": [
        { "header": "격자 수", "value": "56" },
        { "header": "고위험 비율(%)", "value": "21.4" }
      ]
    }
  ]
}
```

</details>

---

## 동작 구조

```mermaid
flowchart LR
    IN["PDF · 오피스 · 데이터 · 이미지"] --> ROUTE{"고속 네이티브 / OCR"}
    ROUTE -->|"PDF / 오피스"| FAST["fast-pdf / 포맷 어댑터<br/>(단일 패스 + BFS 병합표)"]
    ROUTE -->|"이미지 / 스캔"| OCR["다중 백엔드 OCR<br/>Vision -> Tesseract -> Surya -> VLM"]
    FAST --> VER["13개 검증 & 도메인 불변식<br/>정확도 · 일관성 · 합계/단위 검산"]
    OCR --> VER
    VER -->|"검증 통과"| ACC["auto_accept<br/>MD + 좌표 근거 IR + 그림"]
    VER -->|"수리 가능"| REP["타겟 수리 / 결함 페이지 재파싱<br/>(성능 저하 시 자동 롤백)"]
    REP --> VER
    VER -->|"불확실 / 고위험"| HITL["human_review<br/>(우선순위 + 정확한 사유)"]
```

실행할 때마다 4종의 산출물이 생성됩니다:
- **`<문서>.md`** — 다중페이지 표가 병합되고 그림 링크가 연결된 Markdown
- **`<문서>.ir.json`** — `(page, bbox, parent_heading_id)` 좌표 근거와 표 `header_numeric_pairs`가 담긴 Document IR
- **`<문서>.json`** — 점수 궤적, 13개 검증/불변식 결과, `human_review_decision`, 수리·롤백 이력, 토큰 사용량
- **`figures/`** — PDF 내 차트·그림 자동 크롭 이미지

---

## 지원 포맷 및 CLI

| 카테고리 | 지원 포맷 | 기본 처리 경로 |
|---|---|---|
| **PDF** | `.pdf` (디지털, 2단, 병합표, 스캔본) | `fast-pdf` -> 필요 시 `opendataloader-pdf` / `layout-first-pdf` / `docling` 융합 및 결함 페이지 재파싱 |
| **오피스** | `.docx`, `.xlsx`, `.pptx`, `.odt` | 네이티브 XML/OOXML 어댑터 (LibreOffice 불필요) |
| **웹 & 데이터** | `.csv` (UTF-8 / CP949), `.html`, `.json`, `.yaml`, `.xml` | 구조·콘텐츠 보존 어댑터 |
| **이미지** | `.jpg`, `.jpeg`, `.png`, `.tiff`, `.webp` | OCR 자동 활성: `apple-vision` -> `tesseract` -> `surya` -> `vlm` |

| CLI 옵션 | 설명 |
|---|---|
| `--output-dir DIR` | `.md`, `.ir.json`, `.json`, `figures/` 저장 경로 |
| `--workers N` | 다중 파일 배치 처리 동시 워커 수 |
| `--cache` | SHA-256 콘텐츠 해시 캐시 활성 (재실행 `< 20 ms`) |
| `--ocr` / `--no-ocr` | OCR 강제 활성/비활성 (이미지 입력은 기본 자동 활성) |
| `--ocr-provider NAME` | `auto`(기본), `apple-vision`, `tesseract`, `surya`, `vlm` |
| `--ocr-languages LANGS` | Tesseract 언어팩 (기본: `kor+eng`) |
| `--ocr-vlm-base-url URL` | 로컬 OpenAI 호환 VLM 서버 (예: MLX-VLM / vLLM / Ollama의 `http://localhost:8000/v1`) |
| `--judge-model MODEL` | 선택적 LLM judge 및 비전 표 수리 활성 (`OPENAI_API_KEY` 필요) |

<details>
<summary>프로젝트 구조 및 테스트 / 벤치마크 재현 명령</summary>

```text
src/parsing_agent/
├── cli.py / config.py / cache.py             # CLI, PARSING_AGENT_* 설정, SHA-256 캐시
├── pdf_context.py / fast_vector_tables.py    # 단일 패스 PyMuPDF 및 BFS 병합표
├── parsers.py / borderless_tables.py / fusion.py / page_reparse.py / docling_parser.py
├── format_parsers.py / ocr.py                # 오피스/데이터 어댑터 및 다중 OCR
├── evaluation.py / verification.py / invariants.py / table_metrics.py / toc.py / judge.py
├── document_ir.py / figures.py               # 좌표 근거 Document IR (<문서>.ir.json) 및 그림 크롭
├── workflow.py / workflow_state.py           # LangGraph 수리 루프 및 롤백 가드
└── repair.py / llm_repair.py / visual_repair.py / reporting.py / tracing.py / llm_usage.py
benchmarks/   golden/   tests/ (328개)   docs/EXAMPLES.ko.md
```

```bash
uv run --extra dev pytest -q                         # 328개 테스트, 오프라인, 약 3초
uv run python benchmarks/run_four_criteria_eval.py   # GT + 100p 스트레스 + 오탐 함정
uv run python benchmarks/run_expanded_validation.py --mode core
```

</details>

## 라이선스

[MIT](LICENSE)
