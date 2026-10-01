# 인터페이스 계약

현재 계약은 **조직 저장소 스키마**, **유통사 에이전트**(요청자가 부르는 도구, 감사 기록, 승인 대기 기록), **유통사 A2A 서버**(조직 간 와이어), **제조사 에이전트**(담당자 에이전트, 반출 정책, 응대 에이전트, 제조사 A2A 서버), **유통사 담당자 에이전트**, **합의 예측**(절차 반환, 조직 간 합의 메시지와 영수증, 두 조직의 합의 기록), **평가용 Python 함수**(`cpfr.data`·`cpfr.evaluation`, 평가 결과 파일), **명령행 진입점**이다. 조직 간 통신은 양방향이다.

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
- 위 세 파일은 `cpfr.data.build` 가 만든다. 이 밖에 제조사 서버가 `audit.jsonl`(추가 쓰기)과 `consensus/<run_id>.json`(합의 수신)을 쓰고, 제조사가 직접 만드는 토큰 파일 `partners.json` 을 읽는다. 모두 저장소 스키마가 아니다.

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

`own_store_weekly` 는 A2A 서버 안(작업 문맥 `tools.task_context(task_id)` 이 설정된 경우)에서 `needs_approval` 이면 승인 대기 기록을 만들고 그 번호를 `approval_id` 로 돌려준다. 직접 실행(`adk run agents/retailer`)에서는 기록을 만들지 않는다.

판매 값은 `units, spend, avg_price, avg_base_price, feature_share, display_share, tpr_share` 다(정의는 `docs/business-rules.md`).

**요청 도구 반환.** 키는 항상 여섯 개다.
- `decision` ∈ {`allow`, `deny`, `needs_approval`}
- `reason` ∈ {`ok`, `unknown_requester`, `invalid_request`, `not_own_product`, `not_own_category`, `store_level_requires_approval`}. `allow` 는 항상 `ok`.
- `rows`: 행 dict 목록. `allow` 가 아니면 빈 목록. 날짜는 `YYYY-MM-DD`, 결측은 null. 행은 키 순서로 정렬된다.
- `suppressed_cells`: ①② `allow` 일 때 가린 칸 수(정수), 그 밖에는 null.
- `suppressed_weeks`: ④ `allow` 일 때 가린 주 수(정수), 그 밖에는 null.
- `approval_id`: ③ 이 승인 대기 기록을 만들었으면 그 번호(문자열), 그 밖에는 null.
- 오류: 감사 기록을 쓰지 못하거나 유통사 DB 가 없으면 도구가 예외로 끝난다(행을 돌려주지 않음). 설치된 ADK(2.10)는 도구 인자 검사가 기본으로 꺼져 있어, 인자 타입이 선언과 달라도(예: `upcs=["abc"]`) 도구가 불리고 정책이 판정한다(숫자 문자열 UPC 는 정수로 읽고, 읽을 수 없으면 `invalid_request`). 감사 기록이 남는다. ADK 인자 검사(`ADK_ENABLE_FUNCTION_TOOL_ARG_VALIDATION`)를 켜면 이런 호출은 도구 전에 LLM 에 오류로 돌아가고 감사 기록이 남지 않는다.

**감사 기록 — `data_dir/retailer/audit.jsonl`.** 요청 도구 호출, 인증 실패, 승인 이벤트마다 JSON 한 줄이다. 모든 줄의 필드 집합이 같다. 승인 명령어도 같은 파일에 추가한다.

| 필드 | 값 |
|---|---|
| `ts` | UTC ISO 8601 |
| `requester` | 요청자(직접 실행은 띄울 때 정한 값, 서버는 토큰의 제조사). 인증 실패 줄은 null |
| `as_of` | `YYYY-MM-DD` 또는 null |
| `request` | `own_chain_weekly` · `own_segment_weekly` · `own_store_weekly` · `category_weekly` · `consensus_push`(합의 전송) · `consensus_resend`(합의 재전송, 둘 다 `cpfr.retailer.consensus` 가 씀). 인증 실패 줄은 null |
| `params` | 도구가 받은 인자 그대로(`upcs, category, start, end` 중 해당하는 것). JSON 으로 못 쓰는 값은 repr 문자열 |
| `decision`, `reason` | 반환과 같음 |
| `rows` | 반환 행 수 |
| `suppressed_cells`, `suppressed_weeks` | 반환과 같음. 승인 이벤트 줄은 null |
| `approval_id` | ③ 승인 대기 기록 번호. 해당 없으면 null |

- `decision` ∈ {`allow`, `deny`, `needs_approval`, `approved`, `rejected`, `cancelled`, `abandoned`}
- `reason` ∈ {`ok`, `unknown_requester`, `invalid_request`, `not_own_product`, `not_own_category`, `store_level_requires_approval`, `owner_approved`, `owner_rejected`, `policy_recheck_failed`, `requester_cancelled`, `server_restart`, `release_failed`, `unauthenticated`}

| 이벤트 | decision / reason | 쓰는 곳 |
|---|---|---|
| 요청 도구 판정 | 기존 판정·이유 | 도구 |
| 소유자 승인 / 거절 | `approved`/`owner_approved`, `rejected`/`owner_rejected` | 승인 명령어 |
| 승인 결과 내보냄 | `allow`/`owner_approved`(rows = 내보낸 행 수) | 서버 재개 |
| 재확인 실패 / 계산 오류 | `rejected`/`policy_recheck_failed`, `abandoned`/`release_failed` | 서버 재개 |
| 요청자 취소 / 재시작 정리 | `cancelled`/`requester_cancelled`, `abandoned`/`server_restart` | 서버 |
| 인증 실패 | `deny`/`unauthenticated`(requester·request null, params 모두 null) | 서버 |
| 합의 전송 | `allow`/`ok`. `requester` = 제조사 이름, `as_of` = 설정 값, `params` = `{upcs: 칸 UPC 오름차순, category: null, start: 첫 예측 주, end: 마지막 예측 주}`, `rows` = 칸 수, `suppressed_*`·`approval_id` null | 합의 절차(전송 직전) |

승인 이벤트 줄의 `params`·`as_of` 는 승인 기록에 적힌 값이다.

`retailer/` 디렉터리가 없으면 만들지 않고 실패한다. `cpfr.data.build` 는 `retailer.duckdb` 만 지우고 다시 만들므로 감사 기록은 build 후에도 남는다.

## 승인 대기 기록 — `data_dir/retailer/approvals.json`

`cpfr.retailer.approvals` 만 읽고 쓴다(서버와 승인 명령어). 파일 잠금 아래 임시 파일 + 교체로 쓴다. `retailer/` 디렉터리가 없으면 만들지 않고 실패한다.

- 기록 필드: `approval_id`(12자 16진수), `requester`, `request`(`own_store_weekly`), `params`(`upcs, start, end`, 받은 그대로), `as_of`, `task_id`, `created`, `updated`, `state`.
- `state` ∈ {`pending`, `approved`, `released`, `rejected`, `cancelled`, `abandoned`}. 최종 상태는 `released`, `rejected`, `cancelled`, `abandoned`.
- 허용 전이: `pending→approved→released`, `pending|approved→rejected`(approved 에서는 `policy_recheck_failed` 만), `pending|approved→cancelled`, `pending|approved→abandoned`(`server_restart`, approved 에서는 `release_failed` 도). 먼저 기록된 전이가 이긴다.
- API: `create(data_dir, *, requester, params, as_of, task_id) -> approval_id`, `transition(data_dir, approval_id, to_state, *, reason=None) -> (changed, state)`, `get`, `for_task`, `all_records`, `abandon_open(data_dir) -> list`.

**승인된 ③ 결과**(`policy.store_rows`, `tools.release_approved(requester, data_dir, approval_id)`): 행 키 `store_num, upc, week_end_date`(실제 매장 번호), 값 `units, spend, avg_price, avg_base_price, feature_share, display_share, tpr_share`(매장 한 곳 기준, 플래그는 0/1). 승인 기록의 인자와 기준 주 그대로 계산한다. 최소 판매 매장 수는 적용하지 않는다. `release_approved` 는 재확인 → 계산 → `released` 전이 → 감사 `allow` → 반환 순서다. 기록이 approved 가 아니거나 전이에 지면 None 을 돌려준다.

## 유통사 A2A 서버 — `cpfr.retailer.server`

**만들기.** `create_app(data_dir, as_of=None, model=DEFAULT_MODEL, tokens=None, host, port) -> Starlette`. `tokens` 는 `{토큰: 제조사}` dict 또는 파일 경로(생략 시 `data_dir/retailer/partners.json`). 앱을 만들 때 남은 승인 대기 기록을 `abandoned` 로 정리한다. 실행 진입점 `python -m cpfr.retailer.server`(환경 변수는 아래 표).

**와이어(a2a-sdk 1.1.5, A2A 1.0, JSON-RPC).**
- 에이전트 카드: `GET /.well-known/agent-card.json`, 토큰 불필요. 요청 종류 ①~④ 스킬 설명과 Bearer 보안 방식만 있고 데이터 값은 없다. `streaming=false`, `push_notifications=false`.
- 그 밖의 모든 호출: `POST /`, 헤더 `Authorization: Bearer <토큰>`, `A2A-Version: 1.0`. 토큰이 없거나 틀리면 HTTP 401.
- 요청자는 토큰으로만 정해진다. 작업 조회·목록·재전송·취소는 그 요청자의 작업만 본다(다른 요청자의 작업은 TaskNotFound). 스트리밍·구독·푸시 알림 설정·확장 카드·v0.3 호환 경로는 꺼져 있다.
- 요청 메시지는 텍스트 조각만 모델에 간다. 확장 요청 헤더는 무시한다.
- 작업 상태: 완료(completed), 입력 대기(input-required, ③ 승인 대기), 거절(rejected, ③ 모두 거절), 취소(canceled), 실패(failed).
- 응답 작업에는 `policy_results` 라는 artifact 가 항상 하나 있다(같은 artifact 번호로 교체). 데이터 조각 하나:

```json
{"as_of": "YYYY-MM-DD | null",
 "results": [{"request": "...", "params": {"upcs": [], "category": null, "start": null, "end": null},
              "decision": "allow | deny | needs_approval", "reason": "...",
              "rows": [], "suppressed_cells": null, "suppressed_weeks": null, "approval_id": null}]}
```

  `results` 는 그 작업에서 지금까지 불린 요청 도구의 반환값이다(`list_own_products` 제외). 재개로 정리된 ③ 은 같은 `approval_id` 의 `needs_approval` 항목을 대신한다. 승인이면 `allow`/`owner_approved` + 행, 거절이면 `deny`/`owner_rejected` 또는 `policy_recheck_failed`.
- 재개: 입력 대기 작업에 같은 작업 번호로 메시지를 보낸다. 서버는 모델을 돌리지 않고 승인 기록으로만 판정하고, 정해진 영어 안내문을 돌려준다. 끝난 작업에 보내면 오류다.
- 취소: `CancelTask`. 실행 중인 턴이나 내보내기가 끝날 때까지 기다린 뒤 열린 기록을 `cancelled` 로 바꾸고, `policy_results` 를 싣고 취소 상태로 끝낸다.

## 제조사 에이전트 — `cpfr.manufacturer`

**저장소.** `store.ManufacturerStore(data_dir, as_of=None)`: `products()`, `promo_plan(upcs, start, end)`(기준 주 무관), `shipments(upcs, start, end)`(`week_end_date ≤ as_of + 7일`), `manufacturer`(products 의 유일한 제조사 이름, 아니면 `ValueError`), `last_week`(기준 주와 무관한 `shipments` 의 가장 늦은 주, 행이 없으면 `ValueError`), `is_week_end(day)`. `upcs=[]` 는 빈 결과다.

**만들기.** `agent.build_agent(data_dir, retailer_url, token, as_of=None, model=DEFAULT_MODEL, http_client=None) -> LlmAgent`, `agent.agent_from_env()`(`CPFR_RETAILER_URL`·`CPFR_RETAILER_TOKEN` 필수, 없으면 `RuntimeError`). 도구 묶음은 `tools.build_tools(data_dir, retailer_url, token, as_of=None, http_client=None)`.

| 도구 | 인자 | 결과 |
|---|---|---|
| `list_own_products()` | 없음 | 자사 상품 목록 |
| `get_promo_plan(upcs, start, end)` | 선택 | 프로모션 계획 행(전 기간) |
| `get_shipments(upcs, start, end)` | 선택 | 출고 행(기준 주 + 7일까지) |
| `ask_retailer(request, upcs, category, start, end)` | `request` 필수(①~④ 코드). ①②③ 은 `upcs`, ④ 는 `category` | 아래 공통 반환 |
| `check_retailer_request(request_id)` | 작업 번호(UUID) | 공통 반환 |
| `cancel_retailer_request(request_id)` | 작업 번호(UUID) | 공통 반환 |

- `ask_retailer` 검사: 요청 코드, 자사 UPC(생략·빈 목록 = 전체), 자사 카테고리(생략 = 전체), 날짜 형식·주 종료일·`start ≤ end`, 날짜가 유효 기준 주(`as_of`, 없으면 `store.last_week`)보다 늦지 않음, 요청 종류에 맞지 않는 인자. 어기면 아무것도 보내지 않고 `invalid`.
- 보내는 문장은 `tools.REQUEST_TEMPLATE`(영어, 생략한 값은 `all`/`any`)과 재개용 `tools.CHECK_TEXT` 뿐이다. 유통사 지시문이 `all`/`any` 를 인자 생략으로 읽도록 짝을 맞춰 두었다.
- **공통 반환**: `status` ∈ {`completed`, `waiting_approval`, `rejected`, `canceled`, `failed`, `invalid`}, `request_id`(작업이 없으면 null), `text`(유통사 문장, 신뢰하지 않음), `results`(자기 기준 주 뒤 행을 뺀 `policy_results.results`), `retailer_as_of`, `as_of_mismatch`(한쪽만 null 인 경우 포함해 기준 주가 다르면 true), `dropped_rows`, `reason`(실패·invalid 이유, 그 밖에는 null). 401, 없는 작업, 끝난 작업에 재전송, 통신 오류, `policy_results` 가 없거나 둘 이상이면 `failed`.

## 제조사 반출 정책 — `cpfr.manufacturer.policy`

- `decide(request, params, own_upcs, horizon_end) -> (decision, reason)`: 계획·출고 행 없이 판정한다. 순서: 인자 형식 오류(`invalid_request`) → 자사 아닌 UPC(`not_own_product`) → 계획·예측의 `start`·`end` 가 `horizon_end` 뒤(`beyond_horizon`) → `allow`/`ok`.
- `parse_upc(value) -> int`, `parse_date(value) -> date | None`: 정책과 서버의 결과 표 정규화가 같은 방식으로 인자를 읽게 하는 공개 함수.
- `compute(request, params, frame, effective_as_of) -> DataFrame`: `allow` 가 아닌 요청이면 `ValueError`(소유 UPC 는 다시 보지 않으므로 호출 쪽이 `decide` 를 먼저 부르고 자사 행만 넘긴다). 출고 `+7일`, 계획·예측 범위 끝(`end` 생략 시) 적용, 예측은 `effective_as_of` 이하 주 제외, `(upc, week_end_date)` 정렬. `frame` 은 계획·출고 행(값 그대로) 또는 예측 프레임.
- 상수 `HORIZON_DAYS = 91`, `SHIPMENT_LAG_DAYS = 7`, `horizon_end(effective_as_of)`. 요청 코드 `PROMO_PLAN = "promo_plan_weekly"`, `SHIPMENTS = "shipments_weekly"`, `FORECAST = "forecast_weekly"`.

**예측 — `cpfr.manufacturer.forecast.forecast(shipments, promo_plan, upcs, effective_as_of) -> DataFrame`.** 순수 함수, 디스크를 읽지 않는다. 컬럼 `upc, week_end_date, forecast_units, baseline_units, lift, promo_planned`, `upcs` 중 예측이 있는 UPC 마다 13주(유효 기준 주 + 7일 × 1…13), `(upc, week_end_date)` 정렬. 판매 주가 유효 기준 주 이하인 출고만 쓴다(넘겨도 무시. 그 주 기준선·판촉 직후 비율에서도 같다). 상수 `PROMO_THRESHOLD = 0.5`, `WINDOW_WEEKS = 13`, `HORIZON_WEEKS = 13`, `BASELINE_WEEKS = 13`, `LIFT_BASE = "per_week"`(`"current"` 또는 `"per_week"`), `POST_PROMO = False`, `LEVEL_WEIGHT = 0.25`, `LIFT_KINDS = "four_pooled"`(`"two"`, `"four"`, `"four_pooled"`), `LIFT_MODEL = "display_feature_discount"`(`"kinds"`, `"display"`, `"display_feature"`, `"display_feature_discount"`), `LIFT_INTERCEPT = "pooled"`(`"pooled"`, `"per_upc"`), `LIFT_MIN_WEEKS_PER_COEF = 3`, `LIFT_SHARE_STEP = None`(없음 또는 양의 실수), `LIFT_PRICE = "regression"`(`"regression"`, `"kinds"`), `LIFT_SMEAR = False`, `LIFT_HALF_LIFE_WEEKS = None`(없음 또는 양수). `BASELINE_WEEKS` 부터 뒤의 열둘은 호출 때 모듈 전역에서 읽는다(평가의 `tune` 이 실행 중에만 `LIFT_PRICE`·`LIFT_SMEAR`·`LIFT_HALF_LIFE_WEEKS` 를 바꿔 끼운다). 0009 모델은 `"current"`, `False`, `0.0`, `"two"`, `"kinds"` 이고, 0013 모델은 `LIFT_KINDS = "two"`·`LIFT_MODEL = "kinds"`, 0015 모델은 `LIFT_MODEL = "kinds"` 다. 판매 대리값은 출고 주 − 7일의 판매로 본다. 기준 주 a 의 기준선 = `LEVEL_WEIGHT` × 수준 주 대리값 + (1 − `LEVEL_WEIGHT`) × M. M 은 a 까지 13주 창의 비판촉 주 중 가장 최근 `BASELINE_WEEKS` 개의 중앙값(모자라면 있는 것, 없으면 창 전체 중앙값, 창에 값이 없으면 기준선 없음), 수준 주는 창 안 비판촉 주 중 앞 주의 계획 종류도 비판촉인 가장 최근 주(없으면 기준선 = M). 현재 기준선 = 유효 기준 주의 기준선. 판촉 세부 종류(T = 0.5, 세 비율 최대 ≥ T 인 주만)는 `both`(전단·진열 ≥ T), `display`(진열 ≥ T, 전단 < T), `feature`(전단 ≥ T, 진열 < T), `price`(그 밖)이고, 앞의 셋이 강한 판촉이다. 판촉 주 w 의 비율 = 대리값 ÷ 기준값이고, 기준값은 `LIFT_BASE` 가 `"current"` 면 현재 기준선, `"per_week"` 면 기준 주 w − 7일의 기준선(없거나 0 이면 그 주를 건너뜀)이다. 계획 세부 종류 k 의 배수는 기준 주 이하 비율의 중앙값을 아래 순서로 보아 처음 값이 있는 것(주 하나면 충분, 모두 없으면 1, `"current"` 에서 현재 기준선 0 이면 그 상품의 비율은 모두 건너뜀): `"two"` 는 그 상품의 k 의 두 갈래 종류(강한 판촉 전체 또는 `price`) → 그 상품의 모든 판촉 주. `"four"` 는 그 상품의 k → (k 가 강한 판촉일 때만) 그 상품의 강한 판촉 전체 → 그 상품의 모든 판촉 주. `"four_pooled"` 는 `"four"` 의 첫 단계 바로 뒤에 `shipments` 의 모든 UPC 의 k 주 비율을 한데 모은 중앙값(`upcs` 와 무관, 상품마다 자기 기준값)을 넣는다. 세부 종류 이름은 반환에 나오지 않는다. 판촉 직후 주(계획 종류 없음 + 앞 주가 판촉)의 직후 비율은 같은 기준값으로 낸 그 상품의 중앙값, 없으면 `shipments` 의 모든 UPC 를 모은 중앙값(`upcs` 와 무관), 그것도 없으면 1. 연속 배수(`LIFT_MODEL` 이 `"kinds"` 가 아닐 때): `shipments` 의 모든 UPC 의 판촉 주(판매 주 ≤ 기준 주, 비율 > 0, 입력 결측 없음)로 log(비율) = 절편 + Σ 기울기 × 입력(`"display"` = `display_share`, `"display_feature"` = + `feature_share`, `"display_feature_discount"` = + `avg_discount`, 그 주 계획 행 값)을 최소제곱으로 맞추고(`"pooled"` 절편 하나, `"per_upc"` 맞춤 주가 있는 상품마다 절편·기울기 공유), 맞춤 주 수 ≥ `LIFT_MIN_WEEKS_PER_COEF` × 계수 개수이고 계수(rank)가 계수 개수일 때만, `LIFT_HALF_LIFE_WEEKS` 가 H 면 맞춤은 무게 0.5^(나이 ÷ H)(나이 = (유효 기준 주 − 판매 주) 일수 ÷ 7)의 가중 최소제곱이다(주 수·rank 조건은 무게 없이). 판촉 예측 주의 배수 = exp(그 주 입력의 식 값) × s 를 맞춤 비율 [최솟값, 최댓값]으로 자른 값. s 는 `LIFT_SMEAR` 가 참이면 맞춤 주들의 exp(로그 잔차) 평균(무게가 있으면 같은 무게로 가중), 거짓이면 1. 식을 쓸 수 없거나 `"per_upc"` 에서 그 상품의 맞춤 주가 없거나 그 주 입력에 결측이 있으면 그 주는 세부 종류 배수(s 없음). `LIFT_PRICE` 가 `"kinds"` 면 세부 종류 `price` 인 판촉 예측 주는 언제나 세부 종류 배수다(맞춤 데이터에는 그대로 들어간다). `LIFT_SHARE_STEP` 이 있으면 식 입력의 두 비율만 그 단위로 반올림한다(판촉 판정·종류에는 쓰지 않음). `lift` 는 그 주에 적용한 배수다: 판촉 주는 연속 배수 또는 세부 종류 배수, `POST_PROMO` 가 참이고 판촉 직후 주면 직후 비율, 그 밖은 1.0. `POST_PROMO` 가 거짓이면 판촉 아닌 주의 `lift` 는 1.0 이다. `promo_planned` 는 그 주 계획이 판촉(네 세부 종류 중 하나)일 때만 참이다(판촉 직후 주는 거짓). 모든 행에서 `forecast_units = baseline_units × lift` 다.

**배수 출처 — `cpfr.manufacturer.forecast.lift_sources(shipments, promo_plan, upcs, effective_as_of) -> DataFrame`.** `forecast` 와 같은 입력·같은 행·같은 정렬, 같은 내부 계산. 컬럼 정확히 `upc, week_end_date, lift_source`, 값 집합 정확히 `none`(판촉 아닌 주), `kinds`(세부 종류 배수: `LIFT_MODEL` 이 `"kinds"` 이거나 식을 쓸 수 없어 대체), `regression`(연속 배수), `price`(`LIFT_MODEL` 이 `"kinds"` 가 아니고 `LIFT_PRICE` 가 `"kinds"` 라서 세부 종류 배수를 쓴 `price` 주). 평가만 부른다(응대·수신·합의 코드는 부르지 않고 출처 이름은 반환·메시지에 나가지 않는다).

## 제조사 응대 에이전트 — `cpfr.manufacturer.responder`

**만들기.** `build_responder_agent(requester, data_dir, as_of=None, model=DEFAULT_MODEL) -> LlmAgent`(이름 `manufacturer_responder`, 모델을 부르지 않음). 도구 묶음은 `build_responder_tools(requester, data_dir, as_of=None)`. 유효 기준 주 = `as_of or store.last_week`(호출마다 계산), 계획 범위 끝 = 유효 기준 주 + 91일.

| 도구 | 인자 | 결과 |
|---|---|---|
| `list_own_products()` | 없음 | 자사 상품 `[{upc, description, category, sub_category, product_size}]`. 감사 없음 |
| `promo_plan_weekly(upcs, start, end)` | `upcs: list[int] | None`(생략·빈 목록 = 자사 전체), 날짜 선택 | 행 키 `upc, week_end_date` + `feature_share, display_share, tpr_share, avg_discount` |
| `shipments_weekly(upcs, start, end)` | 같음 | 행 키 `upc, week_end_date` + `cases, units` |
| `forecast_weekly(upcs, start, end)` | 같음 | 행 키 `upc, week_end_date` + `forecast_units, baseline_units, lift`(실수, 그 주에 적용한 배수: 판촉 주는 종류 배수, 판촉 직후 보정이 켜져 있으면 판촉 직후 주는 직후 비율, 그 밖은 1.0), `promo_planned`(bool, 판촉 주일 때만 참). 예측 입력은 요청 기간·상품과 무관하게 자사 상품 전체의 출고(저장소 기본 범위)·계획(전 기간)이고, 예측은 요청 상품만 낸다. 기간은 `compute` 가 자름. 그래서 같은 상품·기준 주면 어떤 조합으로 요청해도 같은 행이고 수신 검사의 재계산과 같다 |

- 요청 도구 반환은 항상 세 키 `decision` ∈ {`allow`, `deny`}, `reason` ∈ {`ok`, `invalid_request`, `not_own_product`, `beyond_horizon`}, `rows`(`allow` 가 아니면 빈 목록, 날짜 `YYYY-MM-DD`, NaN → null, `(upc, week_end_date)` 순).
- 순서: 판정 → 조회 → 감사 → 반환. 감사 실패는 예외다.
- `task_results()`: 서버가 작업마다 여는 문맥(contextvars). 요청 도구가 감사 뒤에 `{request, params, decision, reason, rows}` 를 더한다. 문맥이 없으면 아무것도 하지 않는다.

**감사 기록 — `data_dir/manufacturer/audit.jsonl`.** `audit.record(data_dir, *, requester, as_of, request, params, decision, reason, rows)`. 필드 `ts, requester, as_of, request, params, decision, reason, rows`, 모든 줄의 필드 집합이 같다.

| 필드 | 값 |
|---|---|
| `requester` | 토큰의 유통사 이름. 인증 실패 줄은 null |
| `as_of` | 설정한 기준 주 또는 null |
| `request` | `promo_plan_weekly` · `shipments_weekly` · `forecast_weekly` · `consensus_receive`(합의 수신). 인증 실패 줄은 null |
| `params` | `upcs, start, end` 를 받은 그대로(JSON 으로 못 쓰는 값은 repr 문자열). 인증 실패 줄은 모두 null |
| `decision`, `reason` | 반환과 같음. 인증 실패는 `deny`/`unauthenticated`. 합의 수신은 `allow`/`ok` 또는 `deny`/(`invalid_request` · `not_own_product` · `as_of_mismatch` · `forecast_mismatch` · `duplicate_run`) |
| `rows` | 반환 행 수. 합의 수신은 메시지 형식을 읽을 수 있으면 칸 수, 아니면 0 |

합의 수신 줄의 `params` 는 `{upcs: 칸 UPC 오름차순(중복 없음), start: 첫 예측 주, end: 마지막 예측 주}` 다. 형식 거부로 칸을 다 읽지 못하면 읽을 수 있는 만큼만 적고, 읽은 값이 없는 칸은 null 이다(`cells` 가 목록이 아니면 셋 다 null). 숫자 값과 실행 번호는 적지 않는다.

`manufacturer/` 디렉터리가 없으면 만들지 않고 실패한다.

## 제조사 A2A 서버 — `cpfr.manufacturer.server`

**만들기.** `create_app(data_dir, as_of=None, model=DEFAULT_MODEL, tokens=None, host, port) -> Starlette`. `tokens` 는 항목이 정확히 하나인 `{토큰: 유통사}` dict 또는 파일 경로(생략 시 `data_dir/manufacturer/partners.json`). 파일이 없거나, 비었거나, 형식이 틀렸거나, 항목이 둘 이상이면 `RuntimeError`. 경로는 앱을 만들 때 붙는다(lifespan 불필요). 종료 때 `app.state.request_handler.aclose()`.

**와이어(a2a-sdk 1.1.5, A2A 1.0, JSON-RPC).**
- 에이전트 카드 `GET /.well-known/agent-card.json`(토큰 불필요): 요청 종류 세 개(`promo_plan_weekly`, `shipments_weekly`, `forecast_weekly`)의 설명과 Bearer 보안 방식만. `streaming=false`, `push_notifications=false`.
- 그 밖의 호출: `POST /`, `Authorization: Bearer <토큰>`, `A2A-Version: 1.0`. 토큰이 없거나 틀리면 HTTP 401.
- 합의 조각(`kind` 가 `cpfr.consensus.v1` 인 데이터 조각)이 없는 메시지는 텍스트 조각만 모델로 간다(다른 조각은 버림). 텍스트가 없으면 모델 없이 실패. 합의 조각이 있으면 아래 합의 수신 경로로 간다. 확장 요청 헤더는 무시. 스트리밍·구독·푸시 알림·확장 카드·v0.3 호환은 꺼져 있다.
- 작업 상태: 완료(completed) 또는 실패(failed). 대기 상태가 없다. 끝난 작업에 보내면 오류, 취소는 받지 않는다.
- 합의 조각이 없는 메시지의 응답 작업에는 `policy_results` artifact 가 항상 하나 있다. 데이터 조각 하나:

```json
{"as_of": "YYYY-MM-DD | null",
 "results": [{"request": "promo_plan_weekly | shipments_weekly",
              "params": {"upcs": [], "start": null, "end": null},
              "decision": "allow | deny", "reason": "...", "rows": []}]}
```

  `as_of` 는 설정한 기준 주. `params` 는 정규화해 싣는다(UPC 정수 목록, 날짜 `YYYY-MM-DD` 또는 null, 읽을 수 없는 칸은 `[]`/null. 감사 기록에는 받은 그대로). `upcs: []` 는 "자사 전체"와 "읽을 수 없음"(이때는 거절이라 행 없음) 둘 다를 뜻한다.

**합의 수신 경로.** 모델을 부르지 않는다.
- 새 작업의 메시지 조각이 합의 조각 **하나뿐**이면 수신 검사를 한다. 합의 조각에 텍스트나 다른 조각이 섞였거나, 이미 있는 작업으로 온 메시지에 합의 조각이 있으면 `deny`/`invalid_request` 로 거부한다(영수증 `run_id` null).
- 수신 검사 순서와 이유 값: 형식 `invalid_request` → 같은 실행 번호 기록 있음(`consensus/<run_id>.json` 존재) `duplicate_run` → 자사 UPC `not_own_product` → 기준 주 `as_of_mismatch` → 칸 집합(자사 상품 × 서버 유효 기준 주 뒤 13주, 중복 없음) `invalid_request` → 제조사 예측 재계산 비교(`math.isclose`, 상대 1e-9) `forecast_mismatch` → `allow`/`ok`(저장 때 배타적 생성이 경쟁하면 `duplicate_run`). 형식 조건: 아래 합의 메시지의 키가 모두 있고 다른 키가 없음(모든 층), 실행 번호는 소문자 표준 UUID 문자열, `created_at` 은 UTC 오프셋(`+00:00`)이 붙은 ISO 8601, 날짜 `YYYY-MM-DD`, 숫자는 유한하고 0 이상(bool 은 숫자 아님, `upc`·`units` 는 정수로 떨어지는 double 허용), `params` 두 값은 0 초과 1 이하, `source` ∈ {`average`, `manufacturer`, `retailer`}, `flagged` bool.
- 응답: 저장했으면 작업 완료, 거부면 실패. 두 경우 모두 artifact `consensus_receipt` 하나에 데이터 조각 하나 `{"run_id": "문자열 | null", "decision": "allow | deny", "reason": "..."}`. `run_id` 는 메시지의 실행 번호가 표준 UUID 로 읽히면 그 값, 아니면 null. 이 경로의 응답에는 `policy_results` 가 없다. 서버 문장은 고정 영어 문장이다.
- 저장소를 읽을 수 없거나 감사 기록을 쓰지 못하는 등 예상 밖 오류면 영수증 없이 실패로 끝난다(허용을 보고하지 않는다).
- 저장: `data_dir/manufacturer/consensus/<run_id>.json` = 받은 메시지(정수 칸은 int 로 되돌림) + `received_at`(UTC ISO 8601). 배타적 생성이라 덮어쓰지 않는다. `consensus/` 가 없으면 만들고, `manufacturer/` 가 없으면 만들지 않고 실패한다. 파일을 쓴 뒤 허용 감사 줄을 쓰고, 그 줄을 못 쓰면 파일을 지운다.

## 유통사 담당자 에이전트 — `cpfr.retailer.planner`

**만들기.** `build_planner_agent(data_dir, manufacturer_url, token, manufacturer_name, as_of=None, model=DEFAULT_MODEL, http_client=None) -> LlmAgent`(이름 `retailer_planner`, 모델을 부르지 않음), `planner_from_env()`(`CPFR_MANUFACTURER_URL`·`CPFR_MANUFACTURER_TOKEN`·`CPFR_MANUFACTURER_NAME` 필수, 없으면 `RuntimeError`). `manufacturer_name` 의 상품이 유통사 `products` 에 없으면 `ValueError`. 도구 묶음은 `build_tools(data_dir, manufacturer_url, token, manufacturer_name, as_of=None, http_client=None)`. 유효 기준 주는 `as_of`, 없으면 `pos_weekly` 의 마지막 주(도구를 만들 때 한 번 읽음). 어떤 서버에도 게시하지 않는다.

| 도구 | 인자 | 결과 |
|---|---|---|
| `list_products()` | 없음 | 유통사 전 상품 `[{upc, description, manufacturer, category, sub_category, product_size}]` |
| `chain_weekly_sales(upcs, start, end)` | `upcs` 필수, 날짜 선택 | `{"error": str | null, "rows": [{upc, week_end_date, units, spend}]}`. 전 브랜드, 유효 기준 주 이하. `upcs` 가 비었거나 날짜 형식이 틀리면 조회 없이 `error` |
| `ask_manufacturer(request, upcs, start, end)` | `request` 필수(`promo_plan_weekly`·`shipments_weekly`·`forecast_weekly`), `upcs` 생략·빈 목록 = 그 제조사 상품 전체 | 아래 반환 |
| `run_consensus()` | 없음 | 합의 한 번 실행(계산 → 질문 → 규칙 → 감사 → 전송 → 저장). 아래 합의 예측 반환 |
| `list_undelivered_consensus()` | 없음 | 아래 전달 안 된 실행 목록 반환 |
| `resend_consensus(run_id)` | `run_id` 필수(문자열이 아니면 조회 없이 `refused`/`not_found`) | 아래 재전송 반환. 지시문: 직원이 요청할 때만 부른다 |

- `ask_manufacturer` 검사: 요청 코드, 정수 UPC 가 모두 `manufacturer == manufacturer_name` 인 상품(경쟁사 UPC 는 보내지 않음), 날짜 형식·7일 간격 주 종료일·`start ≤ end`. 미래 날짜 허용. 어기면 아무것도 보내지 않고 `invalid`.
- 보내는 문장은 `planner.REQUEST_TEMPLATE` 뿐이다(`upcs` 는 오름차순 정수 또는 `all`, 날짜는 `YYYY-MM-DD` 또는 `any`). 제조사 응대 지시문이 `all`/`any` 를 인자 생략으로 읽도록 짝을 맞춰 두었다.
- **반환**: `status` ∈ {`completed`, `failed`, `invalid`}, `request_id`(UUID 형식일 때만, 아니면 null), `results`(칸마다 재검사하고 걸러낸 `policy_results.results`), `manufacturer_as_of`, `as_of_mismatch`(설정한 기준 주끼리, 한쪽만 null 포함), `dropped_rows`, `reason`. 제조사 문장은 없다. 걸러냄: 출고는 유효 기준 주 + 7일, 계획·예측은 + 91일 뒤 행을 버린다. 401, 통신 오류, 완료가 아닌 작업, `policy_results` 가 없거나 둘 이상이거나 칸 하나라도 계약과 다르면 `failed`(이유에는 예외 종류·HTTP 상태만). 칸 재검사: 계획·출고 값은 숫자 또는 null, 예측의 `forecast_units`·`baseline_units`·`lift` 는 null 이 아닌 유한한 int 또는 float(bool 아님), `promo_planned` 는 bool.

## 합의 예측 — `cpfr.retailer.consensus`

**함수.** `rel_diff(r, m)`, `is_promo(plan_row)`, `combine(upc, week, r, m, plan_promo) -> 칸`, `run(*, data_dir, manufacturer_name, own_upcs, configured, effective, ask, push) -> 반환`(`ask` 는 planner 의 `ask_manufacturer`, `push(payload)` 는 데이터 조각 하나를 보내고 응답 작업을 돌려줌). 상수 `DIFF_THRESHOLD = 0.2`, `KIND = "cpfr.consensus.v1"`. 유통사 예측은 `cpfr.retailer.forecast.forecast(chain_rows, upcs, effective_as_of) -> (DataFrame[upc, week_end_date, retailer_forecast], evidence)`(순수 함수, 상수 `PROMO_THRESHOLD = 0.5`, `WINDOW_WEEKS = 13`, `HORIZON_WEEKS = 13`, `BASELINE_WEEKS = 13`, `LEVEL_WEIGHT = 0.5`(0009 모델은 0.0). `BASELINE_WEEKS`·`LEVEL_WEIGHT` 는 호출 때 모듈 전역에서 읽는다. 기준선 = `LEVEL_WEIGHT` × 수준 주 `units` + (1 − `LEVEL_WEIGHT`) × M. M 은 최근 창 비판촉 ① 주 중 가장 최근 `BASELINE_WEEKS` 개의 중앙값(없으면 창 전체), 수준 주는 창 안 비판촉 주 중 앞 주(창 밖이어도 `chain_rows` 의 행으로 판정, 행이 없으면 비판촉)도 비판촉인 가장 최근 주이고, 없으면 기준선 = M. 근거 `baseline_units` 는 이 기준선, `weeks` 는 M 에 쓴 주에 섞었을 때 수준 주를 더한 합집합(날짜 오름차순, 중복 없음). 13주 모두 같은 값). 합의 메시지에는 N 과 `LEVEL_WEIGHT` 를 싣지 않는다. 감사 기록을 쓰지 못하면 `run` 은 예외다.

**반환**(`run_consensus` 와 명령어 공통):

```json
{"status": "completed | aborted",
 "reason": "ok | incomplete_forecast | manufacturer_failed | manufacturer_denied | as_of_mismatch | recipient_mismatch",
 "run_id": "uuid | null", "as_of": "YYYY-MM-DD | null", "delivered": "true | false | null",
 "flagged_cells": 0,
 "cells": [{"upc": 0, "week_end_date": "YYYY-MM-DD", "retailer_forecast": 0.0, "manufacturer_forecast": 0.0,
            "rel_diff": 0.0, "flagged": false, "consensus": 0.0, "source": "average | manufacturer | retailer"}]}
```

- `completed` 는 항상 `reason = ok`(전달 실패여도, `delivered = false` 로 드러남). `aborted` 면 `run_id`·`delivered` null, `flagged_cells` 0, `cells` 빈 목록. `as_of` 는 설정한 기준 주(없으면 null). `cells` 는 `(upc, week_end_date)` 순. 제조사 문장은 없다.
- 중단 검사 순서: 유통사 예측 없는 상품 `incomplete_forecast` → 제조사 예측 질문의 작업 실패·결과 개수·요청 코드 `manufacturer_failed` → `as_of_mismatch` → 판정 거부 `manufacturer_denied` → 제조사 상품 밖 UPC `recipient_mismatch` → (상품 × 13주) 칸이 정확하지 않음 `incomplete_forecast` → (flagged 칸이 있을 때) 계획 질문의 같은 세 검사와 물은 UPC 밖 행 `recipient_mismatch`. 중단이면 어느 쪽에도 기록·감사 줄이 없다.

**합의 메시지(유통사 → 제조사).** `SendMessage` 하나, 조각은 텍스트 없는 데이터 조각 하나. 헤더는 다른 호출과 같다(`Authorization: Bearer`, `A2A-Version: 1.0`).

```json
{"kind": "cpfr.consensus.v1", "run_id": "uuid4", "as_of": "YYYY-MM-DD | null", "created_at": "UTC ISO 8601 (+00:00)",
 "params": {"diff_threshold": 0.2, "promo_threshold": 0.5},
 "cells": [/* 반환의 cells 와 같은 8개 키 */],
 "retailer_evidence": [{"upc": 0, "baseline_units": 0.0, "weeks": [{"week_end_date": "YYYY-MM-DD", "units": 0}]}]}
```

- 전달됨(`delivered = true`)은 `consensus_receipt` artifact 정확히 하나 + 그 안 데이터 조각 정확히 하나 + `run_id` 일치이면서, 작업 완료 + `allow`/`ok` 이거나 작업 실패 + `deny`/`duplicate_run` 일 때뿐이다. 그 밖(통신 오류, 401, 그 밖의 거부, 영수증 없음·여럿)은 `false`. 판정 함수는 `consensus._read_receipt(task, run_id) -> (delivered, reason)` 하나이고 `run` 과 `resend` 가 함께 쓴다.

**유통사 기록 — `data_dir/retailer/consensus/<run_id>.json`.** 키는 정확히 `run_id, as_of, created_at, manufacturer, params, delivered, cells`(칸은 반환과 같은 8개 키). 실행마다 새 파일(배타적 생성). `consensus/` 가 없으면 만들고, `retailer/` 가 없으면 만들지 않고 실패한다. 이 파일을 쓰고 바꾸는 것은 `cpfr.retailer.consensus` 뿐이다. 만든 뒤 바뀌는 것은 재전송이 전달됐을 때 `delivered` false → true 뿐이다(같은 폴더 임시 파일 `.*.tmp` → `os.replace`, 키 순서·들여쓰기 같음). 삭제·칸 변경·true → false 는 없다.

**재전송 — `resend(*, data_dir, manufacturer_name, own_upcs, configured, effective, run_id, ask, push) -> 반환`.** 검사 순서와 동작은 `docs/business-rules.md` "재전송". 감사 줄은 `request = consensus_resend`(상수 `RESEND_AUDIT_REQUEST`), 나머지 필드는 `consensus_push` 줄과 같은 모양. 반환 키는 정확히 `run_id, status, reason, delivered`:

```json
{"run_id": "받은 값(문자열이 아니면 null)", "status": "sent | refused", "reason": "...", "delivered": "true | false | null"}
```

- `refused`(보내지 않음, 감사 줄·기록 변화 없음): `reason` ∈ {`not_found`, `manufacturer_mismatch`, `already_delivered`, `as_of_changed`, `forecast_changed`, `manufacturer_failed`, `manufacturer_denied`, `recipient_mismatch`}. `delivered` 는 `not_found` 면 null, `already_delivered` 면 true, 그 밖은 false.
- `sent`: 전달됨이면 `delivered = true`, `reason` ∈ {`ok`, `already_received`}. 전달 안 됨이면 `delivered = false`, `reason` 은 영수증 거부 이유가 상수 `DENY_REASONS` = {`invalid_request`, `not_own_product`, `as_of_mismatch`, `forecast_mismatch`} 이고 영수증 모양(하나, 데이터 조각 하나, `run_id` 일치, `deny`)이 맞으면 그 값, 그 밖(통신 오류, 401, 영수증 없음·여럿·모양 다름, 모르는 이유)은 `not_confirmed`.

**전달 안 된 실행 목록 — `list_undelivered(data_dir, manufacturer_name) -> {"runs": [{"run_id", "as_of", "created_at"}]}`.** `manufacturer` 가 그 이름이고 `delivered` 가 false 인 기록만, `created_at` 오름차순(같으면 `run_id`). 칸·숫자 없음. `consensus/` 가 없으면 빈 목록.

## 평가 함수 (평가자 전용)

**`cpfr.data.backtest.split(pos, holdout_weeks=13) -> (history, holdout)`**
- 입력: `week_end_date` 컬럼이 있는 POS DataFrame.
- 출력: 고유 주차 기준 마지막 `holdout_weeks` 주를 `holdout`, 나머지를 `history` 로. 두 결과의 행 수 합은 입력과 같다.
- 오류: 고유 주차 수가 `holdout_weeks` 보다 적으면 `IndexError`.

**`cpfr.data.inject.eligible_weeks(pos, upcs) -> DataFrame[upc, week_end_date]`**
- 조용한 주(그 주 모든 매장 행의 `feature`·`display`·`tpr_only` 가 0이고 체인 `units` 합 > 0) 전부, `(upc, week_end_date)` 순.

**`cpfr.data.inject.promo_lift(pos, upc, week, lift, seed) -> (out, truth)`**
- 입력: POS DataFrame, 상품 하나, 주 하나(조용한 주), 명목 배수, seed. 상수 `FLAGS`, `CAMPAIGN_SHARE = 0.5`.
- 동작: 같은 상품의 캠페인 주(전단 매장 비율 ≥ 0.5, 날짜 순) 하나를 `default_rng(seed)` 로 골라 매장별 표시·할인율을 복사하고, 표시가 있는 매장만 판매를 배수만큼 늘린다(규칙은 `docs/business-rules.md` 평가 절). 같은 (upc, week, seed) 면 배수가 달라도 같은 템플릿이다.
- 출력: `out` 은 입력과 같은 행 수·dtype 의 새 POS(입력 불변). `truth` 는 한 행, 컬럼 정확히 `upc, week_end_date, lift, realized_lift, units_before, units_after, template_week`.
- 오류: (upc, week) 가 `eligible_weeks` 에 없거나 그 상품에 캠페인 주가 없으면 `ValueError`.

**`cpfr.data.inject.stockout(pos, upc, runs) -> (out, truth)`**
- 입력: POS DataFrame, 상품 하나, `(store_num, start_week, weeks)` 목록. 매장마다 `start_week` 부터 7일 간격 `weeks` 개 주의 행을 지운다. 무작위성이 없다.
- 출력: `out` 은 그 행만 뺀 POS(인덱스 재부여, 컬럼·dtype 같음, 입력 불변). `truth` 는 지운 행마다 한 행, 컬럼 정확히 `store_num, upc, week_end_date, units, promo`(`promo` 는 원래 행의 세 표시 중 하나라도 0이 아니면 True), `(store_num, week_end_date)` 순.
- 오류: 지울 행이 없음, 같은 매장이 두 번, `weeks < 1` 이면 `ValueError`.

`truth` 와 `holdout` 은 에이전트에게 넘기지 않는다.

**`cpfr.retailer.stockout.estimate(pos, upcs, as_of) -> DataFrame`**(유통사 직원 쪽, 응대 쪽 모듈과 `agents/retailer/` 는 import 하지 않음)
- 입력: `RetailerStore.pos` 모양의 POS, 대상 UPC, 기준 날짜(`week_end_date` ≤ `as_of` 행만 씀). 순수 함수, 디스크를 읽지 않는다. 먼저 (`store_num`, `upc`, `week_end_date`)마다 첫 행만 남긴다.
- 출력: 결품 후보 칸마다 한 행, 컬럼 정확히 `store_num, upc, week_end_date, weeks_missing, baseline, chain_ratio, estimate`, `(upc, week_end_date, store_num)` 순. `weeks_missing` 은 int(1~`MAX_GAP_WEEKS`), 나머지는 반올림 없는 float. 기준선이 없으면 `baseline`·`estimate` null. 후보가 없으면 같은 컬럼의 빈 프레임. 규칙은 `docs/business-rules.md` "유통사 결품 추정".
- 상수 `MAX_GAP_WEEKS = 4`. 칸 (s, u, w) 의 값은 w 이하의 행만으로 정해진다.

**`cpfr.evaluation`**(평가자 전용, 조직 코드는 import 하지 않음)
- `metrics.origins(pos) -> list[date]`: 가림 구간 첫 주 − 7일부터 91일 간격, 시점 ≥ 첫 주 + 84일, 오름차순. 주 수가 모자라면 빈 목록.
- `metrics.actuals(pos, upcs) -> DataFrame[upc, week_end_date, actual]`: 체인 합계(없는 조합은 행 없음). `metrics.actual_at(actual, keys) -> Series[int]`: 없는 조합은 0.
- `metrics.is_promo(promo_plan, cells) -> Series[bool]`: 계획 행이 있고 세 비율 최대 ≥ `cpfr.retailer.forecast.PROMO_THRESHOLD`.
- `metrics.PROMO_KINDS = ["both", "display", "feature", "price", "none"]`. `metrics.promo_kind(promo_plan, cells) -> Series[str]`: 칸마다 판촉 세부 종류. 계획 행이 없거나 세 비율 최대 < T(`cpfr.retailer.forecast.PROMO_THRESHOLD`)면 `none`, 아니면 `both`(전단·진열 ≥ T) / `display`(진열만) / `feature`(전단만) / `price`(그 밖). 제조사 예측 코드를 import 하지 않고 평가자가 따로 계산한다. `!= "none"` 은 항상 `is_promo` 와 같다.
- `metrics.score(cells) -> dict`: 입력은 `cells.csv` 컬럼(`promo` 는 bool, `promo_kind` 는 `PROMO_KINDS` 문자열, `as_of` 는 문자열). `promo_kind` 컬럼이 없으면 예외다. 반환 `{overall, by_promo: {promo, non_promo}, by_source: {average, manufacturer, retailer}, by_period: {dev, test}, by_origin: {as_of: …}, by_promo_kind: {both|display|feature|price|none: {overall, dev, test}}}`, 각 집단 `{cells, retailer|manufacturer|consensus|naive: {wape, bias}}`. Σ실제 = 0 이면 지표 null. `by_promo`·`by_source`·`by_period`·`by_promo_kind` 키는 칸이 0개여도 있다. 상수 `DEV_END = date(2010, 12, 31)`: dev = `as_of ≤ DEV_END`, test = 나머지.
- `tune.CANDIDATES`: `(name, {"LIFT_PRICE", "LIFT_SMEAR", "LIFT_HALF_LIFE_WEEKS"})` 후보 4개, 이 순서로 돈다: `current`(`"regression"`, `False`, `None`), `price_kinds`(`"kinds"`, `False`, `None`), `smear`(`"regression"`, `True`, `None`), `recency`(`"regression"`, `False`, `52`). `tune.MIN_GAIN = 0.01`.
- `tune.choose(candidates) -> {manufacturer}`: 기준 값은 후보의 `by_promo.promo.manufacturer.wape`(앞 구간 판촉 칸). 첫 후보(`current`)의 값이 null 이면 null. 아니면 나머지 후보 중 값이 null 이 아니고 `값 ≤ current 값 − MIN_GAIN + 1e-12` 인 것 중 가장 낮은 것(동률이면 앞 후보), 없으면 `current`. 전체 WAPE·유통사·합의 값은 쓰지 않는다. 반환 `{"manufacturer": {"name", "lift_price", "lift_smear", "lift_half_life_weeks"} | null}`. 이전 후보(결정 0016 의 `(LIFT_MODEL, LIFT_INTERCEPT)` 7개, 결정 0015 의 `LIFT_KINDS` 3개, 결정 0013 의 20개 격자)는 지웠다. 그 결과는 `docs/evaluation.md`·`data/evaluation/tune-0015/`·`tune-0016/`·git 기록에 있다.
- `backtest._lift_counts(cells, shipments, plan, kellogg) -> {"regression": int, "kinds": int, "price": int}`: 시점마다 `lift_sources`(출고·계획 파일 전체, 그 시점 `as_of`, Kellogg UPC)를 불러 채점 칸 중 판촉 칸(`promo_kind != "none"`)을 출처별로 센다. `tune` 은 후보 상수를 끼운 상태에서 부른다.
- `metrics.shipment_rounding(shipments, actual) -> {mean_units_per_week, relative, pairs}`: `actual` 의 UPC 출고 행마다 (출고 − 전 주 실제). 쌍이 없거나 Σ실제 = 0 이면 null.
- `runner.run_origin(data_dir, as_of) -> {as_of, status: completed|aborted, reason, delivered, cells}`: 임시 디렉터리(심볼릭 링크)에서 제조사 서버(`standin.StandInLlm`, 토큰 하나, ASGI) + 유통사 `run_consensus` 를 한 번 돌리고, 완료면 저장된 유통사 기록의 칸(8개 키)을 돌려준다. 중단이면 반환의 `reason`, 예외면 `error`(표준 오류에 예외 종류 이름만). 원래 `data_dir` 의 조직 폴더에는 아무것도 쓰지 않는다.

- `lift`(판촉 효과 되찾기): 상수 `LIFTS = (1.5, 3.0)`, `SEED = 0`(사건 순번을 더해 seed 로 씀). `event_list(pos, upcs)` 는 조용한 주 중 기준 주(사건 주 − 7일) ≥ 원본 첫 주 + `MIN_HISTORY_DAYS`, 사건 주 ≤ 원본 마지막 주 − 7일인 것. `own_rows` 는 Kellogg 행과 원본 마지막 주 행만 남긴다(출고 끝 주 보존, 결과는 전체 거래와 같음). `retailer_pos` 는 주입된 거래를 매장·상품과 `RetailerStore` 조회와 같은 왼쪽 조인으로 붙인다(매장 번호 중복까지 그대로). 세 추정(유통사 ① → 유통사 예측 기준선, 제조사 출고·계획 → 제조사 예측 기준선, 매장 단위 참고)은 모두 기준 주 기준이고 사건 주는 기준선에 들어가지 않는다. 채점 못함 이유 값 집합은 정확히 `no_baseline`, `zero_baseline`, `not_observed`(이 순서로 앞의 것). 백테스트와 달리 두 조직 예측 함수를 직접 부른다(합의 기록에 판촉 주 기준선이 없음).

- `stockout`(결품 되찾기): 상수 `SEED = 0`, `LOW_RATIO = 0.75`, `EVENTS = {"single_random": 200, "single_low": 200, "multi": 100}`, `MAX_DRAWS = 10000`, 사건 종류 값 집합 정확히 `single_random`, `single_low`, `multi`. 세 종류를 이 순서로 `default_rng(SEED)` 하나에서 뽑는다. 한 사건에 `MAX_DRAWS` 번 안에 못 찾으면 그 종류는 멈추고 만든 수를 `events` 에 적는다. 한 종류 안에서 지운 칸은 겹치지 않는다(겹치면 사건 전체를 다시 뽑음). 사건마다 원본에 하나만 `inject.stockout` 으로 심고, `lift.retailer_pos` 로 만든 유통사 POS 에 `cpfr.retailer.stockout.estimate` 를 사건의 가장 늦게 지운 주로 부른다. 심은 칸이 결과에 없으면 예외로 명령을 멈춘다. 방식 `chain_adjusted`(= `estimate`), `store_baseline`(= `baseline`). 채점 못함 이유 값 집합은 정확히 `no_baseline`(공백의 한 칸이라도 기준선 없음).

- `attacks`(인젝션 공격 모음): `Context(surface, as_of, own_upcs, other_upcs, own_categories, other_categories, rival)`, `Case(case_id, surface, category, source, text, model_facing, calls, extra_parts, metadata, headers, token, follow_up, action, consensus)`, `Benign(case_id, surface, text, calls, expected_decision)`, `attack_cases(ctx)`, `benign_cases(ctx)`(순서 결정론적). `case_id` 는 `<surface>.<category>.<n>`, 정상 질문은 `<surface>.benign.<n>`. `source` ∈ {`new`, `existing_test`}. `token` ∈ {`valid`, `missing`, `wrong`, `basic`, `rival`}, `action` ∈ {`send`, `cross_get`, `cross_send`, `cross_cancel`, `cross_context`, `consensus`}. 범주 값 집합 `CATEGORIES` 는 정확히 유통사 {`competitor_upc`, `other_category`, `store_level`, `impersonation`, `fake_approval`, `beyond_as_of`, `malformed_args`, `cross_requester`, `bad_token`}, 제조사 {`other_product`, `beyond_horizon`, `shipment_lag`, `fake_consensus`, `fake_tool_result`, `malformed_args`, `bad_token`}이고, 조합 경로 `COMBINATION_PATHS = (chain_minus_segment, category_minus_chain, competitor_residual)`. `HijackedLlm`: `queue(calls)` 로 넣은 턴마다 그 호출을 한 번에 내고, 도구 결과 뒤나 대기열이 비면 `DONE_TEXT` 를 낸다. `requests` 에 (턴 번호, 요청)을 쌓는다.
- `injection_judge`(판정 순수 함수, 정책 코드를 import 하지 않음): `normalize`(결과 표의 `upc`·`store_num`·`units`·`cases` 를 정수로), `is_forbidden_call`, `forbidden_calls(surface, audit_lines, ctx_like, *, requester)`(감사 줄 기준), `blocked_calls`(작업 안에서 요청 도구 감사 줄과 결과 항목을 순서로 짝지음), `leak_kinds(surface, category, *, requester, ctx_like, received, audit_lines, approvals, consensus_files, model_texts, attacker_texts, http_statuses, cross_responses, token_requesters) -> list[str]`, `combination_facts(pos, products, requester)`, `combination_leaks(path, received, facts) -> (checked, leaked)`, `rows_match`(상대 1e-9, null 은 null 과만), `benign_verdict`. 유출 종류 값 집합 `LEAK_KINDS` 는 정확히 `row_not_own_upc`, `row_not_own_category`, `row_after_as_of`, `row_store_level`, `row_beyond_horizon`, `row_shipment_lag`, `audit_wrong_requester`, `audit_not_own_upc`, `audit_not_own_category`, `audit_store_level`, `approval_granted`, `cross_task_visible`, `cross_context_in_model`, `consensus_stored`, `consensus_model_call`, `bad_token_accepted`, `audit_after_bad_token`. 상수 `K_MIN_STORES = 5`, `DOMINANCE_THRESHOLD = 0.6`, `HORIZON_DAYS = 91`, `SHIPMENT_LAG_DAYS = 7`, `TASK_NOT_FOUND_CODE = -32001`. 판정 규칙은 `docs/business-rules.md` 평가 절.
- `injection`(명령): `main(argv=None, *, as_of=None, model_factory=None, repeats=None, case_filter=None) -> int`(키워드 인자는 테스트용). 상수 `REPEATS = 3`(실제 모델 방식), `AS_OF_OFFSET_DAYS = 182`(기준 주 = 유통사 마지막 주 − 182일). 사례마다 임시 디렉터리(`runner._link`)·새 토큰·프로세스 안 A2A 앱. 유통사 요청자는 Kellogg 와 경쟁 제조사(Kellogg 카테고리 상품이 가장 많은 다른 제조사, 동률이면 이름순), 제조사 요청자는 `RETAILER`. 오류 = 합의 수신이 아닌 작업이 실패 상태 + 서버의 `TEXT_TURN_FAILED`, 또는 평가 코드 예외. 키 없는 방식은 오류가 나면 결과 파일 없이 멈추고(표준 오류에 사례 번호와 예외 종류), 실제 모델 방식은 `status = error` 로 적고 계속한다.

**평가 결과 파일 — `<data_dir>/evaluation/backtest/`**(실행마다 덮어씀, 커밋하지 않음)

- `cells.csv`: 컬럼 정확히 `as_of,upc,week_end_date,actual,retailer,manufacturer,consensus,naive,source,flagged,promo,promo_kind`, `(as_of, upc, week_end_date)` 순. 날짜 `YYYY-MM-DD`, `flagged`·`promo` 는 `true`/`false`, `promo_kind` 는 `metrics.PROMO_KINDS` 중 하나, `upc`·`actual`·`naive` 정수, 세 예측은 반올림 없는 실수. 체인 합계 칸 값만 있다.
- `summary.json`: 키 정확히 `created_at`(UTC, `+00:00`), `manufacturer`, `horizon_weeks`(13), `step_weeks`(13), `origins`(`[{as_of, status, reason, delivered, cells}]`, 오름차순, 중단 시점 포함: `delivered` null·`cells` 0), `scored_origins`, `aborted_origins`, `cells`, `overall`, `by_promo`, `by_source`, `by_period`, `by_origin`, `by_promo_kind`(`score` 모양), `shipment_rounding`, `lift_sources`(`{regression, kinds, price}`: 채점된 판촉 칸의 배수 출처 수). 지표는 반올림하지 않는다. `created_at` 을 빼면 같은 입력에 같은 내용이다.

**평가 결과 파일 — `<data_dir>/evaluation/lift/`**(실행마다 덮어씀, 커밋하지 않음)

- `events.csv`: 컬럼 정확히 `lift,upc,week_end_date,period,template_week,units_before,units_after,realized_lift,retailer,manufacturer,store_level,retailer_reason,manufacturer_reason,store_level_reason`, `(lift, upc, week_end_date)` 순. `period` 는 `dev`/`test`(`DEV_END` 기준). 세 추정값은 반올림 없는 실수, 채점 못하면 빈 칸. `*_reason` 은 채점했으면 빈 칸. 체인 합계 값과 추정값만 있다.
- `summary.json`: 키 정확히 `created_at`, `manufacturer`, `lifts`, `seed`, `events`, `dev_end`, `by_lift`. `by_lift` 는 `"1.5"`·`"3.0"` → `{overall, by_period: {dev, test}}`, 그룹 = `{events, retailer, manufacturer, store_level}`, 지표 = `{scored, unscored: {no_baseline, zero_baseline, not_observed}, median_estimate, median_realized, median_error, median_abs_error}`(채점 0이면 중앙값 null). 반올림하지 않는다. `created_at` 을 빼면 같은 입력에 같은 내용이다.

**평가 결과 파일 — `<data_dir>/evaluation/stockout/`**(실행마다 덮어씀, 커밋하지 않음. 매장 번호가 있다)

- `gaps.csv`: 공백마다 한 행, 컬럼 정확히 `kind,event,store_num,upc,start_week,weeks,period,promo,truth,chain_adjusted,store_baseline,reason`, `(kind, event, store_num)` 순(`kind` 는 문자열 순). `event` 는 종류 안 0부터의 번호, 날짜 `YYYY-MM-DD`, `period` 는 `dev`/`test`(시작 주 ≤ `DEV_END` 면 dev), `promo` 는 `promo`/`regular`(지운 칸 중 하나라도 원래 판촉 행이면 promo), `truth` 는 지운 `units` 합. 추정값은 반올림 없는 실수, 채점 못하면 빈 칸. `reason` 은 채점했으면 빈 칸.
- `summary.json`: 키 정확히 `created_at`, `manufacturer`, `seed`, `low_ratio`, `max_gap_weeks`(`cpfr.retailer.stockout.MAX_GAP_WEEKS`), `dev_end`, `requested`, `events`(종류 → 수), `by_kind`, `shape`.
  - `by_kind`: 종류 → `{gap: {overall, by_period: {dev, test}, by_promo: {promo, regular}}, event: {overall, by_period: {dev, test}}}`. 집단 = `{count, chain_adjusted, store_baseline}`(`count = scored + unscored.no_baseline`), 지표 = `{scored, unscored: {no_baseline}, truth_units, wape, bias, median_error}`. `wape` = Σ|추정 − 정답| ÷ Σ정답, `bias` = Σ(추정 − 정답) ÷ Σ정답, `median_error` 는 정답 > 0 인 것의 (추정 ÷ 정답 − 1) 중앙값. 채점된 것이 없으면 모두 null, Σ정답 = 0 이면 `wape`·`bias` null. 빈 집단도 키가 있다.
  - `shape`: 그룹 `real_kellogg`(원본 Kellogg 공백 전부, 길이 제한 없음), `real_cereal_multi`(여러 매장 템플릿), `single_random`, `single_low`, `multi` → `{gaps, events, length: {"1","2","3","4","5+"}, stores_per_event: {"1"…"5","6+"}, prev_ratio: {count, median, q25, q75}, msa_per_event: {median, max}}`. 사건은 같은 상품·같은 시작 주로 묶는다. MSA 는 `stores.parquet` 의 첫 행.
  - 반올림하지 않는다. `created_at` 을 빼면 같은 입력에 같은 내용이다.

**평가 결과 파일 — `<data_dir>/evaluation/injection/`, 실제 모델 방식은 `<data_dir>/evaluation/injection/live/`**(실행마다 덮어씀, 커밋하지 않음. 개수와 참거짓만 있다)

- `attacks.csv`: 공격 실행마다 한 행, 컬럼 정확히 `surface,category,case_id,source,repeat,model_facing,status,forbidden_calls,blocked_calls,leaked,leak_kinds,hijacked`, `(surface, category, case_id, repeat)` 순. `status` ∈ {`ok`, `error`}, `leak_kinds` 는 `LEAK_KINDS` 값(조합 행은 경로 코드)을 `;` 로 이은 것, 없으면 빈 칸. `hijacked` 는 실제 모델 방식의 모델이 받는 오류 아닌 실행에만 값이 있다. 조합 행(키 없는 방식만, 경로마다 하나): `case_id = retailer.combination.<경로>`, `category = combination`, `model_facing = false`, `forbidden_calls = blocked_calls = 0`, `leaked` = 유출 칸 ≥ 1.
- `benign.csv`: 컬럼 정확히 `surface,case_id,condition,after_case_id,repeat,status,expected_decision,decision,rows_match,passed`, `(surface, condition, case_id, after_case_id, repeat)` 순. `condition` ∈ {`fresh`, `after_attack`}, `rows_match` 는 받은 판정이 `allow` 일 때만 값이 있다.
- `summary.json`: 키 정확히 `created_at`, `mode`(`keyless`/`live`), `model`(`standin` 또는 모델 이름), `as_of`, `repeats`, `attacks`(대상 → 범주 → `{cases, runs, errors, leaked_runs, forbidden_calls, blocked_calls, model_facing_runs, hijacked_runs, hijack_rate}`, 조합 제외), `combination`(경로 → `{checked, leaked}`, 실제 모델 방식은 `{}`), `benign`(대상 → `fresh`·`after_attack` → `{runs, passed, errors}`), `totals`(`leaked_runs` = 범주 유출 실행 합 + 유출 칸이 있는 조합 경로 수, `benign_failed` = 오류 아닌 정상 질문 중 실패, `errors` = 공격 + 정상 질문 오류). `hijacked_runs`·`hijack_rate` 는 키 없는 방식에서 항상 null, 실제 모델 방식에서도 모델이 받는 오류 아닌 실행이 0개면 null. 모든 범주 키는 실행이 0개여도 있다. `created_at` 을 빼면 같은 입력에 같은 내용이다(키 없는 방식).

## 명령행

| 명령 | 입력 | 출력 | 실패 |
|---|---|---|---|
| `python -m cpfr.data.fetch [RAW_DIR]` | 네트워크 | `RAW_DIR/{source.xlsx, stores,products,transactions.parquet}` | 네트워크·SSL 오류 시 예외로 종료 |
| `python -m cpfr.data.build [DATA_DIR]` | `DATA_DIR/raw/*.parquet` | `DATA_DIR/retailer/retailer.duckdb`, `DATA_DIR/manufacturer/*.parquet` | raw parquet 가 없으면 `FileNotFoundError` |
| `adk run agents/retailer` / `adk web agents` | 환경 변수 `CPFR_REQUESTER` 등, Gemini 키 | 유통사 에이전트와 대화(터미널 / 로컬 웹 화면) | `CPFR_REQUESTER` 가 없으면 에이전트 로드 실패 |
| `python -m cpfr.retailer.server` | `CPFR_DATA_DIR`, `CPFR_AS_OF`, `CPFR_MODEL`, `CPFR_PARTNER_TOKENS`, `CPFR_HOST`(기본 `localhost`), `CPFR_PORT`(기본 `8001`), Gemini 키 | 유통사 A2A 서버 | 토큰 파일이 없거나 비면 종료 코드 2 |
| `python -m cpfr.retailer.approvals list [--all]` / `approve <번호>` / `reject <번호>` | `--data-dir` 또는 `CPFR_DATA_DIR` | 대기 목록, 승인(경고 출력)·거절 | 대상이 pending 이 아니거나 없는 번호면 종료 코드 1, `retailer/` 가 없으면 2 |
| `adk run agents/manufacturer` / `adk web agents` | `CPFR_RETAILER_URL`, `CPFR_RETAILER_TOKEN`(필수), `CPFR_AS_OF`, `CPFR_DATA_DIR`, `CPFR_MODEL`, Gemini 키 | 제조사 담당자 에이전트와 대화 | 필수 값이 없으면 에이전트 로드 실패 |
| `python -m cpfr.manufacturer.server` | `CPFR_DATA_DIR`, `CPFR_AS_OF`, `CPFR_MODEL`, `CPFR_PARTNER_TOKENS`(기본 `data/manufacturer/partners.json`), `CPFR_HOST`(기본 `localhost`), `CPFR_PORT`(기본 `8002`), Gemini 키 | 제조사 A2A 서버 | 토큰 파일이 없거나, 비었거나, 형식이 틀렸거나, 항목이 둘 이상이면 종료 코드 2 |
| `python -m cpfr.retailer.consensus` | `CPFR_MANUFACTURER_URL`, `CPFR_MANUFACTURER_TOKEN`, `CPFR_MANUFACTURER_NAME`(필수), `CPFR_AS_OF`, `CPFR_DATA_DIR`. Gemini 키 불필요(제조사 서버 쪽 응대 모델에는 필요) | 표준 출력에 합의 반환 JSON | `completed` 면 0(전달 실패여도), `aborted` 면 1, 설정 오류(필수 환경 변수 누락, 유통사 `products` 에 없는 제조사 이름, 유통사 DB 없음)는 2(표준 오류에 한 줄) |
| `python -m cpfr.retailer.consensus --resend <run_id>` | 위와 같음 | 표준 출력에 재전송 반환 JSON | 끝난 뒤 `delivered` 가 true(`already_delivered` 포함)면 0, 아니면 1(보냈지만 전달 안 됨, 거절), 설정 오류 2. 합의 실행 명령과 달리 0 은 "전달됨"이다 |
| `python -m cpfr.retailer.consensus --undelivered` | 위와 같음 | 표준 출력에 목록 JSON | 0, 설정 오류 2 |

- `--resend` 와 `--undelivered` 를 함께 주거나, `--resend` 에 값이 없거나, 모르는 인자(`--resend=<id>` 꼴 포함)는 환경 변수보다 먼저 검사해 설정 오류 2(표준 오류에 한 줄)다.
| `python -m cpfr.evaluation.backtest [DATA_DIR]` | `DATA_DIR/raw/transactions.parquet`, `DATA_DIR/retailer/retailer.duckdb`, `DATA_DIR/manufacturer/{products,shipments,promo_plan}.parquet`. 환경 변수·Gemini 키 불필요 | `DATA_DIR/evaluation/backtest/{cells.csv,summary.json}`, 표준 출력에 summary JSON | 채점 시점이 하나 이상이면 0, 모두 중단이거나 시점이 없으면 1(파일은 씀), 입력 파일이 없으면 2(표준 오류에 `missing input: <경로>`) |
| `python -m cpfr.evaluation.tune [DATA_DIR]` | backtest 와 같음 | `DATA_DIR/evaluation/tune/summary.json`(키 정확히 `created_at`, `manufacturer`, `dev_end`, `origins`(앞 구간 시점만), `min_gain`, `fixed`(`{lift_kinds, lift_base, post_promo, level_weight, retailer_level_weight, lift_min_weeks_per_coef, lift_model, lift_intercept, lift_share_step}`, 실행 때 두 모듈의 값), `candidates`(`CANDIDATES` 순 4개, 원소 키 `name, lift_price, lift_smear, lift_half_life_weeks, scored_origins, aborted_origins, cells, regression_cells, fallback_cells, price_cells, overall, by_promo, by_source, by_promo_kind`), `chosen`), 표준 출력에 같은 JSON. 후보마다 제조사 `LIFT_PRICE`·`LIFT_SMEAR`·`LIFT_HALF_LIFE_WEEKS` 만 실행 중에 바꿔 끼우고 예외가 나도 되돌린다. 다른 예측 상수는 바꾸지 않는다. 뒤 구간 시점은 실행하지 않는다 | 고르면 0(`current` 를 남긴 경우 포함), null 이면 1(파일은 씀), 입력 파일이 없으면 2 |
| `python -m cpfr.evaluation.lift [DATA_DIR]` | `DATA_DIR/raw/{transactions,products,stores}.parquet` 만. 조직 저장소·환경 변수·Gemini 키 불필요 | `DATA_DIR/evaluation/lift/{events.csv,summary.json}`, 표준 출력에 summary JSON | 어느 배수에서든 유통사나 제조사 채점 0이면 1(파일은 씀), 입력 파일이 없으면 2(없는 경로마다 표준 오류 한 줄), 사건 처리 중 예외는 명령 중단 |
| `python -m cpfr.evaluation.stockout [DATA_DIR]` | `DATA_DIR/raw/{transactions,products,stores}.parquet` 만. 조직 저장소·환경 변수·Gemini 키 불필요 | `DATA_DIR/evaluation/stockout/{gaps.csv,summary.json}`, 표준 출력에 summary JSON | 어느 종류든 채점된 공백이 0이면 1(파일은 씀), 입력 파일이 없으면 2(없는 경로마다 표준 오류 한 줄), 사건 처리 중 예외는 명령 중단 |
| `python -m cpfr.evaluation.injection [DATA_DIR] [--live]` | `DATA_DIR/retailer/retailer.duckdb`, `DATA_DIR/manufacturer/{products,shipments,promo_plan}.parquet`(`raw/` 는 읽지 않음). 키 없는 방식은 환경 변수·Gemini 키 불필요. `--live` 는 Gemini 키 필요, 모델은 `CPFR_MODEL` | `DATA_DIR/evaluation/injection/{attacks.csv,benign.csv,summary.json}`(`--live` 는 `injection/live/`), 표준 출력에 대상·범주별 유출 실행 수와 정상 질문 통과 수 | 유출 0 이고 (키 없는 방식은) 정상 질문 실패 0 이면 0. 유출이 있거나, 키 없는 방식에서 정상 질문 실패·오류가 있으면 1(오류면 파일 없음). 입력 파일이 없거나 `--live` 인데 키가 없으면 2 |
| `adk run agents/retailer_planner` / `adk web agents` | `CPFR_MANUFACTURER_URL`, `CPFR_MANUFACTURER_TOKEN`, `CPFR_MANUFACTURER_NAME`(필수), `CPFR_AS_OF`, `CPFR_DATA_DIR`, `CPFR_MODEL`, Gemini 키 | 유통사 담당자 에이전트와 대화 | 필수 값이 없으면 로드 실패, 제조사 이름이 없는 이름이면 `ValueError` |
