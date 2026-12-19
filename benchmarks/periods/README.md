# 한국어 재무·통계표의 행과 기간 검증

7개 PDF에서 선택한 물리 페이지 10개를 각각 한 페이지 PDF로 분리해 실행했다.
원본은 저장소에 배포하지 않는다. sources.json에 원본 링크와 SHA-256이 있다.
f0는 현대자동차, f3는 삼성전자, 60671과 69487은 해양수산부 자료다.
g0는 LK삼양, g1은 현대글로비스, g2는 SK이며 세 회사의 문서는 학습에서 제외했다.
검증 문서의 구조도 개발 중 살펴봤으므로 독립적인 블라인드 시험은 아니다.
gold.txt는 원문에서 선택한 행의 값과 병합 경계를 수작업으로 기록했다.
문서 전체 정확도, OCR 정확도, 기관별 일반화 성능을 추정할 규모는 아니다.

## 최종 Markdown 측정

각 셀을 문서·페이지·행 이름·열 이름으로 찾는다. 공백과 행 번호를 정규화하고
괄호, 쉼표, 부호, 백분율은 보존한다. 누락도 분모에 포함한다.
값 존재는 일치하는 칸 중 하나에 정답이 있는 경우다. 단일 값은 행이 하나이고
비어 있지 않은 값이 정답 하나뿐일 때다. 단일 열은 중복 열 제목도 허용하지 않는다.
아래 순서는 값 존재 / 단일 값 / 단일 열이다.

| 실행 | 개발 128개 | 학습 제외 68개 |
|---|---|---|
| a891a90 | 128 / 113 / 50 | 68 / 66 / 14 |
| 빈칸 보호 기본값 | 128 / 128 / 50 | 68 / 66 / 14 |
| 빈칸 보호 + 기간 모델 | 128 / 128 / 128 | 68 / 66 / 66 |

금액 자체는 이전에도 모두 존재했다. 현대글로비스 11쪽의 충당자산은 유동·비유동에
각각 등장한다. Markdown 단독 조회에서는 두 기간 모두 중복으로 남겼다.
IR의 header_numeric_pairs에서 section으로 구분할 수 있다.
검증 페이지 4개의 자동 승인 건수는 전후 모두 4개였다. 내부 표 유사도는
기간 모델 사용 시 원본도 대응되는 논리 열로 변환하므로 버전 간 개선 근거로 쓰지 않는다.

## 적용 범위

기본 동작은 기간별 재무표에 직전 행의 주석이나 금액을 복사하지 않는다.
PARSING_AGENT_PERIOD_MODEL=1 또는 WorkflowConfig(period_model=True)로
한국어 5·6열 괘선표의 Markdown 변환을 추가한다. 이미지 인식 모델은 포함하지 않는다.
7개 좌표·점유 특징을 사용하는 8·4 유닛의 두 은닉층 MLP로 인접 열 쌍을 분류한다.
임계값 0.95는 보정된 정답 확률이 아니다. 표 머리 좌표와 본문 값이 일치하고 두 열의
값이 한 행에서 충돌하지 않을 때만 두 기간을 함께 변환한다. IR의 period_columns는
원본의 0부터 시작하는 열 번호, 머리글 좌표, 모델 점수를 담는다.

개발 29쌍으로 학습한 모델의 검증 결과는 병합 6/6, 유지 12/12다.
개발 문서를 하나씩 제외한 4회 재학습에서는 69487 오병합 1건, f3 누락 2건이 있었다.
두 통계 자료는 같은 기관이므로 이 검사는 문서 단위다.
파서 비교는 워크플로 수리 전 단일 열 기준이다. Fast와 Layout 모두 검증 66/68,
개발 Fast 128/128, Layout 78/128이었다. Layout은 통계표 50개를 이 형식으로
제공하지 못했다. Layout이 같은 영역의 Fast 좌표를 사용할 때에는 원본 행 전체를
대조한다. 두 결과는 독립적인 투표로 쓸 수 없다. 파서별 신뢰도 자동 학습은 보류했다.

## 재현

저장소 루트에서 설치 후 sources.json의 파일을 각 키 이름으로 저장한다.
예를 들어 /tmp/documents/f0.pdf로 저장한다. 측정 환경은 PyMuPDF 1.27.2.3이다.
학습만 scikit-learn을 요구한다. fit.py는 추론 가중치를 다시 쓴다.
이전 버전은 같은 분리 페이지와 bench.py를 유지하고 PYTHONPATH를 이전 src로 설정해
default를 실행한다. 외부 API 키와 추적 설정은 해제한다.

```sh
export PYTHONPATH="$PWD/src"
export PARSING_AGENT_PERIOD_MODEL=0
python benchmarks/periods/bench.py prepare /tmp/documents /tmp/period-data
python benchmarks/periods/bench.py default /tmp/period-data /tmp/default-out
python benchmarks/periods/bench.py model /tmp/period-data /tmp/model-out
python benchmarks/periods/compare.py /tmp/period-data
python -m pip install -e '.[period-training]'
python benchmarks/periods/fit.py /tmp/period-data/edges.json
```
