<p align="left">
  <a href="EXAMPLES.md">English</a> | <a href="EXAMPLES.ko.md">한국어</a> · <a href="../README.md">Back to README</a>
</p>

# Multi-Format Usage Scenarios & Format Gallery

This companion guide holds the full unedited CLI runs (`examples/`) and real-document format gallery (`PDF`, `DOCX`, `PPTX`, `XLSX`, `XML`, `CSV`) referenced from the [main README](../README.md).

---

## Usage Scenarios — Unedited CLI Output

All six scenarios below run without an API key (`uv run parsing-agent examples/<file>`).

### 1. PDF report with ruled tables

`examples/dredging_plan.pdf` is a Korean marine dredging plan containing a ruled table.

```console
$ uv run parsing-agent examples/dredging_plan.pdf
Best score: 0.901
Document: dredging_plan.pdf
Stats: 137 chars, 24 words, 10 lines
Output: outputs/dredging_plan.md
Report: outputs/dredging_plan.json
```

`outputs/dredging_plan.md` *(Chapter 5 Mitigation Plan: silt-curtain length and type table)*:

```markdown
# 제5장 저감방안

공사 시 발생하는 부유사 확산을 저감하기 위하여 오탁방지막을 설치한다. 설치 구간과 규격은 아래 표와 같다.

|구간|연장(m)|형식|
|---|---|---|
|북측 호안|320|고정식|
|남측 개구부|180|이동식|
```

Quality-gate verdict from `outputs/dredging_plan.json`:

```json
"quality_gate": {"passed": true, "selected_candidate_passed": true, "selected_candidate_failed_checks": []}
```

### 2. Legacy CSV (cp949 encoding)

Public-sector CSV exports frequently arrive in `euc-kr`/`cp949`. `examples/kmst_stats.csv` (maritime accident statistics by category) is `cp949`-encoded.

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

Encoding fallback (`utf-8 -> cp949 -> euc-kr`) and delimiter detection run automatically with no preprocessing step.

### 3. Word report (.docx)

`examples/eia_summary.docx` (Chapter 4 Regional Overview: air quality monitoring table) has two heading levels, bulleted items, and a table.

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

Heading styles map to `#`/`##`, numbering becomes bullets, and tables render as Markdown via stdlib OOXML parsing (no `python-docx`).

### 4. Web notice (.html)

`examples/notice.html` (port renewal bid notice with schedule table) embeds `<script>trackVisit(...)</script>`.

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

Scripts and styles are stripped so only visible document structure reaches the output.

### 5. Config and data files (.yaml / .json)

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

Nested mappings render as indented lists, and homogeneous object arrays (`parsers`) automatically render as tables.

### 6. Spreadsheets and structured XML/ODT (.xlsx / .xml / .odt)

`examples/cost_estimate.xlsx` is a two-sheet workbook (cost breakdown and schedule).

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

Each sheet gets a heading and renders via stdlib SpreadsheetML parsing (handling `sharedStrings`, inline strings, and booleans without `openpyxl`). Similarly, `examples/stations.xml` (score `0.910`) converts repeated elements into a table, and `examples/minutes.odt` (score `1.000`) preserves ODF headings, lists, and tables:

```markdown
- **stations (region="남해" updated="2026-07-01"):**

| id | name | depth |
| --- | --- | --- |
| 46042 | 몬터레이 | 2000 |
| 22101 | 덕적도 | 30 |
| 22103 | 칠발도 | 33 |
```

---

## Format Gallery — Real Public Documents

Unedited outputs on public-domain US EPA, NOAA, NASA, and disclosed Korean EIA documents. Only page renderings are committed; source files are not redistributed.

### PDF — Hwaseong EIA summary · 0.719 (keyless) / 0.817 (full loop)

*Source: LH, Hwaseong Jinan public housing district EIA draft summary ([eiass.go.kr](https://www.eiass.go.kr)).*

**Original (p.4)**

<img src="images/formats/pdf_original.jpg" width="480" alt="EIA summary page with a site map and photo grid">

**Parsed output (excerpt)**

```markdown
화성진안 공공주택지구 조성사업

환경영향평가서(초안) 요약문

2025. 09

![image 1](<eia_hwaseong_images/imageFile1.png>)

# 한국토지주택공사

## 화성진안 공공주택지구 조성사업 환 경 영향 평 가서 ( 초 안 ) 요 약문
```

### DOCX — EPA emergency response plan template · 0.912

*Source: US EPA emergency response plan template (public domain; placeholder data).*

**Original (page 1)**

<img src="images/formats/docx_original.jpg" width="480" alt="EPA template first page with a facility information table">

**Parsed output (excerpt)**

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

### PPTX — NASA PACE Ocean Color Instrument performance summary, 82 slides · 0.962

*Source: NASA Goddard Space Flight Center, [NTRS 20230002553](https://ntrs.nasa.gov/citations/20230002553) (public domain).*

**Original (slide 1)**

<img src="images/formats/pptx_original.jpg" width="600" alt="Title slide of the NASA PACE Ocean Color Instrument performance summary">

**Parsed output (slides 1–2, excerpt)**

```markdown
<!-- slide 1 -->

- The Ocean Color Instrument Performance Summary

<!-- slide 2 -->

## Overview

- Calibration equation, GSD, IFOV, FoR, B2B registration (Gerhard Meister)

- Center wavelengths, spectral sampling, OOB (Gerhard Meister)

- SNR, RVS, polarization, linearity (Jeff McIntire)
```

### XLSX — NOAA fisheries monitoring · 0.931

*Source: NOAA Fisheries marine mammal monitoring template (public domain; placeholder contact emails).*

**Original (sheet 1, full-width rendering)**

<img src="images/formats/xlsx_original.jpg" width="720" alt="NOAA monitoring spreadsheet first sheet">

**Parsed output (excerpt)**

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

### XML — NDBC station catalog, 1,359 entries · 1.000

*Source: [NOAA NDBC](https://www.ndbc.noaa.gov) active stations catalog (public domain).*

**Original (raw XML)**

```xml
<?xml version="1.0" encoding="utf-8"?><stations created="2026-07-13T08:45:02UTC" count="1359">
  <!--Site Elevation (elev attribute), when present, is reported in meters above mean sea level.-->
  <station id="13001" lat="12" lon="-23" elev="0" name="NE Extension" owner="Prediction and Research
  <station id="13002" lat="21" lon="-23" elev="0" name="NE Extension" owner="Prediction and Research
```

**Parsed output (repeated elements rendered as a table)**

```markdown
- **stations (created="2026-07-13T08:45:02UTC" count="1359"):**

| id | lat | lon | elev | name | owner | pgm | type | met | currents | waterquality | dart |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 13001 | 12 | -23 | 0 | NE Extension | Prediction and Research Moored Array in the Atlantic | International Partners | buoy | n | n | n | n |
| 13002 | 21 | -23 | 0 | NE Extension | Prediction and Research Moored Array in the Atlantic | International Partners | buoy | n | n | n | n |
| 13008 | 15 | -38 | 0 | Reggae | Prediction and Research Moored Array in the Atlantic | International Partners | buoy | n | n | n | n |
```

### CSV — NOAA tide observations, 1,682 rows · 1.000

*Source: [NOAA CO-OPS](https://tidesandcurrents.noaa.gov) water level observations, San Francisco station (public domain).*

**Original (raw CSV)**

```text
Date Time, Water Level, Sigma, O or I (for verified), F, R, L, Quality 
2026-07-01 00:00,1.25,0.071,0,0,0,0,p
2026-07-01 00:06,1.239,0.074,0,0,0,0,p
2026-07-01 00:12,1.234,0.067,1,0,0,0,p
2026-07-01 00:18,1.222,0.076,1,0,0,0,p
```

**Parsed output**

```markdown
| Date Time | Water Level | Sigma | O or I (for verified) | F | R | L | Quality |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-07-01 00:00 | 1.25 | 0.071 | 0 | 0 | 0 | 0 | p |
| 2026-07-01 00:06 | 1.239 | 0.074 | 0 | 0 | 0 | 0 | p |
| 2026-07-01 00:12 | 1.234 | 0.067 | 1 | 0 | 0 | 0 | p |
| 2026-07-01 00:18 | 1.222 | 0.076 | 1 | 0 | 0 | 0 | p |
```
