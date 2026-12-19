# 한국어 표 복원 실험

기준 커밋은 23e7c598이다. 두 버전에서 동일한 PDF를 사용했다. 다운로드한 원문과 모델은 저장소에 포함하지 않았다.

## 검증 범위

- results/korean_100.csv에는 공개 PDF 100건 248쪽의 URL, SHA-256, 쪽수, 판정과 지표가 있다. 기존 개발 문서와 이번 개발용 10건을 제외하고 공백 제거 본문을 중복 제거한 뒤 해시순으로 골랐다. 이 중 67584, 66373, 63603은 첫 실행 후 오류 분석과 수정에 사용했다. 이후 32건 83쪽을 별도로 고정했다(results/korean_reserve.csv). 두 목록 모두 benchmarks 아래에 있다.
- 수정에 사용하지 않은 97+32건(322쪽)에서 텍스트 커버리지 평균은 0.974488 → 0.974726이다. 표 유사도가 양쪽에 있는 127건은 0.748899 → 0.748745다. 60671이 상승하고 67699가 하락했다. 나머지는 동일하다. 자동 지표의 참조 격자는 파서와 추출 코드를 공유하므로 독립적인 정확도 측정에는 한계가 있다.
- 첫 100건 전체의 표 유사도는 98건에서 0.746895 → 0.748003이었다. 3건 상승, 2건 하락이다. 60671과 67584가 검토 대상에서 자동 승인으로 바뀌었다. 두 문서 전체에 대한 사람의 승인 검증은 수행하지 않았다.
- 사람이 읽듯 렌더링한 원본에서 직접 옮긴 값은 아래와 같다. 물리 페이지, 공백과 대소문자를 정규화한 행 이름, 같은 이름의 등장 순서, 열 위치와 값으로 채점한다. 중복 출력에 대한 정밀도와 헤더 문자열은 별도로 채점하지 않는다.

|용도|문서|수정 전|수정 후|
|---|---|---:|---:|
|행 분리 보정|42949 2쪽|0/30|30/30|
|회귀 검사|67584 2쪽|41/66|66/66|
|회귀 검사|66373, 63603 각 1쪽|0/28|28/28|
|추가 검증|65152 1쪽, 63605 2쪽|80/80|80/80|

추가 검증 문서는 쉼표가 붙은 수치가 많은 페이지에서 골랐다. 65152의 항만후생보안 지자체 건수는 원본을 6배로 확대해 최초 전사 오류를 2에서 7로 고쳤다. 기존 버전과 새 버전 모두 7을 출력했다. 동일 기관과 유사 양식이 많고 일부 셀만 표기했으므로 전체 문서 정확도나 다른 양식의 향상을 추정할 수 없다.

## 복원과 검증

수직 병합처럼 보이는 열은 실제 행마다 숫자와 고유한 행 이름이 정렬되고 마지막 열의 경계가 확인될 때 분리한다. 얇은 구분선은 다음 행과 공유하는 텍스트만 이동한다. 헤더 결합은 최대 3단이다. 연도형 하위 헤더는 상위 병합과 행 이름을 함께 확인한다. page_numeric_binding은 물리 페이지 마커를 사용한 진단값이다. 페이지를 가로질러 합친 표는 누락으로 집계될 수 있어 기존 전역 판정을 유지한다.

## 재현

CSV의 url에서 각 파일을 내려받아 pdfs/ID.pdf로 저장한다. 아래 명령은 해시가 다르면 중단한다. 기준 버전은 동일한 벤치마크 스크립트에서 PYTHONPATH의 src를 기준 커밋의 src로 바꾼다.

```sh
export PYTHONPATH=src:. OMP_THREAD_LIMIT=1 PARSING_AGENT_MULTICORE_WORKERS=1
python -m benchmarks.replay_korean benchmarks/results/korean_100.csv pdfs out
python -m benchmarks.replay_korean benchmarks/results/korean_reserve.csv pdfs reserve
python -m benchmarks.port_rows out reserve
```

## 행 정렬 학습과 Vision 비교

[해양수산부 예산안](https://www.mof.go.kr/jfile/readDownloadFile.do?fileType=MOF_ARTICLE&fileTypeSeq=42949&fileNum=1)의 6행 30개 값을 이용했다. 마지막 열에 0, 1, 2pt 이동을 허용하고 4, 6pt는 거부하는 합성 사례를 더해 임계값을 탐색했다. 2pt와 3pt가 90점으로 공동 최고여서 작은 값 2pt를 적용했다. 한 문서의 규칙 보정이며 모델 가중치는 학습하지 않았다.

4배 렌더링한 숫자 영역을 행별로 잘라 같은 순서의 숫자와 부호를 비교했다. Tesseract kor+eng은 20/30, SmolVLM-256M-Instruct Q8_0은 16/30이었다. 행 전체 숫자열 일치는 각각 4/6과 0/6이었다. 원시 응답은 benchmarks/results/budget_vision.json에 있다. PDF 파서는 텍스트 레이어가 있는 원문을 입력받고 Vision에는 정답 위치로 자른 이미지를 주므로 입력 조건이 다르다. 행·열 대응이 풀린 기존 파서의 0/30은 개별 숫자 인식 실패를 의미하지 않는다. Vision 자동 교체는 활성화하지 않았다.

```sh
python -m benchmarks.budget_rows 42949.pdf crops
for p in crops/c?.png; do
  tesseract "$p" stdout -l kor+eng --psm 7 > "$p.ocr"
  llama-mtmd-cli -m SmolVLM-256M-Instruct-Q8_0.gguf --mmproj mmproj-SmolVLM-256M-Instruct-Q8_0.gguf --image "$p" -p "Transcribe the numbers in this row, from left to right, separated by spaces." -n 60 --temp 0 -t 3 > "$p.vlm"
done
python -m benchmarks.budget_rows 42949.pdf crops
```
