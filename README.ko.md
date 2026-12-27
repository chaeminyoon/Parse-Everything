<p align="center">
  <a href="README.md">English</a> · <a href="README.ko.md">한국어</a>
</p>

<h1 align="center">Parse Everything</h1>

<p align="center">
  <a href="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml"><img src="https://github.com/chaeminyoon/Parse-Everything/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB.svg" alt="Python 3.11+">
</p>

PDF, 스캔 문서, 오피스 파일을 Markdown과 좌표 근거가 포함된 JSON(`DocumentIR`)으로 변환하는 문서 파서입니다. 파싱 직후 숫자 보존율, 헤더-수치 결합, 표 열 일관성, 읽기 순서를 결정적으로 검사해 각 문서를 `auto_accept` 또는 `human_review`로 분류합니다. API 키 없이 로컬에서 동작하며, 선택적 LLM judge와 VLM 에스컬레이션은 기본 비활성 상태입니다.

## 실제 파싱 결과

### Attention Is All You Need (Table 4, 10쪽)

원본: [arXiv:1706.03762](https://arxiv.org/pdf/1706.03762) (15쪽).

![Attention Is All You Need의 Table 4 원본](docs/examples/attention_table4.png)

`fast-pdf` 출력 결과 (15쪽 전체 `709 ms`, `auto_accept`, `169 / 169` 요소에 bbox 좌표 기록):

| Parser | Training | WSJ 23 F1 |
| --- | --- | --- |
| Vinyals & Kaiser el al. (2014) [37] | WSJ only, discriminative | 88.3 |
| Petrov et al. (2006) [29] | WSJ only, discriminative | 90.4 |
| Zhu et al. (2013) [40] | WSJ only, discriminative | 90.4 |
| Dyer et al. (2016) [8] | WSJ only, discriminative | 91.7 |
| Transformer (4 layers) | WSJ only, discriminative | 91.3 |
| Zhu et al. (2013) [40] | semi-supervised | 91.3 |
| Huang & Harper (2009) [14] | semi-supervised | 91.3 |
| McClosky et al. (2006) [26] | semi-supervised | 92.1 |
| Vinyals & Kaiser el al. (2014) [37] | semi-supervised | 92.1 |
| Transformer (4 layers) | semi-supervised | 92.7 |
| Luong et al. (2015) [23] | multi-task | 93.0 |
| Dyer et al. (2016) [8] | generative | 93.3 |

`el al.` 오타는 원본 PDF에 그대로 들어 있습니다. 동일 15쪽 PDF를 같은 머신에서 오프라인으로 비교한 결과:

| 파서 | 소요 시간 (15쪽) | Table 1 (6쪽) | Table 4 (10쪽) |
| --- | ---: | --- | --- |
| Parse Everything (`fast-pdf`) | 709 ms | Markdown 표 | 12행 3열 |
| `markitdown` 0.1.10 | 864 ms | 평탄화 텍스트 | 7열 깨짐, 띄어쓰기 손실 |
| `opendataloader-pdf` 2.7.0 | 1,905 ms | 평탄화 텍스트 | 4개 행이 한 셀에 병합, `&amp;` 이스케이프 |
| `pymupdf4llm` 1.27.2.3 | 3,040 ms | Markdown 표 | 4개 행이 `<br>`로 병합, 3~4쪽 다이어그램에 OCR 수행 |

<details>
<summary>Table 4 IR 발췌 (<code>p10-t1</code>)</summary>

```json
{
  "table_id": "p10-t1",
  "pages": [10],
  "bbox": [145.05, 93.95, 466.95, 236.56],
  "provenance": "vector_ruled",
  "headers": ["Parser", "Training", "WSJ 23 F1"],
  "row_count": 13,
  "col_count": 3,
  "cells_2d": [
    { "row": 0, "col": 0, "rowspan": 1, "colspan": 1, "role": "stub_header", "text": "Parser", "bbox": [145.05, 93.95, 296.58, 104.82] },
    { "row": 1, "col": 2, "rowspan": 1, "colspan": 1, "role": "data", "text": "88.3", "bbox": [415.77, 104.82, 466.95, 115.97] }
  ],
  "header_numeric_pairs": [
    {
      "header": "WSJ 23 F1",
      "row_label": "Vinyals & Kaiser el al. (2014) [37] / WSJ only, discriminative",
      "value": "88.3",
      "row_path": ["Vinyals & Kaiser el al. (2014) [37]", "WSJ only, discriminative"]
    }
  ],
  "jev_decision": { "provider": "calibrated-local", "score": 0.9961, "action": "auto_accept", "blocked_hard_reasons": [] }
}
```

</details>

### 미국 노동통계국 US BLS (Table A-1, 14쪽)

원본: [BLS Employment Situation, Jan 5, 2024](https://www.bls.gov/news.release/archives/empsit_01052024.pdf#page=14). 전체 발췌는 [`docs/examples/outputs.json`](docs/examples/outputs.json)에 있습니다.

![계절조정 전후에 각각 등장하는 Dec. 2023 열이 있는 US BLS Table A-1 원본](docs/examples/employment.png)

두 열이 모두 `Dec. 2023` 하위 제목을 공유하지만 각각 `Not seasonally adjusted`와 `Seasonally adjusted` 상위 제목 아래에 있습니다. 출력 열마다 상위 헤더 경로를 보존합니다(10열 중 3열 발췌, `auto_accept`, 신뢰도 `0.9005`):

| Employment status, sex, and age | Not seasonally adjusted / Dec. 2023 | Seasonally adjusted / Dec. 2023 |
| --- | ---: | ---: |
| TOTAL / Civilian noninstitutional population | 267,991 | 267,991 |
| TOTAL / Civilian labor force | 166,661 | 167,451 |
| TOTAL / Participation rate | 62.2 | 62.5 |

공식 발표된 BLS HTML `<th id>` / `<td headers>` 속성과 3개 릴리즈(Tables A-1~A-4, 표 12개, 숫자 셀 4,293개)에 대해 대조한 결과, 기준 커밋 `a5673c6`의 `0 / 4,293`(잘못된 자동 승인 4건)에서 Markdown과 IR 모두 **`4,293 / 4,293` 완전 일치**(오승인 0건)로 개선되었습니다. 값·헤더·행을 뒤바꾼 변조 테스트에서도 `60 / 60`건을 모두 검토 대상으로 탐지했습니다. 상세 내용과 재현 방법은 [`benchmarks/english/README.md`](benchmarks/english/README.md)에 있습니다.

### NOAA CO-OPS 센서 사양서 (12쪽)

<img src="docs/images/showcase/coops_p1.png" width="75%" alt="NOAA CO-OPS 센서 사양서 1쪽">

16행 사양표가 `colspan=5` 배너 행 아래 1쪽부터 5쪽까지 이어집니다. 2단 헤더를 평탄화하고 반복 바닥글(`Updated 12/2025`)을 제거한 뒤 5쪽 표를 `0.56초` 만에 하나의 표로 병합했습니다(헤더-수치 결합 298쌍, `header_binding = 1.0`). 앞 두 행 발췌:

| CO-OPS Sensor Spec... / Measurement Parameter | CO-OPS Sensor Spec... / Sensor Type | CO-OPS Sensor Spec... / Sensor Manufacturer & Model | CO-OPS Sensor Spec... / Estimated Accuracy | CO-OPS Sensor Spec... / Measurement Specifications |
| --- | --- | --- | --- | --- |
| Water Level (Primary) | Air Acoustic Sensor Mounted in Protective Well | Aquatrak 3003-XCR-4 Model 3000 Transducer with Model 4110 Controller | Relative to Datum ± 0.02 m (Individual measurement) ± 0.005 m (monthly means) | Each individual measurement is the average of 181 one-second water level samples, centered on each tenth of an hour, with a three standard deviation outlier rejection test applied. The standard deviation and number of rejected outliers for this average are also reported. (3 minute water level average) |
| Water Level (Primary) | Pressure - Dual Orifice Bubbler | Two (2) Paroscientific Digiquartz® Intelligent Transmitters - Model # 6000-30G | Relative to Datum ± 0.02 m (Individual measurement) ± 0.005 m (monthly means) | Each individual measurement is the average of 36 five-second water level samples, centered on each tenth of an hour, with a three standard deviation outlier rejection test applied. The standard deviation and number of rejected outliers for this average are also reported. (3 minute water level average) |

복잡한 다중 줄 셀에서 `teds_lite`가 `0.691`로 나와 이 파일은 안전하게 `human_review`(`low_table_cell_similarity`, 우선순위 `medium`)로 분류했습니다.

### 한국어 실문서 예시 (삼성전자 손익계산서 · 해양수산부 항만허가)

#### 삼성전자 · 이미지에서 영업이익 행 복원 (`income.png`)

원본: [연결 손익계산서 · 22쪽](https://images.samsung.com/kdp/ir/general-meeting/2025_SEC_Reference_Material_kor_03_00.pdf#page=22) (2배 PNG 변환 후 표 영역 크롭).

![두 기간의 병합 머리글과 영업이익 금액이 있는 삼성전자 손익계산서 원본](docs/examples/income.png)

병합된 기간 제목을 유지하고 1차 OCR 결과와 최종 선택값을 함께 기록합니다(단위: 백만원, 이미지 표 결과에는 `review_required: true` 유지):

| 셀 (0부터 시작) | Tesseract | 선택한 텍스트 | 선택 근거 |
| --- | --- | --- | --- |
| `[5, 0]` | `Vise 809` | `IV. 영 업 이 익` | `recognizer` |
| `[5, 2]` | `32,725,961` | `32,725,961` | `agreement` |
| `[5, 4]` | `6,566,976` | `6,566,976` | `agreement` |

#### 해양수산부 · 항만시설별 허가 현황 (`ports.png`)

원본: [2024년 비관리청 항만개발사업 시행허가 현황 · 2쪽](https://www.mof.go.kr/jfile/readDownloadFile.do?fileType=MOF_ARTICLE&fileTypeSeq=60671&fileNum=1#page=2).

![합계와 지방청·지자체별 건수 및 금액이 있는 해양수산부 항만허가 원본](docs/examples/ports.png)

기관별 건수·금액 열을 나누고 원본 대시(`-`)를 보존했으며(단위: 백만원), 셀 유사도가 낮아 `human_review`(`low_table_cell_similarity`, 신뢰도 `0.8434`)로 라우팅했습니다:

| 구 분 | 합 계 / 건수 | 합 계 / 금액 | 지방청 / 건수 | 지방청 / 금액 | 지자체 / 건수 | 지자체 / 금액 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1. 외곽시설 | 1 | 537 | 1 | 537 | - | - |
| 2. 임항교통시설 | 2 | 3,544 | 1 | 3,466 | 1 | 78 |
| 3. 계류시설 | 11 | 225,299 | 8 | 207,057 | 3 | 18,242 |

### 스캔 PDF · 래스터 표 이미지 (텍스트 레이어 0)

`--image-table-models` 옵션을 지정하면 로컬 Table Transformer 탐지·구조 인식과 PP-OCRv5 셀 OCR(macOS에서는 선택적 Apple Vision 셀 복구 포함)을 실행합니다. 주변 캡션과 본문을 보존한 채 평탄화된 OCR 표 줄만 제자리에서 2D Markdown 표로 교체하며, 영문 전용 페이지는 영문 셀 파이프라인으로 자동 라우팅합니다.

#### `+3.5°` 기울어진 *Attention Is All You Need* 스캔본 (Table 4, 10쪽, 200 DPI)

![+3.5도 기울어진 스캔 페이지 위에 역회전 투영된 39개 셀 bbox 오버레이](docs/examples/scan_attention_skew_bbox.png)

텍스트 레이어가 전혀 없는 스캔 PDF에서 자동 기울기 보정(`3.6°`) + 로컬 TATR + 영문 PP-OCRv5로 39개 셀 박스를 기울어진 원본 위에 역회전 투영하고 본문을 유지했습니다(`GriTS_Top 1.0000`, `GriTS_Con 0.9938`, `True TEDS 0.9954`). 같은 스캔 파일에서 `pymupdf4llm` 1.27.2.3은 `0.0000`을 기록했습니다.

<details>
<summary>스캔본 원문 Markdown 출력 및 <code>pymupdf4llm</code> 비교</summary>

```markdown
| Parser | Training | WSJ 23 F1 |
| --- | --- | --- |
| Vinvals & Kaiser el al. (2014) [37] | WSJ only, discriminative | 88.3 |
| lPetrov et al. (2006) [29] | WSJ only, discriminative | 90.4 |
| Zhu et al. (2013) [40] | WSJ only, discriminative | 90.4 |
| Dver et al. (2016) [8] | WSJ only, discriminative | 91.7 |
| Transformer (4 layers) | WSJ only, discriminative | 91.3 |
| Zhu et al. (2013) [40] | semi-supervised | 91.3 |
| Huang & Harper (2009)[14] | semi-supervised | 91.3 |
| McClosky et al. (2006) [26] | semi-supervised | 92.1 |
| Vinyals & Kaiser el al. (2014) [37] | semi-supervised | 92.1 |
| Transformer (4 lavers) | semi-supervised | 92.7 |
| Luong et al. (2015) [23] | multi-task | 93.0 |
| Dver et al. (2016) [8] | generative | 93.3 |
```

동일 스캔 파일의 `pymupdf4llm` 1.27.2.3 출력(행과 숫자가 병합됨):

```markdown
VinyalsTransformer & Kaiser el(4 al.la(2014)ers)  [37] semi-supervised 92.1<br>
LuongDyer et al. (2015) [23] multi-task 93.092.7<br>
et al. (2016) [8] generative 93.3<br>
```

</details>

#### US BLS Table A-1 래스터 PNG 직접 입력 (`employment.png`, `--cropped` 미사용)

![BLS employment.png TATR + PP-OCRv5 + Apple Vision 셀 bbox 오버레이](docs/examples/scan_bls_employment_bbox.png)

Apple Vision + TATR + 영문 PP-OCRv5 조합으로 캡션(`Table A-1.`, `[Numbers in thousands]`)을 보존하고, 점선 리더 OCR 노이즈와 잔여 따옴표를 제거했으며, `TOTAL` 배너 행을 `Civilian noninstitutional population`과 분리해 결정적 검증을 통과했습니다(`auto_accept`, `total_score = 0.7458`, `jev = 0.9964`, `text_coverage = 1.0`, `table_preservation = 1.0`, `reading_order = 1.0`):

```markdown
Table A-1. Employment status of the civilian population by sex and age
[Numbers in thousands]

| Employment status, sex, and age | Not seasonally adjusted / Dec. 2022 | Not seasonally adjusted / Nov. 2023 | Not seasonally adjusted / Dec. 2023 | Seasonally adjusted / Dec. 2022 | Seasonally adjusted / Aug. 2023 | Seasonally adjusted / Sept. 2023 | Seasonally adjusted / Oct. 2023 | Seasonally adjusted / Nov. 2023 | Seasonally adjusted / Dec. 2023 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| TOTAL |  |  |  |  |  |  |  |  |  |
| Civilian noninstitutional population | 264,844 | 267,822 | 267,991 | 264,844 | 267,213 | 267,428 | 267,642 | 267,822 | 267,991 |
| Civilian labor force | 164,224 | 167,977 | 166,661 | 164,998 | 167,840 | 167,897 | 167,723 | 168,127 | 167,451 |
| Participation rate | 62.0 | 62.7 | 62.2 | 62.3 | 62.8 | 62.8 | 62.7 | 62.8 | 62.5 |
```

PDF 정답표(`TOTAL / ...` 접두사로 평탄화된 4행)와 비교하면 이미지 모드는 `TOTAL`을 별도 배너 행(5행)으로 두어 `GriTS_Con = 0.8717`, `True TEDS = 0.7897`, 행 정렬 정확 일치 `37 / 40`(헤더 `10 / 10`, 수치 `27 / 27`)입니다.

기타 CLI 예시와 5개 사례 출력 JSON은 [`docs/EXAMPLES.ko.md`](docs/EXAMPLES.ko.md) 및 [`docs/examples/outputs.json`](docs/examples/outputs.json)에서 확인할 수 있습니다.

## 벤치마크

### 정답 PDF 6종 (Ground-truth PDFs)

[`benchmarks/independent_metrics.py`](benchmarks/independent_metrics.py)로 정확한 Levenshtein CER/WER, 표 PDF 4종의 Zhang-Shasha 트리 편집 거리 TEDS, 순서 보존 Heading Tree F1을 측정했습니다. 문서별 상세 표는 [`benchmarks/results/independent_gt_results.md`](benchmarks/results/independent_gt_results.md)와 [`benchmarks/results/four_criteria_results.json`](benchmarks/results/four_criteria_results.json)에 있습니다.

| 파서 | 평균 CER | 평균 WER | 평균 TEDS (표 4종) | 평균 Heading F1 | 중앙 소요 시간 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Parse Everything (`fast-pdf`, 키리스) | 0.0000 | 0.0000 | 1.0000 | 0.9333 | 16.6 ms |
| `pymupdf4llm` | 0.0122 | 0.0123 | 0.8031 | 0.4958 | 150 ms |
| `markitdown` | 0.0129 | 0.0144 | 0.6986 | 0.0000 | 90 ms |
| `opendataloader-pdf` | 0.0137 | 0.0184 | 0.5881 | 0.7694 | 280 ms |

TEDS 격차의 대부분은 `04_borderless_table.pdf`(`1.000` vs `0.860 / 0.821 / 0.000`)와 `05_multipage_split_table.pdf`(`1.000` vs `0.353 / 0.234 / 0.353`)에서 발생했습니다. 이 6건의 생성 PDF는 회귀 테스트용이며 임의 실문서의 정확도 추정치가 아닙니다.

### 스캔 PDF · 표 이미지 6종 (텍스트 레이어 0)

벤치마크 스크립트: [`benchmarks/run_scan_image_benchmark.py`](benchmarks/run_scan_image_benchmark.py). 전체 결과: [`benchmarks/results/scan_image_benchmark.json`](benchmarks/results/scan_image_benchmark.json). Tesseract OCR + 로컬 TATR + PP-OCRv5 + Apple Vision 복구 구성으로 분리된 `GriTS_Top` / `GriTS_Con`([`benchmarks/grits_metrics.py`](benchmarks/grits_metrics.py)) 및 Zhang-Shasha `TEDS`([`benchmarks/independent_metrics.py`](benchmarks/independent_metrics.py))로 채점했습니다.

200 DPI 래스터 스캔 PDF 4종 평균:

| 파서 | `GriTS_Top` | `GriTS_Con` | 평균 TEDS | 평균 소요 시간 |
| --- | ---: | ---: | ---: | ---: |
| Parse Everything (`OCR + TATR + PP-OCRv5`) | 1.0000 | 0.9982 | 0.9987 | 3,175 ms |
| `pymupdf4llm` 1.27.2.3 | 0.4071 | 0.3711 | 0.3723 | 1,351 ms |
| Parse Everything (`OCR only`) | 0.0000 | 0.0000 | 0.0000 | 1,145 ms |
| `opendataloader-pdf` 2.7.0 | 0.0000 | 0.0000 | 0.0000 | 454 ms |
| `markitdown` 0.1.10 | 0.0000 | 0.0000 | 0.0000 | 22 ms |

<details>
<summary>스캔·이미지 전체 6종 개별 점수 보기</summary>

| 케이스 | PE (`TATR + PP-OCRv5`) `GriTS_Top` / `GriTS_Con` / `TEDS` | `pymupdf4llm` TEDS | `opendataloader-pdf` TEDS | `markitdown` TEDS | PE (`OCR only`) TEDS |
| --- | :---: | ---: | ---: | ---: | ---: |
| `03_bordered_table_scan.pdf` | 1.0000 / 1.0000 / 1.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| `04_borderless_table_scan.pdf` | 1.0000 / 1.0000 / 1.0000 | 0.7433 | 0.0000 | 0.0000 | 0.0000 |
| `attention_p10_scan.pdf` | 1.0000 / 0.9989 / 0.9992 | 0.7458 | 0.0000 | 0.0000 | 0.0000 |
| `attention_p10_skew3_5_scan.pdf` | 1.0000 / 0.9938 / 0.9954 | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| `employment.png` | 0.8889 / 0.8530 / 0.7750 | n/a | n/a | 0.0000 | 0.0000 |
| `ports.png` | 1.0000 / 0.9807 / 0.9864 | n/a | n/a | 0.0000 | 0.0000 |

전체 6종(스캔 PDF 4종 + PNG 크롭 2종) 평균: Parse Everything (`OCR + TATR + PP-OCRv5`)는 `GriTS_Top = 0.9815`, `GriTS_Con = 0.9711`, 평균 `TEDS = 0.9593`(평균 `2,729 ms`)이며, Parse Everything (`OCR only`)와 `markitdown` 0.1.10은 모두 `0.0000`(평균 `1,152 ms`, `18 ms`)입니다.

</details>

### 공개 PDF 코퍼스 1,000쪽 (`allenai/olmOCR-bench`)

중복 제거한 단일 페이지 PDF 1,000쪽 샘플(채점 가능 539쪽, 정규화 정확 일치 검사 2,106건, OCR 비활성). 방법론과 재현 스크립트는 [`benchmarks/results/independent.md`](benchmarks/results/independent.md)에 있습니다.

| 항목 | `fast-pdf` | `pymupdf4llm` | Poppler (`pdftotext -layout`) |
| --- | ---: | ---: | ---: |
| 비어 있지 않은 출력 (`/ 1,000`) | 890 | 878 | 890 |
| 표 셀 문자열 (`/ 853`) | 674 | 564 | 667 |
| 읽기 순서 (`/ 448`) | 98 | 93 | 24 |

동일한 148쪽 읽기 순서 검사(448건)에서 N-단 수직 거터 탐지와 유니코드 하이픈 결합을 적용해 `fast-pdf`(OCR 미사용)는 `98`에서 `130`으로, 별도 `reading_text` 추출기는 원문 `170`(스캔 68쪽 영문 OCR 포함 `185`, 두 구문 검출 시 순서 정확도 `185 / 191 = 96.9%`, [`benchmarks/results/reading_text.json`](benchmarks/results/reading_text.json))으로 향상되었습니다.

### 기타 기록된 평가

- 실제 공개 영문 PDF(`Attention`, `BERT`, `Docling`, `NOAA CO-OPS`, `NOAA NDBC`, `NIST AI RMF`, `NIST SP 800-218 SSDF`, `IRS 1040`, 총 153쪽): [`benchmarks/results/EXPANDED_VALIDATION.md`](benchmarks/results/EXPANDED_VALIDATION.md). ACL Anthology, arXiv, IRS 양식 123건(1,925쪽) 별도 스윕: [`benchmarks/results/PUBLIC_PDF_COMPARISON.md`](benchmarks/results/PUBLIC_PDF_COMPARISON.md).
- 이미지 표 평가(`allenai/olmOCR-bench` 미공개 홀드아웃 25쪽, 관계 검사 116건, 2배 PNG; 전체 10개 모델 비교: [`benchmarks/results/wild_vlm_ocr_benchmark.json`](benchmarks/results/wild_vlm_ocr_benchmark.json)):
  - 로컬 CPU/MPS (`TATR + PP-OCRv5`, MIT 기본): `92 / 116` (`79.3%`), 관계 `85 / 116` (`73.3%`), 중앙 `1.46초/쪽` (`5.67초/쪽` 대비 `4.0배` 단축; 개발셋 `137 / 139`, [`benchmarks/results/english_cells.json`](benchmarks/results/english_cells.json)). 한국어 재무표 결과: [`benchmarks/results/korean_images.json`](benchmarks/results/korean_images.json).
  - 로컬 CPU 선택 (`--image-table-ocr-backend caspian`, 40 MB ONNX): `95 / 116` (`81.9%`), 관계 `88 / 116` (`75.9%`), 중앙 `0.51초/쪽`.
  - GPU vLLM / Ollama 선택 (`--image-table-ocr-backend vlm`, RTX 3090 24 GB): `TATR + PaddleOCR-VL-1.5` (0.9B BF16, Apache-2.0) `101 / 116` (`87.1%`) / 관계 `96 / 116` (`82.8%`, `1.96초/쪽`); `qwen3.6:35b` `105 / 116` (`90.5%`) 크롭 / 관계 `95 / 116` (`81.9%`, `4.01–4.14초/쪽`); `TATR + LightOnOCR-2-1B` (1B BF16, Apache-2.0) `108 / 116` (`93.1%`) / 관계 `105 / 116` (`90.5%`, `3.90초/쪽`); `chandra-ocr-2` 전체 페이지 `110 / 116` (`94.8%`) / 관계 `106 / 116` (`91.4%`, `21.11초/쪽`).
  - 교차 검증 자동 승인(Strict Agreement): `TATR + Caspian ∩ LightOnOCR-2-1B` 일치 `12 / 25`쪽에서 Cell `96.3%` / Linked `96.3%` (`52 / 54`), `PaddleOCR-VL-1.5 ∩ chandra-ocr-2` 일치 `19 / 25`쪽에서 Cell `97.4%` / Linked `96.1%` (`74 / 76`).
- 구형·열화 스캔(`olmOCR-bench` `old_scans` 25쪽, 엄격 0-diff 일치 133건; [`benchmarks/results/wild_vlm_ocr_benchmark.json`](benchmarks/results/wild_vlm_ocr_benchmark.json)): 로컬 Tesseract `27 / 133` (`20.3%`, `1.14초/쪽`) 대비 `--ocr-vlm-base-url` VLM 에스컬레이션 시 `glm-ocr` `54 / 133` (`40.6%`, `3.35초/쪽`), `gemma4:latest` `57 / 133` (`42.9%`, `3.58초/쪽`), `qwen3-vl:8b-instruct` `57 / 133` (`42.9%`, `5.22초/쪽`), `LightOnOCR-2-1B` `60 / 133` (`45.1%`, `2.63초/쪽`), `chandra-ocr-2` `60 / 133` (`45.1%`, `8.59초/쪽`).
- 검증 함정 및 처리량: 손상/함정 케이스 `8 / 8`건 모두 `human_review`로 라우팅(오승인 `0.0%`), 100쪽 표 스트레스 PDF `0.39초` 처리([`benchmarks/results/four_criteria_results.json`](benchmarks/results/four_criteria_results.json)).
- 사람 라벨 파일럿(LLM judge Spearman `ρ = +0.73`, 종합 점수 `+0.69`): [`golden/PILOT_FINDINGS.md`](golden/PILOT_FINDINGS.md). 영문 문서와 예시는 [`README.md`](README.md)에 있습니다.

## 설치 및 사용법

Python 3.11+와 [uv](https://docs.astral.sh/uv/)가 필요합니다.

```bash
git clone https://github.com/chaeminyoon/Parse-Everything
cd Parse-Everything
uv sync --extra dev

# 선택적 확장 기능
uv sync --extra dev --extra mac-ocr                        # Apple Vision OCR (macOS)
uv sync --extra dev --extra image-tables --extra cell-ocr  # 로컬 TATR + PP-OCRv5
```

CLI:

```bash
uv run parsing-agent path/to/paper.pdf --output-dir outputs/demo
uv run parsing-agent docs/*.pdf --workers 4 --cache
uv run --extra mac-ocr parsing-agent scan.png --ocr-languages eng
uv run --extra image-tables --extra cell-ocr parsing-agent scan.pdf --ocr --ocr-languages eng --image-table-models ~/.cache/parse-everything/tatr
uv run --extra image-tables parsing-agent scan.pdf --ocr --ocr-provider caspian --image-table-models ~/.cache/parse-everything/tatr --image-table-ocr-backend vlm --ocr-vlm-base-url http://127.0.0.1:18000/v1 --ocr-vlm-model lightonai/LightOnOCR-2-1B
uv run --extra mac-ocr parsing-agent scan.png --ocr-vlm-base-url http://localhost:8000/v1
```

Python:

```python
from pathlib import Path
from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner

runner = WorkflowRunner(WorkflowConfig(result_cache_enabled=True))
result, artifacts = runner.run(Path("paper.pdf"), Path("outputs/demo"))
markdown = result.best_candidate.content
decision = result.report["human_review_decision"]
```

## 산출물 및 지원 포맷

실행할 때마다 4종 산출물이 생성됩니다:
- `<doc>.md`: 병합 헤더 경로, 다페이지 병합 표, 그림 링크가 포함된 Markdown
- `<doc>.ir.json`: 페이지 번호, bbox 좌표, `cells_2d`(`rowspan`, `colspan`, `role`), `column_paths`, `header_numeric_pairs`가 담긴 `DocumentIR`
- `<doc>.json`: 검증 결과, `human_review_decision`, `jev_decision`, 수리·롤백 이력, 토큰 사용량
- `figures/`: PDF 내 차트·그림 크롭 이미지(존재할 때)

| 분류 | 지원 포맷 | 처리 경로 |
| --- | --- | --- |
| PDF | `.pdf` | `fast-pdf` (PyMuPDF + 2D `TableIR` + 선택적 OCR), 선택적 `opendataloader-pdf` / `layout-first-pdf` / `docling` |
| 오피스 | `.docx`, `.xlsx`, `.pptx`, `.odt`, `.hwpx`, `.hwp` | 네이티브 XML/OOXML/SpreadsheetML/OWPML 파서 (LibreOffice 불필요) |
| 웹 · 데이터 | `.csv`, `.html`, `.json`, `.yaml`, `.xml` | 구조화 포맷 어댑터 |
| 이미지 | `.jpg`, `.jpeg`, `.png`, `.tiff`, `.webp` | 자동 OCR (`apple-vision`, `tesseract`, `surya`, `vlm`), 선택적 로컬 TATR |

| 옵션 | 설명 |
| --- | --- |
| `--output-dir DIR` | `.md`, `.ir.json`, `.json`, `figures/` 저장 경로 |
| `--workers N` | 배치 처리용 병렬 워커 수 |
| `--cache` | SHA-256 콘텐츠 해시 캐시 |
| `--ocr` / `--no-ocr` | OCR 강제 활성/비활성 (이미지 입력은 기본 활성) |
| `--ocr-provider NAME` | `auto`(기본), `apple-vision`, `tesseract`, `surya`, `caspian`(선택), `vlm` |
| `--ocr-languages LANGS` | Tesseract 언어팩 (예: `eng`, `kor+eng`) |
| `--image-table-models DIR` | 스캔/이미지 2D 표 복구용 로컬 Table Transformer + PP-OCRv5 디렉터리 |
| `--image-table-ocr-lang LANG` | `image_tables`용 OCR 언어 재지정(기본값: `--ocr-languages`) |
| `--image-table-ocr-backend NAME` | `default`(MIT 기본 PP-OCRv5/Tesseract), `caspian`(선택적 CPU ONNX), `vlm`(TATR 표 크롭 + OpenAI 호환 VLM) |
| `--ocr-vlm-base-url URL` | OpenAI 호환 로컬 VLM 엔드포인트 (vLLM, Ollama, MLX-VLM) |
| `--ocr-vlm-model MODEL` | `--ocr-vlm-base-url`용 VLM 모델명 (예: `lightonai/LightOnOCR-2-1B`, `PaddlePaddle/PaddleOCR-VL-1.5`, `qwen3.6:35b`, `datalab-to/chandra-ocr-2`) |
| `--judge-model MODEL` | 선택적 LLM judge 및 시각 표 복구 (`OPENAI_API_KEY`) |

## 테스트 및 라이선스

```bash
uv run --extra dev pytest -q
uv run python benchmarks/run_four_criteria_eval.py
uv run python benchmarks/run_scan_image_benchmark.py --ocr-provider tesseract
uv run python benchmarks/run_production_benchmark.py
```

[MIT](LICENSE). 선택적 `caspian` 백엔드 가중치(`pulse-ai/Caspian-OCR-Mini`)는 별도 설치(opt-in) 대상이며 Pulse Open-Weights Model License v1.2가 적용됩니다. 기본 MIT 경로에서는 설치·로드되지 않습니다.
