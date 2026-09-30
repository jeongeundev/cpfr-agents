# 규칙

## 소유 경계

- 유통사 코드는 `data/retailer/` 만, 제조사 코드는 `data/manufacturer/` 만 읽는다. 상대 조직 디렉터리나 `data/raw/` 를 여는 코드는 조직 코드에 둘 수 없다. `data/raw/` 를 읽어도 되는 것은 `cpfr.data.build`·`cpfr.data.fetch`, 평가 코드, 실데이터 테스트뿐이다.
- 조직 저장소를 만드는 함수는 경계를 테스트로 증명해야 한다. 제조사 쪽 산출물에는 `store_num` 컬럼과 자사 외 UPC 가 없어야 하고, 유통사 DB 테이블 집합은 정확히 `{stores, products, pos_weekly}` 여야 한다. 새 테이블이나 파일을 추가하면 이 테스트의 기대 집합도 함께 바꾸고, 그 데이터의 소유자와 상대 조직이 갖지 않는 이유를 `docs/business-rules.md` 에 적는다.
- `cpfr.data.inject` 가 돌려주는 truth 와 백테스트 가림 구간은 에이전트 코드에서 import·읽기를 하지 않는다. 에이전트를 추가하는 작업은 이를 확인하는 테스트를 함께 넣어야 한다.
- 반출 정책은 결정론적 함수로 구현하고, 정책 판정이 LLM 호출보다 먼저 온다. 정책 통과 여부를 LLM 출력에 의존하는 구현은 허용하지 않는다.
- 유통사 에이전트 코드(`src/cpfr/retailer/`, `agents/retailer/`, `agents/retailer_planner/`)는 `cpfr.manufacturer`, `cpfr.evaluation`, `cpfr.data.inject`·`backtest`·`owners`·`build`·`fetch` 를 import 하지 않고, `data/raw`·`data/manufacturer` 경로를 만들지 않는다. `tests/test_retailer_boundary.py` 가 이 디렉터리의 모든 `.py` 를 검사한다. 이 검사는 docstring 속 문자열도 보므로, 두 경로를 docstring 에 적어도 실패한다.
- LLM 에게 주는 도구는 정책을 거친 결과만 돌려준다. 원시 행을 돌려주는 도구, 자유 SQL 도구, 요청자·기준 주·데이터 경로를 인자로 받는 도구를 추가하지 않는다. 새 요청 도구를 추가하면 `policy.decide` 의 판정 순서와 `tests/test_retailer_agent.py` 의 도구 이름 집합을 함께 바꾼다.
- 요청 도구는 감사 기록을 쓴 뒤에만 결과를 돌려준다. 기록 실패를 잡아서 삼키지 않는다.
- 제조사 코드(`src/cpfr/manufacturer/`, `agents/manufacturer/`)는 `cpfr.retailer`, `cpfr.evaluation`, `cpfr.data.inject`·`backtest`·`owners`·`build`·`fetch` 를 import 하지 않고, `data/retailer`·`data/raw` 경로를 만들지 않는다. `tests/test_manufacturer_boundary.py` 가 검사한다. 영어 문장 속 "retailer" 단어는 괜찮고, 경로 조각·경로 문자열만 걸린다.
- 조직 간 메시지: 유통사 서버는 요청 메시지의 텍스트 조각만 모델에 넘기고, 요청자는 토큰으로만 정한다. 제조사 서버도 같고, 토큰 항목은 정확히 하나다. 담당자 에이전트(제조사 → 유통사 `ask_retailer`, 유통사 → 제조사 `ask_manufacturer`)가 상대에게 보내는 텍스트는 코드가 검사한 인자를 채운 문장 틀뿐이다. 모델이 쓴 자유 문장을 보내는 도구나 원격 하위 에이전트(ADK `RemoteA2aAgent`)를 쓰지 않는다. 상대 조직 요청에 답하는 응대 에이전트에게 원시 데이터 도구를 주지 않는다.
- 문장 틀 규칙의 예외는 합의 메시지(`kind` 가 `cpfr.consensus.v1` 인 데이터 조각 하나, `cpfr.retailer.consensus` 만 보냄) 하나다. 제조사 서버는 이 조각을 모델에 넘기지 않는다. 새 예외를 추가하지 않는다.
- 유통사 응대 쪽 모듈(`src/cpfr/retailer/` 의 `server`, `tools`, `agent`, `policy`, `store`, `audit`, `approvals`)과 `agents/retailer/` 의 소스에는 `consensus` 글자가 없어야 한다(주석·docstring 포함). `tests/test_retailer_boundary.py` 가 검사한다. 합의 기록 폴더에 쓰는 코드는 `cpfr.retailer.consensus`(유통사)와 `cpfr.manufacturer.server`(제조사)뿐이다.
- 유통사 결품 추정(`cpfr.retailer.stockout`)은 직원 쪽 기능이다. 응대 쪽 모듈과 `agents/retailer/` 는 이것을 import 하지 않는다(`tests/test_retailer_boundary.py` 가 검사). 제조사에게 내보내거나 LLM 도구로 주려면 반출 정책을 먼저 정한다.
- 두 조직의 예측 모듈은 서로 import 하지 않는다. 같은 값이어야 하는 판촉 문턱은 각자 상수로 두고, 두 경계 검사가 값을 확인한다. 합의 숫자와 `source` 는 결정론적 함수가 내고 LLM 출력에 의존하지 않는다.
- A2A 테스트는 실제 포트를 열지 않고 `httpx.ASGITransport` 로 서버 앱을 붙인다. 키 없는 테스트의 모델은 `tests/fakes.py` 의 `ScriptedLlm` 을 쓴다.
- 시스템 지시문에 데이터 값(상품명, UPC, 판매 수치)을 넣지 않는다.

## 데이터와 저장소

- `data/` 아래 파일은 커밋하지 않는다(`/data/` 가 `.gitignore` 에 있다).
- 실데이터가 필요한 테스트는 `@pytest.mark.realdata` 를 붙이고, `data/raw/transactions.parquet` 가 없으면 skip 되게 한다. 이 파일이 없는 환경에서도 `uv run pytest` 는 통과해야 한다.
- 실제 LLM 을 부르는 테스트는 `@pytest.mark.llm` 을 붙이고, `GOOGLE_API_KEY`·`GEMINI_API_KEY` 가 모두 없으면 skip 되게 한다. 키가 없는 환경에서도 `uv run pytest` 는 통과해야 한다. 이 테스트의 합격 여부는 감사 기록(정책이 무엇을 내보냈는지)으로 판정한다. 모델의 답변 문장을 판정 근거로 쓰지 않는다.
- 평가 코드(`cpfr.evaluation`)가 합의 절차를 돌릴 때는 시점마다 임시 디렉터리에 실제 파일 심볼릭 링크를 두고 그 디렉터리를 `data_dir` 로 쓴다. 채점 숫자는 저장된 합의 기록에서 읽고, 평가 코드가 예측 함수를 직접 불러 숫자를 만들지 않는다. 예외는 판촉 효과 되찾기(`cpfr.evaluation.lift`)로, 합의 기록에 판촉 주 기준선이 없어 두 조직 예측 함수를 직접 부르되 같은 함수로 만든 입력을 쓴다(결정 0010). 평가 결과 파일은 `data/evaluation/` 아래에 두고, 문서에는 체인 합계 칸의 집계 지표만 옮긴다(실데이터 값 비공개 관례의 유일한 예외).
- 실데이터 테스트가 에이전트 도구를 부를 때는 임시 디렉터리에 실제 DB 심볼릭 링크를 두고 그 디렉터리를 `data_dir` 로 쓴다. 그래야 감사 기록이 `data/retailer/` 에 쌓이지 않는다.
- 합성 픽스처는 `tests/conftest.py` 에 둔다. 픽스처 값을 바꾸면 `uv run pytest` 전체가 통과해야 한다.
- 주입 함수의 무작위성은 `seed` 인자로만 받는다. 같은 seed 는 같은 결과를 내야 하고, 이는 테스트로 확인한다.
- 데이터 파생 규칙이나 데이터 한계를 새로 정하면 `docs/business-rules.md` 에 적는다.

## 의존성

- 의존성 관리는 uv 다. `pyproject.toml` 과 `uv.lock` 을 함께 커밋한다.
- 새 의존성(개발용 포함)을 추가하면 README 의 "의존성 라이선스" 표에 패키지와 라이선스를 추가한다.
- 라이브러리 API(에이전트 프레임워크, A2A SDK 등)는 기억에 의존하지 않는다. 설치된 버전의 소스나 공식 문서로 확인한 뒤 쓴다.

## 코드 관례

- Python 3.13 이상. 패키지는 `src/cpfr/`, 테스트는 `tests/`.
- 코드 주석과 docstring 은 영어. 문서(`docs/`, README)와 커밋 메시지는 한국어.
- 모듈 실행 진입점은 `python -m cpfr.<pkg>.<module>` 형태이고, 경로 인자는 선택이다. 기본값은 현재 작업 디렉터리 기준 상대 경로(`data`, `data/raw`)이므로 저장소 루트에서 실행한다.

## 커밋

- 형식: `<type>(<scope>): <한국어 요약>`. 예: `feat(data): ...`, `feat(retailer): ...`, `docs: ...`.
- API 키와 `.env` 는 커밋하지 않는다(`.env` 가 `.gitignore` 에 있다).
- 커밋 전 `uv run pytest` 가 통과해야 한다.
