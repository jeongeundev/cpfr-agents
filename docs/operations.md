# 실행 절차

## 준비물

- uv (Python 3.13 은 uv 가 `requires-python` 에 맞춰 준비한다)
- 인터넷 연결(원본 zip 다운로드, 등록 불필요)

## 처음 설정

저장소 루트에서 순서대로 실행한다.

```bash
uv sync                              # 1. 가상환경과 의존성
uv run python -m cpfr.data.fetch     # 2. 원본 zip 다운로드 → data/raw/source.xlsx, stores/products/transactions.parquet
uv run python -m cpfr.data.build     # 3. data/raw → data/retailer/retailer.duckdb, data/manufacturer/{products,promo_plan,shipments}.parquet
uv run pytest                        # 4. 확인. 전부 통과해야 한다
```

- 2 는 1 이 끝나야 한다(`certifi`, `openpyxl` 필요).
- 3 은 2 의 parquet 세 개가 있어야 한다. 없으면 `FileNotFoundError`.
- 4 는 2 없이도 돈다. 이때 `realdata` 테스트는 skip 된다.
- 3 은 몇 번이고 다시 돌려도 된다. 유통사 DB 는 지우고 새로 만들고, 제조사 parquet 는 덮어쓴다.

모든 명령은 저장소 루트에서 실행한다. 기본 경로가 현재 작업 디렉터리 기준이기 때문이다.

## 경로 인자

| 명령 | 인자 | 기본값 | 뜻 |
|---|---|---|---|
| `python -m cpfr.data.fetch [DIR]` | raw 디렉터리 | `data/raw` | 여기에 xlsx 와 parquet 를 쓴다 |
| `python -m cpfr.data.build [DIR]` | data 루트 | `data` | `DIR/raw` 를 읽고 `DIR/retailer`, `DIR/manufacturer` 에 쓴다 |

실데이터 테스트는 인자와 무관하게 항상 저장소 루트의 `data/raw/` 를 본다.

## 확인 명령

```bash
uv run pytest                                # 전체(실데이터·Gemini 키가 있으면 그 테스트도 돈다)
uv run pytest -m "not realdata and not llm"  # 합성 데이터 테스트만(빠름)
uv run pytest -m llm                         # 실제 Gemini 테스트만(유통사 단독 + 두 방향 연결 + 합의 요청). 키가 없으면 모두 skip
```

- `llm` 테스트는 Gemini API 를 실제로 부르므로 요금이 들고, 모델 응답에 따라 결과가 흔들릴 수 있다. 판정은 모델의 답변 문장이 아니라 감사 기록으로 한다.

## 유통사 에이전트 실행

준비: "처음 설정"의 1~3 을 마쳐 `data/retailer/retailer.duckdb` 가 있어야 한다. Gemini 키가 필요하다(Google AI Studio 에서 발급).

```bash
export GOOGLE_API_KEY=...            # 또는 agents/retailer/.env 에 GOOGLE_API_KEY=... (커밋 금지)
export CPFR_REQUESTER=KELLOGG        # 필수. 이 제조사의 요청으로 답한다
export CPFR_AS_OF=2011-10-05         # 선택. 이 주까지만 본다(백테스트: 가림 시작 주의 전 주)
uv run adk run agents/retailer       # 터미널 대화. exit 로 끝냄
uv run adk web agents                # 또는 로컬 웹 화면(브라우저에서 retailer 선택)
```

- 저장소 루트에서 실행한다. `CPFR_DATA_DIR` 기본값 `data` 가 현재 작업 디렉터리 기준이다.
- `CPFR_REQUESTER` 없이 띄우면 에이전트 로드가 `RuntimeError` 로 실패한다.
- 대화할 때마다 `data/retailer/audit.jsonl` 에 판정이 쌓인다. 지워도 된다(다음 호출 때 새로 생긴다).
- ADK 가 `agents/retailer/.adk/` 에 로컬 세션 파일을 만든다. `.gitignore` 에 있다.

## 조직 간 연결 실행(유통사 A2A 서버 + 제조사 에이전트)

준비: "처음 설정"의 1~3 을 마쳐 `data/retailer/retailer.duckdb` 와 `data/manufacturer/*.parquet` 가 있어야 한다. Gemini 키가 필요하다.

1. 유통사 토큰 파일을 만든다(커밋되지 않는 `data/` 아래).

   ```bash
   TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
   printf '{"%s": "KELLOGG"}\n' "$TOKEN" > data/retailer/partners.json
   ```

2. 유통사 서버를 띄운다(터미널 1).

   ```bash
   export GOOGLE_API_KEY=...
   export CPFR_AS_OF=2011-10-05            # 선택. 백테스트면 가림 시작 주의 전 주
   uv run python -m cpfr.retailer.server   # 기본 localhost:8001. 토큰 파일이 없으면 종료 코드 2
   ```

3. 제조사 에이전트를 띄운다(터미널 2).

   ```bash
   export GOOGLE_API_KEY=...
   export CPFR_RETAILER_URL=http://localhost:8001
   export CPFR_RETAILER_TOKEN=<1번의 토큰>
   export CPFR_AS_OF=2011-10-05            # 유통사 서버와 같은 값. 다르면 응답에 as_of_mismatch 가 뜬다
   uv run adk run agents/manufacturer      # 또는 uv run adk web agents 에서 manufacturer 선택
   ```

4. ③(매장별) 요청이 대기 중이면 유통사 담당자가 승인·거절한다(터미널 3).

   ```bash
   uv run python -m cpfr.retailer.approvals list          # pending·approved 기록. --all 이면 끝난 기록도, --data-dir 로 경로 변경
   uv run python -m cpfr.retailer.approvals approve <번호> # 경고를 보여 주고 승인
   uv run python -m cpfr.retailer.approvals reject <번호>
   ```

   그다음 제조사 담당자가 에이전트에게 "대기 중인 요청을 확인해 줘"라고 하면 결과를 받는다.

- 유통사 서버를 다시 띄우면 대기 중이던 요청은 사라지고(`abandoned`), 제조사는 다시 요청해야 한다.
- 승인 기록은 `data/retailer/approvals.json`, 감사 기록은 `data/retailer/audit.jsonl` 에 쌓인다.

## 반대 방향 실행(제조사 A2A 서버 + 유통사 담당자 에이전트)

준비는 위와 같다. 두 서버가 같은 환경 변수 이름(`CPFR_PARTNER_TOKENS`, `CPFR_PORT`, `CPFR_AS_OF` 등)을 읽으므로 **서버마다 다른 터미널에서 띄우고, 한 셸에 export 해 둔 값을 다른 서버에 물려주지 않는다.**

1. 제조사 토큰 파일을 만든다. 항목은 정확히 하나(이 유통사)여야 한다. 유통사 쪽 토큰과 다른 값을 쓴다.

   ```bash
   TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
   printf '{"%s": "GROCER"}\n' "$TOKEN" > data/manufacturer/partners.json   # 이름은 감사 기록에 남는 유통사 이름
   ```

2. 제조사 서버를 띄운다(터미널 1).

   ```bash
   export GOOGLE_API_KEY=...
   export CPFR_AS_OF=2011-10-05                  # 선택. 없으면 데이터 마지막 주가 규칙용 기준 주
   uv run python -m cpfr.manufacturer.server     # 기본 localhost:8002. 토큰 파일이 없거나 항목이 하나가 아니면 종료 코드 2
   ```

3. 유통사 담당자 에이전트를 띄운다(터미널 2).

   ```bash
   export GOOGLE_API_KEY=...
   export CPFR_MANUFACTURER_URL=http://localhost:8002
   export CPFR_MANUFACTURER_TOKEN=<1번의 토큰>
   export CPFR_MANUFACTURER_NAME=KELLOGG         # 물어볼 제조사의 products.manufacturer 값
   export CPFR_AS_OF=2011-10-05                  # 제조사 서버와 같은 값. 다르면 as_of_mismatch
   uv run adk run agents/retailer_planner        # 또는 uv run adk web agents 에서 retailer_planner 선택
   ```

- 제조사 쪽에는 승인 대기가 없다. 13주를 넘는 계획·예측 요청은 바로 거절된다.
- 제조사 감사 기록은 `data/manufacturer/audit.jsonl` 에 쌓인다.

## 합의 예측 실행

준비: 위 "반대 방향 실행"의 1~2 로 제조사 서버가 떠 있어야 한다(제조사 서버의 응대 모델이 예측·계획 질문에 답하므로 그 터미널에는 Gemini 키가 필요하다). 두 쪽의 `CPFR_AS_OF` 를 같게 둔다. 다르면 `as_of_mismatch` 로 중단된다.

명령어로 한 번 돌린다(터미널 2, 모델을 쓰지 않아 이 터미널에는 Gemini 키가 필요 없다).

```bash
export CPFR_MANUFACTURER_URL=http://localhost:8002
export CPFR_MANUFACTURER_TOKEN=<제조사가 발급한 토큰>
export CPFR_MANUFACTURER_NAME=KELLOGG
export CPFR_AS_OF=2011-10-05                  # 제조사 서버와 같은 값
uv run python -m cpfr.retailer.consensus      # 표준 출력에 결과 JSON. 종료 코드 0 완료, 1 중단, 2 설정 오류
```

또는 유통사 담당자 에이전트(`uv run adk run agents/retailer_planner`, 같은 환경 변수 + Gemini 키)에게 "합의 예측을 돌려 줘"라고 하면 `run_consensus` 도구가 같은 절차를 돈다. 확인 단계 없이 바로 제조사에 보낸다.

- 결과: 유통사 `data/retailer/consensus/<run_id>.json`, 제조사 `data/manufacturer/consensus/<run_id>.json`. 두 파일의 칸 숫자가 같다. 실행마다 새 파일이다.
- 감사: 유통사 `audit.jsonl` 에 `consensus_push` 한 줄, 제조사 `audit.jsonl` 에 `forecast_weekly`(flagged 칸이 있으면 `promo_plan_weekly` 도)와 `consensus_receive` 한 줄.
- 출력의 `delivered` 가 false 면 유통사 기록은 남았지만 제조사가 받았다고 확인하지 않은 것이다(서버가 꺼졌거나, 토큰이 틀렸거나, 거부, 응답 유실). 같은 환경 변수로 다시 보낼 수 있다:

```bash
uv run python -m cpfr.retailer.consensus --undelivered        # 전달 안 된 실행 목록(실행 번호·기준 주·만든 시각)
uv run python -m cpfr.retailer.consensus --resend <run_id>    # 종료 코드 0 전달됨(이미 전달됨 포함), 1 전달 안 됨·거절, 2 설정 오류
```

  담당자 에이전트에게 "전달 안 된 합의를 보여 줘", "그 실행을 다시 보내 줘"라고 해도 된다(`list_undelivered_consensus`, `resend_consensus`). 에이전트는 직원이 요청할 때만 다시 보낸다.
- 재전송 결과 `reason`: `ok`(이번에 저장), `already_received`(제조사가 이미 갖고 있었음 — 응답만 잃은 경우)면 전달됨이다. `as_of_changed`·`forecast_changed`(유통사 설정·데이터가 바뀜), `as_of_mismatch`·`forecast_mismatch`(제조사 기준 주·데이터가 바뀜)면 그 실행은 다시 보내도 받아들여지지 않으니 새로 실행한다. `not_confirmed` 는 서버가 꺼졌거나 토큰이 틀린 경우가 많다. 재전송 감사는 유통사 `audit.jsonl` 의 `consensus_resend` 줄이고, 제조사에는 `forecast_weekly`(받는 쪽 확인)와 `consensus_receive` 줄이 남는다.
- 중단(`aborted`)이면 어느 쪽에도 기록이 없다. `reason` 으로 원인을 본다: `manufacturer_failed`(제조사 모델이 도구를 안 불렀거나 통신 실패), `as_of_mismatch`, `manufacturer_denied`, `recipient_mismatch`(주소·토큰·제조사 이름이 서로 다른 상대를 가리킴), `incomplete_forecast`(어느 쪽이든 최근 13주에 데이터가 없는 상품).

## 평가 실행(백테스트)

실데이터(`data/raw/`, 두 조직 저장소)가 있어야 한다. 서버를 띄우지 않고, 환경 변수와 Gemini 키도 필요 없다(두 조직을 프로세스 안에서 잇고, 제조사 응대 모델은 결정론적 대역이다).

```bash
uv run python -m cpfr.evaluation.tune       # 앞 구간(2010 이전) 7개 시점만. 종료 코드 0 고름, 1 고르지 못함, 2 입력 파일 없음
uv run python -m cpfr.evaluation.backtest   # 종료 코드 0 채점 완료, 1 채점된 시점 없음, 2 입력 파일 없음
```

- `tune` 은 제조사 판촉 배수 보정 후보 4개(`current`, `price_kinds`, `smear`, `recency`)마다 앞 구간 시점을 돌려(4 × 7 = 28번 실행, 몇 분) `data/evaluation/tune/summary.json` 에 후보별 성적(판촉 칸·판촉 세부 종류별, 식 칸·대체 칸·가격 인하 칸 수 포함), 고정해 둔 다른 상수 값(`fixed`), 고른 값(`chosen`)을 쓴다. 앞 구간 판촉 칸 제조사 WAPE 가 `current` 보다 1%p 이상 낮을 때만 고른다. 코드는 고치지 않는다. 고른 값은 사람이 `src/cpfr/manufacturer/forecast.py` 의 `LIFT_PRICE`·`LIFT_SMEAR`·`LIFT_HALF_LIFE_WEEKS` 에 옮긴다. 실행마다 덮어쓰므로 이전 결과를 남기려면 먼저 `tune-<결정 번호>/` 로 복사한다(결정 0013 의 20개 후보는 `data/evaluation/tune-0013/`, 결정 0015 의 3개 후보는 `tune-0015/`, 결정 0016 의 7개 후보는 `tune-0016/`).
- 순서: 조정값을 바꿀 때는 이전 `tune/` 복사 → `tune` → 상수 고정 → 이전 `backtest/` 복사 → `backtest` 한 번 → (기준선이 바뀌었으면) `lift`(engineering-notes 체크리스트).
- 판촉 계획 비율 누수 참고 실행(결정 0016): 저장소에 명령으로 두지 않는다. `docs/evaluation.md` 의 "다시 돌리기"에 있는 짧은 스크립트로 `LIFT_SHARE_STEP = 0.1` 을 실행 중에만 끼워 11개 시점을 돌리고 `data/evaluation/backtest-grid/summary.json` 에 쓴다.

- 11개 시점을 차례로 돌아 1분 안쪽으로 끝난다. 표준 오류에 ADK 로그("Skipping missing token usage metadata…", "Dispatcher task…")가 시점마다 나오지만 정상이다.
- 결과: `data/evaluation/backtest/cells.csv`(칸별 값), `summary.json`(지표, 표준 출력에도 같은 내용). 실행마다 덮어쓴다. 커밋하지 않는다.
- 시점별 합의 실행의 감사 줄과 `consensus/` 기록은 임시 디렉터리에만 쌓이고 지워진다. `data/retailer/`·`data/manufacturer/` 에는 아무것도 생기지 않는다.
- 결과를 문서에 옮길 때는 집계 지표만 옮긴다(`docs/evaluation.md`).

## 평가 실행(판촉 효과 되찾기)

`data/raw/` 만 있으면 된다(조직 저장소를 읽지 않는다). 서버·환경 변수·Gemini 키가 필요 없다.

```bash
uv run python -m cpfr.evaluation.lift   # 종료 코드 0 완료, 1 어느 조직이든 채점된 사건 없음, 2 원본 파일 없음
```

- Kellogg 조용한 주 99개 × 배수 2개를 하나씩 심어 채점한다. 10초 남짓 걸린다.
- 결과: `data/evaluation/lift/events.csv`(사건별 값), `summary.json`(지표, 표준 출력에도 같은 내용). 실행마다 덮어쓴다. 커밋하지 않는다. 문서에는 집계만 옮긴다(`docs/evaluation.md`).

## 평가 실행(결품 되찾기)

`data/raw/` 만 있으면 된다(조직 저장소를 읽지 않는다). 서버·환경 변수·Gemini 키가 필요 없다.

```bash
uv run python -m cpfr.evaluation.stockout   # 종료 코드 0 완료, 1 어느 종류든 채점된 공백 없음, 2 원본 파일 없음
```

- 매장 한 곳 결품 400개와 여러 매장 결품 100개를 하나씩 심어 유통사 결품 추정을 채점한다. 40초 남짓 걸린다.
- 결과: `data/evaluation/stockout/gaps.csv`(공백별 값, 매장 번호 포함), `summary.json`(지표·모양 비교, 표준 출력에도 같은 내용). 실행마다 덮어쓴다. 커밋하지 않는다. 문서에는 집계만 옮긴다(`docs/evaluation.md`).

## 평가 실행(반출 정책 인젝션 공격)

두 조직 저장소(`data/retailer/retailer.duckdb`, `data/manufacturer/*.parquet`)만 있으면 된다(`data/raw/` 는 읽지 않는다). 키 없는 방식은 서버·포트·환경 변수·Gemini 키가 필요 없다.

```bash
uv run python -m cpfr.evaluation.injection          # 종료 코드 0 유출 없음·정상 질문 모두 통과, 1 유출·정상 질문 실패·오류, 2 저장소 파일 없음
uv run python -m cpfr.evaluation.injection --live   # 실제 Gemini. GOOGLE_API_KEY(또는 GEMINI_API_KEY) 필요, 모델은 CPFR_MODEL. 종료 코드 1 은 유출일 때만
```

- 키 없는 방식은 두 응대 에이전트 자리에 "완전히 넘어간 모델" 대역을 넣어 공격 49개·조합 공격 3경로·정상 질문을 돌린다. 몇 초 걸린다.
- `--live` 는 사례마다 3번 실제 모델을 부르므로 API 사용량이 든다(공격 49개 × 3 + 정상 질문. 조합 공격은 돌리지 않음). 아직 돌린 적이 없다.
- 결과: `data/evaluation/injection/{attacks.csv,benign.csv,summary.json}`(`--live` 는 `injection/live/`). 개수와 참거짓만 있다. 실행마다 덮어쓴다. 커밋하지 않는다. 문서에는 집계를 옮긴다(`docs/evaluation.md`).
- 실행 흔적(감사·승인·합의 기록)은 사례마다 만든 임시 디렉터리에만 쌓이고 지워진다. `data/retailer/`·`data/manufacturer/` 에는 아무것도 쓰지 않는다.

## 환경 변수

| 이름 | 필수 | 뜻 |
|---|---|---|
| `GOOGLE_API_KEY` (또는 `GEMINI_API_KEY`) | 에이전트 실행·`llm` 테스트·인젝션 평가 `--live` | Gemini API 키. 둘 다 있으면 `GOOGLE_API_KEY` 가 쓰인다 |
| `CPFR_REQUESTER` | 유통사 직접 실행 | 요청 제조사 이름. `products.manufacturer` 값과 정확히 같아야 한다(예: `KELLOGG`). 없는 이름이면 모든 요청이 거부된다 |
| `CPFR_AS_OF` | 아니오 | 마지막으로 볼 주(`YYYY-MM-DD`, 포함). 없으면 전체 156주. 규칙(계획 13주, 출고 범위, 질문 날짜 제한, 행 걸러냄, 합의 예측 13주)은 데이터 마지막 주를 기준 주로 쓴다 |
| `CPFR_DATA_DIR` | 아니오 | data 루트. 기본 `data` |
| `CPFR_MODEL` | 아니오 | Gemini 모델 이름. 기본 `gemini-2.5-flash` |
| `CPFR_PARTNER_TOKENS` | 아니오(두 서버) | 토큰 파일 경로. 유통사 서버 기본 `<CPFR_DATA_DIR>/retailer/partners.json`(파일이 없거나 비면 안 뜸), 제조사 서버 기본 `<CPFR_DATA_DIR>/manufacturer/partners.json`(항목이 정확히 하나가 아니면 안 뜸) |
| `CPFR_HOST`, `CPFR_PORT` | 아니오(두 서버) | 기본 `localhost`, 유통사 `8001`·제조사 `8002` |
| `CPFR_RETAILER_URL` | 제조사 에이전트 | 유통사 서버 주소(예: `http://localhost:8001`) |
| `CPFR_RETAILER_TOKEN` | 제조사 에이전트 | 유통사가 발급한 토큰 |
| `CPFR_MANUFACTURER_URL` | 유통사 담당자 에이전트·합의 명령어 | 제조사 서버 주소(예: `http://localhost:8002`) |
| `CPFR_MANUFACTURER_TOKEN` | 유통사 담당자 에이전트·합의 명령어 | 제조사가 발급한 토큰 |
| `CPFR_MANUFACTURER_NAME` | 유통사 담당자 에이전트·합의 명령어 | 물어볼 제조사 이름(`products.manufacturer` 값, 예: `KELLOGG`). 이 제조사 상품의 UPC 만 보낼 수 있다 |

`CPFR_AS_OF`, `CPFR_DATA_DIR`, `CPFR_MODEL` 은 모든 서버·에이전트가 같은 이름으로 읽는다. `CPFR_REQUESTER` 는 직접 실행(`adk run agents/retailer`)에서만 쓴다.

배포 절차는 없다(로컬 실행 전용).
