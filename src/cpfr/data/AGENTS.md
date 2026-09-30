# cpfr.data

## 범위

원본 dunnhumby 파일을 받아(`fetch`), 두 조직의 저장소로 나누고(`owners`, `build`), 평가용 데이터를 만든다(`backtest`, `inject`).

이 모듈이 하지 않는 일:
- 예측, 추정, 반출 정책 판정. 에이전트는 이 모듈이 만든 저장소 파일을 읽는 쪽이다. 에이전트가 `owners` 함수를 호출해 원본에서 데이터를 다시 만들면 안 된다.
- 평가 채점. `backtest`·`inject` 는 가림 구간과 truth 를 만들어 돌려줄 뿐이고, 비교·점수 계산은 `cpfr.evaluation` 이 한다.

## 경계

- `owners` 의 제조사 함수(`manufacturer_products`, `promo_plan`, `shipments`, `build_manufacturer`)는 `manufacturer` 인자로 준 제조사의 UPC 만 출력한다. 출력에 `store_num` 컬럼과 판매량 컬럼을 두지 않는다(`shipments.units` 는 판매량이 아니라 출고 수량이다).
- `build_retailer` 는 거래를 변형 없이 `pos_weekly` 로 넣는다. 유통사 쪽에 파생 컬럼이나 제조사 데이터를 섞지 않는다.
- `backtest`·`inject` 는 평가자 전용이다. 에이전트 코드에서 import 되지 않아야 한다.
- 이 모듈은 `data/` 아래 파일을 만들지만, 그 파일을 커밋하지 않는다.

## 불변식

- 제조사 산출물 세 파일에는 자사 UPC 외의 행과 `store_num` 컬럼이 없다.
- 유통사 DB 테이블은 정확히 `stores`, `products`, `pos_weekly` 다. `pos_weekly` 행 수는 원본 거래 행 수(실데이터 524,950)와 같다.
- `promo_plan` 의 모든 행은 `feature_share + display_share + tpr_share > 0` 이다.
- `shipments.units == shipments.cases * 12` 이고, 주 w 의 출고는 주 w−1 판매만으로 계산된다. 첫 주 행은 없다.
- `backtest.split` 의 두 결과는 행을 빠뜨리거나 겹치지 않고, 가림 구간의 모든 주가 학습 구간의 모든 주보다 뒤다.
- `inject.promo_lift` 는 조용한 (상품, 주) 하나의 행만 바꾸고(표시는 실제 캠페인 주에서 복사, 판매는 표시 있는 매장만 늘림), 행 수·dtype 을 유지하며, 입력을 제자리에서 바꾸지 않는다(테스트로 확인). truth 는 한 행이고 실현 배수를 담는다. 같은 (upc, week, seed) 면 배수가 달라도 같은 템플릿이다. `promo_lift` 는 같은 seed 면 같은 결과다. `inject.stockout` 은 주어진 (매장, 시작 주, 주 수) 목록의 행만 지우는 결정론적 함수이고(어디에 심을지는 `cpfr.evaluation.stockout` 이 고름), 입력·dtype 을 바꾸지 않으며, truth 는 지운 행마다 한 행이다.

## 구현 방식

- 함수는 pandas DataFrame 을 받아 새 DataFrame 을 돌려주는 순수 함수이고, 파일 입출력은 `build_*`, `fetch`, `convert`, `build.build` 에만 있다. 새 파생 규칙도 이 분리를 따른다. 파생 함수를 먼저 DataFrame 수준에서 테스트할 수 있게 한다.
- 제조사 대상은 문자열 `manufacturer` 인자로 받는다. `OUR_MANUFACTURER = "KELLOGG"` 는 `build` 에서만 쓴다. 파생 함수 안에 Kellogg 를 하드코딩하지 않는다.
- 조인·키는 `inject.KEY = ["store_num", "upc", "week_end_date"]` 를 쓴다. 매장 목록의 키는 `stores.store_id` 로 이름이 다르다.
- 무작위성은 `np.random.default_rng(seed)` 하나로만 만든다.

## 테스트

- 합성 픽스처(`tests/conftest.py`): UPC 1·2 KELLOGG, 3 GENERAL MI, 매장 4곳, 30주, 모든 조합에 행이 있음, 판촉 확률 20%, 판촉 시 판매 약 2배.
- 새 파생 규칙은 합성 데이터로 (1) 경계(자사 UPC 만, 매장 컬럼 없음), (2) 값 하나를 손으로 계산한 기대값과 비교, (3) 첫 주·빈 주 같은 가장자리를 테스트한다.
- 실데이터에서만 드러나는 성질(행 수, 제조사 수, 공백)은 `tests/test_build.py` 에 `realdata` 마커로 넣는다.
- 합성 픽스처에는 판매 공백이 없다. 공백을 다루는 코드는 공백이 있는 입력을 테스트 안에서 직접 만들어 검증한다.
- 알려진 가장자리: 가격 결측 행(할인율 NaN → 평균에서 빠짐), `stockout` 에 없는 행·같은 매장 두 번·`weeks < 1`(`ValueError`, 원본 키 (매장, 상품, 주)가 유일하다고 가정), `promo_lift` 에 조용한 주가 아닌 주를 주거나 그 상품에 캠페인 주가 없음(`ValueError`), 템플릿 할인율 결측·무한(템플릿 평균으로 대체), 정가 결측 행(가격 그대로), `split` 의 주 수 부족(`IndexError`).
