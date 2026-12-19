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
