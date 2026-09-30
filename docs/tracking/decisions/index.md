# 결정 기록

| 번호 | 결정 | 날짜 |
|---|---|---|
| [0001](0001-real-data-with-semi-synthetic-eval.md) | 실데이터(dunnhumby) + 반합성 주입으로 평가한다 | 2026-09-27 |
| [0002](0002-kellogg-and-derived-manufacturer-data.md) | 우리 제조사는 Kellogg, 제조사 데이터는 POS 에서 파생한다 | 2026-09-27 |
| [0003](0003-deterministic-export-policy.md) | 반출 정책은 소유자 측 결정론적 코드로 강제한다 | 2026-09-27 |
| [0004](0004-retailer-agent-adk-and-policy-values.md) | 유통사 에이전트는 ADK + Gemini, 반출 정책은 등급 단일 묶음 + 짝 가림 + 판매량·매출 지배 규칙 | 2026-09-28 |
| [0005](0005-a2a-manufacturer-to-retailer.md) | 조직 간 통신은 A2A 자연어 + 결과 표, 토큰 인증, 사람이 승인하는 ③ 대기·재개, 제조사 질문은 문장 틀 | 2026-09-29 |
| [0006](0006-manufacturer-policy-and-reverse-direction.md) | 제조사 반출 정책은 계획 13주·값 그대로·이 유통사 한 곳, 유통사 → 제조사는 담당자 에이전트가 문장 틀로 묻고 표만 받는다 | 2026-09-29 |
| [0007](0007-deterministic-consensus-forecast.md) | 합의 예측은 코드가 고정 규칙으로 내고(판촉 계획 칸은 제조사, 그 밖 차이 큰 칸은 유통사, 나머지 평균), 유통사가 시작해 결과를 데이터 조각으로 보내며 두 조직이 한 벌씩 보관한다 | 2026-09-29 |
| [0008](0008-rolling-origin-backtest.md) | 백테스트는 11개 시점에서 실제 합의 절차를 돌려(제조사 응대 모델은 대역), 유통사·제조사·합의·단순 기준을 같은 칸의 pooled WAPE·편향으로 채점하고, 유리·불리한 조건은 한계로 공개한다 | 2026-09-30 |
