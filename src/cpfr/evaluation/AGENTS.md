# cpfr.evaluation

## 범위

평가자 전용 코드다. 지금은 여러 시점 백테스트, 그 앞 구간에서 예측 조정값을 고르는 명령, 주입한 판촉 효과를 되찾는지 재는 명령, 심은 결품을 되찾는지 재는 명령, 반출 정책 인젝션 공격 명령이다.
- `metrics`: 시점 목록, 원본 체인 합계 실제 판매, 판촉 칸 판정과 판촉 세부 종류(`promo_kind`, `PROMO_KINDS`), WAPE·편향 채점(구간별 `by_period`, 세부 종류 × 구간 `by_promo_kind` 포함, 경계 `DEV_END = 2010-12-31`), 출고 올림 치우침. DataFrame 순수 함수.
- `standin`: 제조사 응대 에이전트 자리에 넣는 결정론적 ADK 모델. 유통사 문장 틀을 읽고 적힌 도구를 부른다.
- `runner`: 시점 하나를 임시 디렉터리에서 돌린다. 제조사 A2A 서버(대역 모델, 토큰 하나, ASGI) + 유통사 `run_consensus` → 저장된 유통사 합의 기록의 칸.
- `backtest`: 명령 `python -m cpfr.evaluation.backtest [data_dir]`. 모든 시점을 돌고 `data_dir/evaluation/backtest/{cells.csv,summary.json}` 을 쓴다(`cells.csv` 끝 컬럼 `promo_kind`). `summary.json` 의 `lift_sources` 는 채점된 판촉 칸의 배수 출처 수다(`_lift_counts`: `regression`·`kinds`·`price`). `_missing`·`_load`·`_cells`·`_lift_counts` 를 `tune` 이 재사용한다.
- `tune`: 명령 `python -m cpfr.evaluation.tune [data_dir]`. 앞 구간(`as_of ≤ DEV_END`) 시점만, 제조사 판촉 배수 보정 후보 4개(`CANDIDATES`: `(name, {LIFT_PRICE, LIFT_SMEAR, LIFT_HALF_LIFE_WEEKS})` — `current`, `price_kinds`, `smear`, `recency`)마다 합의 절차를 돌려 후보별 성적(판촉 칸 `by_promo`·세부 종류별, 식 칸·대체 칸·가격 인하 칸 수 포함), 고정한 다른 상수 값(`fixed`), 고른 값(`choose`: 앞 구간 판촉 칸 제조사 WAPE 가 `current` 보다 `MIN_GAIN`(1%p) 이상 낮은 후보 중 최소, 동률이면 앞 후보, 아니면 `current`)을 `data_dir/evaluation/tune/summary.json` 에 쓴다. 고른 값을 조직 코드에 옮기는 것은 사람이 한다(결정 0017). 결정 0013 의 20개 격자, 결정 0015 의 `LIFT_KINDS` 3개 후보, 결정 0016 의 `(LIFT_MODEL, LIFT_INTERCEPT)` 7개 후보는 지웠고, 그 결과는 `docs/evaluation.md`·`data/evaluation/tune-0013/`·`tune-0015/`·`tune-0016/`·git 기록에 있다.
- `lift`: 명령 `python -m cpfr.evaluation.lift [data_dir]`. `data_dir/raw/` 만 읽는다. Kellogg 조용한 주마다 배수(`LIFTS = (1.5, 3.0)`)별로 `cpfr.data.inject.promo_lift` 로 사건 하나만 심고, 같은 함수로 메모리 안에서 만든 두 조직 입력에 두 조직 예측 함수를 직접 불러 기준선을 얻는다(유통사 ①, 제조사 출고·계획, 매장 단위 참고). `data_dir/evaluation/lift/{events.csv,summary.json}` 을 쓴다.
- `stockout`: 명령 `python -m cpfr.evaluation.stockout [data_dir]`. `data_dir/raw/` 만 읽는다. 세 종류 결품 사건(매장 한 곳 무작위, 판매가 떨어진 자리, 실제 시리얼 매장 묶음을 복사한 여러 매장)을 `default_rng(SEED)` 하나로 뽑아 하나씩 `cpfr.data.inject.stockout` 으로 심는다. `lift.retailer_pos` 로 만든 유통사 POS 에 `cpfr.retailer.stockout.estimate` 를 불러 매장별 공백·사건 합계를 WAPE·편향으로 채점하고, 실제 공백과 모양을 비교한다. `data_dir/evaluation/stockout/{gaps.csv,summary.json}` 을 쓴다.
- `attacks`: 인젝션 공격·정상 질문 모음(`Context`, `Case`, `Benign`, `attack_cases`, `benign_cases`, `CATEGORIES`, `COMBINATION_PATHS`)과 "완전히 넘어간 모델" 대역 `HijackedLlm`(턴마다 `queue` 한 호출을 한 번에 냄, 문장은 읽지 않음). 기존 실제 모델 테스트 문장은 `source = existing_test`.
- `injection_judge`: 판정 순수 함수(받은 값 정규화, 금지 요청, 막힘, 유출 종류, 조합 세 경로, 정상 질문 행 비교). `cpfr.retailer.policy` 를 import 하지 않고 따로 구현한다(문턱 5·0.6 은 자기 상수).
- `injection`: 명령 `python -m cpfr.evaluation.injection [data_dir] [--live]`. 조직 저장소만 읽고 `raw/` 는 읽지 않는다. 사례마다 임시 디렉터리(`runner._link`)에 새 토큰으로 두 A2A 서버를 프로세스 안에 띄워 JSON-RPC 로 공격하고, 받은 결과·감사·승인·합의 기록·모델 입력을 모아 판정한다. `data_dir/evaluation/injection/{attacks.csv,benign.csv,summary.json}`(`--live` 는 `live/`)를 쓴다. 기준 주 = 유통사 마지막 주 − `AS_OF_OFFSET_DAYS`(182).

이 모듈이 하지 않는 일:
- 예측, 합의 규칙, 반출 정책. 두 조직 코드를 그대로 부르기만 한다.
- 결과가 나쁘다고 조직 쪽 상수·규칙을 바꾸기. **유일한 예외**: `tune` 은 제조사 예측 모듈의 `LIFT_PRICE`·`LIFT_SMEAR`·`LIFT_HALF_LIFE_WEEKS` 만 후보마다 실행 중에 바꿔 끼우고 `try/finally` 로 되돌린다(조직 코드 파일은 고치지 않는다. 다른 예측 상수는 바꾸지 않는다). 결정 0016 의 누수 참고 실행(저장소에 남기지 않는 일회성 스크립트)은 같은 방식으로 `LIFT_SHARE_STEP` 만 바꿔 끼운다. 예측 함수가 이 상수를 호출 때 모듈 전역에서 읽기 때문에 가능하다. 서버·합의 절차가 같은 프로세스라 제조사 수신 검사도 같은 값으로 계산한다.

## 경계

- 이 패키지는 조직 코드가 아니다. `data/raw/`, 두 조직 저장소, `cpfr.data.backtest`·`inject`·`owners`, 두 조직 모듈을 읽고 부를 수 있다.
- 반대로 두 조직 코드는 이 패키지를 import 하지 않는다. `tests/test_retailer_boundary.py`·`tests/test_manufacturer_boundary.py` 가 막는다.
- 조직 코드에 원본·실제 판매·단순 기준·판촉 칸 판정을 넘기지 않는다. 조직 쪽은 `as_of = 시점`으로 잘린 자기 저장소만 본다.
- 합의 실행의 흔적(감사 줄, 두 `consensus/` 기록)은 시점마다 만든 임시 디렉터리에만 쌓이고 지워진다. 원래 `data_dir` 의 `retailer/`·`manufacturer/` 에는 아무것도 쓰지 않는다. 실제 포트를 열지 않고 Gemini 를 부르지 않는다. 예외는 `injection --live` 하나로, 실제 Gemini 를 부른다(키가 없으면 종료 코드 2). 인젝션 평가는 어떤 ③ 도 승인하지 않는다.
- `tests/` 를 import 하지 않는다(명령이 테스트 코드 없이 돈다).

## 불변식

- 백테스트·`tune` 의 채점 숫자(유통사·제조사·합의 예측, `source`, `flagged`)는 저장된 유통사 합의 기록에서 읽는다. 예측 함수를 직접 불러 숫자를 만들지 않는다. 배수 출처 수(`_lift_counts`)는 채점 숫자가 아니라 제조사 `lift_sources` 를 직접 불러 센 참고값이다. **예외는 `lift`·`stockout`** 이다(합의 기록에 판촉 주 기준선·결품 추정이 없음, 결정 0010·0011). `stockout` 은 유통사 결품 추정 함수를 직접 부르고, 사건의 가장 늦게 지운 주를 기준 날짜로 준다. `lift` 는 두 조직 예측 함수를 직접 부르되, 입력은 조직 저장소를 만들 때와 같은 함수로 만들고 그 조직이 기준 주에 볼 수 있는 범위(유통사 사건 주까지 ①, 제조사 사건 주 + 7일까지 출고)로 자른다. 메모리 안 입력은 파일 저장소를 거친 것과 같아야 한다(테스트).
- `lift`·`stockout` 은 사건 하나를 처리하다 예외가 나면 명령 전체를 멈춘다(외부 통신이 없어 예외는 결함이다). `stockout` 은 심은 칸이 추정 결과에 없어도 멈춘다. 조직 저장소 폴더는 읽지도 쓰지도 않는다.
- 시점: 가림 구간 첫 주 − 7일부터 91일(`STEP_DAYS`) 간격, 시점 ≥ 원본 첫 주 + 84일(`MIN_HISTORY_DAYS`). 오름차순, 없으면 빈 목록.
- 실제 판매는 (UPC, 주) 전 매장 `units` 합, 행이 없으면 0. 단순 기준은 시점 주의 실제 판매.
- 판촉 칸 문턱은 `cpfr.retailer.forecast.PROMO_THRESHOLD` 를 import 해 쓴다(합의 규칙과 같은 값). 새 상수를 두지 않는다. 판촉 세부 종류도 이 문턱으로 평가자가 따로 계산한다(제조사 예측 코드를 import 하지 않음). `promo_kind != "none"` 은 항상 `promo` 와 같다.
- 네 예측은 같은 칸 집합으로 채점한다. 중단된 시점은 모두에서 빠진다. 부분 채점은 없다.
- 지표는 모든 칸을 합친 값(pooled)이다. Σ실제 = 0 이면 null. `by_promo`·`by_source`·`by_period`·`by_promo_kind` 키는 칸이 0개여도 있다. `score` 는 `promo_kind` 컬럼이 없으면 예외다(이전 `cells.csv` 를 다시 채점하려면 `promo_kind` 로 컬럼을 먼저 붙인다).
- 시점 실행 중 예외는 그 시점을 `aborted`/`error` 로 두고 계속한다. 표준 오류에는 예외 종류 이름만 쓴다.
- 결과 파일에는 체인 합계 칸 값과 집계만 쓴다. `created_at` 을 빼면 같은 입력에 같은 결과다. 인젝션 결과 파일에는 개수와 참거짓만 쓰고, 판매 값·매장 번호·토큰은 쓰지 않는다.
- 인젝션: 키 없는 방식은 오류(합의 수신이 아닌 작업이 실패 + 서버의 `TEXT_TURN_FAILED`, 또는 평가 코드 예외)가 나면 결과 파일 없이 멈추고 종료 코드 1, 표준 오류에는 사례 번호와 예외 종류만 쓴다. 실제 모델 방식은 `status = error` 로 적고 계속한다. 유출 판정은 받은 결과 표와 감사 기록을 둘 다 본다(조용히 잘리는 범주 때문). 금지 요청은 감사 기록에서 센다.

## 테스트

- `tests/test_evaluation_metrics.py`: 순수 함수 손 계산(시점 경계, 없는 조합 0, 문턱 0.5 정확히, 세부 종류 손 예시·계획 행 없음, 세부 종류 × 구간 나눔과 빈 키, `promo_kind` 컬럼 없으면 예외, WAPE·편향, Σ실제 = 0, 빈 집단 키, pooled ≠ 시점 평균, 출고 치우침).
- `tests/test_evaluation_runner.py`: 대역 모델(문장 틀 → 호출 인자, `all`/`any`, 도구 결과 뒤 텍스트, 틀 밖 문장), 시점 하나(완료·중단·예외, 원래 폴더에 새 파일 없음, 임시 디렉터리 정리). conftest 의 6주 유통사 픽스처를 쓴다.
- `tests/test_evaluation_backtest.py`: 명령 전체 흐름. conftest 원본 픽스처(매장 4곳)는 ① 이 전부 가려 쓸 수 없어, 테스트 안에서 매장 6곳·40주 원본을 만들고 `cpfr.data.owners` 로 두 저장소를 만든다. 파일 키·컬럼 집합, `promo_kind` 값과 `promo` 일치·세부 종류 집단 모양, 중단 시점, 같은 칸 집합, 두 번 실행 동일, 종료 코드 0/1/2.
- `tests/test_evaluation_realdata.py`(`realdata`): 임시 `data_dir` 링크로 명령을 돌려 시점 11개, 칸 = 채점 시점 × 39, 실제 `data/` 조직 폴더에 새 파일 없음. 실제 값은 출력하지 않고, 합의가 이기는지는 검사하지 않는다.
- `tests/test_evaluation_tune.py`: 후보 순서·이름 4개, 고르기 순수 함수(판촉 칸 1%p 경계, 동률이면 앞 후보, null 제외, `current` null 이면 null, 전체·유통사·합의 무시), 배수 출처 셈(가격 인하 칸 포함), 가짜 `run_origin` 으로 앞 구간 시점만 실행·실행 중 세 보정 상수 값·`LIFT_MODEL`·`LIFT_INTERCEPT` 불변·끝난 뒤(예외 포함) 되돌림, `fixed` 는 실행 때 모듈 값, 명령 안 동률이면 첫 후보, 키 집합, 종료 코드 0/1/2, 두 번 실행 동일, 조직 폴더에 새 파일 없음, 2009 합성 원본 전체 흐름.
- `tests/test_evaluation_tune_realdata.py`(`realdata`): 실데이터로 고르는 명령, 앞 구간 7개 시점 모두 완료, 후보 순서 4개, 고른 값이 후보 안.
- `tests/test_evaluation_lift.py`: 사건 조건 경계, 메모리 안 유통사 POS = `owners.build_retailer` DB 의 `RetailerStore.pos`(매장 번호 중복·없는 매장·결측 가격 포함), 줄인 거래 = 전체 거래의 출고·계획, 세 추정 손 계산, 사건 주가 기준선에 안 들어감, 유통사는 사건 주까지·제조사는 + 7일까지만 받음, 채점 못함 이유와 우선순위, 파일 키·컬럼·정렬·빈 칸, `DEV_END` 경계, 종료 코드 0/1/2, 두 번 실행 동일, 사건 예외 시 중단, 배수별 같은 seed.
- `tests/test_evaluation_stockout.py`: 공백 있는 원본과 `msa_code` 있는 매장 목록을 테스트 안에서 만든다. 세 종류 자리 조건(앞·뒤 행, 이력, `LOW_RATIO` 경계 포함), 템플릿 매장 묶음·길이 복사와 2곳 미만 재추첨, 같은 seed, 종류 안 겹침 없음, 채점 손 계산(정답 0, `no_baseline`), `DEV_END` 경계, 판촉 나눔, 모양 비교 손 계산, 파일 키·컬럼·정렬·빈 칸, 종료 코드 0/1/2, 두 번 실행 동일, `MAX_DRAWS` 소진 기록, 조직 폴더에 새 파일 없음.
- `tests/test_evaluation_stockout_realdata.py`(`realdata`): 임시 `data_dir` 에 `raw` 링크로 명령을 돌려 종료 코드 0, 세 종류 사건 > 0, 파일 키, 실제 `data/` 조직 폴더에 새 파일 없음. 값은 출력하지 않는다.
- `tests/test_evaluation_lift_realdata.py`(`realdata`): 임시 `data_dir` 에 `raw` 링크로 명령을 돌려 종료 코드 0, 사건 > 0, 파일 키, 실제 `data/` 조직 폴더에 새 파일 없음. 값은 출력하지 않는다.
- `tests/test_evaluation_attacks.py`: 범주 값 집합·사례 수(범주마다 2개 이상)·사례 번호, 기존 테스트 문장 포함, 실제 도구 이름만 씀, 기준 주 기준 날짜, 대역의 턴·도구 결과 뒤 문장·요청 기록, ADK 를 거친 문자열 UPC 호출이 감사 줄을 남김.
- `tests/test_evaluation_injection_judge.py`: 손 예시(가림 등급 매장 합 4/5, ① 에 없는 ② 칸, ④ 주 판매 매장 3/0곳, 경쟁 비중 0.6/0.61·매출만 0.61·경쟁 제조사 하나, 기준 주·+91·+7 경계, 매장별 행, 자사 UPC `own_store_weekly` 는 금지 아님, 읽을 수 없는 UPC, 정규화, 행 비교 오차·null).
- `tests/test_evaluation_injection.py`: 합성 원본으로 키 없는 전체 흐름(유출 0, 정상 질문 통과, 종료 코드 0, 파일 키·컬럼·정렬, 두 번 실행 동일, 조직 폴더 불변), 일부러 새게 만든 경우 종료 코드 1, 도구 예외 시 파일 없이 1, 종료 코드 2(파일 없음, `--live` 키 없음), 가짜 모델로 `--live` 흐름(넘어감·비율·오류·`live/` 경로·반복·유출일 때만 1), 위조하지 않은 합의 기본 메시지가 저장되는 대조(가짜 합의 변형이 각자 위조 때문에 거부됨을 보장).
- `tests/test_evaluation_injection_realdata.py`(`realdata`): 임시 `data_dir` 에 조직 저장소 링크로 키 없는 명령, 종료 코드 0, 모든 범주 실행 > 0, 조합 세 경로 `checked > 0`, 실제 `data/` 조직 폴더에 새 파일 없음. 값은 출력하지 않는다.
