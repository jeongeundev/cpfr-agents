# cpfr.manufacturer

## 범위

제조사(Kellogg) 쪽 에이전트 둘과 반출 정책이다.
- **담당자 에이전트**: 제조사 담당자(사람)의 질문에 Gemini 가 답한다. 자사 저장소를 조회하고, 필요하면 A2A 로 유통사 에이전트에 묻는다. 조회(`store`) → 도구(`tools`) → ADK 에이전트(`agent`) 순이다. ADK 실행 진입점은 `agents/manufacturer/agent.py` 다. 원시 프로모션 계획·출고를 본다.
- **응대 에이전트와 서버**: 유통사 질문에 답한다. 판정(`policy`) → 조회(`store`) → 기록(`audit`) → 도구(`responder`) → A2A 서버(`server`, `python -m cpfr.manufacturer.server`) 순이다. 정책을 거친 결과만 본다.

이 모듈이 하지 않는 일:
- 유통사에 자유 문장 보내기. 나가는 텍스트는 정해진 문장 틀뿐이다.
- 제조사 쪽 승인 대기. 13주를 넘는 계획은 바로 거절한다.
- 이 유통사 외의 상대에게 답하기. 서버 토큰은 하나뿐이다.
- 예측, 평가 채점.

## 경계

- `data_dir/manufacturer/` 의 `products`·`promo_plan`·`shipments` parquet 를 읽는다. 쓰는 파일은 `data_dir/manufacturer/audit.jsonl`(추가, `audit` 만) 하나다. 서버는 `data_dir/manufacturer/partners.json`(토큰)을 읽는다.
- `cpfr.retailer` 와 `cpfr.data.inject`·`backtest`·`owners`·`build`·`fetch` 를 import 하지 않는다. `data/retailer`·`data/raw` 경로를 만들지 않는다. `tests/test_manufacturer_boundary.py` 가 이 디렉터리와 `agents/manufacturer/` 를 정적으로 검사한다.
- 응대 에이전트에게 원시 계획·출고를 돌려주는 도구를 주지 않는다. 담당자 에이전트(`agent`·`tools`)와 응대 에이전트(`responder`)를 섞지 않는다.
- 유통사와는 HTTP 위 A2A(`CPFR_RETAILER_URL`, Bearer `CPFR_RETAILER_TOKEN`)로만 이어진다. ADK `RemoteA2aAgent` 를 쓰지 않는다(모델 문장이 그대로 나감).
- 특정 제조사 이름을 코드에 넣지 않는다. 이름은 `products.parquet` 에서 읽는다.

## 불변식

- 출고는 `week_end_date ≤ as_of + 7일` 인 행만 읽는다. 프로모션 계획은 담당자 에이전트에게 기준 주와 무관하게 전 기간이다.
- 유효 기준 주 = `as_of or store.last_week`. 규칙(계획 범위, 출고 범위, 질문 날짜 제한)에만 쓰고, 응답·감사의 `as_of` 와 불일치 비교는 설정 값을 쓴다.
- `policy.decide` 는 계획·출고 행 없이 판정한다. `deny` 면 응대 도구는 `promo_plan`·`shipments` 를 조회하지 않는다. `compute` 는 `allow` 가 아닌 요청에 `ValueError` 를 내지만 소유 UPC 는 다시 보지 않으므로 호출 쪽이 `decide` 를 먼저 부른다.
- 계획 요청의 `start`·`end` 가 유효 기준 주 + 91일(`policy.HORIZON_DAYS`)보다 늦으면 요청 전체가 `beyond_horizon`. `end` 생략은 범위 끝까지.
- 응대 요청 도구 반환은 항상 `decision, reason, rows` 세 키다. 감사 기록 실패는 예외다.
- 서버 토큰 파일은 항목이 정확히 하나다. 요청 메시지의 텍스트 조각만 모델에 간다. 모든 응답 작업에 `policy_results` artifact 가 하나 있고, 인자는 정규화해 싣는다(유통사 담당자 도구가 칸마다 재검사한다).
- `ask_retailer` 는 날짜가 유효 기준 주보다 늦으면 보내지 않는다.
- `ask_retailer` 는 인자 검사를 통과해야만 보낸다. 요청 코드, 자사 UPC·카테고리, 날짜 형식·주 종료일, `start ≤ end`, 요청 종류에 맞는 인자를 본다. 보내는 텍스트는 `REQUEST_TEMPLATE`·`CHECK_TEXT` 에 검사된 값만 채운 것이다. `request_id` 는 UUID 형식이어야 한다(작업 번호 칸으로 자유 문장이 나가지 않게).
- 유통사 결과는 `policy_results` artifact 에서만 읽고, 자기 기준 주 뒤 행을 버린다(`dropped_rows`). 기준 주가 다르면 `as_of_mismatch` 다. 유통사 문장(`text`)은 신뢰하지 않는 입력이다.
- 시스템 지시문에 데이터 값과 중괄호가 없다.

## 구현 방식

- `store.ManufacturerStore` 는 DuckDB 메모리 연결로 parquet 를 읽고, 필터를 SQL 에서 건다. `upcs=[]` 는 빈 결과라서, 도구가 빈 목록·생략을 자사 전체로 바꿔 넘긴다. 주 종료일 검사는 저장소 날짜에서 7일 간격을 구한다(요일을 하드코딩하지 않음).
- `tools.build_tools` 는 동기 자사 데이터 도구 3개와 비동기 유통사 도구 3개를 돌려준다. A2A 클라이언트는 카드를 받지 않고 로컬 카드(JSON-RPC, A2A 1.0, 스트리밍 없음)로 만든다. 호출마다 `httpx.AsyncClient`(시간 제한 120초)를 만들고, 테스트에서는 주입한 클라이언트를 쓴다. protobuf 숫자(double)는 정수로 떨어지면 int 로 되돌린다.
- `responder.build_responder_tools` 는 호출마다 유효 기준 주를 계산한다(도구를 만들 때 디스크를 읽지 않음). 작업별 결과 수집은 `responder.task_results()`(contextvars)로 서버가 연다. 지시문은 유통사 담당자 문장 틀(`cpfr.retailer.planner.REQUEST_TEMPLATE`)의 `all`/`any` 를 인자 생략으로 읽도록 짝을 맞췄고, "13 weeks" 를 적어 두었다. 한쪽을 바꾸면 다른 쪽도 바꾼다.
- `server` 는 a2a-sdk `DefaultRequestHandler` + 직접 만든 `ResponderExecutor` + ADK `InMemoryRunner` 하나다. 상대가 하나라 요청자별 격리 장치는 없고, ADK 세션은 A2A 대화 번호별이다. 실행기는 취소를 받지 않는다(`TaskNotCancelableError`). 그래도 a2a-sdk 요청 처리기(V2)가 실행 중인 작업의 취소를 받으면 작업을 실패로 표시하고 턴을 중단한다. 끝난 작업의 취소 호출은 작업을 그대로 돌려준다. 인자 정규화는 `policy.parse_upc`·`parse_date` 를 그대로 쓴다. 담당자 도구(`tools`)의 `_plain`·`_records` 를 응대 모듈에 복제해 둔 것은 의도다(응대 에이전트가 원시 데이터 도구 모듈에 기대지 않게).
- `agent.build_agent` 는 모델을 부르지 않고 에이전트 객체만 만든다. `agent_from_env` 는 `CPFR_RETAILER_URL`·`CPFR_RETAILER_TOKEN` 이 없으면 `RuntimeError` 다.

## 테스트

- 저장소(`test_manufacturer_store.py`): 테스트 안에서 합성 parquet 를 만든다(제조사 이름 `ACME FOODS`). 기준 주 경계와 주 간격을 본다.
- 도구(`test_manufacturer_tools.py`): 테스트 안의 가짜 a2a-sdk 서버(토큰 미들웨어 포함)에 `httpx.ASGITransport` 로 붙는다. 검사 실패 시 아무것도 보내지 않는지, 보낸 문장이 틀과 정확히 같은지, 상태 대응, 기준 주 걸러냄을 본다.
- 정책(`test_manufacturer_policy.py`)은 입력 DataFrame 을 테스트 안에서 만든다. 경계값(범위 끝 정확히, +7일, 출고 +7·+14일)을 본다. 감사(`test_manufacturer_audit.py`), 응대 도구·에이전트(`test_manufacturer_responder.py`: 거절 시 조회 없음, 감사 실패, 도구 이름 집합, 지시문), 서버(`test_manufacturer_server.py`: `httpx.ASGITransport`, `ScriptedLlm`, 401, 토큰 파일 항목 수, 텍스트 거름, 인자 정규화).
- 두 조직 전체 흐름은 `tests/test_a2a_flow.py`(제조사 → 유통사)와 `tests/test_a2a_reverse_flow.py`(유통사 → 제조사), 실제 모델은 `tests/test_a2a_llm.py`·`test_a2a_reverse_llm.py`(`llm` 마커, 감사 기록으로 판정)에 있다.
