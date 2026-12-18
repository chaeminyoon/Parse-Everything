<p align="center">
  <a href="README.md">English</a> · <a href="README.ko.md">한국어</a>
</p>

<h1 align="center">Parse Everything</h1>

<p align="center">
  <strong>PDF · 오피스 · 카메라 사진을 빠르게 파싱하고 스스로 검증하는 오픈소스 문서 파싱 파이프라인</strong><br/>
  RAG용 Markdown과 좌표 근거 JSON IR을 생성하고, 숫자·표·OCR 신뢰도를 자동 검산해 안전한 문서만 자동 처리합니다.
</p>

<p align="center">
  <a href="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml"><img src="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Tests-328%20passed-2ea44f.svg" alt="328 Tests Passed">
  <img src="https://img.shields.io/badge/Mode-Offline%20%7C%20Optional%20VLM-6f42c1.svg" alt="Offline or VLM">
</p>

<p align="center">
  <a href="#빠른-시작">빠른 시작</a> ·
  <a href="#왜-parse-everything인가">핵심 장점</a> ·
  <a href="#벤치마크">벤치마크</a> ·
  <a href="#지원-포맷-및-cli">CLI &amp; 포맷</a> ·
  <a href="#동작-구조">동작 구조</a>
</p>

---

**핵심 지표 한눈에 보기 (Apple M5 · API 키 없는 오프라인 기본 모드):**
- ⚡ 벤치마크 PDF 중앙값 **15.1 ms** (기존 대비 **21~35배 가속**, 100p 표 문서 **640 pages/sec**, `--cache` 재실행 최대 **477배↑**)
- 🎯 외부 Ground-Truth 기준 **CER/WER 0.0000 · 정식 TEDS 1.0000 · Heading F1 0.9333**
- 🛡️ 적대적 오탐 함정 **8 / 8 전수 적발 (오탐률 0.0%)** — 표 합계 불일치(`100+200+300≠900`), 수치 누락, 래스터 PDF, 처방전 용량 손상(`30mg→30078`) 자동 차단
- 👁️ **다중 백엔드 OCR**: Apple Vision(`ocrmac`, 270° 회전 한·영 처방전 **0.57초 / 오타 0개**) → Tesseract(자동 회전) → Surya → OpenAI 또는 로컬 VLM(`MLX-VLM` / `vLLM` / `Ollama`)
- 📦 **키리스(Keyless) 로컬 실행**: API 키 없이 바로 실행되며, 필요한 문서만 선택적으로 LLM/VLM 수리로 승격

---

## 빠른 시작

Python 3.11+와 [uv](https://docs.astral.sh/uv/)가 필요합니다.

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev

# macOS라면 Apple Vision Neural Engine OCR 활성화 (사진·스캔본 대폭 향상):
uv sync --extra dev --extra mac-ocr
```

### CLI로 바로 실행하기

```bash
# 1. PDF 파싱 (오프라인 키리스 모드 — .md, .ir.json, .json, figures/ 자동 생성)
uv run parsing-agent examples/dredging_plan.pdf --output-dir outputs/demo

# 2. 폴더 단위 대량 병렬 처리 + SHA-256 콘텐츠 해시 캐시
uv run parsing-agent docs/*.pdf --workers 4 --cache

# 3. 처방전·영수증 등 카메라 사진 파싱 (이미지 입력 시 OCR 자동 활성)
uv run --extra mac-ocr parsing-agent photo.jpg

# 4. 저신뢰 손글씨만 로컬 VLM(MLX-VLM / vLLM / Ollama) 또는 OpenAI로 자동 에스컬레이션
uv run --extra mac-ocr parsing-agent photo.jpg --ocr-vlm-base-url http://localhost:8000/v1
# 또는: export OPENAI_API_KEY=sk-...
```

```console
$ uv run parsing-agent examples/dredging_plan.pdf
Best score: 1.000
Decision: auto_accept (confidence=1.000, priority=none)
Document: dredging_plan.pdf
Stats: 137 chars, 24 words, 10 lines
Output: outputs/dredging_plan.md
Report: outputs/dredging_plan.json
```

### Python 코드에서 사용하기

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

<details>
<summary>출력 예시 보기: 깔끔한 Markdown + 좌표 근거 Document IR JSON</summary>

**`outputs/demo/dredging_plan.md`**
```markdown
# 제5장 저감방안

공사 시 발생하는 부유사 확산을 저감하기 위하여 오탁방지막을 설치한다. 설치 구간과 규격은 아래 표와 같다.

| 구간 | 연장(m) | 형식 |
| --- | --- | --- |
| 북측 호안 | 320 | 고정식 |
| 남측 개구부 | 180 | 이동식 |
```

**`outputs/demo/dredging_plan.ir.json`** *(발췌 — 출처 추적 RAG 및 정형 파이프라인에 바로 연결)*
```json
{
  "schema_version": "1.0",
  "stats": { "table_count": 1, "header_numeric_pairs": 2, "grounded_bbox_elements": 4 },
  "tables": [
    {
      "table_id": "p1_t1",
      "page": 1,
      "headers": ["구간", "연장(m)", "형식"],
      "header_numeric_pairs": [
        { "header": "연장(m)", "value": "320" },
        { "header": "연장(m)", "value": "180" }
      ]
    }
  ]
}
```

</details>

---

## 왜 Parse Everything인가?

일반 단발 파서는 깨끗한 텍스트 PDF에서는 잘 보이지만, 실제 업무 문서에 들어가면 병합 헤더가 깨지거나, 2단 본문이 뒤섞이거나, 재무표 숫자가 빠지거나, 처방전 용량이 오인식돼도 **조용히 통과**시켜 버립니다.

| 실무 문제 | Parse Everything의 해결 방식 |
|---|---|
| **느린 다중 패스 파서** | `fast-pdf`가 PyMuPDF **단일 패스**로 텍스트·선분·BFS 병합 셀(`rowspan`/`colspan`)·다단 읽기 순서·페이지 경계 표 병합을 한 번에 처리하고, `--workers` 병렬화와 SHA-256 `--cache`를 지원합니다. |
| **조용한 오탐(Silent Failure)** | **13개 결정적 검증 & HITL 게이트**가 수치 보존, 표 헤더-숫자 바인딩, 읽기 순서, TEDS-lite 셀 근거, 래스터 맹점, OCR 신뢰도, **도메인 불변식(표 합계 산술 검산 · 처방전 용량/단위 검증)**을 검사해 위험 문서를 `human_review`로 분리합니다. |
| **수리하다가 오히려 망가지는 문제** | 휴리스틱·페이지 타겟 재파싱·LLM/비전 수리 모두 재평가 후 품질이나 일관성이 떨어지면 **즉시 이전 결과로 롤백**합니다. |
| **실제 사진·스캔본 OCR 한계** | `auto` 체인이 **Apple Vision(`ocrmac`) → Tesseract(병렬 0/90/180/270° 자동 회전 + 단어 신뢰도) → Surya → VLM** 순으로 동작하며, 저신뢰 손글씨는 절대 자동 통과시키지 않습니다. |
| **Markdown만으로는 부족한 RAG** | Markdown과 함께 `(page, bbox, parent_heading_id)` 및 표 `header_numeric_pairs`가 담긴 `<문서>.ir.json`, 그리고 `figures/` 크롭 차트를 함께 출력합니다. |

---

## 동작 구조

```mermaid
flowchart LR
    IN["PDF · 오피스 · 데이터 · 이미지"] --> ROUTE{"고속 네이티브 / OCR"}
    ROUTE -->|"PDF / 오피스"| FAST["fast-pdf / 포맷 어댑터<br/>(단일 패스 + BFS 병합표)"]
    ROUTE -->|"이미지 / 스캔"| OCR["다중 백엔드 OCR<br/>Vision → Tesseract → Surya → VLM"]
    FAST --> VER["13개 검증 & 도메인 불변식<br/>정확도 · 일관성 · 합계/단위 검산"]
    OCR --> VER
    VER -->|"검증 통과"| ACC["auto_accept<br/>MD + 좌표 근거 IR + 그림"]
    VER -->|"수리 가능"| REP["타겟 수리 / 결함 페이지 재파싱<br/>(성능 저하 시 자동 롤백)"]
    REP --> VER
    VER -->|"불확실 / 고위험"| HITL["human_review<br/>(우선순위 + 정확한 사유)"]
```

실행할 때마다 4종의 산출물이 일관되게 생성됩니다:
1. `<문서>.md` — 다중페이지 표가 병합되고 그림 링크가 연결된 Markdown
2. `<문서>.ir.json` — 페이지·bbox·상위 헤딩·표 `header_numeric_pairs`가 구조화된 Document IR
3. `<문서>.json` — 점수 궤적, 13개 검증/불변식 결과, `human_review_decision`, 수리·롤백 이력, 토큰 사용량
4. `figures/` — PDF 내 차트·그림 자동 크롭 이미지

---

## 벤치마크

### 1. 오픈소스 파서 비교 (외부 Ground-Truth PDF 6종)

`src/` 코드와 완전히 분리된 외부 지표([benchmarks/independent_metrics.py](benchmarks/independent_metrics.py))로 6종 GT PDF(중첩 헤딩, 한·영 보고서, 괘선 표, 무괘선 표, 2페이지 분할 표, 혼합 보고서)를 측정한 결과입니다.

| 엔진 | Mean CER ↓ | Mean WER ↓ | 정식 TEDS ↑ | Heading F1 ↑ | 중앙 시간 |
|---|---:|---:|---:|---:|---:|
| **Parse Everything (`fast-pdf`, 키리스)** | **0.0000** | **0.0000** | **1.0000** | **0.9333** | **15.1 ms** |
| [opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf) | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 280 ms |
| [pymupdf4llm](https://github.com/pymupdf/pymupdf4llm) | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 150 ms |
| [markitdown](https://github.com/microsoft/markitdown) | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 90 ms |

### 2. 실전 42종 종합 검증 (6개 모달리티)

Apple M5 오프라인 키리스 환경 실측 — 42개 개별 문서 전체 결과는 **[benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)**([원본 JSON](benchmarks/results/expanded_validation_results.json)) 참고:

| 검증 스위트 | 케이스 | 속도 / 처리량 | 추출 품질 | HITL / 안전성 |
|---|---:|---|---|---|
| **실제 공개 PDF** *(7개 도메인 178p: 한국 EIA/재해, NOAA, arXiv Transformer/BERT/Docling, 미국 IRS 1040, NIST AI RMF·SP 800-218)* | 10 | 콜드 `19.1s` · 4워커 `13.2s` (`13.5 p/s`) · **`--cache` `91.9 ms` (208배, 최대 478배↑)** | 평균 점수 `0.859`, 커버리지 **`97.1%`**, 수치 보존 **`94.7%`**, IR 표 `62개`, 헤더-수치 쌍 `3,292개`, 그림 `20개` | `5건 auto_accept` / `5건 human_review` *(IRS 1040 체크박스 양식 등 정직하게 격리)* |
| **오피스 & 구조화 데이터** *(`.docx`, `.xlsx`, `.pptx`, `.odt`, `.csv` cp949, `.html`, `.yaml`, `.xml`)* | 8 | 평균 **`2.89 ms`** | 평균 점수 **`0.972`**, 커버리지 **`100.0%`** | **`8 / 8` `auto_accept`** (자동처리율 `100%`) |
| **이미지 & 실제 카메라 사진** *(Wikimedia 실제 사진 6종: 처방전·영수증·1868 원장·송장 + 회전/합계 함정 3종)* | 9 | Apple Vision **`0.17~2.06 s`** *(Tesseract 대비 최대 **7.8배↑**)* | 270° 회전 한·영 처방전 **`0.63 s` / 100% / 오타 0개**, 스페인 송장 `100%`, 1868 원장 `98.0%` | 손글씨·도트영수증·고딕체 및 Tesseract `30mg→30078`·합계 오류 송장(`91.3%` 신뢰도) 전부 `human_review (high)` 차단 |
| **적대적 오탐 함정** *(래스터 맹점, 헤더 유실, 읽기 순서, 합계 불일치, 처방전 용량 손상, OCR 자기비교)* | 8 | 체크당 `< 5 ms` | 구조 + 도메인 불변식 검증 | **`8 / 8` 적발 (오탐률 `0.0%`)** |
| **외부 Ground-Truth PDF** *(독립 CER/WER/TEDS/Heading F1)* | 6 | 합계 **`97 ms`** (중앙 `15.1 ms`, **21.2배↑**) | CER/WER **`0.0000`**, TEDS **`1.0000`**, Heading F1 **`0.9333`** | `6 / 6` 통과 |
| **100페이지 표 스트레스 PDF** | 1 | **콜드 `0.156 s` (`640.2 p/s`)** · **`--cache` `18.1 ms`** | 표 합계 산술 불변식 **`270 / 270`** 전수 통과 | `auto_accept` |

로컬 재현:
```bash
uv run python benchmarks/run_four_criteria_eval.py
uv run python benchmarks/run_expanded_validation.py --mode core
```

<details>
<summary>상세 벤치마크 및 과거 실험 기록 (EIA 비교, 풀 루프 트레이드오프, 사람 라벨 골든 파일럿)</summary>

- **42종 전체 문서별 상세 결과표**: [benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)
- **키리스 융합 vs LLM+비전 풀 루프 트레이드오프** (NOAA, 화성진안 31p EIA, KIOST 117p): [benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md) — 건강한 표(`TEDS >= 0.8`) 비전 게이트로 실행 시간을 `5.8배` 단축하면서 손상된 한국어 EIA 표에서는 `+0.098` 품질 향상 유지.
- **사람 라벨 골든 파일럿** (실제 문서 10건, LLM judge `ρ=+0.73`, 종합 점수 `ρ=+0.69`): [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md) — 분할 표 병합, 래스터 맹점 경고, Apple Vision 한국어 OCR, 헤딩 순서·계층 감점 설계의 근거.
- **실제 문서 CLI 예시 및 갤러리** (PDF, DOCX, PPTX, XLSX, CSV, HTML, YAML, XML, ODT 12종): [docs/EXAMPLES.ko.md](docs/EXAMPLES.ko.md)

</details>

---

## 지원 포맷 및 CLI

| 카테고리 | 지원 포맷 | 기본 처리 경로 |
|---|---|---|
| **PDF** | `.pdf` (디지털, 다단, 병합표, 스캔본) | `fast-pdf` → 필요 시 `opendataloader-pdf` / `layout-first-pdf` / `docling` 융합 및 결함 페이지 재파싱 |
| **오피스** | `.docx`, `.xlsx`, `.pptx`, `.odt` | 네이티브 XML/OOXML 어댑터 (LibreOffice 불필요) |
| **웹 & 데이터** | `.csv` (UTF-8 / CP949), `.html`, `.json`, `.yaml`, `.xml` | 구조·콘텐츠 보존 어댑터 |
| **이미지** | `.jpg`, `.jpeg`, `.png`, `.tiff`, `.webp` | OCR 자동 활성: `apple-vision` → `tesseract` → `surya` → `vlm` |

### 주요 CLI 옵션

| 옵션 | 설명 |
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
<summary>미리보기: 실제 문서 파싱 갤러리 (한국 EIA PDF · NOAA XLSX)</summary>

**PDF — 화성진안 환경영향평가 요약문**

<img src="docs/images/formats/pdf_original.jpg" width="460" alt="사업지구 위치도와 현황 사진이 실린 요약문 페이지">

**XLSX — NOAA 어업 모니터링**

<img src="docs/images/formats/xlsx_original.jpg" width="680" alt="NOAA 모니터링 스프레드시트 첫 시트">

12종 CLI 무편집 실행 및 비교 갤러리: **[docs/EXAMPLES.ko.md](docs/EXAMPLES.ko.md)**

</details>

---

## 프로젝트 구조

```text
src/parsing_agent/
├── cli.py / config.py / cache.py             # CLI, PARSING_AGENT_* 설정, SHA-256 캐시
├── pdf_context.py / fast_vector_tables.py    # 단일 패스 PyMuPDF 및 BFS 병합표
├── parsers.py / borderless_tables.py / fusion.py / page_reparse.py / docling_parser.py
├── format_parsers.py / ocr.py                # 오피스/데이터 어댑터 및 다중 OCR (Vision/Tesseract/Surya/VLM)
├── evaluation.py / verification.py / invariants.py / table_metrics.py / toc.py / judge.py
├── document_ir.py / figures.py               # 좌표 근거 Document IR (<문서>.ir.json) 및 그림 크롭
├── workflow.py / workflow_state.py           # LangGraph 수리 루프 및 롤백 가드
└── repair.py / llm_repair.py / visual_repair.py / reporting.py / tracing.py / llm_usage.py
benchmarks/   golden/   tests/ (328개)   docs/EXAMPLES.ko.md
```

## 개발 및 테스트

```bash
uv sync --extra dev
uv run --extra dev pytest -q   # 328개 테스트, 오프라인, 약 3초
```

## 라이선스

[MIT](LICENSE)
