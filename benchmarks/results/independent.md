# 공개 문서 1,000쪽 비교와 이미지 표 진단

Allen Institute for AI의 [olmOCR-bench](https://huggingface.co/datasets/allenai/olmOCR-bench/tree/54a96a6fb6a2bd3b297e59869491db4d3625b711) (ODC-BY-1.0)에서 추출한 다국어 표본이다. 원문과 정답은 배포하지 않는다. 저장소 파일 목록을 시드 320으로 섞고 파일명과 출처 URL을 기준으로 중복을 줄였다. Internet Archive의 페이지 경로는 제거했다. [입력 목록](olm_pages.txt)의 원본 파일 해시와 출처 키는 각각 1,000개가 고유하다. URL이 달라도 출판물이 같을 수 있다. 한 파일은 한 쪽이며, 전체 문서의 연속 페이지나 사전학습 데이터와의 중복 여부를 검증하지 않았다.

## 실행 방법

고정한 리비전의 bench_data 폴더가 있는 경로를 OLM에 지정한다. Linux, Python 3.12, PyMuPDF 1.27.2.3, PyMuPDF4LLM 0.0.27, Poppler pdftotext 25.03.0을 사용했다. 이미지 실행에는 [로컬 표 모델](../../docs/image-tables.md)과 Tesseract 영어 데이터가 필요하다.

```sh
python -m pip install -e '.[image-tables]' pymupdf4llm==0.0.27
export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 OPENBLAS_NUM_THREADS=1
python -m benchmarks.independent_pages "$OLM" /tmp/paired.json
python -m benchmarks.independent_images "$OLM" "$TABLE_MODELS"
```

## PDF 텍스트 비교

같은 PDF를 FastPdfParserAdapter, PyMuPDF4LLM, pdftotext -layout 순서로 처리했다. OCR과 전체 워크플로는 제외했다. 실행 시간은 다른 작업이 동시에 돌아간 환경의 참고치다. 캐시, 실행 순서와 부하를 통제한 속도 비교에는 쓸 수 없다.

NFKC와 연속 공백 정규화 후 부분 문자열이 정확하게 있는지, 없는지, 지정한 두 문자열이 순서대로 있는지 검사했다. 대소문자는 정답 설정을 따르며 기본은 구별한다. 셀 문자열은 본문 어디에든 있으면 통과한다. 빈 출력은 부재 검사도 실패한다. 수식, 범위 제한 검사와 공백뿐인 정답은 제외한다. 편집 거리 허용이나 공식 채점기를 사용하지 않았다. 항목 수가 다른 지표를 한 점수로 합산하지 않는다.

[집계 결과](independent_pages.json)에서 1,000쪽 전체에 대해 출력 여부를 확인했고 정답 비교가 가능한 539쪽에서 2,106건을 채점했다. 수식 두 그룹이 445쪽이다. PyMuPDF4LLM의 시간 초과 한 건은 실패로 포함했다. 본문 존재 검사 290건 중 오래된 스캔이 많은 만큼 OCR을 끈 조건을 해석에 반영해야 한다.

| 검사 | Fast PDF | PyMuPDF4LLM | Poppler |
|---|---:|---:|---:|
| 비어 있지 않은 출력 / 1,000 | 890 | 878 | 890 |
| 셀 문자열 포함 / 853 | 674 | 564 | 667 |
| 읽기 순서 / 448 | 98 | 93 | 24 |
| 불필요한 문구 제외 / 515 | 168 | 217 | 137 |
| 본문 문구 포함 / 290 | 10 | 12 | 8 |

## 이미지 표 별도 진단

목록에서 tables 그룹의 앞 25쪽을 2배 PNG로 렌더링한 뒤 영어 Tesseract와 Table Transformer로 재처리했다. [결과](independent_images.json)에서 한 개 이상 표를 반환한 페이지는 22/25다. 미반환 3쪽 중 한 쪽은 회전 표 경고가 있었다. 이는 표별 검출 재현율이나 행·열 정확도와 구별된다.

정답 셀 텍스트가 일치한 검사는 92/139(66.2%), 지정한 관계까지 모두 만족한 검사는 88/139(63.3%)다. NFKC와 공백을 정규화해 셀 전체를 대조한다. 미검출도 실패로 센다. 상하좌우 이웃은 격자에서 맞닿아야 하며 병합 범위를 반영한다. 제목은 해당 열 위쪽 또는 해당 행 왼쪽에 일치하는 셀이 있는지 검사한다. 헤더 분류 자체는 검증하지 않는다. 이 결과는 한국어 재무표의 계정명·기간 평가와 척도가 다르다.

실패 51건 중 19건은 표를 반환하지 않은 페이지에 속했다. 28건은 표가 나온 페이지에서 목표 문자열과 일치하는 셀이 없었고, 4건은 셀 문자열이 맞아도 관계가 맞지 않았다. 28건은 표 일부 누락, 격자 오류와 OCR 오류를 모두 포함할 수 있다. 다음 개선은 세 유형을 분리해 측정하는 것이 우선이다.
