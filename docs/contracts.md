# 인터페이스 계약

아직 조직 간 네트워크 인터페이스(A2A)는 없다. 현재 계약은 **조직 저장소 스키마**, **유통사 에이전트**(요청자가 부르는 도구와 감사 기록), **평가용 Python 함수**, **명령행 진입점** 네 가지다.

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

## 유통사 에이전트 — `cpfr.retailer`

**만들기.** `cpfr.retailer.agent.build_agent(requester, data_dir="data", as_of=None, model="gemini-2.5-flash") -> LlmAgent`
- `requester`: 제조사 이름(`products.manufacturer` 값, 예: `KELLOGG`). 대소문자까지 정확히 맞아야 한다. `products` 에 없는 이름이면 에이전트는 만들어지지만 모든 요청이 `unknown_requester` 로 거부된다.
- `data_dir`: data 루트. `data_dir/retailer/retailer.duckdb` 만 읽고, `data_dir/retailer/audit.jsonl` 에 추가한다.
- `as_of`: 마지막으로 볼 수 있는 `week_end_date`(포함). `date` 또는 `YYYY-MM-DD`. 생략하면 전체 주.
- 모델 호출 없이 도구만 쓰려면 `cpfr.retailer.tools.build_tools(requester, data_dir, as_of=None)` 가 아래 다섯 함수를 그 순서로 돌려준다.
- `agent_from_env()` 는 같은 값을 환경 변수 `CPFR_REQUESTER`(필수, 없으면 `RuntimeError`), `CPFR_DATA_DIR`, `CPFR_AS_OF`, `CPFR_MODEL` 에서 읽는다. ADK 진입점 `agents/retailer/agent.py` 가 이것으로 `root_agent` 를 만든다.

**도구.** 요청자·기준 주·데이터 경로는 인자가 아니다. 인자는 모두 선택이다. 날짜는 `YYYY-MM-DD`, 양 끝 포함이다.

| 도구 | 인자 | 결과 |
|---|---|---|
| `list_own_products()` | 없음 | 요청자 자사 상품 목록 `[{upc, description, category, sub_category, product_size}]`. 감사 기록 없음 |
| `own_chain_weekly(upcs, start, end)` | `upcs: list[int]`(생략·빈 목록 = 자사 전체) | 행 키 `upc, week_end_date` + 판매 값 |
| `own_segment_weekly(upcs, start, end)` | 같음 | 행 키 `upc, week_end_date, segment` + 판매 값 |
| `own_store_weekly(upcs, start, end)` | 같음 | 항상 행 없음(`needs_approval` 또는 `deny`) |
| `category_weekly(category, start, end)` | `category: str`(생략 = 자사 카테고리 전부) | 행 키 `category, week_end_date` + `category_units, category_spend, own_units_share, own_spend_share` |

판매 값은 `units, spend, avg_price, avg_base_price, feature_share, display_share, tpr_share` 다(정의는 `docs/business-rules.md`).

**요청 도구 반환.** 키는 항상 다섯 개다.
- `decision` ∈ {`allow`, `deny`, `needs_approval`}
- `reason` ∈ {`ok`, `unknown_requester`, `invalid_request`, `not_own_product`, `not_own_category`, `store_level_requires_approval`}. `allow` 는 항상 `ok`.
- `rows`: 행 dict 목록. `allow` 가 아니면 빈 목록. 날짜는 `YYYY-MM-DD`, 결측은 null. 행은 키 순서로 정렬된다.
- `suppressed_cells`: ①② `allow` 일 때 가린 칸 수(정수), 그 밖에는 null.
- `suppressed_weeks`: ④ `allow` 일 때 가린 주 수(정수), 그 밖에는 null.
- 오류: 감사 기록을 쓰지 못하거나 유통사 DB 가 없으면 도구가 예외로 끝난다(행을 돌려주지 않음). 인자 타입이 선언과 다르면(예: `upcs=["abc"]`) ADK 가 도구 실행 전에 오류를 LLM 에 돌려준다. 이 경우 감사 기록이 남지 않는다.

**감사 기록 — `data_dir/retailer/audit.jsonl`.** 요청 도구 호출 하나당 JSON 한 줄이다.

| 필드 | 값 |
|---|---|
| `ts` | UTC ISO 8601 |
| `requester` | 에이전트를 띄울 때 정한 요청자 |
| `as_of` | `YYYY-MM-DD` 또는 null |
| `request` | `own_chain_weekly` · `own_segment_weekly` · `own_store_weekly` · `category_weekly` |
| `params` | 도구가 받은 인자 그대로(`upcs, category, start, end` 중 해당하는 것). JSON 으로 못 쓰는 값은 repr 문자열 |
| `decision`, `reason` | 반환과 같음 |
| `rows` | 반환 행 수 |
| `suppressed_cells`, `suppressed_weeks` | 반환과 같음 |

`retailer/` 디렉터리가 없으면 만들지 않고 실패한다. `cpfr.data.build` 는 `retailer.duckdb` 만 지우고 다시 만들므로 감사 기록은 build 후에도 남는다.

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
| `adk run agents/retailer` / `adk web agents` | 환경 변수 `CPFR_REQUESTER` 등, Gemini 키 | 유통사 에이전트와 대화(터미널 / 로컬 웹 화면) | `CPFR_REQUESTER` 가 없으면 에이전트 로드 실패 |
