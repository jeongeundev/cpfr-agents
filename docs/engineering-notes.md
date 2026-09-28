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

**주입 결과로 조직 저장소를 다시 만들면 promo_plan 모양이 달라진다.**
- `inject.promo_lift` 는 `feature` 만 1로 바꾸고 `price` 는 정가 그대로 둔다. 이 POS 로 `owners.promo_plan` 을 만들면 주입 행은 전단 비율을 올리지만 할인율 0 인 판촉으로 평균에 들어간다.
- 현재 주입은 POS DataFrame 만 돌려주고 조직 저장소 재생성은 연결돼 있지 않다. 주입 데이터로 두 조직을 모두 평가하려면 두 저장소를 같은 주입 POS 에서 만들어야 한다. 한쪽만 원본에서 만들면 두 조직이 서로 다른 세계를 보게 된다.

**주입된 판촉 행은 눈에 띈다.**
- `promo_lift` 가 만든 행은 전단만 있고 가격은 정가다(`feature=1`, `display=0`, `tpr_only=0`, `price == base_price`). 실제 Kellogg 데이터에서 이 패턴은 전단 단독 1,995행 중 103행뿐이라, 300행을 심으면 이 패턴의 약 74%가 주입 행이 된다.
- 주입 POS 를 에이전트에게 줄 때 에이전트가 이 패턴으로 주입 위치를 찾으면 truth 격리가 무의미해진다. 주입 설계를 바꿀지는 정하지 않았다.

**경로 기본값은 현재 작업 디렉터리 기준이다.**
- `fetch`·`build` 의 기본 경로 `data/raw`, `data` 는 저장소 루트가 아니라 실행 위치 기준이다. 다른 디렉터리에서 실행하면 그곳에 `data/` 가 생긴다. 실데이터 테스트는 파일 위치 기준으로 저장소 루트의 `data/raw/` 를 보므로, 다른 곳에 받으면 테스트가 skip 된다.

**다운로드 링크가 깨질 수 있다.**
- `fetch.URL` 은 dunnhumby 파일 호스팅(CDN)의 직접 링크다. 404 등으로 실패하면 https://www.dunnhumby.com/source-files/ 에서 "Breakfast at the Frat" zip 의 새 링크를 찾아 `URL` 을 바꾼다. 받은 xlsx 는 `fetch.convert(xlsx, raw_dir)` 로 변환만 따로 돌릴 수 있다.

**`realdata` 테스트는 마커가 아니라 파일 존재로 skip 된다.**
- `tests/test_build.py` 는 저장소 루트의 `data/raw/transactions.parquet` 가 없으면 skip 한다. 파일이 있으면 매번 원본 전체(52만 행)로 build 까지 돈다.
- 빠르게 돌리려면 `uv run pytest -m "not realdata"`.

**ADK 가 인자 타입을 먼저 검사해 감사 기록이 남지 않는 호출이 있다.**
- 증상: Gemini 가 `upcs=["abc"]` 처럼 선언과 다른 타입으로 도구를 부르면, `audit.jsonl` 에 줄이 생기지 않고 LLM 은 오류 메시지를 받는다.
- 원인: ADK `FunctionTool` 이 타입 힌트(`list[int] | None`)로 인자를 검증한 뒤에야 함수를 실행한다. 정책의 `invalid_request` 판정은 함수 안에 있어서 이 경우 돌지 않는다.
- 대응: 데이터는 나가지 않으므로 그대로 둔다. 모든 호출을 기록해야 하게 되면 도구 인자 타입을 느슨하게(`list | None` 등) 바꾸고 형식 검사를 정책에 맡긴다. 도구를 Python 에서 직접 부르는 테스트는 이 경로를 거치지 않는다.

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

## 반복 작업 체크리스트(유통사 에이전트)

**요청 도구를 추가하거나 정책 규칙을 바꿀 때**
1. `docs/business-rules.md` 의 "유통사 반출 정책"에 규칙, 판정 순서, 뺄셈 공격 여부를 먼저 적는다. 새 결과가 기존 결과와 합쳐져 작은 집단(판매 매장 1~4곳)이나 한 경쟁사 값을 되살리는지 따진다.
2. `policy.decide` 는 POS 없이 판정할 수 있게 유지한다. 가림 계산은 `policy.compute` 에 둔다.
3. `tools.py` 에서 판정 → 조회 → 감사 → 반환 순서를 지킨다. `tests/test_retailer_agent.py` 의 도구 이름 집합, `docs/contracts.md` 의 도구 표와 `reason` 값 집합을 갱신한다.
4. 확인: `uv run pytest` 전체 통과. 실데이터가 있으면 `tests/test_retailer_realdata.py` 도 통과.

## 추정 기준선의 성질

- "매장·상품별 비판촉 주 판매 중앙값" 기준선으로 주입 lift 를 추정하면 1.5 주입 시 seed 0~2 에서 1.43~1.50, seed 7 에서 1.57 이 나온다. 편향 방향은 확인되지 않았다. 새 추정 방법은 이 기준선과 비교한다.
- 원본의 실제 판촉 주 평균 판매 배수: Kellogg 3.3, Quaker 3.2, General Mills 2.3. 주입 lift 1.5 는 이보다 훨씬 약한 효과를 찾아내는 시험이다.

## 반복 작업 체크리스트

**조직 저장소에 테이블·컬럼을 추가할 때**
1. 소유자가 누구인지, 상대 조직이 갖지 않는 이유를 `docs/business-rules.md` 에 적는다.
2. 미래 판매를 쓰는 파생이면 백테스트 누수 경로를 적고, 백테스트 때 자를 기준을 정한다.
3. `tests/test_owners.py` 의 파일·테이블 기대 집합과 `store_num`·UPC 검사를 갱신한다.
4. 확인: `uv run pytest` 전체 통과, 실데이터가 있으면 `tests/test_build.py` 도 통과.
