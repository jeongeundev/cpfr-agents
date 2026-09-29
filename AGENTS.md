# cpfr-agents

제조사(Kellogg)와 유통사가 원본 데이터를 넘기지 않고 수요 예측을 맞추는 CPFR 을, 조직별 데이터 에이전트 간 A2A 협업으로 구현한다. AI 엔지니어·데이터 직군 포트폴리오용 1인 저장소다. 로컬 실행 전용이고 Python 3.13 + uv 를 쓴다. 현재는 데이터 층(원본 수집, 조직별 저장소, 평가 데이터), 유통사 에이전트(ADK + Gemini, 결정론적 반출 정책, 토큰 인증 A2A 서버, 사람이 승인하는 ③ 대기·재개), 그리고 A2A 로 유통사에 묻는 제조사 에이전트가 있다. 통신은 제조사 → 유통사 한 방향이고, 제조사 반출 정책은 아직 없다. 데이터는 dunnhumby 공개 파일로 156주, 52만 행 규모다.

## 프로젝트 구조

```
cpfr-agents/
├── CLAUDE.md                      → 개요·핵심 규칙·작업 전 확인·문제 보고
├── AGENTS.md                      → CLAUDE.md 와 같은 내용
├── README.md                      → 포트폴리오 독자용 소개, 데이터 출처, 의존성 라이선스 표
├── docs/
│   ├── architecture.md            → 조직 경계, 데이터 흐름, 유통사 에이전트 요청 처리 흐름, 조직 간 A2A 흐름, 계획된 구성
│   ├── business-rules.md          → 소유 경계, 제조사 데이터 파생 규칙, 평가 두 층, 반출 정책(유통사 정책 값, ③ 승인 예외), 제조사 기준 주
│   ├── security.md                → 보호 자산, 주체별 접근 규칙, 토큰 인증·요청자 격리·승인 경로, 감사 기록, 위협 모델 밖, 키 취급
│   ├── standards.md               → 지켜야 할 규칙 전체(경계, 테스트, 의존성, 관례, 커밋)
│   ├── engineering-notes.md       → 함정(SSL, 경로 인자, 출고 누수, 주입 후 재생성, ADK 인자 검사·지시문 중괄호, ADK A2A 기본값, a2a-sdk protobuf)과 체크리스트
│   ├── operations.md              → 설정·데이터 준비·테스트 명령, 유통사 에이전트 실행, 유통사 서버·제조사 에이전트·승인 명령어 실행, 환경 변수
│   ├── contracts.md               → 조직 저장소 스키마, 유통사 에이전트 도구·감사 기록·승인 기록, A2A 와이어, 제조사 에이전트, 평가 함수, 명령행 계약
│   └── tracking/
│       ├── status.md              → 완료·남은 일·미결정
│       ├── findings.md            → 미해결 문제(이상치, 픽스처 공백, stockouts n_runs=0, 주입 행 식별 가능, 실제 모델 미검증, 제조사 담합, 질문 인자 신호, 실패 작업의 열린 승인 기록, 재시작 시 대기 소실)
│       └── decisions/
│           ├── index.md           → 결정 목록
│           └── 000N-*.md          → 실데이터+반합성 평가, Kellogg·파생 제조사 데이터, 결정론적 반출 정책, ADK·정책 값, A2A 통신·승인
├── src/cpfr/
│   ├── data/
│   │   └── AGENTS.md              → 데이터 모듈 범위·불변식·테스트 방법
│   ├── retailer/
│   │   └── AGENTS.md              → 유통사 에이전트(조회·정책·감사·도구·ADK·승인·A2A 서버) 경계·불변식·테스트
│   └── manufacturer/
│       └── AGENTS.md              → 제조사 에이전트(저장소·도구·ADK, 유통사 질문 문장 틀) 경계·불변식·테스트
├── agents/retailer/agent.py       → ADK 실행 도구(adk run/web)용 진입점, 환경 변수로 유통사 에이전트 생성(요청자 고정)
├── agents/manufacturer/agent.py   → ADK 실행 도구용 진입점, 환경 변수로 제조사 에이전트 생성
└── tests/                         → 합성 픽스처 테스트(+ fakes.py 가짜 모델) + realdata·llm 마커 테스트
```

## 핵심 규칙

- **소유 경계.** 유통사 코드는 `data/retailer/` 만, 제조사 코드는 `data/manufacturer/` 만 읽는다. 상대 조직 데이터는 상대 에이전트가 반출 정책을 통과시켜 준 결과로만 받는다. `data/raw/` 는 조직 코드가 읽지 않는다.
- **반출 정책은 결정론적 코드다.** LLM 판단이나 프롬프트로 정책을 지키게 하지 않는다. 정책을 통과하지 않은 데이터는 외부 요청을 처리하는 LLM 의 컨텍스트에도 들어가지 않는다. LLM 도구는 판정 → 조회 → 감사 기록 → 반환 순서를 지키고, 요청자·기준 주를 인자로 받지 않는다.
- **정답은 평가자만 읽는다.** `cpfr.data.inject` 의 truth 와 백테스트 가림 구간(백테스트 때 가림 첫 주의 다음 주부터의 출고 포함)은 에이전트 코드가 읽지 못한다. 시스템은 정답 없이 동작해야 한다.
- **원본 데이터와 키는 커밋하지 않는다.** dunnhumby 파일은 재배포 불가라 `/data/` 전체가 `.gitignore` 에 있다. 테스트는 `tests/conftest.py` 의 합성 데이터를 쓴다. Gemini 키와 `.env` 도 커밋하지 않는다.

## 작업 전 확인

- 항상: `docs/standards.md`, `docs/engineering-notes.md`, 건드리는 모듈의 `AGENTS.md`.
- 조직 저장소에 테이블·컬럼을 추가하거나 파생 규칙을 바꿀 때: `docs/business-rules.md` 의 소유 경계와 shipments 누수 설명, `docs/engineering-notes.md` 의 체크리스트.
- 에이전트나 조직 간 통신을 만들 때: `docs/security.md` 의 접근 규칙 표와 현재 미구현 목록, `docs/tracking/decisions/0003-deterministic-export-policy.md`, 결정 0005, `src/cpfr/retailer/AGENTS.md`·`src/cpfr/manufacturer/AGENTS.md` 의 경계, `docs/engineering-notes.md` 의 ADK A2A 기본값 항목.
- 유통사 반출 정책이나 요청 도구를 바꿀 때: `docs/business-rules.md` 의 "유통사 반출 정책"(특히 짝 가림과 묶음 기준이 하나뿐인 이유), `docs/engineering-notes.md` 의 유통사 에이전트 체크리스트, 결정 0004.
- 평가·주입 코드를 쓸 때: `docs/business-rules.md` 의 평가 절, `docs/engineering-notes.md` 의 "주입 결과로 조직 저장소를 다시 만들면" 항목.
- 라이브러리 API(에이전트 프레임워크, A2A SDK 등)를 쓸 때: 설치된 버전의 소스나 공식 문서로 먼저 확인한다.

## 문제 보고

즉시 사용자에게 알릴 것:
- 한 조직의 코드나 에이전트가 상대 조직 저장소, `data/raw/`, truth, 가림 구간을 읽을 수 있는 경로를 발견했을 때
- 한 요청자(제조사)가 다른 요청자의 작업·대화·결과를 보거나, 승인 없이 ③ 결과를 받을 수 있는 경로를 발견했을 때
- 반출 정책을 거치지 않은 데이터가 외부 요청 처리 LLM 에 들어가는 경로를 발견했을 때
- 반출 결과끼리 빼거나 조합해 판매 매장 1~4곳 집단이나 경쟁사 한 곳의 값을 되살릴 수 있는 경로를 발견했을 때
- `data/` 아래 파일이나 실데이터 행이 커밋되었거나 커밋될 상황일 때
- 제조사 파생 데이터나 평가 데이터에 미래 판매가 섞이는 누수를 발견했을 때

그 밖의 문제는 `docs/tracking/findings.md` 에 기록한다.
