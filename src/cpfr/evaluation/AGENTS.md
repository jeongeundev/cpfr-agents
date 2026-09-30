# cpfr.evaluation

## 범위

평가자 전용 코드다. 지금은 여러 시점 백테스트와, 그 앞 구간에서 예측 조정값을 고르는 명령이다.
- `metrics`: 시점 목록, 원본 체인 합계 실제 판매, 판촉 칸 판정, WAPE·편향 채점(구간별 `by_period` 포함, 경계 `DEV_END = 2010-12-31`), 출고 올림 치우침. DataFrame 순수 함수.
- `standin`: 제조사 응대 에이전트 자리에 넣는 결정론적 ADK 모델. 유통사 문장 틀을 읽고 적힌 도구를 부른다.
- `runner`: 시점 하나를 임시 디렉터리에서 돌린다. 제조사 A2A 서버(대역 모델, 토큰 하나, ASGI) + 유통사 `run_consensus` → 저장된 유통사 합의 기록의 칸.
- `backtest`: 명령 `python -m cpfr.evaluation.backtest [data_dir]`. 모든 시점을 돌고 `data_dir/evaluation/backtest/{cells.csv,summary.json}` 을 쓴다. `_missing`·`_load`·`_cells` 를 `tune` 이 재사용한다.
- `tune`: 명령 `python -m cpfr.evaluation.tune [data_dir]`. 앞 구간(`as_of ≤ DEV_END`) 시점만, 기준선 주 수 후보(`CANDIDATES = (3, 5, 8, 13)`)마다 합의 절차를 돌려 후보별 성적과 조직별로 고른 N(`choose`)을 `data_dir/evaluation/tune/summary.json` 에 쓴다. 고른 값을 조직 코드에 옮기는 것은 사람이 한다.

이 모듈이 하지 않는 일:
- 예측, 합의 규칙, 반출 정책. 두 조직 코드를 그대로 부르기만 한다.
- 결과가 나쁘다고 조직 쪽 상수·규칙을 바꾸기. **유일한 예외**: `tune` 은 두 조직 예측 모듈의 `BASELINE_WEEKS` 를 후보마다 실행 중에만 바꿔 끼우고 `try/finally` 로 되돌린다(조직 코드 파일은 고치지 않는다). 두 예측 함수가 이 상수를 호출 때 모듈 전역에서 읽기 때문에 가능하다. 서버·합의 절차가 같은 프로세스라 제조사 수신 검사도 같은 값으로 계산한다.
- 주입 truth 채점(아직 없음).

## 경계

- 이 패키지는 조직 코드가 아니다. `data/raw/`, 두 조직 저장소, `cpfr.data.backtest`, 두 조직 모듈을 읽고 부를 수 있다.
- 반대로 두 조직 코드는 이 패키지를 import 하지 않는다. `tests/test_retailer_boundary.py`·`tests/test_manufacturer_boundary.py` 가 막는다.
- 조직 코드에 원본·실제 판매·단순 기준·판촉 칸 판정을 넘기지 않는다. 조직 쪽은 `as_of = 시점`으로 잘린 자기 저장소만 본다.
- 합의 실행의 흔적(감사 줄, 두 `consensus/` 기록)은 시점마다 만든 임시 디렉터리에만 쌓이고 지워진다. 원래 `data_dir` 의 `retailer/`·`manufacturer/` 에는 아무것도 쓰지 않는다. 실제 포트를 열지 않고 Gemini 를 부르지 않는다.
- `tests/` 를 import 하지 않는다(명령이 테스트 코드 없이 돈다).

## 불변식

- 채점 숫자(유통사·제조사·합의 예측, `source`, `flagged`)는 저장된 유통사 합의 기록에서 읽는다. 예측 함수를 직접 불러 숫자를 만들지 않는다.
- 시점: 가림 구간 첫 주 − 7일부터 91일(`STEP_DAYS`) 간격, 시점 ≥ 원본 첫 주 + 84일(`MIN_HISTORY_DAYS`). 오름차순, 없으면 빈 목록.
- 실제 판매는 (UPC, 주) 전 매장 `units` 합, 행이 없으면 0. 단순 기준은 시점 주의 실제 판매.
- 판촉 칸 문턱은 `cpfr.retailer.forecast.PROMO_THRESHOLD` 를 import 해 쓴다(합의 규칙과 같은 값). 새 상수를 두지 않는다.
- 네 예측은 같은 칸 집합으로 채점한다. 중단된 시점은 모두에서 빠진다. 부분 채점은 없다.
- 지표는 모든 칸을 합친 값(pooled)이다. Σ실제 = 0 이면 null. `by_promo`·`by_source` 키는 칸이 0개여도 있다.
- 시점 실행 중 예외는 그 시점을 `aborted`/`error` 로 두고 계속한다. 표준 오류에는 예외 종류 이름만 쓴다.
- 결과 파일에는 체인 합계 칸 값과 집계만 쓴다. `created_at` 을 빼면 같은 입력에 같은 결과다.

## 테스트

- `tests/test_evaluation_tune.py`: 고르기 순수 함수(최소 WAPE, 동률 큰 N, null 제외, 합의 무시), 가짜 `run_origin` 으로 앞 구간 시점만 실행·실행 중 두 상수 = N·끝난 뒤(예외 포함) 되돌림, 키 집합, 종료 코드 0/1/2, 두 번 실행 동일, 조직 폴더에 새 파일 없음, 2009 합성 원본 전체 흐름.
- `tests/test_evaluation_tune_realdata.py`(`realdata`): 실데이터로 고르는 명령, 앞 구간 7개 시점 모두 완료, 고른 값이 후보 안.

- `tests/test_evaluation_metrics.py`: 순수 함수 손 계산(시점 경계, 없는 조합 0, 문턱 0.5 정확히, WAPE·편향, Σ실제 = 0, 빈 집단 키, pooled ≠ 시점 평균, 출고 치우침).
- `tests/test_evaluation_runner.py`: 대역 모델(문장 틀 → 호출 인자, `all`/`any`, 도구 결과 뒤 텍스트, 틀 밖 문장), 시점 하나(완료·중단·예외, 원래 폴더에 새 파일 없음, 임시 디렉터리 정리). conftest 의 6주 유통사 픽스처를 쓴다.
- `tests/test_evaluation_backtest.py`: 명령 전체 흐름. conftest 원본 픽스처(매장 4곳)는 ① 이 전부 가려 쓸 수 없어, 테스트 안에서 매장 6곳·40주 원본을 만들고 `cpfr.data.owners` 로 두 저장소를 만든다. 파일 키·컬럼 집합, 중단 시점, 같은 칸 집합, 두 번 실행 동일, 종료 코드 0/1/2.
- `tests/test_evaluation_realdata.py`(`realdata`): 임시 `data_dir` 링크로 명령을 돌려 시점 11개, 칸 = 채점 시점 × 39, 실제 `data/` 조직 폴더에 새 파일 없음. 실제 값은 출력하지 않고, 합의가 이기는지는 검사하지 않는다.
