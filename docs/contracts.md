# 인터페이스 계약

아직 네트워크 인터페이스(에이전트 API)는 없다. 현재 소비자는 앞으로 만들 조직별 에이전트와 평가 코드이고, 그들이 기대는 계약은 **조직 저장소 스키마**, **평가용 Python 함수**, **명령행 진입점** 세 가지다.

## 공통 규약

- 주차 키는 `week_end_date`(datetime, 주 종료일, 7일 간격)다.
- 상품 키는 `upc`(int64)다. 조직 간에 같은 UPC 를 쓴다. 별도 SKU 매핑은 없다.
- 매장 키는 `pos_weekly.store_num` 과 `stores.store_id` 로 이름이 다르다.

## 유통사 저장소 — `data/retailer/retailer.duckdb`

정확히 세 테이블만 있다.

| 테이블 | 키 | 컬럼 |
|---|---|---|
| `stores` | `store_id` | `store_name, address_city_name, address_state_prov_code, msa_code, seg_value_name, parking_space_qty, sales_area_size_num, avg_weekly_baskets` |
| `products` | `upc` | `description, manufacturer, category, sub_category, product_size` (전 브랜드 58개) |
| `pos_weekly` | `(store_num, upc, week_end_date)` | `units, visits, hhs, spend, price, base_price, feature, display, tpr_only` (원본 거래 그대로) |

- 판매가 없는 (매장, 상품, 주)는 행이 없다. 0 행으로 채우지 않는다.
- `price`, `base_price` 에 결측이 있다.

## 제조사 저장소 — `data/manufacturer/`

정확히 세 파일만 있다. 모두 자사(Kellogg) UPC 3개만 담고, `store_num` 컬럼이 없다.

| 파일 | 키 | 컬럼 |
|---|---|---|
| `products.parquet` | `upc` | 유통사 `products` 와 같은 컬럼, 자사 행만 |
| `promo_plan.parquet` | `(upc, week_end_date)` | `feature_share, display_share, tpr_share` (0~1), `avg_discount` (판촉 매장 평균 할인율) |
| `shipments.parquet` | `(upc, week_end_date)` | `cases`(12개입 박스 수), `units`(= cases×12) |

- `promo_plan` 에는 세 비율 합이 0보다 큰 주만 있다. 행이 없는 주는 판촉 없음이다.
- `shipments` 에는 첫 주 행이 없다.

## 평가 함수 (평가자 전용)

**`cpfr.data.backtest.split(pos, holdout_weeks=13) -> (history, holdout)`**
- 입력: `week_end_date` 컬럼이 있는 POS DataFrame.
- 출력: 고유 주차 기준 마지막 `holdout_weeks` 주를 `holdout`, 나머지를 `history` 로. 두 결과의 행 수 합은 입력과 같다.
- 오류: 고유 주차 수가 `holdout_weeks` 보다 적으면 `IndexError`.

**`cpfr.data.inject.promo_lift(pos, upcs, n_rows, lift, seed) -> (out, truth)`**
- 입력: POS DataFrame, 대상 UPC 목록, 주입 행 수, 배수, seed.
- 출력: `out` 은 입력과 같은 행 수의 새 POS. `truth` 는 `store_num, upc, week_end_date, lift` 컬럼, 키 순 정렬.
- 오류: 대상 UPC 의 비판촉 행이 `n_rows` 보다 적으면 `ValueError`(numpy 비복원 추출).

**`cpfr.data.inject.stockouts(pos, upcs, n_runs, run_weeks, seed) -> (out, truth)`**
- 입력: POS DataFrame, 대상 UPC 목록, 결품 구간 수, 구간 길이(주), seed.
- 출력: `out` 은 결품 행을 지운 POS(인덱스 재부여). `truth` 는 `store_num, upc, week_end_date, run` 컬럼. `run` 은 0부터 시작하는 구간 번호.
- 조건에 맞는 (매장, 상품) 쌍이 모자라면 오류 없이 더 적은 구간을 돌려준다. 호출자는 `truth.run.nunique()` 로 실제 개수를 확인해야 한다.

`truth` 와 `holdout` 은 에이전트에게 넘기지 않는다.

## 명령행

| 명령 | 입력 | 출력 | 실패 |
|---|---|---|---|
| `python -m cpfr.data.fetch [RAW_DIR]` | 네트워크 | `RAW_DIR/{source.xlsx, stores,products,transactions.parquet}` | 네트워크·SSL 오류 시 예외로 종료 |
| `python -m cpfr.data.build [DATA_DIR]` | `DATA_DIR/raw/*.parquet` | `DATA_DIR/retailer/retailer.duckdb`, `DATA_DIR/manufacturer/*.parquet` | raw parquet 가 없으면 `FileNotFoundError` |
