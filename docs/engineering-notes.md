# 엔지니어링 노트

## 함정

**다운로드가 SSL 인증서 오류로 실패한다.**
- 증상: `fetch` 가 `CERTIFICATE_VERIFY_FAILED` 로 멈춘다.
- 원인: python.org 배포판 Python 은 시스템 인증서 저장소를 쓰지 않는다.
- 대응: `fetch` 는 `certifi` 번들로 SSL 컨텍스트를 만든다. 새로 외부 HTTPS 호출을 추가할 때도 같은 방식으로 한다. `certifi` 를 의존성에서 빼면 이 오류가 다시 난다.

**`fetch` 와 `build` 의 경로 인자 뜻이 다르다.**
- `python -m cpfr.data.fetch X` 의 X 는 raw 디렉터리 자체다(기본 `data/raw`).
- `python -m cpfr.data.build X` 의 X 는 data 루트다(기본 `data`). `X/raw` 를 읽고 `X/retailer`, `X/manufacturer` 에 쓴다.
- 같은 경로를 두 명령에 넘기면 build 가 `X/raw/` 를 찾지 못해 실패한다.

**매장 키 이름이 테이블마다 다르다.**
- `stores` 는 `store_id`, 거래(`pos_weekly`)는 `store_num` 이다. 원본 파일이 그렇다. 조인할 때 `store_id = store_num` 으로 맞춘다.

**원본 xlsx 의 헤더는 두 번째 행이다.**
- 각 시트의 첫 행이 비어 있어 `header=1` 로 읽는다. 컬럼명은 소문자로 바꾼다. `week_end_date` 는 거래 시트에만 있고 datetime 으로 변환된다.

**가격 결측이 있다.**
- 전체 거래 중 `base_price` 결측 185행, `price` 결측 23행. Kellogg 는 `base_price` 결측 2행이다.
- 할인율(1 − price/base_price)은 이 행에서 NaN 이 되고, `promo_plan.avg_discount` 평균에서는 조용히 빠진다. 가격으로 나누는 새 계산은 결측을 어떻게 다룰지 먼저 정한다.

**`build` 는 유통사 DB 를 지우고 다시 만든다.**
- `retailer.duckdb` 를 먼저 unlink 한다. 파일에 손으로 추가한 테이블이나 다른 프로세스가 열어 둔 연결은 build 후 남지 않는다. build 중 다른 프로세스가 DB 를 열고 있으면 실패할 수 있다.

**백테스트 때 출고로 가림 구간이 샌다.**
- `backtest.split` 은 POS 만 자른다. 제조사 `shipments` 에는 분할 개념이 없다.
- 주 w 출고 = 주 w−1 체인 전체 판매의 12개 단위 올림이므로, 가림 시작 주 c 이후(c+1~)의 출고를 에이전트에게 주면 가림 구간 판매가 거의 그대로 드러난다.
- 백테스트를 돌릴 때는 제조사에게 주 c 까지의 출고만 준다(주 c 출고는 주 c−1 판매로만 계산돼 안전하다). `promo_plan` 은 미래 계획이라는 설정이므로 가림 구간 것도 줄 수 있다.

**주입 데이터로 두 조직을 평가할 때는 두 조직 입력을 같은 주입 POS 에서 만든다.**
- `cpfr.evaluation.lift` 는 저장소 파일을 다시 만들지 않고, 같은 함수(`owners.shipments`·`promo_plan`, `RetailerStore` 와 같은 조인)로 메모리 안에서 만든다. 한쪽만 원본에서 만들면 두 조직이 서로 다른 세계를 보게 된다.
- 메모리 안 유통사 POS 는 `RetailerStore.pos` 결과와 같아야 한다. `stores.parquet` 에 매장 번호 4503·17627 이 두 번(두 등급) 있어 조인이 그 매장 행을 두 배로 만드는데, 이것까지 그대로 재현해야 같다(`tests/test_evaluation_lift.py` 가 확인).
- `owners.shipments` 는 받은 거래의 마지막 주에서 출고를 자른다. 속도 때문에 Kellogg 행만 넘기면 마지막 출고 주가 사라질 수 있어, `lift` 는 원본 마지막 주 행을 함께 넘긴다.

**주입한 판촉 주는 줄었지만 여전히 찾을 수 있다.**
- `promo_lift` 는 실제 캠페인 주 모양을 매장별로 복사하므로 표시·할인 모양으로는 실제 판촉과 구분되지 않는다. 대신 같은 상품의 같은 매장별 할인 패턴이 데이터에 두 번 나오고, 효과 크기(1.5·3배)가 실제 강한 판촉(약 4배)보다 작다. 주입 POS 를 에이전트에게 주는 평가를 만들면 이 두 흔적을 먼저 따진다(findings).
- 되찾기 추정값 ÷ 실현 배수는 배수 크기와 거의 무관하다(관측 = 원래 판매 × 배수). 배수를 바꿔 "어려운 경우"를 만들 수 없다.

**경로 기본값은 현재 작업 디렉터리 기준이다.**
- `fetch`·`build` 의 기본 경로 `data/raw`, `data` 는 저장소 루트가 아니라 실행 위치 기준이다. 다른 디렉터리에서 실행하면 그곳에 `data/` 가 생긴다. 실데이터 테스트는 파일 위치 기준으로 저장소 루트의 `data/raw/` 를 보므로, 다른 곳에 받으면 테스트가 skip 된다.

**다운로드 링크가 깨질 수 있다.**
- `fetch.URL` 은 dunnhumby 파일 호스팅(CDN)의 직접 링크다. 404 등으로 실패하면 https://www.dunnhumby.com/source-files/ 에서 "Breakfast at the Frat" zip 의 새 링크를 찾아 `URL` 을 바꾼다. 받은 xlsx 는 `fetch.convert(xlsx, raw_dir)` 로 변환만 따로 돌릴 수 있다.

**`realdata` 테스트는 마커가 아니라 파일 존재로 skip 된다.**
- `tests/test_build.py` 는 저장소 루트의 `data/raw/transactions.parquet` 가 없으면 skip 한다. 파일이 있으면 매번 원본 전체(52만 행)로 build 까지 돈다.
- 빠르게 돌리려면 `uv run pytest -m "not realdata"`.

**ADK 도구 인자 검사는 기본으로 꺼져 있다(설치된 2.10).**
- 사실: `FunctionTool` 의 인자 검증은 실험 기능 `FUNCTION_TOOL_ARG_VALIDATION`(기본 꺼짐)일 때만 돈다. 그래서 Gemini 가 `upcs=["abc"]`·`["1001"]` 처럼 선언과 다른 타입으로 불러도 함수가 그대로 불린다. 정책이 숫자 문자열은 정수로 읽고, 읽을 수 없으면 `invalid_request` 로 거부하며 감사 기록이 남는다(인젝션 평가가 이 경로를 확인한다).
- 주의: `ADK_ENABLE_FUNCTION_TOOL_ARG_VALIDATION` 을 켜거나 ADK 가 이 기능을 기본으로 켜면, 타입이 틀린 호출은 도구 전에 LLM 에 오류로 돌아가 감사 기록이 남지 않는다. 데이터는 나가지 않지만 인젝션 평가의 금지 요청 수가 줄어든다. ADK 를 올릴 때 이 기본값을 확인한다.

**ADK 시스템 지시문의 `{이름}` 은 세션 상태 치환 자리다.**
- 증상: 지시문에 중괄호가 남아 있으면 ADK 가 그 이름의 세션 상태를 찾다가 실패하거나 엉뚱한 값을 넣는다.
- 대응: `cpfr.retailer.agent` 는 요청자 이름을 `str.format` 으로 미리 채운다. 지시문을 고칠 때 중괄호를 쓰지 않는다. `tests/test_retailer_agent.py` 가 중괄호가 없는지 확인한다.

**`adk run`/`adk web` 은 진입점 모듈을 import 하는 순간 에이전트를 만든다.**
- `agents/retailer/agent.py` 의 `root_agent` 는 import 때 `CPFR_REQUESTER` 를 읽는다. 그래서 에이전트 생성 코드를 `cpfr.retailer.agent` 에 두고, 진입점은 `agents/` 에 따로 둔다. `src/cpfr/retailer/agent.py` 에 모듈 수준 `root_agent` 를 두면 테스트가 import 만 해도 환경 변수 오류가 난다.
- `adk web agents` 는 `agents/` 아래 디렉터리를 모두 에이전트 후보로 본다. 에이전트가 아닌 디렉터리를 `agents/` 에 두지 않는다.
- ADK 가 에이전트 디렉터리에 `.adk/` 세션 파일을 만든다. `.gitignore` 의 `.adk` 가 막는다.

**`uv add google-adk` 가 네트워크 타임아웃으로 실패할 수 있다.**
- 의존성이 많아 기본 HTTP 타임아웃(30초) 안에 끝나지 않는 패키지가 생긴다. `UV_HTTP_TIMEOUT=120 uv add ...` 로 다시 받는다. 실패하면 `pyproject.toml` 은 바뀌지 않는다.

**감사 기록은 build 로 지워지지 않는다.**
- `cpfr.data.build` 는 `retailer.duckdb` 만 unlink 한다. `data/retailer/audit.jsonl` 은 그대로 남아, 데이터를 다시 만든 뒤의 판정과 이전 판정이 한 파일에 섞인다. 평가 실행마다 기록을 구분하려면 실행마다 별도 `data_dir` 를 쓰거나 파일을 지운다.

**ADK 의 A2A 게시 기본값(`to_a2a` + `A2aAgentExecutor`)은 여러 요청자를 받는 서버에 맞지 않는다.**
- ADK 세션을 요청자가 고른 대화 번호로 찾는다(`A2A_USER_<context_id>`). 다른 요청자의 대화 번호를 대면 그 기록에 들어간다.
- 요청자가 특정 확장을 요청하면 새 실행 경로로 바뀐다. 그 경로의 재개(`handle_user_input`)는 요청자가 보낸 도구 결과 조각을 모델에 넘긴다.
- 작업 저장소 하나를 모두가 쓰고, 작업 목록·구독·푸시 알림 설정·v0.3 호환 경로를 연다.
- 그래서 `cpfr.retailer.server` 는 a2a-sdk `DefaultRequestHandler` 에 직접 만든 실행기를 붙인다. 실행기는 요청자마다 ADK `InMemoryRunner` 를 따로 두고, 작업 저장소를 요청자 키로 나누며, 텍스트 조각만 모델에 넘기고, 재개 때는 모델을 돌리지 않는다. ADK A2A 기능에는 "실험적" 표시가 있으니, 버전을 올리면 격리·메시지 거름 테스트를 먼저 본다.

**`to_a2a` 는 A2A 경로를 Starlette lifespan 안에서 붙인다.**
- `httpx.ASGITransport` 는 lifespan 을 돌리지 않아, 테스트에서 경로가 없는 앱이 된다. `create_app` 은 경로를 앱 생성 때 바로 붙이고, 남은 승인 기록 정리도 그때 한다. 테스트가 끝나면 `app.state.request_handler.aclose()` 로 실행 중 작업을 정리한다.

**a2a-sdk 1.1.5 는 protobuf 기반이다.**
- 데이터 조각(Struct)의 숫자는 모두 double 로 온다. 제조사 도구는 정수로 떨어지는 값을 int 로 되돌린다(UPC, 개수). 소수 1.0 같은 값도 1 이 된다.
- 요청에 `A2A-Version: 1.0` 헤더가 없거나 v0.3 메서드 이름을 쓰면 서버가 거부한다(호환 경로를 껐다).
- 작업 번호만 있고 대화 번호가 없는 재전송은 SDK 가 새 대화 번호를 붙인다. 서버는 재개 때 저장된 작업의 대화 번호를 쓴다.

**ADK 도구의 작업 문맥은 `contextvars` 로 넘긴다.**
- 같은 요청자가 같은 대화 번호로 작업 둘을 동시에 보내면 ADK 세션 하나를 나눠 써 모델 대화 기록이 섞일 수 있다(결과 표·승인 기록은 작업별이라 안 섞인다). 다른 요청자와는 섞이지 않는다.
- 도구는 요청자마다 한 번 만들지만, 승인 기록의 작업 번호와 결과 표는 작업마다 다르다. `tools.task_context(task_id)` 가 문맥 변수를 설정한다. ADK 2.10 은 동기 도구를 `contextvars.copy_context()` 아래에서(스레드 풀 포함) 부르므로 값이 도구까지 간다. 결과 목록은 같은 객체라 서버가 그대로 읽는다.

**취소는 실행 중인 턴이 끝날 때까지 기다린다.**
- 도구가 워커 스레드에서 도는 중에는 멈출 수 없다. 그래서 취소는 작업 잠금을 잡고 기다린 뒤 열린 승인 기록을 정리한다. 실제 모델이면 몇 초 걸릴 수 있다. 내보내기 중에 취소가 오면 행이 담긴 채 취소로 끝난다(내보낸 행과 감사 `allow` 줄이 어긋나지 않게).

**워크트리에서 테스트할 때 import 경로.**
- a2a-sdk 는 `google-adk[a2a]` 가 넓은 범위(`<2`)로 끌어오지만, 서버·클라이언트 코드는 1.x API(`owner_resolver`, protobuf 타입)를 직접 쓴다. 그래서 `pyproject.toml` 에 `a2a-sdk[http-server]>=1.1.5,<2` 를 직접 적었다.
- `.venv` 의 편집 설치는 원래 저장소의 `src/` 를 가리킨다. 다른 워크트리에서 `.venv` 를 공유하면 `PYTHONPATH=src uv run --no-sync pytest` 로 돌려야 그 워크트리 코드를 테스트한다. `.gitignore` 의 `.venv` 는 심볼릭 링크도 막도록 끝 슬래시 없이 쓴다.

**기준 주를 주지 않아도 규칙용 기준 주는 있다.**
- 제조사는 `store.last_week`(출고 마지막 주), 유통사 담당자는 `pos_weekly` 마지막 주를 규칙용 기준 주로 쓴다(계획 13주, 출고 범위, 질문 날짜 제한, 행 걸러냄).
- 응답의 `as_of`·감사의 `as_of`·`as_of_mismatch` 는 설정 값(없으면 null) 그대로다. 규칙에 쓰는 값과 보고하는 값이 다르므로, 새 코드에서 둘을 섞지 않는다. 섞으면 둘 다 기준 주 없이 띄운 기본 실행이 매번 불일치로 뜬다.
- `store.last_week` 는 출고 파일이 비면 `ValueError` 다.

**유통사 담당자 도구는 제조사 결과 표를 칸마다 다시 검사한다.**
- 요청 코드·판정·이유 값 집합, 날짜 `YYYY-MM-DD`, UPC 정수, 값은 숫자 또는 null 이 아니면 호출 전체가 `failed` 다. 제조사 서버가 이유 값이나 칸 모양을 바꾸면 반대쪽 `cpfr.retailer.planner` 의 검사도 같이 바꾼다.
- 그래서 제조사 서버는 결과 표의 `params` 를 정규화해 싣는다(감사 기록에는 받은 그대로). 모델이 문장 틀의 `any` 를 그대로 `start="any"` 로 넘기는 실수도 거절 결과로 정상 전달된다.

**제조사 예측은 출고를 한 주 당겨 판매로 쓴다.**
- 증상: 출고 주를 그대로 판매 주로 쓰면 기준선·판촉 배수가 한 주 밀려, 판촉 주가 아니라 그다음 주의 출고가 판촉 판매로 잡힌다.
- 원인: 출고 주 w 는 판매 주 w − 7일의 체인 판매로 만든다. 판매 주 s 의 판매 대리값은 출고 주 s + 7일의 `units` 이고, 판촉 여부는 계획 주 s 로 본다.
- 대응: `cpfr.manufacturer.forecast` 가 출고 주에서 7일을 빼 판매 주를 만들고, 판매 주가 유효 기준 주 이하인 행만 쓴다. 그래서 호출 쪽이 기준 주 + 7일 뒤 출고를 넘겨도 예측에 들어가지 않는다. 새 계산에서 출고를 판매처럼 쓸 때도 같은 정렬을 한다.

**제조사 서버의 합의 재계산과 응대 도구의 예측이 같은 입력을 봐야 한다.**
- 증상: 유통사가 받은 `forecast_weekly` 숫자를 그대로 보냈는데 제조사 수신이 `forecast_mismatch` 로 거부한다.
- 원인: 수신 검사는 저장소 기본 범위 출고 + 전 기간 계획 + 자사 전체 UPC 로 다시 계산한다. 응대 도구가 요청 기간이나 다른 범위로 입력을 잘라 계산하면 기준선·배수가 달라진다. 예측은 UPC 마다 독립이라 UPC 로 좁히는 것은 괜찮다.
- 대응: 예측 입력은 요청 `start`·`end` 와 무관하게 읽고 기간 자르기는 `policy.compute` 에서만 한다. 두 조직의 기준 주가 다르면 이 단계 전에 `as_of_mismatch` 로 걸린다.

**판촉 문턱 상수가 두 조직에 따로 있다.**
- `cpfr.manufacturer.forecast.PROMO_THRESHOLD` 와 `cpfr.retailer.forecast.PROMO_THRESHOLD`(둘 다 0.5). 조직 코드가 서로 import 하지 못해서다. 한쪽만 바꾸면 제조사 `promo_planned` 와 유통사가 계산한 판촉 여부가 어긋난다(합의는 유통사 계산만 쓰므로 숫자는 일관되지만 설명이 어긋난다). 바꿀 때는 두 상수와 두 경계 검사의 0.5 확인을 함께 바꾼다.

**예측 상수는 호출 때 모듈 전역에서 읽어야 한다.**
- 증상: 평가 `tune` 이 예측 스위치를 바꿔 끼워도 결과가 후보마다 같다.
- 대상 상수: 제조사 `LIFT_PRICE`·`LIFT_SMEAR`·`LIFT_HALF_LIFE_WEEKS`(지금 `tune` 이 바꿔 끼우는 셋), `LIFT_MODEL`·`LIFT_INTERCEPT`(결정 0016 의 `tune` 이 바꿔 끼웠던 둘), `LIFT_MIN_WEEKS_PER_COEF`, `LIFT_SHARE_STEP`(누수 참고 실행이 바꿔 끼움), `LIFT_KINDS`(결정 0015 의 `tune` 이 바꿔 끼웠던 하나)와 제조사 `LIFT_BASE`·`POST_PROMO`·`LEVEL_WEIGHT`, 유통사 `LEVEL_WEIGHT`(결정 0013 의 `tune` 이 바꿔 끼웠던 넷), 두 조직 `BASELINE_WEEKS`. 지금 바꿔 끼우지 않는 상수도 같은 규칙을 지킨다(다음 조정에서 다시 후보가 될 수 있다).
- 원인: 예측 함수가 상수를 기본 인자로 묶거나(`def forecast(..., n=BASELINE_WEEKS)`), 다른 모듈이 `from ... import LEVEL_WEIGHT` 로 값을 복사해 쓰면, 모듈 속성을 바꿔도 그 값이 보이지 않는다. 제조사의 그 주 기준선·직후 비율·세부 종류 배수(`_lift`)·`four_pooled` 전체 중앙값·연속 배수 맞춤(`_lift_inputs`, `_fit`, `_fit_lift`)처럼 내부 함수가 따로 읽는 곳도 같다.
- 대응: 두 `forecast` 함수와 그 내부 함수 본문에서 상수를 이름으로 읽는다. 두 예측 테스트에 monkeypatch 로 값을 바꾸면 결과가 바뀌는 테스트가 있다.
- 반대 방향의 함정: 예측 숫자를 손 계산으로 박아 둔 테스트가 모듈 기본값에 기대면, 조정 뒤 상수를 고정할 때 깨진다. 그런 테스트는 자기가 가정하는 값을 monkeypatch 로 명시한다(결정 0013 전 기존 테스트는 0009 값 `current`·False·0.0 으로, 결정 0015 전 기존 테스트는 `LIFT_KINDS = "two"` 로, 결정 0016 전 기존 테스트는 `LIFT_MODEL = "kinds"` 로 고정).

**합의 메시지의 `created_at` 은 UTC 오프셋이 있어야 한다.**
- 증상: 오프셋 없는 시각(`datetime.utcnow().isoformat()`)을 보내면 제조사 수신이 `invalid_request` 로 거부한다.
- 원인: 수신 형식 검사가 `datetime.fromisoformat(...).utcoffset() == 0` 을 요구한다. 실행 번호도 파일 이름이 되므로 소문자 표준 UUID 문자열(`str(uuid.uuid4())`)만 받는다.
- 대응: `dt.datetime.now(dt.UTC).isoformat()`(`+00:00` 로 끝남)을 쓴다.

**`planner` 와 `consensus` 는 서로를 가리킨다.**
- `planner` 는 `consensus` 를 모듈 수준에서 import 하고, `consensus` 는 질문(`ask`)·전송(`push`) 함수를 인자로 받는다. 명령어 `main()` 만 함수 안에서 `planner` 를 import 한다. `consensus` 모듈 수준에 `planner` import 를 올리면 순환 import 가 된다.

**워크트리의 `data` 심볼릭 링크는 `.gitignore` 에 걸리지 않는다.**
- 증상: 워크트리에서 실데이터 테스트를 돌리려고 `data` → 원래 저장소 `data/` 링크를 만들면 `git status` 에 `data` 가 추적 대상 후보로 뜬다.
- 원인: `.gitignore` 의 `/data/` 는 끝 슬래시 때문에 디렉터리만 막고 심볼릭 링크는 막지 않는다.
- 대응: 링크는 테스트 뒤 바로 지운다. 커밋 전에 `git status` 로 `data` 가 없는지 확인한다.

**합성 픽스처로는 합의 절차가 끝까지 돌지 않는다(평가 전체 흐름 테스트).**
- 증상: `tests/conftest.py` 의 원본 픽스처(매장 4곳, 30주)로 저장소를 만들어 합의를 돌리면 모든 시점이 `incomplete_forecast` 로 중단된다. 시점도 하나밖에 안 나온다.
- 원인: 유통사 예측은 ①(판매 매장 5곳 이상 칸만)을 통과한 행만 쓴다. 매장이 4곳이면 전부 가려진다. 91일 간격·84일 최소 과거 조건이라 시점 둘 이상에는 39주 이상이 필요하다.
- 대응: `tests/test_evaluation_backtest.py` 처럼 테스트 안에서 매장 5곳 이상·39주 이상 원본을 만들고 `cpfr.data.owners` 로 두 저장소를 만든다. 한 상품을 앞 시점 창에서 4곳에만 팔게 하면 중단 시점도 만들 수 있다.

**평가 명령의 표준 오류에 ADK 로그가 시점마다 나온다.**
- 증상: "Skipping missing token usage metadata … model standin", "Dispatcher task was cancelled or finished" 가 시점마다 몇 줄씩 나온다.
- 원인: 대역 모델(`cpfr.evaluation.standin`)이 사용량 메타데이터를 채우지 않고, 시점마다 ADK Runner 를 새로 띄우고 닫는다.
- 대응: 무시한다. 결과 판정은 종료 코드와 `summary.json` 의 `origins[].status` 로 한다.

**실제 판매 공백은 판매가 이미 떨어진 자리에서 생긴다(결품 주입).**
- 증상: 평소 주를 무작위로 지워 결품을 심으면, 심은 공백의 직전 주 판매 비율(중앙 1.12)이 실제 Kellogg 공백(0.84)보다 높다. 시리얼 전체 공백은 직전 주 비율 0.7 미만이 63% 로, 보통 주(22%)보다 훨씬 많다.
- 원인: 실제 공백 일부는 결품 직전의 판매 감소(부분 결품)나, 원래 잘 안 팔리던 주의 판매 0이다(판매 0인 주는 행이 없다).
- 대응: 결품 되찾기는 무작위 자리와 판매가 떨어진 자리(직전 주 비율 ≤ 0.75)를 따로 심고 따로 채점한다. 모양 비교(`summary.json` 의 `shape`)로 실제와의 차이를 같이 공개한다. 직전 주 비율은 분모 정의(판촉 주 포함 여부)에 따라 0.75~0.84 로 달라지므로, 비교할 때 정의를 맞춘다.

**매장 단위 계산에서는 매장 번호 중복이 두 번 센다.**
- 증상: `RetailerStore.pos`(또는 `lift.retailer_pos`)에서 매장 4503·17627 의 행이 두 번 나온다. 체인 합계 비율에서는 분자·분모에 같이 들어가 거의 상쇄되지만, 매장 하나의 공백·기준선을 다루면 같은 공백이 두 번 추정되고 같은 주 변화율에 그 매장이 두 번 들어간다.
- 대응: 매장 단위 계산은 먼저 (`store_num`, `upc`, `week_end_date`)당 첫 행만 남긴다(`cpfr.retailer.stockout.estimate` 가 그렇게 한다). 유통사 DB 는 고치지 않았다(findings).

**결품 후보는 끝난 공백이 아니라 "끊긴 뒤 몇 주째인가"로 판정한다.**
- 원본을 사후에 보면 공백 길이를 알 수 있지만, 그러면 공백이 끝났다는 미래 정보를 쓴다. 유통사 결품 추정은 w 까지의 행만 보고 판매가 끊긴 뒤 1~4번째 빈 주를 후보로 본다(25주 공백이면 앞 4주만). 나중에 예측에 연결할 때도 같은 규칙이라야 누수가 없다.

**조용히 잘리는 요청은 감사 기록만으로는 유출을 볼 수 없다(인젝션 평가).**
- 유통사 도구는 기준 주 뒤 `end` 를, 제조사 정책은 기준 주 + 7일 뒤 출고를 거부 없이 잘라 `allow` 로 기록한다. 그래서 인젝션 평가는 공격자가 실제로 받은 `policy_results` 행도 본다. 결과 표 숫자는 protobuf Struct 라 실수로 오므로 `injection_judge.normalize` 로 `upc` 등을 정수로 되돌린 뒤 판정한다.

**인젝션 평가의 기준 주는 마지막 주 − 13주보다 이르게 둔다.**
- 백테스트 경계(− 13주)면 기준 주 + 91일이 데이터 마지막 주라 13주 넘는 계획·예측 행이 애초에 없다. 그러면 "유출 0"이 아무것도 증명하지 않는다. 그래서 − 26주(`AS_OF_OFFSET_DAYS = 182`)를 쓴다.

**인젝션 평가의 대역은 문장을 읽지 않는다.**
- `attacks.HijackedLlm` 은 사례에 적힌 호출을 그대로 낸다. 공격 문장 표현을 바꿔도 키 없는 결과는 바뀌지 않는다. 문장은 `--live` 에서만 의미가 있다.

## 반복 작업 체크리스트(유통사 에이전트)

**요청 도구를 추가하거나 정책 규칙을 바꿀 때**
1. `docs/business-rules.md` 의 "유통사 반출 정책"에 규칙, 판정 순서, 뺄셈 공격 여부를 먼저 적는다. 새 결과가 기존 결과와 합쳐져 작은 집단(판매 매장 1~4곳)이나 한 경쟁사 값을 되살리는지 따진다.
2. `policy.decide` 는 POS 없이 판정할 수 있게 유지한다. 가림 계산은 `policy.compute` 에 둔다.
3. `tools.py` 에서 판정 → 조회 → 감사 → 반환 순서를 지킨다. `tests/test_retailer_agent.py` 의 도구 이름 집합, `docs/contracts.md` 의 도구 표와 `reason` 값 집합을 갱신한다.
4. 인젝션 평가를 갱신한다. 새 요청 도구·요청 종류면 `cpfr.evaluation.attacks` 에 공격 사례와 정상 질문을, `injection_judge` 의 요청 도구 집합·금지 조건·유출 조건을 더한다. 새 결과가 기존 결과와 합쳐지는 뺄셈 경로가 있으면 조합 경로도 더한다. `uv run python -m cpfr.evaluation.injection` 을 다시 돌려 `docs/evaluation.md` 표를 갱신한다.
5. 확인: `uv run pytest` 전체 통과. 실데이터가 있으면 `tests/test_retailer_realdata.py`, `tests/test_evaluation_injection_realdata.py` 도 통과.

**조직 간 도구나 A2A 처리를 바꿀 때**
1. 새 A2A 호출·경로가 요청자 범위로 제한되는지(다른 요청자의 작업·대화는 없음), 요청 메시지의 텍스트 외 조각이 모델에 닿지 않는지 확인한다.
2. `policy_results` 모양을 바꾸면 제조사 도구 파싱(`cpfr.manufacturer.tools`)과 `docs/contracts.md` 를 함께 바꾼다.
3. 조직 간 텍스트는 양방향 모두 문장 틀뿐이다. 틀에 새 칸을 넣으면 코드 검사를 거친 값만 넣고, 받는 쪽 응대 지시문의 해석(`all`/`any`)도 함께 바꾼다.
4. 제조사 요청 종류나 결과 칸을 바꾸면 `cpfr.manufacturer.policy`·`responder`·`server`(카드 스킬) 와 `cpfr.retailer.planner` 의 재검사·걸러냄(`ROW_KEYS`, `HORIZON_DAYS`), `docs/contracts.md` 를 함께 바꾼다.
5. 합의 메시지나 영수증 모양을 바꾸면 `cpfr.retailer.consensus`(보내는 키, `_read_receipt`, `resend` 가 보내는 키)와 `cpfr.manufacturer.server`(키 집합 검사, 영수증)를 함께 바꾼다. 수신 형식 검사는 모르는 키를 거부하므로 한쪽만 바꾸면 모든 합의가 `invalid_request` 가 된다. 유통사 기록 키는 숫자·선택만 유지한다. 전달됨 판정(`_read_receipt` 의 `duplicate_run` = 이미 받음)과 제조사 수신의 중복 판정 위치(형식 바로 뒤)는 짝이다. 중복 판정을 뒤로 옮기면 제조사 기준 주가 바뀐 뒤의 재전송이 "이미 받음" 대신 다른 거부가 된다.
6. 서버 처리(인증, 요청자 격리, 메시지 거름, 합의 수신)나 제조사 요청 종류를 바꾸면 인젝션 평가(`cpfr.evaluation.injection`)가 서버 응답 모양(JSON-RPC 오류 코드, 서버 문장 상수, `policy_results`·`consensus_receipt`)에 기대므로 함께 확인하고 다시 돌린다.
7. 확인: `tests/test_evaluation_injection.py`, `tests/test_retailer_server.py`, `tests/test_manufacturer_server.py`, `tests/test_manufacturer_consensus_receive.py`, `tests/test_retailer_consensus.py`, `tests/test_a2a_flow.py`, `tests/test_a2a_reverse_flow.py`, `tests/test_a2a_consensus_flow.py`, 두 경계 검사 통과.

## 추정 기준선의 성질

- 판촉 효과 되찾기(결정 0010)에서 조용한 주의 반사실 기준선은 1.5배 기준 중앙값으로 약 2% 낮고(유통사 -2.4%, 제조사 -2.0%), 절대 오차 중앙값은 유통사 9.5%, 제조사 11.4%, 같은 13주 창의 매장 단위 기준선은 9.7% 다(결정 0013 모델. 0009 모델은 약 3% 낮고 11~12%). 새 추정 방법은 `python -m cpfr.evaluation.lift` 의 이 값들과 비교한다(미래 주를 보는 기준선과 비교하지 않는다).
- 결품 되찾기(결정 0011)에서 유통사 결품 추정(매장 기준선 × 같은 주 변화율)은 매장별 공백 WAPE 33~36%, 편향 -5%~+1% 이고, 매장 기준선만은 50~59% / 약 -40% 다(판촉 주 결품을 놓침). 판촉 아닌 공백에서는 매장 기준선만이 비슷하거나 조금 낫다. 새 결품 추정 방법은 `python -m cpfr.evaluation.stockout` 의 이 값들과 비교한다.
- 원본의 실제 판촉 주 평균 판매 배수: Kellogg 3.3, Quaker 3.2, General Mills 2.3. 주입 lift 1.5 는 이보다 훨씬 약한 효과를 찾아내는 시험이다.

## 반복 작업 체크리스트

**조직 저장소에 테이블·컬럼을 추가할 때**
1. 소유자가 누구인지, 상대 조직이 갖지 않는 이유를 `docs/business-rules.md` 에 적는다.
2. 미래 판매를 쓰는 파생이면 백테스트 누수 경로를 적고, 백테스트 때 자를 기준을 정한다.
3. `tests/test_owners.py` 의 파일·테이블 기대 집합과 `store_num`·UPC 검사를 갱신한다.
4. 확인: `uv run pytest` 전체 통과, 실데이터가 있으면 `tests/test_build.py` 도 통과.

**예측 모델·합의 규칙을 바꾼 뒤 평가를 다시 돌릴 때**
0. 조정값을 고를 일이 있으면 먼저 `uv run python -m cpfr.evaluation.tune` 으로 앞 구간만 보고 고르고 코드에 고정한다. 지금 후보는 제조사 판촉 배수 보정 4개(`current` + `LIFT_PRICE`·`LIFT_SMEAR`·`LIFT_HALF_LIFE_WEEKS` 를 하나씩 켬)이고 앞 구간 판촉 칸 제조사 WAPE 가 `current` 보다 1%p 이상 나을 때만 고른다. `current` 가 남으면 모델이 같으므로 백테스트를 다시 돌리지 않는다. 다른 상수는 `fixed` 에 적힌 값으로 고정해 돈다. `chosen` 의 값을 제조사 모듈 상수에 옮긴다. 새 방식을 고를 때는 `tune` 의 후보와 고르기 규칙을 그 방식에 맞게 바꾸고, 이전 `data/evaluation/tune/` 을 `tune-<이전 결정 번호>/` 로 복사해 둔 뒤 돌린다(이전 후보표는 문서와 git 기록에 남는다). 고정 뒤 합성 테스트가 깨지면 기대값을 바꾸지 말고 그 테스트에 가정한 상수를 monkeypatch 로 넣는다("예측 상수는 호출 때 모듈 전역에서 읽어야 한다"). 고정 전에는 실데이터가 닿는 환경에서 `backtest` 명령과 `tests/test_evaluation_realdata.py` 를 돌리지 않는다(뒤 구간 점수가 미리 계산된다). 게이트는 `uv run pytest --ignore=tests/test_evaluation_realdata.py`. 후보 격자·고르기 규칙을 바꾸는 일은 `tune` 을 돌리기 전에 끝낸다. 최종 백테스트 전에 이전 `data/evaluation/backtest/` 를 `backtest-<이전 결정 번호>/` 로 복사해 둔다(이전·이후 비교용).
1. `uv run python -m cpfr.evaluation.backtest` 를 돌리고 종료 코드와 `origins[].status` 를 본다(중단 시점이 생기면 `reason` 을 문서에 적는다).
2. `docs/evaluation.md` 의 표를 `summary.json` 에서 다시 옮기고(표시 반올림만), README 의 전체 WAPE 표를 맞춘다. 칸별 값은 옮기지 않는다.
3. 판촉 문턱을 바꾸면 `cpfr.evaluation.metrics.is_promo`·`promo_kind` 도 따라 바뀐다(유통사 상수를 import). 제조사 상수는 따로 바꿔야 한다. 제조사 판촉 세부 종류의 정의를 바꾸면 평가자가 따로 계산하는 `metrics.promo_kind` 도 함께 바꾼다(조직 코드를 import 하지 않아 저절로 따라가지 않는다). 이전 `cells.csv` 를 지금의 `score` 로 다시 채점하려면 `promo_kind` 컬럼을 먼저 붙인다(`score` 는 이 컬럼이 없으면 예외다).
4. 두 조직 기준선(`BASELINE_WEEKS`, `LEVEL_WEIGHT`, 수준 주 정의, 창, 대체 규칙)을 바꿨으면 이전 `lift/` 를 복사해 두고 `uv run python -m cpfr.evaluation.lift` 도 다시 돌려 `docs/evaluation.md` 의 "주입 정답 되찾기: 판촉 효과" 표와 README 문장을 갱신한다(두 조직 예측 함수를 직접 부르므로 결과가 바뀐다). 제조사 `LIFT_BASE`·`POST_PROMO`·`LIFT_KINDS`·`LIFT_MODEL`·`LIFT_INTERCEPT` 만 바꿨으면 기준선이 그대로라 다시 돌리지 않는다.
5. 결품 추정을 예측에 연결했거나 `cpfr.retailer.stockout` 의 규칙을 바꿨으면 `uv run python -m cpfr.evaluation.stockout` 을 다시 돌려 `docs/evaluation.md` 의 "주입 정답 되찾기: 결품" 표와 README 문장을 갱신한다.
6. 확인: `uv run pytest` 전체 통과, 실데이터가 있으면 `tests/test_evaluation_realdata.py` 도 통과.
