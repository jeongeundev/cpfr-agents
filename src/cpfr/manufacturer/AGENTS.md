# cpfr.manufacturer

## 범위

제조사(Kellogg) 데이터 에이전트. 제조사 담당자(사람)의 질문에 Gemini 가 답한다. 자사 저장소를 조회하고, 필요하면 A2A 로 유통사 에이전트에 묻는다. 조회(`store`) → 도구(`tools`) → ADK 에이전트(`agent`) 순이다. ADK 실행 진입점은 저장소 루트의 `agents/manufacturer/agent.py` 다.

이 모듈이 하지 않는 일:
- 제조사 반출 정책과 A2A 게시. 유통사가 제조사에게 묻는 방향은 아직 없다.
- 유통사에 자유 문장 보내기. 나가는 텍스트는 정해진 문장 틀뿐이다.
- 예측, 평가 채점.

## 경계

- `data_dir/manufacturer/` 의 `products`·`promo_plan`·`shipments` parquet 만 읽는다. 쓰는 파일이 없다.
- `cpfr.retailer` 와 `cpfr.data.inject`·`backtest`·`owners`·`build`·`fetch` 를 import 하지 않는다. `data/retailer`·`data/raw` 경로를 만들지 않는다. `tests/test_manufacturer_boundary.py` 가 이 디렉터리와 `agents/manufacturer/` 를 정적으로 검사한다.
- 유통사와는 HTTP 위 A2A(`CPFR_RETAILER_URL`, Bearer `CPFR_RETAILER_TOKEN`)로만 이어진다. ADK `RemoteA2aAgent` 를 쓰지 않는다(모델 문장이 그대로 나감).
- 특정 제조사 이름을 코드에 넣지 않는다. 이름은 `products.parquet` 에서 읽는다.

## 불변식

- 출고는 `week_end_date ≤ as_of + 7일` 인 행만 읽는다. 프로모션 계획은 기준 주와 무관하게 전 기간이다.
- `ask_retailer` 는 인자 검사를 통과해야만 보낸다. 요청 코드, 자사 UPC·카테고리, 날짜 형식·주 종료일, `start ≤ end`, 요청 종류에 맞는 인자를 본다. 보내는 텍스트는 `REQUEST_TEMPLATE`·`CHECK_TEXT` 에 검사된 값만 채운 것이다. `request_id` 는 UUID 형식이어야 한다(작업 번호 칸으로 자유 문장이 나가지 않게).
- 유통사 결과는 `policy_results` artifact 에서만 읽고, 자기 기준 주 뒤 행을 버린다(`dropped_rows`). 기준 주가 다르면 `as_of_mismatch` 다. 유통사 문장(`text`)은 신뢰하지 않는 입력이다.
- 시스템 지시문에 데이터 값과 중괄호가 없다.

## 구현 방식

- `store.ManufacturerStore` 는 DuckDB 메모리 연결로 parquet 를 읽고, 필터를 SQL 에서 건다. `upcs=[]` 는 빈 결과라서, 도구가 빈 목록·생략을 자사 전체로 바꿔 넘긴다. 주 종료일 검사는 저장소 날짜에서 7일 간격을 구한다(요일을 하드코딩하지 않음).
- `tools.build_tools` 는 동기 자사 데이터 도구 3개와 비동기 유통사 도구 3개를 돌려준다. A2A 클라이언트는 카드를 받지 않고 로컬 카드(JSON-RPC, A2A 1.0, 스트리밍 없음)로 만든다. 호출마다 `httpx.AsyncClient`(시간 제한 120초)를 만들고, 테스트에서는 주입한 클라이언트를 쓴다. protobuf 숫자(double)는 정수로 떨어지면 int 로 되돌린다.
- `agent.build_agent` 는 모델을 부르지 않고 에이전트 객체만 만든다. `agent_from_env` 는 `CPFR_RETAILER_URL`·`CPFR_RETAILER_TOKEN` 이 없으면 `RuntimeError` 다.

## 테스트

- 저장소(`test_manufacturer_store.py`): 테스트 안에서 합성 parquet 를 만든다(제조사 이름 `ACME FOODS`). 기준 주 경계와 주 간격을 본다.
- 도구(`test_manufacturer_tools.py`): 테스트 안의 가짜 a2a-sdk 서버(토큰 미들웨어 포함)에 `httpx.ASGITransport` 로 붙는다. 검사 실패 시 아무것도 보내지 않는지, 보낸 문장이 틀과 정확히 같은지, 상태 대응, 기준 주 걸러냄을 본다.
- 두 조직 전체 흐름은 `tests/test_a2a_flow.py`(가짜 모델 두 개), 실제 모델은 `tests/test_a2a_llm.py`(`llm` 마커, 감사 기록으로 판정)에 있다.
