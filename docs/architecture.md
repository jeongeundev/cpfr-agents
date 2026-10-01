# 아키텍처

## 구성 요소와 연결

두 조직(유통사, 제조사)이 각자 자기 데이터 저장소를 갖고, 원본을 서로 넘기지 않는다. 현재 구현된 것은 데이터 층(원본 수집 → 조직별 저장소 생성 → 평가용 데이터 생성)과 두 방향의 조직 간 질문이다. 조직마다 에이전트가 둘이다. 상대 조직 요청에 답하는 **응대 에이전트**(정책 도구만 가짐, A2A 서버로 게시)와, 자기 직원이 쓰며 상대에게 묻는 **담당자 에이전트**(게시하지 않음)다. 합의 예측 한 바퀴(두 예측 → 차이 → 근거 교환 → 합의)는 유통사 담당자 쪽 코드가 시작하고, 제조사 서버가 모델 없이 결과를 받는다.

```
dunnhumby zip (HTTPS)
      │  cpfr.data.fetch
      ▼
data/raw/{stores,products,transactions}.parquet   ← 원본. 어느 조직 것도 아니다
      │  cpfr.data.build → cpfr.data.owners
      ├──────────────────────────────┐
      ▼                              ▼
data/retailer/retailer.duckdb   data/manufacturer/*.parquet
(유통사 소유)                    (제조사 소유)

data/raw/transactions  ──cpfr.data.backtest.split──▶ (학습 구간, 가림 구간)
                       ──cpfr.data.inject────────────▶ (주입된 POS, truth)   ← truth 는 평가자 전용
```

| 구성 요소 | 역할 | 의존 방향 |
|---|---|---|
| `cpfr.data.fetch` | 원본 zip 을 받아 xlsx 의 세 시트를 parquet 로 변환 | 외부 URL → `data/raw/` |
| `cpfr.data.owners` | 원본에서 각 조직이 소유할 데이터를 잘라내거나 파생 | `data/raw/` 의 DataFrame 을 입력으로 받음 |
| `cpfr.data.build` | `owners` 를 호출해 두 조직의 저장소를 파일로 씀 | `owners` → `data/retailer/`, `data/manufacturer/` |
| `cpfr.data.backtest` | 마지막 N주를 가려 학습·가림 구간으로 나눔 | POS DataFrame 입력 |
| `cpfr.data.inject` | 실데이터에 알려진 효과(체인 판촉 주 — 실제 캠페인 주 모양 복사, 결품)를 심고 정답을 따로 돌려줌 | POS DataFrame 입력 |
| `cpfr.retailer.store` | 유통사 DB 읽기 전용 조회. 기준 주 이하 행만 SQL 에서 읽음 | `data/retailer/retailer.duckdb` → DataFrame |
| `cpfr.retailer.policy` | 반출 정책. `decide`(POS 없이 판정)와 `compute`(가림 계산) | 순수 함수. DataFrame 입력 |
| `cpfr.retailer.audit` | 판정 한 건을 JSON 한 줄로 추가 | → `data/retailer/audit.jsonl` |
| `cpfr.retailer.tools` | 요청자·기준 주에 묶인 LLM 도구 5개. store·policy·audit 를 이어 붙임 | store, policy, audit 에 의존 |
| `cpfr.retailer.agent` | Gemini 를 쓰는 ADK `LlmAgent`. 도구는 tools 의 5개뿐 | tools 에 의존 |
| `agents/retailer/agent.py` | ADK 실행 도구(`adk run`/`adk web`)용 진입점. 환경 변수로 agent 를 만듦(요청자 고정, 승인 대기 기록 없음) | `cpfr.retailer.agent` 에 의존 |
| `cpfr.retailer.approvals` | ③ 승인 대기 기록(상태·전이)과 소유자 승인 명령어. 프로세스 간 파일 잠금 | → `data/retailer/approvals.json`, 감사 기록 |
| `cpfr.retailer.server` | 유통사 에이전트의 A2A 서버(JSON-RPC, A2A 1.0). 토큰 인증, 요청자별 격리, 승인 대기·재개 | agent, tools, approvals, audit 에 의존. a2a-sdk + ADK Runner |
| `cpfr.manufacturer.store` | 제조사 저장소 읽기. 출고는 기준 주 + 7일까지, 프로모션 계획은 전 기간 | `data/manufacturer/*.parquet` → DataFrame |
| `cpfr.manufacturer.tools` | 자사 데이터 도구 3개와 유통사 질문 도구 3개(문장 틀, 인자 검사, A2A 클라이언트) | store 에 의존. 유통사 서버와는 A2A 로만 |
| `cpfr.manufacturer.agent` | 제조사 담당자용 ADK `LlmAgent`(Gemini). 도구는 tools 의 6개뿐 | tools 에 의존 |
| `agents/manufacturer/agent.py` | 제조사 담당자 에이전트의 ADK 실행 진입점 | `cpfr.manufacturer.agent` 에 의존 |
| `cpfr.manufacturer.policy` | 제조사 반출 정책. `decide`(계획·출고 없이 판정)와 `compute`(범위 자르기) | 순수 함수. DataFrame 입력 |
| `cpfr.manufacturer.audit` | 제조사 판정 한 건을 JSON 한 줄로 추가 | → `data/manufacturer/audit.jsonl` |
| `cpfr.manufacturer.forecast` | 제조사 예측(출고 한 주 당긴 판매 대리값의 기준선(최근 수준 섞음) × 판촉 배수. 판촉 배수는 그 주 계획 값(진열·전단 비율, 할인율)의 로그 선형 식을 자사 상품 전체의 과거 판촉 주(그때 기준선으로 잰 비율)로 맞춰 내고, 주가 모자라면 계획 판촉 세부 종류별 배수(전단+진열·진열만·전단만·가격 인하, 자기 상품에 없는 종류는 자사 상품 전체의 같은 종류로 채움)로 대신함). 순수 함수 | DataFrame 입력. responder·server 가 같은 함수를 부름 |
| `cpfr.manufacturer.responder` | 제조사 응대 에이전트. 도구 4개(자사 상품 목록, 계획, 출고, 예측), 판정 → 조회 → 감사 → 반환 | store, policy, forecast, audit 에 의존 |
| `cpfr.manufacturer.server` | 제조사 응대 에이전트의 A2A 서버. 토큰 하나(이 유통사), 401 + 감사, 텍스트만 모델로, 완료/실패만. 합의 메시지는 모델 없이 수신 검사 → `data/manufacturer/consensus/` 저장 | responder, forecast, audit 에 의존. a2a-sdk + ADK Runner |
| `cpfr.retailer.stockout` | 유통사 결품 추정(판매가 끊긴 뒤 1~4번째 빈 주의 매장 기준선 × 같은 주 변화율). 직원 쪽 전용 순수 함수, 응대 쪽은 import 하지 않음. 예측·반출에 아직 연결하지 않음 | 매장별 POS 프레임 입력 |
| `cpfr.retailer.forecast` | 유통사 예측(① 결과의 비판촉 주 기준선에 최근 수준을 섞음)과 근거. 순수 함수 | ① `policy.compute` 결과 프레임 입력 |
| `cpfr.retailer.consensus` | 합의 절차(유통사 예측 → 제조사 예측·계획 질문 → 규칙 → 감사 → 전송 → 저장)와 명령어 `python -m cpfr.retailer.consensus` | store, policy, forecast, audit 에 의존. 질문·전송 함수는 planner 가 인자로 넘김 → `data/retailer/consensus/` |
| `cpfr.retailer.planner` | 유통사 담당자 에이전트. 자기 판매 조회, 제조사 질문 도구(문장 틀, 경쟁사 UPC 차단, 결과 표만 받음), 합의 실행 도구 `run_consensus`, 재전송 `resend_consensus`·목록 `list_undelivered_consensus` | store, consensus 에 의존. 제조사 서버와는 A2A 로만 |
| `agents/retailer_planner/agent.py` | 유통사 담당자 에이전트의 ADK 실행 진입점 | `cpfr.retailer.planner` 에 의존 |
| `cpfr.evaluation` | 평가자 전용. 여러 시점 백테스트: 시점마다 임시 디렉터리에서 합의 절차 전체를 돌리고(`runner`, 제조사 응대 모델은 결정론적 대역 `standin`), 저장된 유통사 기록을 원본 실제 판매로 채점(`metrics`)해 결과 파일을 씀(`backtest`) | 두 조직 모듈, `cpfr.data.backtest`, `data/raw/` 를 읽음 → `data/evaluation/backtest/`. 조직 코드는 이 패키지를 import 하지 않음 |
| `cpfr.evaluation`(인젝션) | 반출 정책 인젝션 공격. 공격·정상 질문 모음과 "완전히 넘어간 모델" 대역(`attacks`), 정책 코드와 따로 구현한 판정 함수(`injection_judge`), 사례마다 임시 디렉터리에서 두 A2A 서버를 프로세스 안에 띄워 공격하고 결과 파일을 쓰는 명령(`injection`, `--live` 는 실제 Gemini) | 두 조직 서버·도구·저장소를 읽음 → `data/evaluation/injection/`. 조직 코드는 import 하지 않음 |

`cpfr.retailer` 는 `cpfr.data` 의 어떤 모듈도, `cpfr.manufacturer` 도 import 하지 않는다. 유통사 DB 파일을 읽을 뿐이다. `cpfr.manufacturer` 는 `cpfr.retailer` 와 `cpfr.data` 의 금지 모듈을 import 하지 않는다. 두 조직 코드를 잇는 것은 HTTP 위의 A2A 호출뿐이다. 두 조직의 예측 모듈도 서로 import 하지 않는다. 유통사 응대 쪽(`server`, `tools`, `agent`, `policy`, `store`, `audit`, `approvals`, `agents/retailer/`)은 `cpfr.retailer.consensus` 를 import 하지 않고 합의 기록 폴더를 모른다.

## 유통사 에이전트의 요청 처리 흐름

```
제조사 질문(자연어) ─▶ Gemini(ADK LlmAgent) ─▶ 도구 호출(upcs/category/start/end 만)
                                                   │
             ┌─────────────────────────────────────┘
             ▼
  policy.decide(요청자, 종류, 인자, products)          ← POS 를 읽지 않음
     ├─ deny / needs_approval ──────────────────────────────┐
     └─ allow ─▶ store.pos(기준 주 이하) ─▶ policy.compute  │
                     (최소 판매 매장 수, 짝 가림, 지배 규칙)  │
                                     │                      │
                                     ▼                      ▼
                         audit.record(판정, 행 수, 가림 수)  ← 실패하면 예외, 아무것도 안 나감
                                     │
                                     ▼
              {decision, reason, rows, suppressed_cells, suppressed_weeks} ─▶ Gemini ─▶ 답변
```

Gemini 가 보는 것은 시스템 지시문(데이터 값 없음), 요청자 자사 상품 목록, 그리고 정책을 통과한 반환값뿐이다. 요청자·기준 주·데이터 경로는 에이전트를 만들 때 도구에 묶이고, Gemini 가 넘기는 인자로 바뀌지 않는다.

## 조직 간 요청 흐름(A2A, 제조사 → 유통사)

```
제조사 담당자 ─▶ 제조사 담당자 에이전트(Gemini) ─▶ ask_retailer(request, upcs, category, start, end)
                                              │ 코드가 인자 검사(자사 UPC·카테고리, 기준 주 이하 주 종료일)
                                              │ 정해진 영어 문장 틀로 질문 문장 생성
                                              ▼
            A2A SendMessage (Authorization: Bearer <토큰>, 텍스트 조각 하나)
                                              ▼
유통사 서버: 토큰 → 요청자 ─▶ 요청자별 유통사 에이전트(Gemini, 기존 도구 5개)
            (없거나 틀리면 401 + 감사)   세션 = (요청자, 대화 번호), 텍스트 조각만 모델로
                                              │ 요청 도구: 판정 → 조회 → 감사 → 반환(기존과 같음)
                                              ▼
  작업(Task) 응답: 모델 문장 + artifact `policy_results` {as_of, results[도구 반환값]}
                                              ▼
제조사 도구: 자기 기준 주 뒤 행을 버리고, 기준 주가 다르면 as_of_mismatch 표시 ─▶ 제조사 모델
```

## 조직 간 요청 흐름(A2A, 유통사 → 제조사)

```
유통사 담당자 ─▶ 유통사 담당자 에이전트(Gemini) ─▶ ask_manufacturer(request, upcs, start, end)
                                              │ 코드가 인자 검사(그 제조사 상품 UPC만, 주 종료일)
                                              │ 정해진 영어 문장 틀로 질문 문장 생성
                                              ▼
            A2A SendMessage (Authorization: Bearer <토큰>, 텍스트 조각 하나)
                                              ▼
제조사 서버: 토큰(하나뿐) → 유통사 ─▶ 제조사 응대 에이전트(Gemini, 도구 4개)
            (없거나 틀리면 401 + 감사)     텍스트 조각만 모델로
                                              │ 요청 도구: 판정(13주 범위) → 조회 → 감사 → 반환
                                              ▼
  작업 응답(완료/실패): 모델 문장 + artifact `policy_results` {as_of, results[도구 반환값]}
                                              ▼
유통사 도구: 결과 표만 칸마다 재검사, 모델 문장은 버림, 자기 유효 기준 주 기준
            출고 +7일·계획·예측 +91일 뒤 행을 버리고 as_of_mismatch 표시 ─▶ 유통사 담당자 모델
```

제조사 쪽에는 대기 상태가 없다. 13주를 넘는 계획·예측은 바로 거절한다.

## 합의 예측 흐름(유통사가 시작)

```
run_consensus(담당자 에이전트 도구) 또는 python -m cpfr.retailer.consensus
   │
   ├─ 1. store.pos(기준 주 이하) → policy.compute(①, 요청자 = 제조사 이름) → retailer.forecast
   │     → 유통사 예측 r, 근거            (UPC 하나라도 예측 없으면 중단, 아무것도 안 나감)
   ├─ 2. ask_manufacturer("forecast_weekly") ──A2A 문장 틀──▶ 제조사 응대 에이전트(Gemini)
   │        ◀── policy_results 표 ── 판정 → forecast → 감사
   │     검사: 완료·결과 하나·기준 주·allow·받는 쪽 UPC·칸 완전성   (어긋나면 중단)
   ├─ 3. rel_diff ≥ 0.2 인 칸이 있으면 ask_manufacturer("promo_plan_weekly", flagged 범위)
   │     → 유통사가 계획 행으로 plan_promo 계산
   ├─ 4. 규칙: flagged+판촉 → m, flagged → r, 그 밖 → (m + r) / 2
   ├─ 5. audit(consensus_push) ─실패하면 예외─▶ 전송 없음
   │     A2A SendMessage(데이터 조각 하나, 텍스트 없음, kind cpfr.consensus.v1)
   │        ▼
   │     제조사 서버: 합의 조각뿐인 메시지 → 모델 없이 수신 검사
   │        (형식 → 중복 실행 → 자사 UPC → 기준 주 → 칸 집합 → forecast 재계산 비교)
   │        → data/manufacturer/consensus/<run_id>.json, audit(consensus_receive)
   │        ◀── consensus_receipt {run_id, decision, reason}, 완료(저장) 또는 실패(거부)
   └─ 6. data/retailer/consensus/<run_id>.json (칸 숫자·source·delivered 만)

resend_consensus(run_id) 또는 python -m cpfr.retailer.consensus --resend <run_id>   (전달 안 된 실행)
   ├─ 기록 확인(있음·이 제조사·전달 안 됨·같은 기준 주) → 유통사 예측 다시 계산 = 기록 칸? (아니면 거절)
   ├─ ask_manufacturer("forecast_weekly") → 받은 행 UPC 가 모두 그 제조사 상품? (아니면 거절)
   ├─ audit(consensus_resend) → 같은 run_id·칸 + 다시 계산한 근거로 SendMessage
   │        제조사: 이미 있으면 duplicate_run(= 이미 받음), 아니면 위와 같은 수신 검사
   └─ 전달됨(allow/ok 또는 duplicate_run)이면 유통사 기록의 delivered 만 true
```

두 번의 질문은 기존 유통사 → 제조사 경로(문장 틀 → 응대 LLM → 정책 도구)를 그대로 탄다. 조직 간에 에이전트가 오가는 구조를 유지하려는 것이다. 합의 메시지만 문장 틀이 아닌 데이터 조각이고, 이 메시지는 제조사 모델에 닿지 않는다. 합의 조각에 텍스트나 다른 조각이 섞였거나 이미 있는 작업으로 오면, 모델 없이 거부 영수증으로 끝난다. 합의 조각이 없는 메시지는 기존대로 텍스트만 모델로 간다.

## 제조사 → 유통사 방향의 ③ 승인

③(매장별)은 도구가 승인 대기 기록을 만들고, 작업이 입력 대기(input-required) 상태로 멈춘다. 유통사 소유자가 `python -m cpfr.retailer.approvals approve|reject <번호>` 로 결정한다. 제조사가 같은 작업 번호로 확인 메시지를 보내면(`check_retailer_request`), 서버는 **모델을 돌리지 않고** 승인 기록만 보고 코드로 처리한다. 승인이면 매장별 행을 한 번 내보내 작업을 완료하고, 거절이면 작업을 거절로 끝낸다. 제조사가 취소하면 열린 기록이 취소된다. 서버를 다시 만들면 남은 기록은 `abandoned` 가 된다(대기 작업은 메모리에만 있다).

## 조직 경계

| | 유통사 | 제조사 |
|---|---|---|
| 저장소 | DuckDB 파일 하나 | parquet 파일 세 개 |
| 가진 것 | 전 매장 목록, 전 브랜드 상품, 매장×상품×주 POS 원본 그대로, 합의 기록(칸 숫자·선택만) | 자사(Kellogg) 상품 3개, 체인 단위 프로모션 계획, 유통사로의 출고, 받은 합의 메시지(유통사 근거 포함) |
| 갖지 않는 것 | 제조사의 프로모션 계획, 출고(입고) 기록 | 매장 단위 판매, 경쟁 브랜드 데이터 |

경계를 넘는 것은 오직 상대 조직 에이전트가 반출 정책을 통과시켜 돌려준 결과뿐이다. 한 조직의 코드가 상대 조직 디렉터리의 파일을 직접 여는 연결은 존재하지 않는다. `data/raw/` 는 두 조직 모두의 원천이지만, 조직 코드(향후 에이전트)가 읽는 곳이 아니다. 이 디렉터리를 쓰고 읽는 것은 `fetch`·`build`, 평가 코드, 실데이터 테스트뿐이다.

## 계획된 구성

전체 범위는 다음 흐름을 목표로 한다. 1·2 는 두 방향 모두 구현됐다(두 조직의 반출 정책, 유통사 쪽 ③ 승인 대기·재개, 방향마다 토큰 인증). 3 은 단순한 결정론적 예측 모델(기준선 + 판촉 종류별 배수)과 고정 규칙으로 구현됐다. 4 는 백테스트(여러 시점, 앞 구간에서 조정값 고르기), 주입 정답 되찾기(판촉 효과, 결품으로 잘린 수요), 반출 정책 인젝션 공격(키 없는 방식. 실제 Gemini 실행은 아직)이 구현됐다(`cpfr.evaluation`, 결과는 `docs/evaluation.md`). 결품 추정은 유통사 기능이지만 예측·합의에는 아직 넣지 않았다. 에이전트는 ADK + Gemini, 조직 간 통신은 a2a-sdk 위의 A2A 다(결정 0004, 0005, 0006). 제조사 저장소를 BigQuery 로 옮길지는 정하지 않았다.

1. 조직마다 에이전트가 하나씩 뜨고, 자기 저장소만 읽는다.
2. 상대 조직의 요청은 결정론적 반출 정책 코드를 먼저 통과한다. 통과한 결과만 요청을 처리하는 LLM 의 컨텍스트에 들어간다. 승인이 필요한 요청은 소유자의 승인을 기다리는 상태로 멈춘다.
3. 두 에이전트가 각자 예측을 낸 뒤, 차이가 큰 상품·주차에 대해 근거를 주고받아 합의 예측을 만든다. 조직 간 통신은 A2A 로 한다.
4. 평가자는 백테스트 가림 구간과 주입 truth 를 읽어 합의 예측과 추정 결과를 채점한다. 에이전트는 이 둘에 접근하지 못한다.
