<p align="left">
  <a href="EXAMPLES.md">English</a> | <a href="EXAMPLES.ko.md">한국어</a> · <a href="../README.ko.md">README로 돌아가기</a>
</p>

# 다중 포맷 사용 시나리오 및 갤러리

[메인 README](../README.ko.md)에서 분리한 `examples/` 전체 CLI 무편집 실행 결과와 실제 공개 문서 포맷 갤러리(`PDF`, `DOCX`, `PPTX`, `XLSX`, `XML`, `CSV`)입니다.

---

## 사용 시나리오 — 무편집 CLI 출력

아래 여섯 시나리오는 전부 `examples/` 동봉 입력으로 API 키 없이 재현됩니다 (`uv run parsing-agent examples/<파일>`).

### 1. PDF 보고서 — 괘선 표를 마크다운으로

`examples/dredging_plan.pdf`는 실제 괘선 표가 그려진 PDF입니다.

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

`outputs/dredging_plan.json`의 품질 게이트 판정:

```json
"quality_gate": {"passed": true, "selected_candidate_passed": true, "selected_candidate_failed_checks": []}
```

### 2. 레거시 CSV — cp949 인코딩 그대로 입력

`examples/kmst_stats.csv`는 `cp949`로 인코딩된 파일입니다.

```console
$ uv run parsing-agent examples/kmst_stats.csv
Best score: 1.000
Document: kmst_stats.csv
Stats: 132 chars, 49 words, 7 lines
```

```markdown
| 사고유형 | 재결건수 | 업무정지월 |
| --- | --- | --- |
| 충돌 | 42 | 52 |
| 인명사상 | 31 | 47 |
| 화재폭발 | 18 | 33 |
| 좌초 | 15 | 28 |
| 접촉 | 11 | 19 |
```

인코딩 폴백(`utf-8 -> cp949 -> euc-kr`)과 구분자 감지가 자동으로 동작합니다.

### 3. Word 보고서 (.docx)

`examples/eia_summary.docx`는 헤딩 2단계, 불릿, 표가 포함된 Word 문서입니다.

```console
$ uv run parsing-agent examples/eia_summary.docx
Best score: 1.000
```

```markdown
# 제4장 지역개황

대상지역은 광양항 낙포부두 일원이며, 조사 범위는 반경 5km로 설정하였다.

## 4.1 대기질

- 측정 지점: 3개소 (부두, 배후단지, 주거지역)

- 측정 항목: PM-10, PM-2.5, NO2

| 지점 | PM-10 | 판정 |
| --- | --- | --- |
| 부두 | 48 | 기준 이내 |
| 배후단지 | 41 | 기준 이내 |
| 주거지역 | 36 | 기준 이내 |
```

Heading 스타일→`#`/`##`, 번호 매기기→불릿, 표→마크다운 표를 `python-docx` 없이 stdlib OOXML 파싱만으로 처리합니다.

### 4. 웹 공지 (.html)

`examples/notice.html`에는 `<script>trackVisit(...)</script>`가 포함되어 있습니다.

```console
$ uv run parsing-agent examples/notice.html
Best score: 1.000
```

```markdown
# 낙포부두 리뉴얼사업 입찰 공고

본 공고는 환경영향평가 협의 완료에 따라 게시한다.

## 일정

| 단계 | 기한 |
| --- | --- |
| 서류 접수 | 2026-07-25 |
| 결과 발표 | 2026-08-08 |

- 문의: 항만시설과

- 제출: 전자입찰시스템
```

script와 style은 제거되고 가시 텍스트만 마크다운 구조로 남습니다.

### 5. 설정·데이터 파일 (.yaml / .json)

`examples/pipeline.yaml`:

```console
$ uv run parsing-agent examples/pipeline.yaml
Best score: 0.869
```

```markdown
- **service:** parse-everything
- **quality_gate:**
  - **min_total_score:** 0.7
  - **min_text_coverage:** 0.7
- **repair_rounds:** 3
- **parsers:**

| name | role |
| --- | --- |
| opendataloader-pdf | primary |
| layout-first-pdf | support |
```

중첩 매핑은 들여쓴 리스트로, 동질 객체 배열(`parsers`)은 자동으로 표로 변환됩니다.

### 6. 스프레드시트·구조화 XML/ODT (.xlsx / .xml / .odt)

`examples/cost_estimate.xlsx`는 2개 시트(공사비·일정)를 가진 엑셀 파일입니다.

```console
$ uv run parsing-agent examples/cost_estimate.xlsx
Best score: 1.000
Document: cost_estimate.xlsx
Stats: 193 chars, 61 words, 13 lines
```

```markdown
## 공사비

| 공종 | 수량 | 단가(천원) | 금액(천원) |
| --- | --- | --- | --- |
| 오탁방지막 설치 | 2 | 45000 | 90000 |
| 준설 | 1 | 120000 | 120000 |

## 일정

| 구분 | 일정 |
| --- | --- |
| 착공 | 2026-09 |
| 준공 | 2027-06 |
```

시트마다 헤딩이 붙고 `openpyxl` 없이 stdlib SpreadsheetML 파싱(`sharedStrings`, inline 문자열, 불리언 지원)으로 처리됩니다. `examples/stations.xml`(0.910)은 반복 요소를 표로, `examples/minutes.odt`(1.000)는 ODF 헤딩·리스트·표를 보존합니다.

```markdown
- **stations (region="남해" updated="2026-07-01"):**

| id | name | depth |
| --- | --- | --- |
| 46042 | 몬터레이 | 2000 |
| 22101 | 덕적도 | 30 |
| 22103 | 칠발도 | 33 |
```

---

## 포맷 갤러리 — 실제 공개 문서

실제 공개 문서(미국 EPA·NOAA·NASA, 국내 환경영향평가 공람 문서)를 무편집으로 실행한 결과입니다. 페이지 렌더링 이미지만 저장소에 포함하며 원본 파일은 재배포하지 않습니다.

### PDF — 화성진안 환경영향평가 요약문 · 0.719(키리스) / 0.817(풀루프)

*출처: LH 화성진안 공공주택지구 환경영향평가서(초안) 요약문 ([eiass.go.kr](https://www.eiass.go.kr)).*

**원본 (p4)**

<img src="images/formats/pdf_original.jpg" width="480" alt="사업지구 위치도와 현황 사진이 실린 요약문 페이지">

**파싱 결과 (발췌)**

```markdown
화성진안 공공주택지구 조성사업

환경영향평가서(초안) 요약문

2025. 09

![image 1](<eia_hwaseong_images/imageFile1.png>)

# 한국토지주택공사

## 화성진안 공공주택지구 조성사업 환 경 영향 평 가서 ( 초 안 ) 요 약문
```

### DOCX — EPA 비상대응계획 템플릿 · 0.912

*출처: 미국 EPA 비상대응계획 템플릿 (퍼블릭 도메인, 템플릿 예시 값).*

**원본 (1쪽)**

<img src="images/formats/docx_original.jpg" width="480" alt="시설 정보 표가 있는 EPA 템플릿 첫 페이지">

**파싱 결과 (발췌)**

```markdown
| PWSID | 123456 |
| --- | --- |
| Street Address | 12 Main Street |
| City, State, Zip Code | Anytown, XX, 98765 |
| Phone number | 555-555-5555 |
| Population Served | 7,500 |
| Prepared by | April Smith |
| Reviewed by | Joe Jones |
| Date completed | MM/DD/YYYY |

Plan Distribution
```

### PPTX — NASA PACE 해색 센서(OCI) 성능 요약 82슬라이드 · 0.962

*출처: NASA 고다드 우주비행센터, [NTRS 20230002553](https://ntrs.nasa.gov/citations/20230002553) (퍼블릭 도메인).*

**원본 (슬라이드 1)**

<img src="images/formats/pptx_original.jpg" width="600" alt="NASA PACE 해색 센서 성능 요약 제목 슬라이드">

**파싱 결과 (슬라이드 1–2 발췌)**

```markdown
<!-- slide 1 -->

- The Ocean Color Instrument Performance Summary

<!-- slide 2 -->

## Overview

- Calibration equation, GSD, IFOV, FoR, B2B registration (Gerhard Meister)

- Center wavelengths, spectral sampling, OOB (Gerhard Meister)

- SNR, RVS, polarization, linearity (Jeff McIntire)
```

### XLSX — NOAA 어업 모니터링 · 0.931

*출처: NOAA Fisheries 해양포유류 모니터링 템플릿 (퍼블릭 도메인).*

**원본 (시트 1, 전체 폭 렌더링)**

<img src="images/formats/xlsx_original.jpg" width="720" alt="NOAA 모니터링 스프레드시트 첫 시트">

**파싱 결과 (발췌)**

```markdown
## Agency Contact Information

| Reason for Contact | Contact Information |
| --- | --- |
| Consultation Questions | Consultation Biologist: firstname.lastname@noaa.gov |
| IHA Questions | Point of Contact: firstname.lastname@noaa.gov |
| Reports & Data Submittal | IHA POC: firstname.lastname@noaa.gov |
| Reports & Data Submittal | AKR.section7@noaa.gov |
| Stranded, Injured, or Dead Marine Mammal | Stranding Hotline (24/7 coverage) 877-925-7773 |
```

### XML — NDBC 관측소 카탈로그 1,359개 · 1.000

*출처: [NOAA NDBC](https://www.ndbc.noaa.gov) 활성 관측소 카탈로그 (퍼블릭 도메인).*

**원본 (원시 XML)**

```xml
<?xml version="1.0" encoding="utf-8"?><stations created="2026-07-13T08:45:02UTC" count="1359">
  <!--Site Elevation (elev attribute), when present, is reported in meters above mean sea level.-->
  <station id="13001" lat="12" lon="-23" elev="0" name="NE Extension" owner="Prediction and Research
  <station id="13002" lat="21" lon="-23" elev="0" name="NE Extension" owner="Prediction and Research
```

**파싱 결과 (반복 요소 표 변환)**

```markdown
- **stations (created="2026-07-13T08:45:02UTC" count="1359"):**

| id | lat | lon | elev | name | owner | pgm | type | met | currents | waterquality | dart |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 13001 | 12 | -23 | 0 | NE Extension | Prediction and Research Moored Array in the Atlantic | International Partners | buoy | n | n | n | n |
| 13002 | 21 | -23 | 0 | NE Extension | Prediction and Research Moored Array in the Atlantic | International Partners | buoy | n | n | n | n |
| 13008 | 15 | -38 | 0 | Reggae | Prediction and Research Moored Array in the Atlantic | International Partners | buoy | n | n | n | n |
```

### CSV — NOAA 조위 관측 1,682행 · 1.000

*출처: [NOAA CO-OPS](https://tidesandcurrents.noaa.gov) 수위 관측 자료, 샌프란시스코 관측소 (퍼블릭 도메인).*

**원본 (원시 CSV)**

```text
Date Time, Water Level, Sigma, O or I (for verified), F, R, L, Quality 
2026-07-01 00:00,1.25,0.071,0,0,0,0,p
2026-07-01 00:06,1.239,0.074,0,0,0,0,p
2026-07-01 00:12,1.234,0.067,1,0,0,0,p
2026-07-01 00:18,1.222,0.076,1,0,0,0,p
```

**파싱 결과**

```markdown
| Date Time | Water Level | Sigma | O or I (for verified) | F | R | L | Quality |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-07-01 00:00 | 1.25 | 0.071 | 0 | 0 | 0 | 0 | p |
| 2026-07-01 00:06 | 1.239 | 0.074 | 0 | 0 | 0 | 0 | p |
| 2026-07-01 00:12 | 1.234 | 0.067 | 1 | 0 | 0 | 0 | p |
| 2026-07-01 00:18 | 1.222 | 0.076 | 1 | 0 | 0 | 0 | p |
```
