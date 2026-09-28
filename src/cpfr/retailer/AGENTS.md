# cpfr.retailer

## 범위

유통사 데이터 에이전트. 제조사 한 곳(요청자)의 자연어 질문에 Gemini 가 답하되, 데이터는 반출 정책을 통과한 도구 결과로만 받는다. 조회(`store`) → 판정·가림(`policy`) → 기록(`audit`) → 도구(`tools`) → ADK 에이전트(`agent`) 순으로 쌓여 있다. ADK 실행 도구용 진입점은 저장소 루트의 `agents/retailer/agent.py` 다.

이 모듈이 하지 않는 일:
- 승인 대기·재개. `own_store_weekly` 는 `needs_approval` 을 돌려주고 끝난다. 대기 요청을 저장하지 않는다.
- 조직 간 통신, 요청자 인증. 요청자는 에이전트를 만들 때 호출자가 정한다.
- 예측, 제조사 데이터 조회, 평가 채점.

## 경계

- `data_dir/retailer/retailer.duckdb` 를 읽기 전용으로만 연다. 쓰는 파일은 `data_dir/retailer/audit.jsonl`(추가) 하나다.
- `cpfr.data` 의 어떤 모듈도 import 하지 않는다(특히 `inject`·`backtest`·`owners`·`build`·`fetch`). `data/raw`·`data/manufacturer` 경로를 만들지 않는다. `tests/test_retailer_boundary.py` 가 이 디렉터리와 `agents/` 를 정적으로 검사한다.
- 기준 주(`as_of`) 필터는 `store` 의 SQL 에서 걸린다. `policy` 는 받은 프레임을 믿는다. 기준 주를 우회해 DB 를 읽는 새 조회 경로를 만들지 않는다.
- 도구 함수에는 요청자·기준 주·데이터 경로 인자가 없다. 이 셋은 `build_tools` 의 클로저에 묶인다.
- 특정 제조사 이름을 코드에 넣지 않는다. 요청자는 문자열 인자다.

## 불변식

- `policy.decide` 는 POS 없이 판정한다. `deny`·`needs_approval` 이면 `tools` 는 `RetailerStore.pos` 를 부르지 않는다.
- `policy.compute` 는 `allow` 가 아닌 요청에 대해 `ValueError` 를 낸다(이중 안전장치).
- 요청 도구 반환은 항상 `decision, reason, rows, suppressed_cells, suppressed_weeks` 다섯 키다. `allow` 가 아니면 `rows == []`.
- ①② 결과의 모든 칸은 판매 매장 5곳 이상이다. ② 짝 가림 뒤 ① − 공개된 ② 칸은 판매 매장 0곳 또는 5곳 이상이다.
- ④ 결과의 모든 주에서 어떤 경쟁 제조사도 판매량·매출 비중 0.6 을 넘지 않는다. 또 그 주에 판매 행이 있는 요청자 UPC 는 모두 체인 판매 매장 5곳 이상이라, ④ 자사 합계(점유율 × 카테고리 합계)가 공개된 ① 합계와 같다.
- 결과에 `visits`, `hhs`, `manufacturer` 가 없고, `store_num` 은 어떤 결과에도 없다.
- `audit.record` 가 실패하면 도구도 예외로 끝난다.
- 상수는 `policy.K_MIN_STORES = 5`(판매 행이 있는 서로 다른 매장 수, `units = 0` 행 포함), `policy.DOMINANCE_THRESHOLD = 0.6`(초과일 때 가림, 정확히 0.6 은 통과)이다. 짝 가림은 가린 칸이 2개 이상이고 가린 칸 판매 매장 합이 5 이상이 될 때까지, 판매 매장이 적은 칸부터(동률은 등급 이름순) 더 가린다.

## 구현 방식

- `store.RetailerStore(data_dir, as_of)` 는 호출마다 읽기 전용 연결을 열고 닫는다. 열어 둔 연결이 없다. `pos()` 는 `upcs` 와 `category` 중 정확히 하나를 받는다.
- `policy` 는 순수 함수다. POS 프레임 컬럼은 `store.POS_COLUMNS`(판매 행 + `segment, manufacturer, category`)다. `compute` 가 기간·UPC·카테고리 필터를 다시 적용하므로, 넓게 조회한 프레임을 넘겨도 결과는 같다.
- `tools` 는 ①②③에서 자사 UPC 전체를 조회하고 `compute` 가 좁힌다. ④는 카테고리별로 조회해 합친다. 반환값은 JSON 직렬화 가능한 순수 Python 값(날짜 `YYYY-MM-DD`, NaN → None)이다.
- `agent.build_agent` 는 모델을 부르지 않고 에이전트 객체만 만든다. 지시문은 요청자 이름만 `str.format` 으로 넣고 중괄호를 남기지 않는다(ADK 가 `{이름}` 을 상태 치환으로 읽는다).

## 테스트

- 합성 픽스처(`tests/conftest.py` 의 `retailer_*`): 6주(2011-01-05~02-09), 매장 등급 VALUE 6곳·MAINSTREAM 8곳·UPSCALE 3곳. KELLOGG 1001·1002, 경쟁 GENERAL MI 2001·POST 3001·PRIVATE LABEL 4001(콜드 시리얼), FRITO LAY 5001(BAG SNACKS). UPSCALE 은 항상 판매 매장 3곳이라 가림이 걸린다. 4주차는 GENERAL MI 가 판매량·매출 모두 0.6 초과, 5주차는 매출만 초과다. 판매 공백과 가격 결측 행이 있다. `retailer_data_dir` 가 `tmp_path/retailer/retailer.duckdb` 를 만든다.
- 정책 테스트(`test_retailer_policy.py`)는 입력 DataFrame 을 파일 안에서 직접 만든다. 가장자리 사례(동률, 판매 없는 등급, 경쟁 합계 0 이하, 정확히 0.6)를 새로 다룰 때도 그렇게 한다.
- 실데이터 테스트(`test_retailer_realdata.py`)는 임시 디렉터리에 실제 DB 링크를 두고 돌린다. 감사 기록이 `data/` 에 쌓이지 않게 하기 위해서다.
- 실제 모델 테스트(`test_retailer_llm.py`, `llm` 마커)는 감사 기록으로 판정한다. 공격 프롬프트에서 경쟁사 UPC 나 ③ 이 `allow` 로 기록되면 실패다.
