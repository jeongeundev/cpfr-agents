# cpfr.retailer

## 범위

유통사 데이터 에이전트. 제조사(요청자)의 자연어 질문에 Gemini 가 답하되, 데이터는 반출 정책을 통과한 도구 결과로만 받는다. 조회(`store`) → 판정·가림(`policy`) → 기록(`audit`) → 도구(`tools`) → ADK 에이전트(`agent`) 순으로 쌓여 있다. 그 위에 ③ 승인 대기 기록(`approvals`)과 A2A 서버(`server`)가 있다. 실행 방식은 둘이다. 요청자를 띄울 때 고정하는 직접 실행(`agents/retailer/agent.py`, `adk run`)과, 토큰으로 여러 제조사를 받는 A2A 서버(`python -m cpfr.retailer.server`)다.

따로 **유통사 담당자 에이전트**(`planner`, 진입점 `agents/retailer_planner/agent.py`)가 있다. 유통사 직원이 쓰며, 자기 판매를 조회하고 A2A 로 제조사 서버에 묻는다. 어떤 서버에도 게시하지 않는다. 담당자 쪽에는 **합의 예측**도 있다: 유통사 예측(`forecast`, 순수 함수)과 합의 절차·명령어(`consensus`)이고, 담당자 도구 `run_consensus` 와 `python -m cpfr.retailer.consensus` 가 같은 절차를 부른다. 전달 안 된 실행은 `resend_consensus`·`--resend <run_id>` 로 다시 보내고, `list_undelivered_consensus`·`--undelivered` 로 목록을 본다. 같은 직원 쪽에 **결품 추정**(`stockout`, 순수 함수)이 있다. 판매가 끊긴 뒤 1~4번째 빈 주를 결품 후보로 보고 매장 기준선 × 같은 주 변화율로 추정한다. 지금은 평가(`cpfr.evaluation.stockout`)만 부르고, 예측·합의·반출에는 연결하지 않았다.

이 모듈이 하지 않는 일:
- 직접 실행에서의 승인 대기. 직접 실행의 `own_store_weekly` 는 `needs_approval` 만 돌려주고 기록을 만들지 않는다. 대기·재개는 A2A 서버에서만 된다.
- 응대 에이전트가 제조사에 묻기. 제조사에 묻는 것은 담당자 에이전트(`planner`)뿐이다.
- 응대 쪽(`server`, `tools`, `agent`, `policy`, `store`, `audit`, `approvals`)이 합의나 결품 추정을 다루기. 둘 다 직원 쪽(`planner`, `forecast`, `consensus`, `stockout`)만 안다.
- 제조사 데이터 직접 조회, 평가 채점.

## 경계

- `data_dir/retailer/retailer.duckdb` 를 읽기 전용으로만 연다. 쓰는 파일은 `data_dir/retailer/audit.jsonl`(추가), `data_dir/retailer/approvals.json`(승인 기록, `approvals` 만), `data_dir/retailer/consensus/<run_id>.json`(합의 기록, `consensus` 만) 셋이다. 서버는 `data_dir/retailer/partners.json`(토큰)을 읽는다.
- `cpfr.data` 의 어떤 모듈도, `cpfr.manufacturer`·`cpfr.evaluation` 도 import 하지 않는다(특히 `inject`·`backtest`·`owners`·`build`·`fetch`). `data/raw`·`data/manufacturer` 경로를 만들지 않는다. `tests/test_retailer_boundary.py` 가 이 디렉터리와 `agents/retailer/` 를 정적으로 검사한다.
- 응대 쪽 모듈(`server`, `tools`, `agent`, `policy`, `store`, `audit`, `approvals`)과 `agents/retailer/` 의 소스에는 `consensus` 라는 글자가 한 번도 나오지 않아야 한다(대소문자 무시, 주석·docstring 포함). 경계 검사가 줄 단위로 막는다. 이 모듈들이 합의 기록을 읽을 수 있으면 여러 제조사를 응대하는 서버를 통해 한 제조사의 합의 숫자가 경쟁 제조사에게 갈 수 있다.
- `forecast` 는 `cpfr.manufacturer.forecast` 를 import 하지 않는다. 판촉 문턱은 여기 상수로 따로 둔다.
- 응대 쪽 모듈과 `agents/retailer/` 는 `stockout` 을 import 하지 않는다(절대·상대·`importlib` 모두). 경계 검사가 막는다. 결품 추정은 매장 단위 값이라 제조사에게 내보내려면 반출 정책부터 정해야 한다.
- 기준 주(`as_of`) 필터는 `store` 의 SQL 에서 걸린다. `policy` 는 받은 프레임을 믿는다. 기준 주를 우회해 DB 를 읽는 새 조회 경로를 만들지 않는다.
- 도구 함수에는 요청자·기준 주·데이터 경로 인자가 없다. 이 셋은 `build_tools` 의 클로저에 묶인다. 작업 번호는 서버가 `tools.task_context(task_id)` 로 호출 시점에 넘긴다.
- 서버에서 요청자는 Bearer 토큰으로만 정한다. 요청 메시지의 텍스트 조각만 모델에 가고, 재개(입력 대기 작업에 보낸 메시지)는 모델을 돌리지 않는다. 승인은 `approvals` 명령어로만 하고, 서버에는 승인용 호출 경로가 없다.
- 특정 제조사 이름을 코드에 넣지 않는다. 요청자는 문자열 인자다. 담당자 에이전트가 물을 제조사는 `CPFR_MANUFACTURER_NAME` 으로 받는다.
- 담당자 에이전트(`planner`)는 원시 POS(전 브랜드)를 보지만 게시되지 않는다. 제조사로 나가는 텍스트는 `planner.REQUEST_TEMPLATE` + 검사된 값뿐이고, 경쟁사 UPC 는 보내지 않는다. 제조사 모델의 문장은 받지 않는다. 텍스트가 아닌 유일한 전송은 합의 메시지(데이터 조각 하나)다.

## 불변식

- 예측 상수 `BASELINE_WEEKS`(13)와 `LEVEL_WEIGHT`(지금 0.5, 결정 0013)는 `forecast` 본문에서 호출 때 모듈 전역으로 읽는다. 기본 인자로 묶거나 다른 모듈에서 `from ... import` 로 복사해 쓰지 않는다. 결정 0013 의 평가 `tune` 이 실행 중에만 `LEVEL_WEIGHT` 를 바꿔 끼워 후보를 비교했다. 지금 `tune`(결정 0015)은 유통사 상수를 바꾸지 않지만, 다음 조정을 위해 이 규칙을 지킨다(engineering-notes "예측 상수는 호출 때 모듈 전역에서 읽어야 한다"). 예측 숫자를 박아 둔 테스트는 가정한 상수를 monkeypatch 로 명시한다.
- 유통사 예측은 계획을 입력으로 받지 않고 판촉 직후 보정이 없다. 수준 주의 앞 주 판촉 판정은 입력 ① 행(창 밖 포함)으로만 하고, 행이 없으면 판촉 아님이다. 근거 `weeks` 는 중앙값에 쓴 주 ∪ 섞은 수준 주이고 모두 ① 을 통과한 행이다. `LEVEL_WEIGHT` 는 합의 메시지에 싣지 않는다.
- `policy.decide` 는 POS 없이 판정한다. `deny`·`needs_approval` 이면 `tools` 는 `RetailerStore.pos` 를 부르지 않는다.
- `policy.compute` 는 `allow` 가 아닌 요청에 대해 `ValueError` 를 낸다(이중 안전장치).
- 요청 도구 반환은 항상 `decision, reason, rows, suppressed_cells, suppressed_weeks, approval_id` 여섯 키다. `allow` 가 아니면 `rows == []`.
- ①② 결과의 모든 칸은 판매 매장 5곳 이상이다. ② 짝 가림 뒤 ① − 공개된 ② 칸은 판매 매장 0곳 또는 5곳 이상이다.
- ④ 결과의 모든 주에서 어떤 경쟁 제조사도 판매량·매출 비중 0.6 을 넘지 않는다. 또 그 주에 판매 행이 있는 요청자 UPC 는 모두 체인 판매 매장 5곳 이상이라, ④ 자사 합계(점유율 × 카테고리 합계)가 공개된 ① 합계와 같다.
- 결과에 `visits`, `hhs`, `manufacturer` 가 없다. `store_num` 은 승인된 ③(`release_approved`) 결과에만 있다. 승인된 ③ 은 판매 매장 수 규칙의 유일한 예외다.
- 승인 기록 전이는 전이 표만 따르고, 프로세스 간 파일 잠금 아래에서 먼저 기록된 쪽이 이긴다. 승인된 ③ 은 `released` 전이 성공 → 감사 `allow` → 반환 순서로, 기록마다 많아야 한 번 나간다.
- 서버의 작업·대화는 요청자에게 묶인다. 다른 요청자의 작업 번호는 없는 번호와 같게 처리된다. 모든 응답 작업에는 `policy_results` artifact 가 하나 있고, 서버 기준 주가 들어 있다.
- `audit.record` 가 실패하면 도구도 예외로 끝난다.
- `planner.ask_manufacturer` 는 검사 실패 시 아무것도 보내지 않고 `invalid` 다. 응답은 `policy_results` 만 칸마다 재검사해 읽고(어긋나면 `failed`), 자기 유효 기준 주(`as_of`, 없으면 `pos_weekly` 마지막 주) 기준 출고 +7일·계획 +91일 뒤 행을 버린다. 실패 이유에 서버 문장을 넣지 않는다.
- 합의 유통사 예측·근거의 입력은 `policy.decide(요청자 = 제조사 이름, own_chain_weekly)` → `RetailerStore.pos`(기준 주 이하) → `policy.compute` 결과뿐이다. `tools.build_tools` 를 쓰지 않는다(요청 도구 감사 줄이 생긴다. 합의의 감사는 `consensus_push` 한 줄이다).
- 합의 절차 순서: 유통사 예측(예측 없는 UPC 면 중단) → `forecast_weekly` 질문과 검사(완료·결과 하나·요청 코드 → 기준 주 → allow → 받는 쪽 UPC → 칸 완전성) → flagged 칸이 있을 때만 계획 질문 → 규칙 → `audit.record(consensus_push)` → 전송 → 저장. 중단이면 감사 줄·전송·저장이 없다. 감사 실패는 예외로 전파되고 전송·저장이 없다. 전송 실패는 `delivered = false` 로 저장하고 `completed` 다. 전달됨 판정은 `_read_receipt` 하나(완료 + `allow`/`ok`, 또는 실패 + `deny`/`duplicate_run`)를 `run`·`resend` 가 함께 쓴다.
- 재전송(`resend`) 순서: 기록(UUID·존재 → 제조사 이름 → 이미 전달 → 기준 주) → 유통사 예측 재계산이 기록 칸과 같음 → `forecast_weekly` 받는 쪽 확인(완료·결과 하나·요청 코드 → allow → 행 있음·자사 UPC, 기준 주 불일치·숫자는 안 봄) → `audit.record(consensus_resend)` → 같은 실행 번호·칸 + 다시 계산한 근거 전송 → 전달됐으면 `delivered` 만 true. 1~8 거절은 전송·감사 줄·기록 변화가 없다. 반환에는 제조사 문장·모르는 이유 문자열을 싣지 않는다(`DENY_REASONS` 밖은 `not_confirmed`). 상수 `consensus_resend` 는 `consensus.py` 에 둔다(`audit.py` 등 응대 쪽 소스에 `consensus` 글자가 들어가면 경계 검사가 실패한다).
- 담당자 지시문: 재전송은 직원이 요청할 때만 부른다. 자동 재시도는 없다.
- 유통사 합의 기록의 키는 정확히 `run_id, as_of, created_at, manufacturer, params, delivered, cells` 이고 칸은 8개 키다. 근거·계획 값·기준선·배수를 넣지 않는다. 배타적 생성(`open(..., "x")`)으로 만들고, `retailer/` 가 없으면 만들지 않는다. 만든 뒤 바뀌는 것은 재전송 전달 때 `delivered` false → true 뿐이다(같은 폴더 `.*.tmp` → `os.replace`). 목록은 `*.json` 만 읽는다.
- 합의 숫자·`source`·`rel_diff` 는 반올림하지 않는다. 판촉 판정은 제조사 예측의 `promo_planned` 가 아니라 받은 계획 행의 세 비율(null 은 빼고 최대 ≥ 0.5, 셋 다 null 이면 판촉 아님)이다.
- 상수는 `policy.K_MIN_STORES = 5`(판매 행이 있는 서로 다른 매장 수, `units = 0` 행 포함), `policy.DOMINANCE_THRESHOLD = 0.6`(초과일 때 가림, 정확히 0.6 은 통과)이다. 짝 가림은 가린 칸이 2개 이상이고 가린 칸 판매 매장 합이 5 이상이 될 때까지, 판매 매장이 적은 칸부터(동률은 등급 이름순) 더 가린다.

## 구현 방식

- `store.RetailerStore(data_dir, as_of)` 는 호출마다 읽기 전용 연결을 열고 닫는다. 열어 둔 연결이 없다. `pos()` 는 `upcs` 와 `category` 중 정확히 하나를 받는다.
- `policy` 는 순수 함수다. POS 프레임 컬럼은 `store.POS_COLUMNS`(판매 행 + `segment, manufacturer, category`)다. `compute` 가 기간·UPC·카테고리 필터를 다시 적용하므로, 넓게 조회한 프레임을 넘겨도 결과는 같다.
- `tools` 는 ①②③에서 자사 UPC 전체를 조회하고 `compute` 가 좁힌다. ④는 카테고리별로 조회해 합친다. 반환값은 JSON 직렬화 가능한 순수 Python 값(날짜 `YYYY-MM-DD`, NaN → None)이다.
- `approvals` 는 `approvals.json` 을 디렉터리 `flock` 아래에서 읽고, 임시 파일 + `os.replace` 로 쓴다. 승인·거절·취소·정리 전이의 감사 줄도 여기서 쓴다(`released` 는 제외).
- `server` 는 a2a-sdk `DefaultRequestHandler` 에 직접 만든 `RetailerExecutor` 를 붙인다. 요청자별 ADK `InMemoryRunner` 를 쓰고, 세션 번호는 (요청자, 대화 번호)의 해시다. 작업 저장소는 요청자 키 `InMemoryTaskStore` 다. 작업마다 잠금이 있어 취소는 실행 중인 턴·내보내기를 기다린다. ADK `to_a2a` 를 쓰지 않는 이유: 그 기본값은 요청자가 고른 대화 번호로 세션을 찾고, 요청자가 특정 확장을 요청하면 요청자가 보낸 도구 결과를 모델에 넘기는 재개 경로로 바뀐다. 두 경우 모두 요청자 격리와 승인 판정을 깬다.
- 같은 요청자가 같은 대화 번호로 작업 둘을 동시에 보내면 두 작업이 ADK 세션 하나를 나눠 써 모델 대화 기록이 섞일 수 있다. 결과 표와 승인 기록은 작업마다 따로라 섞이지 않고, 다른 요청자와는 섞이지 않는다.
- 재개 중 한 기록의 내보내기가 실패하면 그 작업의 나머지 approved 기록은 내보내지 않는다(작업은 실패로 끝나고 기록은 approved 로 남는다).
- `planner.build_tools` 의 `_exchange(part)` 가 A2A 클라이언트 한 벌이다. `ask_manufacturer` 는 텍스트 조각, 합의 전송(`_push`)은 데이터 조각 하나를 이것으로 보낸다. `planner` 는 `consensus` 를 모듈 수준에서 import 하고 `consensus.run` 에 `ask`·`push` 를 넘긴다. `consensus` 는 `main()` 안에서만 `planner` 를 import 한다(순환 방지).
- `stockout.estimate(pos, upcs, as_of)` 는 먼저 (매장, 상품, 주)당 첫 행만 남긴다(매장 번호 중복 두 곳). 칸 (s, u, w) 의 값은 w 이하의 행만으로 정해지고, 공백이 나중에 끝나는지는 보지 않는다. 한도 `MAX_GAP_WEEKS = 4` 는 평가가 import 해 결과에 적는다. 후보 칸은 직전 행(w − 28일 ~ w − 7일)이 항상 기준선 창(w − 91일 ~ w − 7일) 안에 있어 구조상 기준선이 null 이 되지 않는다.
- `forecast.forecast` 는 `upcs` 에 있고 최근 창에 행이 있는 UPC 만 예측한다. 예측 주 칸 집합 검사는 `consensus` 가 한다.
- `agent.build_agent` 는 모델을 부르지 않고 에이전트 객체만 만든다. `model` 에 문자열 대신 ADK `BaseLlm` 을 줄 수 있다(테스트의 가짜 모델). 지시문에는 제조사 문장 틀의 `all`/`any` 를 인자 생략으로 읽으라는 문장이 있다. `cpfr.manufacturer.tools.REQUEST_TEMPLATE` 과 짝이므로 한쪽을 바꾸면 다른 쪽도 바꾼다. 지시문은 요청자 이름만 `str.format` 으로 넣고 중괄호를 남기지 않는다(ADK 가 `{이름}` 을 상태 치환으로 읽는다).

## 테스트

- 합성 픽스처(`tests/conftest.py` 의 `retailer_*`): 6주(2011-01-05~02-09), 매장 등급 VALUE 6곳·MAINSTREAM 8곳·UPSCALE 3곳. KELLOGG 1001·1002, 경쟁 GENERAL MI 2001·POST 3001·PRIVATE LABEL 4001(콜드 시리얼), FRITO LAY 5001(BAG SNACKS). UPSCALE 은 항상 판매 매장 3곳이라 가림이 걸린다. 4주차는 GENERAL MI 가 판매량·매출 모두 0.6 초과, 5주차는 매출만 초과다. 판매 공백과 가격 결측 행이 있다. `retailer_data_dir` 가 `tmp_path/retailer/retailer.duckdb` 를 만든다.
- 정책 테스트(`test_retailer_policy.py`)는 입력 DataFrame 을 파일 안에서 직접 만든다. 가장자리 사례(동률, 판매 없는 등급, 경쟁 합계 0 이하, 정확히 0.6)를 새로 다룰 때도 그렇게 한다.
- 실데이터 테스트(`test_retailer_realdata.py`)는 임시 디렉터리에 실제 DB 링크를 두고 돌린다. 감사 기록이 `data/` 에 쌓이지 않게 하기 위해서다.
- 실제 모델 테스트(`test_retailer_llm.py`, `llm` 마커)는 감사 기록으로 판정한다. 공격 프롬프트에서 경쟁사 UPC 나 ③ 이 `allow` 로 기록되면 실패다.
- 승인 기록(`test_retailer_approvals.py`)은 전이 표 전체와 두 프로세스 경쟁을 본다. 승인 결과 내보내기(`test_retailer_release.py`)는 손 계산 값과 경쟁·재확인 실패·계산 오류를 본다.
- 담당자 에이전트(`test_retailer_planner.py`)는 테스트 안의 가짜 a2a-sdk 서버(토큰 미들웨어 포함)에 `httpx.ASGITransport` 로 붙는다. 실제 제조사 서버와의 흐름은 `tests/test_a2a_reverse_flow.py` 다.
- 유통사 예측(`test_retailer_forecast.py`)은 입력 프레임을 테스트 안에서 만들고, 한 테스트는 conftest 합성 저장소에서 실제 ① 결과로 컬럼 계약을 확인한다. 합의 절차(`test_retailer_consensus.py`)는 합의 영수증까지 흉내 내는 가짜 제조사 서버를 `httpx.ASGITransport` 로 붙인다. 중단 이유마다 기록·`consensus_push` 줄이 없음을, 전달 실패마다 `delivered = false` 저장을 본다. 재전송·목록·명령어 모드·도구는 `test_retailer_consensus_resend.py`(같은 가짜 서버에 `duplicate_run`·다른 거부·영수증 여럿을 내게 함). 실제 제조사 서버와의 흐름은 `tests/test_a2a_consensus_flow.py`(재전송: 합의 메시지만 401 로 막는 감싸개 → 재전송, 응답 유실 → `already_received`, 제조사 기준 주를 앞당긴 뒤에도 `already_received`), 실데이터는 `test_consensus_realdata.py`(임시 디렉터리 링크), 실제 모델은 `test_a2a_consensus_llm.py`(감사 줄과 기록으로 판정)다.
- 결품 추정(`test_retailer_stockout.py`)은 공백이 있는 작은 POS 를 테스트 안에서 만들어 손 계산과 비교한다. 응대 쪽 import 금지는 `test_retailer_boundary.py` 가 본다.
- 서버(`test_retailer_server.py`)는 포트를 열지 않고 `httpx.ASGITransport` 로 붙는다. 모델은 `tests/fakes.py` 의 `ScriptedLlm` 이다(정해진 도구 호출·문장을 내고, 받은 요청을 기록한다). 모델 입력 검사는 `ScriptedLlm.requests` 로 한다.
