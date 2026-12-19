# 이미지 기반 표 구조 인식

Microsoft [Table Transformer Detection](https://huggingface.co/microsoft/table-transformer-detection)으로 표를 찾고 [Structure Recognition v1.1 All](https://huggingface.co/microsoft/table-transformer-structure-recognition-v1.1-all)로 각 영역의 행, 열, 헤더와 병합 셀을 추정한다. 기본 설치에는 모델이 포함되지 않는다. 가중치는 명시적으로 받으며 추론 시 문서를 외부로 전송하지 않는다.

## 설치 및 실행

저장소 루트의 가상 환경에서 실행한다. 로컬 CPU에서 검증한 조합은 Python 3.12, PyMuPDF 1.27.2.3, PyTorch 2.6.0 CPU, torchvision 0.21.0, transformers 4.50.3, timm 1.0.15다. 모델 다운로드에는 인터넷 연결이 필요하다. 두 모델의 safetensors와 설정 파일은 약 220 MiB다.

```sh
python -m pip install -e '.[image-tables]'
export TABLE_MODELS="$HOME/.cache/parse-everything/tatr"
parsing-image-tables --models "$TABLE_MODELS" --download
parsing-image-tables --models "$TABLE_MODELS" report.pdf > tables.json
parsing-image-tables --models "$TABLE_MODELS" --ocr-lang kor+eng scan.png > scan.json
parsing-image-tables --models "$TABLE_MODELS" --cropped --ocr-lang eng --html crop.png > table.html
```

설치된 명령 대신 `python -m parsing_agent.image_tables`를 사용할 수 있다. 이미 표 하나만 잘라낸 이미지라면 `--cropped`로 위치 탐지를 건너뛴다. HTML은 rowspan과 colspan을 보존한 표 조각이다. 검토할 때는 좌표와 경고가 포함된 JSON을 권장한다.

PDF 단어의 중심점을 셀에 배정한다. 영역에 텍스트가 없을 때만 선택적으로 Tesseract를 호출한다. Tesseract 실행 파일과 지정한 언어 데이터는 별도 설치해야 한다. `tesseract --list-langs`로 확인한다. OCR을 생략하면 텍스트 레이어가 없는 이미지에서도 빈 셀과 구조가 반환된다. 잘못된 기존 OCR 텍스트 레이어는 자동으로 대체되지 않는다.

## 워크플로 통합

```python
import os
from pathlib import Path
from parsing_agent.config import WorkflowConfig
from parsing_agent.workflow import WorkflowRunner

config = WorkflowConfig(
    image_table_models=os.environ["TABLE_MODELS"],
    image_table_max_pages=5,
    image_table_max_tables=10,
    image_table_ocr_lang="kor+eng",
    emit_document_ir=True,
)
result, paths = WorkflowRunner(config).run(Path("report.pdf"), Path("output"))
print(result.report.get("image_tables"))
print(paths.get("image_tables"))
```

기본 워크플로가 먼저 문서 파싱을 완료해야 추가 검사가 실행된다. 텍스트가 없는 PNG는 독립 실행 명령을 사용하거나 기본 워크플로의 OCR도 활성화한다.

기존 워크플로에서는 환경 변수 `PARSING_AGENT_IMAGE_TABLE_MODELS`로 모델 디렉터리를 지정해도 된다. `PARSING_AGENT_IMAGE_TABLE_OCR_LANG`은 이미지 표 전용 OCR 옵션이다. 독립 실행은 `--max-pages`, `--max-tables`로 처리 한도를 조정한다. 회전된 표로 분류한 영역은 경고와 함께 건너뛴다.

- 모델 경로가 없으면 기본 파싱만 수행한다. 경로를 지정하면 결과 캐시를 우회하고 기본 파싱 후 이미지 검사를 수행한다. 메모리에는 모델을 재사용하므로 가중치 교체 후 프로세스를 재시작한다.
- 추가 결과는 `*.image-tables.json`과 IR의 `image_tables`에 저장한다. 오류 시 기본 결과를 유지하고 보고서에 오류 유형을 남긴다. 기본 Markdown, 점수 및 승인 결정은 이미지 후보를 반영하지 않는다. 이미지 결과에는 항상 `review_required=true`가 붙는다.
- 페이지는 1부터, 셀의 행·열은 0부터 센다. 좌표는 렌더링 방향의 페이지 왼쪽 위를 원점으로 한 포인트 단위다. 이미지도 `page_size`를 기준으로 픽셀에 비례 변환한다. 병합 셀은 시작 칸에 한 번만 기록한다.
- `model_shape`는 중복 탐지를 제거한 모델 행·열 수다. `pixel_rules`는 긴 괘선이 모델 경계와 대체로 일치해 보정에 쓰였는지 나타낸다. 두 축 모두 확인되면 내부 선의 끊김으로 병합 영역을 복원한다. 인접한 빈 열과 단위만 적힌 열을 합친 경우 `joined_unit_header`를 기록한다. 탐지 점수는 셀 정답률이 아니다.

## 재현 및 한계

```sh
OMP_NUM_THREADS=2 python benchmarks/image_tables.py "$TABLE_MODELS"
# 한국어 실문서 검증은 benchmarks/periods/README.md의 분리 페이지를 사용한다.
OMP_NUM_THREADS=2 python benchmarks/image_tables.py "$TABLE_MODELS" --korean /tmp/period-data/f3-22.pdf
```

테스트는 PDF를 2배 크기의 PNG로 변환한 뒤 원본 텍스트 없이 실행했다. 영어는 저장소의 합성 표 HTML 정답과 행·열별 문자열을 공백까지 비교했다. Tesseract 5.5.0을 사용했다.

| PNG | 모델 행×열 | 보정 후 | 결과 |
|---|---|---|---|
| 영어 괘선 표 | 8×6 | 8×6 | 48/48 셀 일치 |
| 영어 무괘선 표 | 7×6 | 7×5 | 34/35 셀 일치. 0.03 m의 공백 누락 |
| 삼성전자 손익계산서 | 19×5 | 19×5 | 기간 헤더 두 쌍 병합. 영업이익 금액 32,725,961 일치. 행 이름 OCR 오류 |

삼성전자 원본 PDF는 모델 19×6에서 19×5, 현대글로비스 재무상태표는 52×7에서 44×6으로 보정됐다. 이 표본은 구현 중 확인한 사례다. 문서 전반의 정확도나 임의의 스캔에서 얻을 성능을 추정하기에는 부족하다.

## 한국어 이미지 셀 OCR

```sh
python -m pip install -e '.[image-tables,cell-ocr]'
parsing-image-tables --models "$TABLE_MODELS" --download --download-korean
parsing-image-tables --models "$TABLE_MODELS" --ocr-lang kor+eng scan.png > scan.json
```

[monkt/paddleocr-onnx의 한국어 PP-OCRv5](https://huggingface.co/monkt/paddleocr-onnx/tree/7b02d0a30a07ba2b92ad1ff5a8941ae2c633de65/languages/korean) 가중치와 사전을 고정하고 SHA-256을 확인한다. ONNX Runtime 1.32.0 CPU로 시험했다. 다운로드 후 한국어를 지정하면 PDF 단어가 없는 괘선 표에서 작동한다. 셀 안의 글자를 잘라 읽고 불확실하거나 기존 값과 다른 경우 여백을 바꿔 다시 읽는다. 같은 모델의 두 결과는 독립적인 검증이 아니다. JSON의 셀별 ocr 필드에 원래 값, 후보와 선택 근거가 남는다. 모델 오류가 나면 warnings를 확인한다.

과목과 기간 두 개 이상이 확인된 재무표에서 기간 열의 반복된 천 단위 구분자를 보정한다. 단일 소수점은 유지한다. 부호 충돌은 기존 금액을 유지한다. 첫 열의 한글 앞에서 목록 기호로 잘못 읽은 세로줄을 보정한다. 희미한 괘선은 두 축에서 모두 격자가 확인된 경우에만 재시도 결과를 쓴다. 자동 확정이나 최종 Markdown 교체는 하지 않는다.

### 재현과 한계

[기간별 평가 자료](../benchmarks/periods/README.md)의 prepare 단계로 만든 한 페이지 PDF를 사용한다. 저장소 루트에서 실행한다.

```sh
OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 python -m benchmarks.korean_images /tmp/period-data "$TABLE_MODELS"
```

5개 기업의 재무제표 8장을 2배 PNG로 변환했다. 추론에는 PNG만 입력했다. 평가 시에는 gold.txt의 수기 항목을 원본 PDF 격자에서 유일하게 찾은 위치와 비교했다. 표 누락은 오답으로 집계한다. 두 실행 모두 Tesseract kor+eng을 사용했고, 기존 버전은 6a6432c이다. [페이지별 결과](../benchmarks/results/korean_images.json)

| 지표 | 기존 | 격자 보정과 셀 OCR 적용 |
|---|---:|---:|
| 가장 큰 표에서 금액 발견 | 131/146 | 146/146 |
| 원래 위치에서 금액 일치 | 103/146 | 146/146 |
| 위치·계정명·기간·금액 일치 | 69/146 | 144/146 |
| 행 수와 열 수 모두 일치 | 6/8 | 8/8 |

삼성전자 25쪽 기말의 현금 및 현금성자산 행에서 목록 기호 인식 오류로 두 기간의 연결이 실패했다. 개발 중 확인한 소규모 표본이다. 행·열 수가 같아도 병합 범위나 모든 셀의 내용까지 맞는다는 뜻은 아니다. 실물 스캔의 노이즈, 다른 양식, 전체 워크플로의 품질은 별도 검증이 필요하다. 영어 합성 표 재실행은 48/48 및 34/35였다.

[공개 PDF 1,000쪽 비교와 이미지 표 25쪽 별도 평가](../benchmarks/results/independent.md)

## 영어 셀 OCR과 작은 표 재탐색

```sh
python -m pip install -e '.[image-tables,cell-ocr]'
parsing-image-tables --models "$TABLE_MODELS" --download --download-english
parsing-image-tables --models "$TABLE_MODELS" --ocr-lang eng page.png > page.json
```

[영어 PP-OCRv5 ONNX 파일](https://huggingface.co/monkt/paddleocr-onnx/tree/7b02d0a30a07ba2b92ad1ff5a8941ae2c633de65/languages/english)을 별도로 받는다. Tesseract 영어 데이터도 설치한다. 영어 가중치가 있고 언어가 eng이며 페이지에 PDF 단어가 없을 때만 추가 처리를 적용한다. 기본 모델 디렉터리와 영어 모델 디렉터리를 분리하면 같은 입력을 비교할 수 있다.

- 전체 화면에서 후보가 없으면 겹치는 네 영역에서 다시 찾는다. 약한 후보도 구조를 구성할 수 있으면 검토 대상으로 남긴다. 오탐이 늘 수 있다.
- 회전 감지 결과는 시계 방향으로 90도 보정하고 셀 좌표를 원래 페이지로 환산한다. 반대 방향 회전이나 기울기는 검증하지 않았다.
- 음영 머리글 아래 일정한 격자는 선으로 복원한다. 모든 열에 두 줄이 정렬된 경우에만 큰 행을 나눈다.
- 셀별 후보와 전체 표 토큰을 대조하고 어두운 머리글은 반전 후 다시 읽는다. 숫자, 단위와 식별자 보정은 추정이며 원래 문자열과 후보는 셀의 ocr 필드에 기록한다. 값이 바뀐 금액과 식별자는 확인이 필요하다.

### 같은 입력의 전후 비교

[공개 문서 목록과 채점 기준](../benchmarks/results/independent.md)의 tables 그룹에서 앞 25쪽을 개발에 쓰고 다음 25쪽은 모델과 선택 규칙을 정한 후 처음 채점했다. 영어 OCR을 사용한 다국어 표본이다. PDF의 단어는 입력하지 않았다. [결과 JSON](../benchmarks/results/english_cells.json)

| 구간 | 표가 반환된 페이지 | 셀 전체 일치 | 셀과 지정 관계 일치 |
|---|---:|---:|---:|
| 개발 25쪽, 기존 | 22/25 | 92/139 | 88/139 |
| 개발 25쪽, 개선 | 25/25 | 137/139 | 130/139 |
| 추가 25쪽, 기존 | 24/25 | 82/116 | 67/116 |
| 추가 25쪽, 개선 | 25/25 | 90/116 | 80/116 |

추가 표본의 출력도 이후 진단에 사용했다. 단위 헤더 분할 방지와 한 글자 충돌 시 기존 구문 보존을 추가한 뒤 저장한 OCR 후보로 50쪽을 재확인했으며 위 집계는 같았다. 다음 블라인드 시험은 새 구간이 필요하다. 합성 영어 표는 48/48과 35/35였다. 실제 표에는 여러 줄 문장, 체크박스, 첨자, 구두점과 행 병합 오류가 남는다. 표 없는 페이지의 오탐률은 이 결과에서 알 수 없다.

```sh
python -m benchmarks.independent_images "$OLM" "$TABLE_MODELS" --offset 0
python -m benchmarks.independent_images "$OLM" "$TABLE_MODELS" --offset 25
```

### 오류 검토 후 재실행

첫 평가의 신규 오답 중 두 건은 기존 머리글에 불필요한 괄호나 문자가 붙은 경우였다. 해당 충돌에서 원래 단어를 보존하도록 수정했다. 같은 입력의 탐지 결과와 전체 표 OCR 토큰을 캐시에서 읽고 셀 인식과 선택을 다시 실행했다. 두 구간 모두 이전 정답을 잃지 않았다. 아래 결과는 오류를 확인한 뒤 같은 자료에서 얻은 회귀 측정치다. 추가 표본의 첫 평가를 일반화 판단에 사용한다.

| 구간 | 셀 | 셀과 지정 관계 | 표가 반환된 페이지 |
|---|---:|---:|---:|
| 개발 | 137/139 | 131/139 | 25/25 |
| 추가 | 90/116 | 81/116 | 25/25 |

두 합성 표는 각각 48/48, 35/35였다. JSON의 english는 첫 평가, after_review는 회귀 측정이다.
