<p align="center">
  <a href="README.md">English</a> · <a href="README.ko.md">한국어</a>
</p>

<h1 align="center">Parse Everything</h1>

<p align="center">
  <strong>틀렸을 때 스스로 멈추는 고속 문서 파싱 파이프라인.</strong><br/>
  PDF · 오피스 · 카메라 사진을 RAG용 Markdown과 좌표 근거 JSON IR로 변환하고,<br/>
  숫자·표·OCR 신뢰도를 자동 검산해 조용한 오탐이 프로덕션으로 넘어가는 것을 차단합니다.
</p>

<p align="center">
  <a href="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml"><img src="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB.svg" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Tests-328%20passed-2ea44f.svg" alt="328 Tests Passed">
  <img src="https://img.shields.io/badge/Mode-Local%20Keyless%20%7C%20Optional%20VLM-1f2937.svg" alt="Local Keyless or Optional VLM">
</p>

<p align="center">
  <a href="#모든-rag-파이프라인이-숨기고-있는-문제">왜 필요한가</a> ·
  <a href="#실제-파싱-결과-가장-어려운-구간">실제 파싱 결과</a> ·
  <a href="#벤치마크">벤치마크</a> ·
  <a href="#빠른-시작">빠른 시작</a> ·
  <a href="#동작-구조">동작 구조</a> ·
  <a href="#지원-포맷-및-cli">CLI &amp; 포맷</a>
</p>

---

## 모든 RAG 파이프라인이 숨기고 있는 문제

대부분의 문서 파서는 결과가 망가져도 **아무 경고 없이 성공**을 반환합니다.

- 재무표에서 행 하나가 빠져 `100 + 200 + 300`의 합계가 `900`으로 나와도 그대로 벡터 DB에 적재됩니다.
- 2단 논문 본문 순서가 뒤섞이거나, 여러 페이지에 걸친 표가 반으로 쪼개집니다.
- Tesseract OCR은 `Ambroxol 30mg Tablet`을 `Ambroxol 30078 Tablet`으로 잘못 읽고도 **신뢰도 90.5%**를 출력합니다.
- 스캔 이미지만 담긴 PDF에서 표지 제목 한 줄만 뽑고도 자체 텍스트 커버리지 `0.95`로 통과합니다.

**Parse Everything은 속도와 신뢰성을 동시에 해결합니다.** 단일 패스 네이티브 PDF 엔진(중앙값 **15.1 ms**, 100p 표 문서 **640 pages/sec**)으로 파싱한 뒤 **13개 결정적 검증 및 도메인 불변식 가드**로 전수 검산하고, 수리 후 점수가 떨어지면 자동 롤백하며, 위험한 문서만 정확한 사유와 함께 `human_review`로 분리합니다.

```console
# OCR이 깨진 처방전 (신뢰도 90.5%지만 "30mg" -> "30078" 오인식)
Decision: human_review (priority=high, reasons=clinical_dosage_invariant_violation)

# 같은 270도 회전 처방전을 Apple Vision으로 처리 (0.57s, 오타 0개)
Decision: auto_accept  (confidence=1.000, priority=none)

# 15페이지 Transformer 논문 (0.97s, 표 10개, 헤더-수치 쌍 195개, 그림 2개)
Decision: auto_accept  (confidence=0.949, priority=none)
```

---

## 실제 파싱 결과: 가장 어려운 구간

기존 단발 파서가 가장 자주 깨지는 실제 문서 구간을 무편집 출력으로 비교했습니다.

### 1. 다단 병합 헤더 + 5페이지에 걸친 분할 기술 표
**입력**: `CO-OPS_Measurement_Spec.pdf` (NOAA, 12페이지) — 5개 열을 가로지르는 2단 병합 헤더, 셀 내부 다중 불릿, 그리고 반복 바닥글을 끼고 **1~5페이지에 걸쳐 이어지는 대형 표**.
**실측 결과**: `0.56 s` · `5페이지 -> 1개 연속 표 병합` · `헤더-수치 바인딩 1.000` · `298개 헤더-수치 쌍`

<table>
<tr>
<td width="44%" valign="top">
<strong>원본 PDF (5페이지 표 중 1페이지)</strong><br/><br/>
<img src="docs/images/showcase/coops_p1.png" alt="NOAA CO-OPS 1페이지 병합 헤더 표 원본">
</td>
<td width="56%" valign="top">
<strong>실제 파싱 결과 (발췌)</strong>

```markdown
## Section 1: NWLON, PORTS and Short Term Water Level Sensors

| ... / Measurement Parameter | ... / Sensor Type | ... / Sensor Manufacturer & Model | ... / Estimated Accuracy |
| --- | --- | --- | --- |
| Water Level (Primary) | Air Acoustic Sensor Mounted in Protective Well | Aquatrak3003-XCR-4 Model 3000 Transducer with Model 4110 Controller | Relative to Datum ± 0.02 m (Individual) ± 0.005 m (monthly means) |
| Water Level (Primary) | Pressure - Dual Orifice Bubbler | Two (2) Paroscientific Digiquartz® Intelligent Transmitters - Model # 6000-30G | Relative to Datum ± 0.02 m (Individual) ± 0.005 m (monthly means) |
| ... (2~5페이지 반복 바닥글 제거 후 나머지 14행 연속 병합) |
```

- BFS `colspan`/`rowspan` 평탄화로 상위 헤더와 하위 열 이름의 연결을 유지합니다.
- 페이지 경계의 반복 바닥글(`Updated 12/2025`, `Page N`)을 제거하고 하나의 표로 잇습니다.

</td>
</tr>
</table>

### 2. 한국어 HWP 변환 PDF: 통계 표 + 내장 차트 자동 크롭
**입력**: `coastal-hazard-report-sample.pdf` (24페이지) — 한글(HWP)에서 PDF로 변환된 공공 보고서로, 일반 파서에서는 문단 줄바꿈이 조각나고 내장 차트가 누락되기 쉽습니다.
**실측 결과**: `0.315 s` · `TEDS-lite 1.000` · `표 15개 / 헤더-수치 쌍 366개` · `그림 7개 자동 크롭` · `Decision: auto_accept`

<table>
<tr>
<td width="44%" valign="top">
<strong>원본 PDF (11페이지)</strong><br/><br/>
<img src="docs/images/showcase/kr_p11.png" alt="한국어 연안재해 보고서 11페이지 표와 차트">
</td>
<td width="56%" valign="top">
<strong>실제 파싱 Markdown + 자동 크롭된 그림</strong>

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

## 4.2 고위험 지역 요인 프로파일
```

<strong>자동 추출된 <code>figures/p11_fig1.png</code>:</strong><br/>
<img src="docs/images/showcase/kr_p11_fig1.png" width="320" alt="11페이지에서 자동 크롭된 차트">

</td>
</tr>
</table>

### 3. 270도 회전된 한·영 처방전 사진: OCR + 고신뢰 오탐 차단
**입력**: 옆으로 270도 누운 한·영 혼합 처방전 이미지 (`500mg`, `650mg`, `30mg` 약물 용량 포함).

<table>
<tr>
<td width="38%" valign="top">
<strong>원본 270도 회전 입력 이미지</strong><br/><br/>
<img src="docs/images/showcase/rx_rotated.png" alt="270도 회전된 한영 처방전 이미지">
</td>
<td width="62%" valign="top">
<strong>Tesseract (4.47 s · 신뢰도 90.5% — 고신뢰 오탐 적발!)</strong>

```text
3. Ambroxol 30078 Tablet | 18/19 | 1 일 3 회 | 5 일 분
-> Decision: human_review (priority=high)
-> Reasons:  clinical_dosage_invariant_violation
```
OCR 평균 신뢰도가 **90.5%**로 높게 나와도, 도메인 불변식이 `30mg -> 30078` 손상을 적발해 자동 처리를 차단합니다.

<strong>Apple M5 Vision (0.57 s · 신뢰도 100.0% — 오타 0개)</strong>

```text
처방전 (MEDICAL PRESCRIPTION)
발행기관: 서울중앙내과의원 (Seoul Central Clinic)
교부일자: 2026-05-12 | 환자성명: 홍길동 (Hong Gil Dong)
질병분류기호: J03.9 (Acute Tonsillitis)
1. Amoxicillin 500mg Capsule | 1회 1캡슐 | 1일 3회 | 7일분
2. Acetaminophen 650mg Tablet | 1회 1정 | 1일 3회 | 5일분
3. Ambroxol 30mg Tablet | 1회 1정 | 1일 3회 | 5일분
-> Decision: auto_accept (confidence=1.000, priority=none)
```

</td>
</tr>
</table>

---

## 벤치마크

<p align="center">
  <img src="docs/images/showcase/benchmark_chart.svg" alt="Parse Everything 속도 및 정식 TEDS 표 정확도 비교 차트">
</p>

### 단발 오픈소스 파서 대비 더 빠르고 더 정확합니다

`src/` 코드와 완전히 분리된 외부 지표([benchmarks/independent_metrics.py](benchmarks/independent_metrics.py))로 6종 Ground-Truth PDF(중첩 헤딩, 한·영 보고서, 괘선 표, 무괘선 표, 2페이지 분할 표, 혼합 보고서)를 비교했습니다.

| 엔진 | Mean CER (낮을수록 우수) | Mean WER (낮을수록 우수) | 정식 TEDS (높을수록 우수) | Heading F1 (높을수록 우수) | 중앙 소요 시간 |
|---|---:|---:|---:|---:|---:|
| **Parse Everything (`fast-pdf`, 오프라인)** | **0.0000** | **0.0000** | **1.0000** | **0.9333** | **15.1 ms** |
| [markitdown](https://github.com/microsoft/markitdown) | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 90 ms (`6.0배` 느림) |
| [pymupdf4llm](https://github.com/pymupdf/pymupdf4llm) | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 150 ms (`9.9배` 느림) |
| [opendataloader-pdf](https://github.com/opendataloader-project/opendataloader-pdf) | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 280 ms (`18.5배` 느림) |

### 6개 모달리티 · 실전 42종 종합 검증

Apple M5 오프라인 키리스 환경 실측 — 42개 개별 문서 전체 결과는 **[benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)**([원본 JSON](benchmarks/results/expanded_validation_results.json))에서 확인할 수 있습니다.

| 검증 스위트 | 케이스 | 속도 / 처리량 | 추출 품질 & 구조 | 안전성 / HITL 결과 |
|---|---:|---|---|---|
| **실제 공개 PDF** *(178p: 한국 EIA/재해, NOAA, arXiv Transformer/BERT/Docling, 미국 IRS 1040, NIST AI RMF·SP 800-218)* | 10 | 콜드 `19.1 s` · 4워커 `13.2 s` (`13.5 p/s`) · **`--cache` `91.9 ms` (208배, 최대 478배↑)** | 평균 점수 `0.859`, 커버리지 **`97.1%`**, 수치 보존 **`94.7%`**, IR 표 `62개`, 헤더-수치 쌍 `3,292개`, 그림 `20개` | `5건 auto_accept` / `5건 human_review` *(IRS 1040 체크박스 양식 등 정직하게 격리)* |
| **오피스 & 구조화 데이터** *(`.docx`, `.xlsx`, `.pptx`, `.odt`, `.csv` cp949, `.html`, `.yaml`, `.xml`)* | 8 | 평균 **`2.89 ms`** | 평균 점수 **`0.972`**, 커버리지 **`100.0%`** | **`8 / 8` `auto_accept`** (자동처리율 `100%`) |
| **카메라 사진 & 스캔** *(Wikimedia 실제 사진 6종: 처방전·영수증·1868 원장·송장 + 회전/합계 함정 3종)* | 9 | Apple Vision **`0.17~2.06 s`** *(Tesseract 대비 최대 **7.8배↑**)* | 270도 회전 한·영 처방전 **`0.63 s` / 100% / 오타 0개**, 스페인 송장 `100%`, 1868 원장 `98.0%` | 손글씨·도트영수증·고딕체 및 Tesseract `30mg->30078`·합계 오류 송장(`91.3%` 신뢰도) 전부 `human_review (high)` 차단 |
| **적대적 오탐 함정** *(래스터 맹점, 헤더 유실, 읽기 순서, 합계 불일치, 처방전 용량 손상, OCR 자기비교)* | 8 | 체크당 `< 5 ms` | 구조 + 도메인 불변식 가드 | **`8 / 8` 적발 (오탐률 `0.0%`)** |
| **외부 Ground-Truth PDF** | 6 | 합계 **`97 ms`** (중앙 `15.1 ms`, **21.2배↑**) | CER/WER **`0.0000`**, TEDS **`1.0000`**, Heading F1 **`0.9333`** | `6 / 6` 검증 완료 |
| **100페이지 표 스트레스 PDF** | 1 | **콜드 `0.156 s` (`640.2 p/s`)** · **`--cache` `18.1 ms`** | 표 합계 산술 불변식 **`270 / 270`** 전수 통과 | `auto_accept` |

<details>
<summary>상세 벤치마크 및 과거 실험 기록 (EIA 비교, LLM 풀 루프 트레이드오프, 사람 라벨 파일럿)</summary>

- **42종 전체 문서별 상세 결과표**: [benchmarks/results/EXPANDED_VALIDATION.md](benchmarks/results/EXPANDED_VALIDATION.md)
- **키리스 융합 vs LLM+비전 풀 루프 트레이드오프** (NOAA, 화성진안 31p EIA, KIOST 117p): [benchmarks/results/RESULTS.md](benchmarks/results/RESULTS.md) — 건강한 표(`TEDS >= 0.8`) 비전 게이트로 실행 시간을 `5.8배` 단축하면서 손상된 한국어 EIA 표에서는 `+0.098` 품질 향상 유지.
- **사람 라벨 골든 파일럿** (실제 문서 10건): [golden/PILOT_FINDINGS.md](golden/PILOT_FINDINGS.md) — LLM judge `ρ=+0.73`, 종합 점수 `ρ=+0.69` 상관 검증. 분할 표 병합, 래스터 맹점 가드, Apple Vision 한국어 OCR, 헤딩 계층 감점의 설계 근거.
- **실제 문서 CLI 예시 및 갤러리 (12종)**: [docs/EXAMPLES.ko.md](docs/EXAMPLES.ko.md)

</details>

---

## 빠른 시작

Python 3.11+와 [uv](https://docs.astral.sh/uv/)가 필요합니다. **API 키 없이 100% 오프라인으로 동작**합니다.

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev

# macOS: 사진·스캔본용 Apple Vision Neural Engine OCR 활성화
uv sync --extra dev --extra mac-ocr
```

### CLI

```bash
# 단일 PDF 파싱 -> .md, .ir.json, .json, figures/ 생성
uv run parsing-agent examples/dredging_plan.pdf --output-dir outputs/demo

# 폴더 단위 4워커 병렬 처리 + SHA-256 콘텐츠 해시 캐시
uv run parsing-agent docs/*.pdf --workers 4 --cache

# 처방전·영수증 사진 파싱 (이미지 입력 시 OCR 자동 활성)
uv run --extra mac-ocr parsing-agent photo.jpg

# 저신뢰 손글씨만 로컬 VLM(MLX-VLM / vLLM / Ollama) 또는 OpenAI로 2차 에스컬레이션
uv run --extra mac-ocr parsing-agent photo.jpg --ocr-vlm-base-url http://localhost:8000/v1
# 또는: export OPENAI_API_KEY=sk-...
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

<details>
<summary>출력 예시: Markdown + 좌표 근거 Document IR JSON</summary>

**`outputs/demo/dredging_plan.md`**
```markdown
# 제5장 저감방안

공사 시 발생하는 부유사 확산을 저감하기 위하여 오탁방지막을 설치한다. 설치 구간과 규격은 아래 표와 같다.

| 구간 | 연장(m) | 형식 |
| --- | --- | --- |
| 북측 호안 | 320 | 고정식 |
| 남측 개구부 | 180 | 이동식 |
```

**`outputs/demo/dredging_plan.ir.json`** *(발췌)*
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

## 기존 단발 파서 vs Parse Everything

| 실무 장애 유형 | 기존 단발 파서 | Parse Everything |
|---|---|---|
| **병합 헤더 · 다중페이지 표** | 상위 헤더 유실, 페이지 경계에서 표 분리 | BFS 벡터 병합 셀 평탄화 + 페이지 경계 표 자동 병합 |
| **재무 · 통계표 합계 오류** | 산술 검증 없음 | `합계`/`소계`/`Total` 행과 본문 셀 합계 자동 검산 |
| **처방전 용량 OCR 오인식** | 평균 신뢰도가 높으면 그대로 통과 | 도메인 불변식으로 단위 손상(`30mg -> 30078`) 즉시 적발 |
| **회전된 사진 · 의사 손글씨** | 실패하거나 깨진 텍스트에 `1.0` 점수 부여 | 0/90/180/270도 자동 회전, 단어 신뢰도 집계, VLM 또는 `human_review` 라우팅 |
| **잘못된 수리 · 환각 패치** | 검증 없이 덮어쓰기 | 모든 수리 전후 재채점, 성능 저하 시 **즉시 이전 결과로 롤백** |
| **출처 추적 RAG 연동** | 평면 Markdown만 출력 | `(page, bbox, parent_heading_id)` + `header_numeric_pairs` IR 및 `figures/` 출력 |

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
1. **`<문서>.md`** — 다중페이지 표가 병합되고 그림 링크가 연결된 Markdown
2. **`<문서>.ir.json`** — 페이지·bbox·상위 헤딩·표 `header_numeric_pairs`가 구조화된 Document IR
3. **`<문서>.json`** — 점수 궤적, 13개 검증/불변식 결과, `human_review_decision`, 수리·롤백 이력, 토큰 사용량
4. **`figures/`** — PDF 내 차트·그림 자동 크롭 이미지

---

## 지원 포맷 및 CLI

| 카테고리 | 지원 포맷 | 기본 처리 경로 |
|---|---|---|
| **PDF** | `.pdf` (디지털, 다단, 병합표, 스캔본) | `fast-pdf` -> 필요 시 `opendataloader-pdf` / `layout-first-pdf` / `docling` 융합 및 결함 페이지 재파싱 |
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
<summary>미리보기: 실제 문서 파싱 갤러리 (한국 EIA PDF · NOAA XLSX)</summary>

**PDF — 화성진안 환경영향평가 요약문**

<img src="docs/images/formats/pdf_original.jpg" width="460" alt="사업지구 위치도와 현황 사진이 실린 요약문 페이지">

**XLSX — NOAA 어업 모니터링**

<img src="docs/images/formats/xlsx_original.jpg" width="680" alt="NOAA 모니터링 스프레드시트 첫 시트">

12종 CLI 무편집 실행 및 비교 갤러리: **[docs/EXAMPLES.ko.md](docs/EXAMPLES.ko.md)**

</details>

---

## 프로젝트 구조 및 테스트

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

## 라이선스

[MIT](LICENSE)
