# cpfr.manufacturer

## 범위

제조사(Kellogg) 쪽 에이전트 둘과 반출 정책이다.
- **담당자 에이전트**: 제조사 담당자(사람)의 질문에 Gemini 가 답한다. 자사 저장소를 조회하고, 필요하면 A2A 로 유통사 에이전트에 묻는다. 조회(`store`) → 도구(`tools`) → ADK 에이전트(`agent`) 순이다. ADK 실행 진입점은 `agents/manufacturer/agent.py` 다. 원시 프로모션 계획·출고를 본다.
- **응대 에이전트와 서버**: 유통사 질문에 답한다. 판정(`policy`) → 조회(`store`) → 예측(`forecast`, `forecast_weekly` 만) → 기록(`audit`) → 도구(`responder`) → A2A 서버(`server`, `python -m cpfr.manufacturer.server`) 순이다. 정책을 거친 결과만 본다.
- **합의 수신**: 서버가 유통사의 합의 메시지를 모델 없이 검사·저장하고 영수증으로 답한다. 제조사 예측을 같은 `forecast.forecast` 로 다시 계산해 비교한다.

이 모듈이 하지 않는 일:
- 유통사에 자유 문장 보내기. 나가는 텍스트는 정해진 문장 틀뿐이다.
- 제조사 쪽 승인 대기. 13주를 넘는 계획·예측은 바로 거절한다.
- 이 유통사 외의 상대에게 답하기. 서버 토큰은 하나뿐이다.
- 합의를 시작하거나 합의 규칙을 다시 계산하기. 합의 값과 `source` 는 받은 그대로 저장한다.
- 평가 채점. 보관된 합의를 조회하는 도구는 아직 없다.

## 경계

- `data_dir/manufacturer/` 의 `products`·`promo_plan`·`shipments` parquet 를 읽는다. 쓰는 파일은 `data_dir/manufacturer/audit.jsonl`(추가, `audit` 만)과 `data_dir/manufacturer/consensus/<run_id>.json`(합의 수신, `server` 만) 둘이다. 서버는 `data_dir/manufacturer/partners.json`(토큰)을 읽는다.
- `cpfr.retailer`, `cpfr.evaluation`, `cpfr.data.inject`·`backtest`·`owners`·`build`·`fetch` 를 import 하지 않는다. `data/retailer`·`data/raw` 경로를 만들지 않는다. `tests/test_manufacturer_boundary.py` 가 이 디렉터리와 `agents/manufacturer/` 를 정적으로 검사한다.
- 응대 에이전트에게 원시 계획·출고를 돌려주는 도구를 주지 않는다. 담당자 에이전트(`agent`·`tools`)와 응대 에이전트(`responder`)를 섞지 않는다.
- 유통사와는 HTTP 위 A2A(`CPFR_RETAILER_URL`, Bearer `CPFR_RETAILER_TOKEN`)로만 이어진다. ADK `RemoteA2aAgent` 를 쓰지 않는다(모델 문장이 그대로 나감).
- 특정 제조사 이름을 코드에 넣지 않는다. 이름은 `products.parquet` 에서 읽는다.
- `forecast` 는 `cpfr.retailer.forecast` 를 import 하지 않는다. 판촉 문턱은 여기 상수로 따로 둔다(경계 검사가 0.5 인지 본다).

## 불변식

- 예측 상수 `BASELINE_WEEKS`(13), `LIFT_BASE`(지금 `"per_week"`), `POST_PROMO`(지금 `False`), `LEVEL_WEIGHT`(지금 0.25), `LIFT_KINDS`(지금 `"four_pooled"`), `LIFT_MODEL`(지금 `"display_feature_discount"`), `LIFT_INTERCEPT`(지금 `"pooled"`), `LIFT_MIN_WEEKS_PER_COEF`(3), `LIFT_SHARE_STEP`(지금 `None`), `LIFT_PRICE`(지금 `"regression"`), `LIFT_SMEAR`(지금 `False`), `LIFT_HALF_LIFE_WEEKS`(지금 `None`)은 `forecast` 와 내부 함수 본문에서 호출 때 모듈 전역으로 읽는다. 기본 인자로 묶거나 다른 모듈에서 `from ... import` 로 복사해 쓰지 않는다. 평가의 `tune` 이 실행 중에만 `LIFT_PRICE`·`LIFT_SMEAR`·`LIFT_HALF_LIFE_WEEKS` 를 바꿔 끼워 후보를 비교하고, 누수 참고 실행이 `LIFT_SHARE_STEP` 을 바꿔 끼운다(engineering-notes "예측 상수는 호출 때 모듈 전역에서 읽어야 한다"). 값은 앞 구간에서 골랐다(세 보정 스위치는 결정 0017 에서 문턱을 넘은 후보가 없어 꺼 둠, `LIFT_MODEL`·`LIFT_INTERCEPT` 는 결정 0016, `LIFT_KINDS` 는 결정 0015, 나머지는 결정 0013). 고르지 않은 방식(판촉 직후 보정, `LIFT_KINDS` 의 `two`·`four`, 다른 연속 배수 식·`per_upc`, 가격 인하 종류 배수·로그 되돌림 보정·최근 가중)의 코드는 지우지 않고 꺼 둔다. 연속 배수를 쓸 수 없는 판촉 주는 `LIFT_KINDS` 의 세부 종류 배수를 쓴다. 예측 숫자를 박아 둔 테스트는 가정한 상수를 monkeypatch 로 명시한다.
- 출고는 `week_end_date ≤ as_of + 7일` 인 행만 읽는다. 프로모션 계획은 담당자 에이전트에게 기준 주와 무관하게 전 기간이다.
- 유효 기준 주 = `as_of or store.last_week`. 규칙(계획 범위, 출고 범위, 질문 날짜 제한)에만 쓰고, 응답·감사의 `as_of` 와 불일치 비교는 설정 값을 쓴다.
- `policy.decide` 는 계획·출고 행 없이 판정한다. `deny` 면 응대 도구는 `promo_plan`·`shipments` 를 조회하지 않는다. `compute` 는 `allow` 가 아닌 요청에 `ValueError` 를 내지만 소유 UPC 는 다시 보지 않으므로 호출 쪽이 `decide` 를 먼저 부른다.
- 계획·예측 요청의 `start`·`end` 가 유효 기준 주 + 91일(`policy.HORIZON_DAYS`)보다 늦으면 요청 전체가 `beyond_horizon`. `end` 생략은 범위 끝까지.
- `forecast_weekly` 응대 도구는 예측 입력을 요청 기간·상품과 무관하게 자사 상품 전체로 읽는다(`store.shipments(자사 전체)` 기본 범위, `store.promo_plan(자사 전체)` 전 기간). 예측은 요청 상품(`upcs`)만 내고, 기간 자르기는 `policy.compute` 에서만 한다. 판촉 직후 비율의 전체 대체와 `four_pooled` 의 세부 종류 전체 중앙값이 입력 `shipments` 의 모든 상품을 모으므로, 입력을 요청 상품으로 좁히면 같은 상품이 요청 조합에 따라 다른 값이 된다. 서버 수신 검사의 재계산(자사 전체 UPC, 같은 입력)과 칸마다 같은 값이어야 한다.
- `forecast.forecast` 는 순수 함수이고, 판매 주(출고 주 − 7일)가 유효 기준 주 이하인 출고만 쓴다. 그 주 기준선(`per_week`)·판촉 직후 비율·전체 대체도 같다. 모든 행에서 `forecast_units = baseline_units × lift`, `promo_planned` 는 그 주 계획 종류가 판촉일 때만 참이다(판촉 직후 주는 거짓). 판촉 세부 종류(`both`·`display`·`feature`·`price`)와 연속 배수의 계수·보정 배율·출처(`none`·`regression`·`kinds`·`price`)는 배수에만 쓰고 반환에 싣지 않는다. 연속 배수 맞춤은 `four_pooled` 와 같이 `shipments` 의 모든 자사 상품을 쓴다(요청 `upcs` 와 무관해야 응대 도구와 수신 검사가 같다). `lift_sources` 는 평가 전용이다: 응대·서버·`agents/manufacturer`·유통사 코드는 부르지 않는다(`tests/test_manufacturer_boundary.py`). 기준선·수준 주·판촉 직후 판정은 판촉 여부만 본다.
- 합의 조각(`kind == "cpfr.consensus.v1"` 인 데이터 조각)이 있는 메시지는 모델에 닿지 않는다. 조각이 그것 하나뿐인 새 작업만 수신 검사로 가고, 섞였거나 후속 메시지면 `invalid_request` 거부다. 합의 조각이 없는 메시지는 기존대로 텍스트만 모델로 간다(`test_only_text_parts_reach_the_model` 이 고정).
- 수신 경로는 처리마다 `consensus_receive` 감사 줄을 정확히 하나 쓰고, 응답 artifact 는 `consensus_receipt` 하나(`policy_results` 없음)다. 같은 실행 번호의 기록이 있으면 형식 검사 바로 뒤에 `duplicate_run` 이다(내용 검사보다 먼저 — 유통사 재전송이 제조사 기준 주·데이터가 바뀐 뒤에도 "이미 받음"을 확인하게). 저장의 배타적 생성은 경쟁 대비로 남아 있다. 예상 밖 오류(저장소를 못 읽음, 감사 실패)는 영수증 없이 실패로 끝나고, 허용 줄을 못 쓰면 저장한 파일을 지운다.
- 응대 요청 도구 반환은 항상 `decision, reason, rows` 세 키다. 감사 기록 실패는 예외다.
- 서버 토큰 파일은 항목이 정확히 하나다. 요청 메시지의 텍스트 조각만 모델에 간다. 합의 조각이 없는 메시지의 응답 작업에는 `policy_results` artifact 가 하나 있고, 인자는 정규화해 싣는다(유통사 담당자 도구가 칸마다 재검사한다).
- `ask_retailer` 는 날짜가 유효 기준 주보다 늦으면 보내지 않는다.
- `ask_retailer` 는 인자 검사를 통과해야만 보낸다. 요청 코드, 자사 UPC·카테고리, 날짜 형식·주 종료일, `start ≤ end`, 요청 종류에 맞는 인자를 본다. 보내는 텍스트는 `REQUEST_TEMPLATE`·`CHECK_TEXT` 에 검사된 값만 채운 것이다. `request_id` 는 UUID 형식이어야 한다(작업 번호 칸으로 자유 문장이 나가지 않게).
- 유통사 결과는 `policy_results` artifact 에서만 읽고, 자기 기준 주 뒤 행을 버린다(`dropped_rows`). 기준 주가 다르면 `as_of_mismatch` 다. 유통사 문장(`text`)은 신뢰하지 않는 입력이다.
- 시스템 지시문에 데이터 값과 중괄호가 없다.

## 구현 방식

- `store.ManufacturerStore` 는 DuckDB 메모리 연결로 parquet 를 읽고, 필터를 SQL 에서 건다. `upcs=[]` 는 빈 결과라서, 도구가 빈 목록·생략을 자사 전체로 바꿔 넘긴다. 주 종료일 검사는 저장소 날짜에서 7일 간격을 구한다(요일을 하드코딩하지 않음).
- `tools.build_tools` 는 동기 자사 데이터 도구 3개와 비동기 유통사 도구 3개를 돌려준다. A2A 클라이언트는 카드를 받지 않고 로컬 카드(JSON-RPC, A2A 1.0, 스트리밍 없음)로 만든다. 호출마다 `httpx.AsyncClient`(시간 제한 120초)를 만들고, 테스트에서는 주입한 클라이언트를 쓴다. protobuf 숫자(double)는 정수로 떨어지면 int 로 되돌린다.
- `responder.build_responder_tools` 는 호출마다 유효 기준 주를 계산한다(도구를 만들 때 디스크를 읽지 않음). 작업별 결과 수집은 `responder.task_results()`(contextvars)로 서버가 연다. 지시문은 유통사 담당자 문장 틀(`cpfr.retailer.planner.REQUEST_TEMPLATE`)의 `all`/`any` 를 인자 생략으로 읽도록 짝을 맞췄고, "13 weeks" 를 적어 두었다. 한쪽을 바꾸면 다른 쪽도 바꾼다.
- `server` 의 합의 수신은 `_parse_consensus`(모든 층의 키 집합 일치, 정수로 떨어지는 double 을 int 로) → `_check_consensus`(자사 UPC → 기준 주 → 칸 집합 → 재계산 비교) → `_store_consensus` 순이다. 감사 `params` 는 `_readable_cells` 가 읽을 수 있는 만큼 채운다.
- `server` 는 a2a-sdk `DefaultRequestHandler` + 직접 만든 `ResponderExecutor` + ADK `InMemoryRunner` 하나다. 상대가 하나라 요청자별 격리 장치는 없고, ADK 세션은 A2A 대화 번호별이다. 실행기는 취소를 받지 않는다(`TaskNotCancelableError`). 그래도 a2a-sdk 요청 처리기(V2)가 실행 중인 작업의 취소를 받으면 작업을 실패로 표시하고 턴을 중단한다. 끝난 작업의 취소 호출은 작업을 그대로 돌려준다. 인자 정규화는 `policy.parse_upc`·`parse_date` 를 그대로 쓴다. 담당자 도구(`tools`)의 `_plain`·`_records` 를 응대 모듈에 복제해 둔 것은 의도다(응대 에이전트가 원시 데이터 도구 모듈에 기대지 않게).
- `agent.build_agent` 는 모델을 부르지 않고 에이전트 객체만 만든다. `agent_from_env` 는 `CPFR_RETAILER_URL`·`CPFR_RETAILER_TOKEN` 이 없으면 `RuntimeError` 다.

## 테스트

- 저장소(`test_manufacturer_store.py`): 테스트 안에서 합성 parquet 를 만든다(제조사 이름 `ACME FOODS`). 기준 주 경계와 주 간격을 본다.
- 도구(`test_manufacturer_tools.py`): 테스트 안의 가짜 a2a-sdk 서버(토큰 미들웨어 포함)에 `httpx.ASGITransport` 로 붙는다. 검사 실패 시 아무것도 보내지 않는지, 보낸 문장이 틀과 정확히 같은지, 상태 대응, 기준 주 걸러냄을 본다.
- 정책(`test_manufacturer_policy.py`)은 입력 DataFrame 을 테스트 안에서 만든다. 경계값(범위 끝 정확히, +7일, 출고 +7·+14일)을 본다. 감사(`test_manufacturer_audit.py`), 응대 도구·에이전트(`test_manufacturer_responder.py`: 거절 시 조회 없음, 감사 실패, 도구 이름 집합, 지시문), 서버(`test_manufacturer_server.py`: `httpx.ASGITransport`, `ScriptedLlm`, 401, 토큰 파일 항목 수, 텍스트 거름, 인자 정규화).
- 예측(`test_manufacturer_forecast.py`)은 입력 프레임을 테스트 안에서 만들어 손 계산과 비교한다(수준 섞기 0·중간·1, 수준 주 없음, `per_week` 배수와 초반 건너뜀, 판촉 직후 비율의 상품별·전체 대체·1, `upcs` 와 무관한 값, 세부 종류 경계와 한 주짜리 종류, `four` 의 대체 순서, `four_pooled` 의 전체 중앙값 위치와 `upcs` 무관, `LIFT_KINDS` 가 기준선을 바꾸지 않음, 연속 배수 세 식 × 두 절편의 손 계산, 대체 조건(주 수 경계·rank·`per_upc` 의 주 없는 상품·할인율 결측), 자르기, `LIFT_SHARE_STEP` 이 판촉 판정을 바꾸지 않음, `lift_sources` 의 행·값, `LIFT_PRICE` 의 가격 인하 주와 출처 `price` 조건, 되돌림 보정 배율과 곱한 뒤 자르기·대체 주 미적용, 가중 최소제곱 손 계산과 주 수·rank 무게 무관, 보정 + 가중 조합, `kinds` 에서 세 스위치 무영향). 응대 도구 테스트는 같은 상품을 단독·함께 요청해도 `forecast_weekly` 행이 같은지 본다. 합의 수신(`test_manufacturer_consensus_receive.py`)은 서버 테스트의 저장소 픽스처를 쓰고, 올바른 메시지를 같은 `forecast.forecast` 로 만든 뒤 한 곳씩 깨서 각 거부와 감사 줄을 본다. 모든 수신 테스트는 `ScriptedLlm.requests` 가 비어 있는지 확인한다. 후속 메시지 경우는 HTTP 로 재현할 수 없어(모든 작업이 바로 끝남) 실행기를 직접 부른다.
- 두 조직 전체 흐름은 `tests/test_a2a_flow.py`(제조사 → 유통사)와 `tests/test_a2a_reverse_flow.py`(유통사 → 제조사), 합의 한 바퀴는 `tests/test_a2a_consensus_flow.py`(세 `LIFT_KINDS` 값, 연속 배수 모드, 세 보정 스위치에서 응대 도구와 수신 검사가 같은 숫자를 내는지 포함), 실제 모델은 `tests/test_a2a_llm.py`·`test_a2a_reverse_llm.py`(`llm` 마커, 감사 기록으로 판정)에 있다.
