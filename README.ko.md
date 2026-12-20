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
  <img src="https://img.shields.io/badge/Mode-Offline%20Keyless%20%7C%20Optional%20VLM-1f2937.svg" alt="Offline Keyless or Optional VLM">
</p>

<p align="center">
  <a href="#실제-파싱-결과">실제 파싱 결과</a> ·
  <a href="#30초-빠른-시작">빠른 시작</a> ·
  <a href="#벤치마크">벤치마크</a> ·
  <a href="#복잡한-실전-pdf-파싱-사례">복잡한 PDF</a> ·
  <a href="#동작-구조">아키텍처</a> ·
  <a href="#지원-포맷-및-cli">CLI</a>
</p>

---

**Parse Everything**은 PDF, 스캔 이미지, 오피스 문서를 Markdown과 구조화된 JSON으로 변환합니다. 검색 색인을 만들기 전에 셀 좌표와 OCR 후보를 대조하고 검토가 필요한 문서를 골라낼 수 있습니다.

## 실제 파싱 결과

[다섯 사례의 출력 발췌 JSON](docs/examples/outputs.json) · [CLI 예시 12종](docs/EXAMPLES.ko.md)

### 삼성전자 · 이미지에서 영업이익 행 복원

[연결 손익계산서 · 22쪽](https://images.samsung.com/kdp/ir/general-meeting/2025_SEC_Reference_Material_kor_03_00.pdf#page=22)

![두 기간의 병합 머리글과 영업이익 금액이 있는 원본 표](docs/examples/income.png)

전체 페이지를 2배 크기 PNG로 변환해 입력했습니다. 위는 해당 부분입니다. 두 열에 걸친 기간 제목을 유지하고 처음 읽은 값과 최종 선택값을 함께 기록합니다.

| 셀 (0부터 시작) | Tesseract | 선택한 텍스트 | 선택 근거 |
|---|---|---|---|
| [5, 0] | `Vise 809` | `IV. 영 업 이 익` | `recognizer` |
| [5, 2] | `32,725,961` | `32,725,961` | `agreement` |
| [5, 4] | `6,566,976` | `6,566,976` | `agreement` |

금액 단위는 백만원입니다. 이미지 표 결과에는 `review_required: true`가 남습니다.

<details>
<summary>행 이름의 좌표와 OCR 후보 두 개 보기</summary>

```json
{
  "row": 5,
  "column": 0,
  "rowspan": 1,
  "colspan": 1,
  "header": false,
  "bbox": [
    74.61,
    404.16,
    299.6,
    431.14
  ],
  "text": "IV. 영 업 이 익",
  "ocr": {
    "original": "Vise 809",
    "alternatives": [
      [
        "IV. 영 업 이 익",
        0.9723
      ],
      [
        "IV. 영 업 이 익",
        0.9483
      ]
    ],
    "selection": "recognizer"
  }
}
```

</details>

### 해양수산부 · 항만시설별 허가 현황과 검토 판정

[2024년 비관리청 항만개발사업 시행허가 현황 · 2쪽](https://www.mof.go.kr/jfile/readDownloadFile.do?fileType=MOF_ARTICLE&fileTypeSeq=60671&fileNum=1#page=2)

![합계와 지방청·지자체별 건수 및 금액이 있는 원본 표](docs/examples/ports.png)

한 페이지의 두 번째 표에서 기관별 건수와 금액을 나누고 원본의 대시를 보존했습니다. 금액 단위는 백만원입니다. 셀 유사도가 낮아 이 페이지는 검토 대상으로 분류됐습니다.

| 구 분 | 합 계 / 건수 | 합 계 / 금액 | 지방청 / 건수 | 지방청 / 금액 | 지자체 / 건수 | 지자체 / 금액 |
| --- | --- | --- | --- | --- | --- | --- |
| 1. 외곽시설 | 1 | 537 | 1 | 537 | - | - |
| 2. 임항교통시설 | 2 | 3,544 | 1 | 3,466 | 1 | 78 |
| 3. 계류시설 | 11 | 225,299 | 8 | 207,057 | 3 | 18,242 |

```json
{
  "decision": "human_review",
  "auto_processable": false,
  "confidence": 0.8434,
  "review_priority": "medium",
  "review_reasons": [
    "low_table_cell_similarity"
  ]
}
```

### 미국 고용 통계 · 같은 달의 두 열 구분

[미국 노동통계국, 표 A-1 · 14쪽](https://www.bls.gov/news.release/archives/empsit_01052024.pdf#page=14)

![계절조정 전후에 각각 등장하는 2023년 12월 열](docs/examples/employment.png)

2023년 12월 경제활동인구는 계절조정 전과 후가 다릅니다. 상위 제목과 월을 결합한 Markdown 출력에서 10개 열 중 3개만 골랐습니다. 인원은 천 명 단위이고 참가율은 %입니다.

| Employment status, sex, and age | Not seasonally adjusted / Dec. 2023 | Seasonally adjusted / Dec. 2023 |
| --- | --- | --- |
| TOTAL / Civilian noninstitutional population | 267,991 | 267,991 |
| TOTAL / Civilian labor force | 166,661 | 167,451 |
| TOTAL / Participation rate | 62.2 | 62.5 |

<details>
<summary>현대글로비스 · 연결 손익계산서의 Document IR 보기</summary>

[현대글로비스 연결 손익계산서 · 13쪽](https://www.glovis.net/upload/files/2025/06/c84ddc36-dcf5-4ee8-9007-f2ca63b863db.pdf#page=13)

한 쪽만 잘라 입력했으므로 IR의 페이지 번호는 1입니다. 금액 단위는 원이며 첫 다섯 행을 발췌했습니다.

```json
{
  "table_id": "p1-t1",
  "pages": [
    1
  ],
  "bbox": [
    50.0,
    146.0,
    545.0,
    486.0
  ],
  "headers": [
    "과 목",
    "주석",
    "제 24 기",
    "제 23 기"
  ],
  "rows": [
    [
      "I. 매출액",
      "26,30,32",
      "28,407,374,301,315",
      "25,683,197,164,064"
    ],
    [
      "II. 매출원가",
      "23,26",
      "25,957,178,819,827",
      "23,591,728,438,829"
    ],
    [
      "III. 매출총이익",
      "",
      "2,450,195,481,488",
      "2,091,468,725,235"
    ],
    [
      "IV. 판매비와관리비",
      "22,23",
      "697,328,039,262",
      "537,436,215,148"
    ],
    [
      "V. 영업이익",
      "",
      "1,752,867,442,226",
      "1,554,032,510,087"
    ]
  ]
}
```

</details>

<details>
<summary>수산물 수출 통계 · 반복된 머리글과 품질 검사 결과 보기</summary>

[해양수산부 수산물 수출실적 누계 · 2쪽](https://www.mof.go.kr/jfile/readDownloadFile.do?fileType=MOF_ARTICLE&fileTypeSeq=69487&fileNum=1#page=2)

첫 세 열의 제목이 모두 구분으로 추출됐습니다. 아래에 실제 출력을 그대로 남겼습니다.

| 구분 | 구분 | 구분 | 2025년 (1~10월) | 2026년 (1~10월) | 비중 | 증감 | 증감률 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 전체 | 구분 | 물량 | 61.0 | 64.4 | 100.0% | 3.4 | 5.5% |
| 전체 | 구분 | 금액 | 27.1 | 30.3 | 100.0% | 3.2 | 11.9% |
| 김 | 구분 | 물량 | 3.2 | 3.3 | 5.1% | 0.1 | 3.7% |
| 김 | 구분 | 금액 | 9.6 | 9.6 | 31.7% | 0.1 | 0.7% |

```json
{
  "decision": "human_review",
  "auto_processable": false,
  "confidence": 0.7867,
  "review_priority": "medium",
  "review_reasons": [
    "quality_gate_failed"
  ]
}
```

</details>

<details>
<summary>추가 OCR 예시 · 회전된 처방전과 손글씨 처방전</summary>

<p align="center">
  <img src="docs/images/showcase/card_rx_hook.png" alt="270도 회전 처방전: Tesseract 30mg->30078 오인식을 도메인 불변식이 차단 vs Apple M5 Vision 0.57초 무편집 출력 자동 승인" width="100%">
</p>

<p align="center">
  <img src="docs/images/showcase/card_real_rx_photo.png" alt="실제 구겨진 손글씨 처방전 사진(Wikimedia): Tesseract와 Apple M5 Vision 무편집 출력 비교 및 안전한 human_review 격리" width="100%">
</p>

</details>

---

## 30초 빠른 시작

Python 3.11+와 [uv](https://docs.astral.sh/uv/)만 있으면 됩니다. 설치 후 기본 파서는 API 키 없이 로컬에서 실행됩니다.

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev
# macOS: 사진·스캔본용 Apple Vision Neural Engine OCR 활성화
uv sync --extra dev --extra mac-ocr
```

[이미지 표 인식 설치와 사용법](docs/image-tables.md) · 로컬 Table Transformer와 선택적 OCR로 PDF 및 스캔 이미지에서 병합 셀과 좌표를 추출합니다.

### 이미지 표 직접 실행하기

Tesseract와 한국어·영어 언어 데이터를 먼저 설치합니다. 첫 명령은 고정된 버전의 모델을 받습니다. 삼성전자 예시는 원본 22쪽 전체를 2배로 렌더링한 `page.png`를 사용합니다.

[원본 PDF](https://images.samsung.com/kdp/ir/general-meeting/2025_SEC_Reference_Material_kor_03_00.pdf)를 `samsung.pdf`로 저장하세요.

```bash
uv run python -c "import fitz; doc=fitz.open('samsung.pdf'); doc[21].get_pixmap(matrix=fitz.Matrix(2,2)).save('page.png')"
uv run --extra image-tables --extra cell-ocr parsing-image-tables --models "$HOME/.cache/parse-everything/tatr" --download --download-korean
uv run --extra image-tables --extra cell-ocr parsing-image-tables --models "$HOME/.cache/parse-everything/tatr" --ocr-lang kor+eng page.png > cells.json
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

### 다국어 이미지 표 평가

두 집단에 동일한 영어 OCR 설정을 적용했습니다. 관계 검사는 목표 셀과 정답에 지정된 이웃 셀 또는 머리글까지 모두 일치해야 통과합니다.

| 최초 평가 | 셀 텍스트 | 셀과 관계 |
|---|---:|---:|
| 개발 25쪽 | 137/139 (98.6%) | 130/139 (93.5%) |
| 최초 평가까지 따로 둔 25쪽 | 90/116 (77.6%) | 80/116 (69.0%) |

오류를 검토한 뒤 같은 자료에서 관계 일치가 각각 131/139건, 81/116건으로 늘었습니다. 새로운 문서의 예상 성능은 최초 평가 결과를 참고하세요.

[전후 비교](benchmarks/results/english_cells.json) · [공개 PDF 1,000쪽과 읽기 순서 평가](benchmarks/results/independent.md) · [한국어 재무표 결과](benchmarks/results/korean_images.json)

[PDF와 이미지 추가 평가](benchmarks/results/generalization.md)에서 기존 표본의 읽기 순서 검사 통과 건수는 448개 중 99개에서 126개로 늘었습니다. 이미지 표 25쪽을 추가로 평가한 결과 관계 일치는 145개 중 81개에서 82개로 늘었습니다.

[영역별 처리와 오답 분석](benchmarks/results/region_routing.md) · 같은 표 이미지 25장에 검색 가능한 PDF 캡션을 추가한 실험에서 관계 일치가 145건 중 64건에서 79건으로 늘었습니다. fast-pdf 본문에서 텍스트가 없는 이미지 영역은 `--region-ocr`로 읽을 수 있습니다.

[모델별 평가와 실행 방법](benchmarks/results/model_pipeline.md) · 선택형 레이아웃 분석으로 제외 문구 검사가 515건 중 216건에서 338건으로 늘었습니다. 추가 표 이미지 25쪽에서 관계 일치는 171건 중 87건에서 89건으로 늘었습니다.

### 문서 보존과 검토 기준

저장소의 합성 PDF 6건에서 텍스트 오류율과 제목 F1을 평가하고, 그중 표가 있는 4건에서 TEDS를 계산합니다. 실제 사용자 문서의 정확도는 별도 측정이 필요합니다.

- 100페이지 스트레스 테스트는 표 100개, 지역별 행 300개와 합계 300개를 확인합니다.
- 오류 주입 테스트는 수심이 뒤바뀐 경우, 부호·백분율·소수점이 사라진 경우에 검토 요청을 확인합니다. 기준 표와 행·열을 유일하게 대응할 수 있을 때 적용됩니다. 기본 기준 표 범위는 앞 40페이지입니다.
- 기존 42건 보고서는 합성 자료가 포함된 과거 기록입니다. 과거의 합계 검사 270건 통과에는 누락된 표 10개가 반영되지 않았습니다.

[로컬 API와 진단 실행법](docs/integrity.md)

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
benchmarks/   golden/   tests/   docs/EXAMPLES.ko.md
```

```bash
uv run --extra dev pytest -q
uv run python benchmarks/run_four_criteria_eval.py   # GT + 100p 스트레스 + 오탐 함정
uv run python benchmarks/run_expanded_validation.py --mode core
```

</details>

## 라이선스

[MIT](LICENSE)
