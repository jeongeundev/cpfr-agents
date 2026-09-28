# 아키텍처

## 구성 요소와 연결

두 조직(유통사, 제조사)이 각자 자기 데이터 저장소를 갖고, 원본을 서로 넘기지 않는다. 현재 구현된 것은 데이터 층(원본 수집 → 조직별 저장소 생성 → 평가용 데이터 생성)까지다. 에이전트, 조직 간 통신, 합의 예측은 아직 없다.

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
| `cpfr.data.inject` | 실데이터에 알려진 효과(프로모션 lift, 결품)를 심고 정답을 따로 돌려줌 | POS DataFrame 입력 |

## 조직 경계

| | 유통사 | 제조사 |
|---|---|---|
| 저장소 | DuckDB 파일 하나 | parquet 파일 세 개 |
| 가진 것 | 전 매장 목록, 전 브랜드 상품, 매장×상품×주 POS 원본 그대로 | 자사(Kellogg) 상품 3개, 체인 단위 프로모션 계획, 유통사로의 출고 |
| 갖지 않는 것 | 제조사의 프로모션 계획, 출고(입고) 기록 | 매장 단위 판매, 경쟁 브랜드 데이터 |

경계를 넘는 것은 오직 상대 조직 에이전트가 반출 정책을 통과시켜 돌려준 결과뿐이다. 한 조직의 코드가 상대 조직 디렉터리의 파일을 직접 여는 연결은 존재하지 않는다. `data/raw/` 는 두 조직 모두의 원천이지만, 조직 코드(향후 에이전트)가 읽는 곳이 아니다. 이 디렉터리를 쓰고 읽는 것은 `fetch`·`build`, 평가 코드, 실데이터 테스트뿐이다.

## 계획된 구성 (미구현)

전체 범위는 다음 흐름을 목표로 한다. 프레임워크, LLM, 저장소 이전 여부 같은 기술 선택은 아직 정하지 않았다.

1. 조직마다 에이전트가 하나씩 뜨고, 자기 저장소만 읽는다.
2. 상대 조직의 요청은 결정론적 반출 정책 코드를 먼저 통과한다. 통과한 결과만 요청을 처리하는 LLM 의 컨텍스트에 들어간다. 승인이 필요한 요청은 소유자의 승인을 기다리는 상태로 멈춘다.
3. 두 에이전트가 각자 예측을 낸 뒤, 차이가 큰 상품·주차에 대해 근거를 주고받아 합의 예측을 만든다. 조직 간 통신은 A2A 로 한다.
4. 평가자는 백테스트 가림 구간과 주입 truth 를 읽어 합의 예측과 추정 결과를 채점한다. 에이전트는 이 둘에 접근하지 못한다.
