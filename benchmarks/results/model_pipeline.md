# 모델 선택과 오답 학습 실험

[기준 커밋](https://github.com/chaeminyoon/Parse-Everything/commit/fa0cc8d86f4f7699328227b2a645746925417a76) · [집계](model_pipeline.json) · [데이터와 기존 평가 조건](generalization.md)

## 결과

| 입력과 검사 | 기준 | 개선 옵션 | 목표 |
|---|---:|---:|---:|
| 표 이미지 25쪽, 셀 및 관계 | 82/145 | 86/145 (59.3%) | 85% |
| 추가 표 이미지 25쪽, 셀 및 관계 | 87/171 | 89/171 (52.0%) | 85% |
| 스캔 80쪽, 지정 문구 포함 | 30/230 | 34/230 (14.8%) | 70% |
| PDF 텍스트, 읽기 순서 | 126/448 | 132/448 (29.5%) | 70% |
| PDF 텍스트, 셀 문자열 포함 | 683/853 | 683/853 (80.1%) | 95% |
| PDF 텍스트, 제외 문구 없음 | 216/515 | 338/515 (65.6%) | 85% |

입력 그룹은 서로 겹친다. 원본 PDF 평가는 OCR을 끈 상태이며 이미지 표 결과는 별도 검토용으로 유지한다. 수치는 각 조건별 통과 건수다. 모델별 비교에 같은 입력과 동일한 문자열 비교 규칙을 사용했다. 아래 옵션을 켜야 해당 경로를 사용한다.

### 2. 스캔 재인식

영어 Tesseract에서 신뢰도가 0.9 미만인 단어 중 크기 조건을 만족하는 최대 96개를 PP-OCRv5로 다시 읽는다. 기본 선택 규칙은 인식 점수가 0.90을 넘고 기존보다 0.13을 초과해 높을 때만 대안을 검토한다. 숫자가 포함된 단어는 교체하지 않는다. 소문자 사이의 한 줄짜리 하이픈 줄바꿈도 정리한다. 두 모델의 점수는 별도로 보정되지 않았고 실제 복합어의 하이픈까지 사라질 수 있다. 이 조합에서 본문 포함은 6건 개선, 2건 악화됐고 스캔 읽기 순서는 13건에서 15건으로 늘었다. 필기체 복원율은 별도 측정하지 않았다.

### 3과 5. 레이아웃과 읽기 순서

PyMuPDF 2.3의 BoxRFDGNN 레이아웃 결과를 파일 해시로 연결한다. 본문 단락에 속한 줄을 제목으로 오인하는 경우를 줄이고, 가장자리의 머리말과 꼬리말은 후보의 margin_notes에 보관한다. 표가 있거나 각 요소를 한 영역에만 연결할 수 없는 경우 기존 순서를 사용한다.

1,000쪽 가운데 headers_footers, multi_column, long_tiny_text, tables 그룹 475쪽에 모델을 적용했다. 나머지 525쪽은 같은 기본 출력으로 집계했다. 59쪽에서 영역 순서가 바뀌었다. 읽기 순서 검사는 10건 개선, 4건 악화됐다. 제외 검사는 123건 개선, 1건 악화됐다. [별도 44쪽](olm_extra.txt) 중 같은 그룹 21쪽에 적용하고 전체 44쪽을 재평가한 결과 순서는 3→5/32, 제외는 23→37/48이었다. 지정 문구와 셀 문자열은 각각 0/16과 19/28로 같았다.

### 4. 이미지 표

영어 셀 모델 사용 시 글줄의 방향으로 잘못된 90도 회전을 방지하고, 이미 찾은 표가 지면의 24% 미만이면 해당 영역을 가린 뒤 한 번 더 검출한다. 기존 25쪽과 추가 25쪽은 표 그룹의 시작 위치 50과 75에 해당한다. 셀 일치는 각각 101→107/145, 109→112/171이었다. 관계 일치도 각각 4건, 2건 늘었고 두 그룹에서 기존 성공 항목의 실패 전환은 없었다. 같은 픽셀의 검출 결과와 OCR 단어는 캐시했다. 추가 25쪽은 앞선 PDF 평가에 포함된 자료이므로 완전히 독립적인 검증 자료는 아니다.

### 6. 선택적 비전 재인식

별도 옵션인 `--region-vision`은 기존 텍스트나 표와 겹치지 않는 이미지 중 Tesseract 결과가 비어 있지 않고 신뢰도 검사를 통과하지 못한 영역을 지정 서버에 보낸다. `--ocr-vlm-base-url` 또는 환경 변수로 직접 지정한 서버에만 이미지가 전달된다. 숫자열, 부호, 순서, 유사도, 신뢰도와 판독 불가 표시를 검사한다. API 응답 대역으로 선택과 거부를 검증했다. 실제 VLM 추론 성능은 미측정이며 위 결과에 포함되지 않는다.

### 7. 오답 기반 학습

스캔 80쪽 중 앞 50쪽의 정답 구절과 이웃 단어를 대조해 45개 약지도 학습 쌍을 만들었다. Tesseract와 PP-OCR 중 채택할 결과를 결정하는 로지스틱 분류기를 학습했다. OCR 본체 가중치는 고정했다. 뒤 30쪽은 분류기 학습에서 제외했지만 기존 OCR 개발 과정에 사용된 표본이다.

검증 30쪽에서 문구 일치는 Tesseract 11/80, 고정 규칙 12/80, 학습 모델 11/80이었다. 순서는 각각 5/47, 6/47, 6/47이었다. [실험 가중치](scan_gate.experimental.json)는 명시적으로 지정할 때만 사용한다.

## 실행

[로컬 표 모델과 언어 파일](../../docs/image-tables.md)을 준비한다. 기존 표 실행 환경과의 버전 충돌을 방지하려고 레이아웃 추론만 별도 Python 환경에서 실행했다. LAYOUT_PY는 PyMuPDF 2.3과 ONNX Runtime이 설치된 Python 실행 경로다. 아래는 한 파일의 사용 예다.

```sh
"$LAYOUT_PY" src/parsing_agent/learned_layout.py layout-cache report.pdf
parsing-agent report.pdf --parser fast-pdf --learned-layout-dir layout-cache
parsing-agent scan.pdf --ocr --ocr-provider tesseract --ocr-languages eng --scan-recognizer "$TABLE_MODELS"
parsing-image-tables page.png --models "$TABLE_MODELS" --ocr-lang eng --recover-tables
```

벤치마크는 고정 리비전의 bench_data 상위 디렉터리를 OLM으로 지정한다. 레이아웃 파일은 비교할 PDF마다 같은 방식으로 생성한다. 학습 명령은 80쪽을 다시 읽고 새 가중치 파일을 쓴다.

```sh
python -m benchmarks.independent_pages "$OLM" native.json --learned-layout-dir layout-cache
python -m benchmarks.generalization "$OLM" --learned-layout-dir layout-cache
python -m benchmarks.generalization "$OLM" --scans --scan-recognizer "$TABLE_MODELS"
python -m benchmarks.scan_trials "$OLM" "$TABLE_MODELS" trained.json
for offset in 50 75
do
  python -m benchmarks.independent_images "$OLM" "$TABLE_MODELS" --offset "$offset" --recover-tables
done
```
