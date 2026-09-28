# cpfr-agents

제조사와 유통사가 원본 데이터를 넘기지 않고 수요 예측을 맞추는 CPFR(Collaborative Planning, Forecasting and Replenishment)을, 조직마다 따로 띄운 데이터 에이전트 간 A2A 협업으로 구현한다.

- 각 조직의 에이전트는 자기 데이터 플랫폼만 본다.
- 다른 조직의 요청에는 소유자가 정한 반출 정책(필드, 집계, 경쟁 정보 보호, 승인)을 코드로 강제한 결과만 돌려준다.
- 예측이 크게 어긋나는 상품·주차는 에이전트끼리 근거를 주고받아 합의 예측을 낸다.

## 개발

```bash
uv sync
uv run python -m cpfr.data.fetch   # 원본 데이터 받기 (저장소에 포함하지 않음)
uv run python -m cpfr.data.build
uv run pytest
```

데이터 구성과 파생 규칙은 [docs/business-rules.md](docs/business-rules.md), 실행 절차는 [docs/operations.md](docs/operations.md).

## 데이터 출처

dunnhumby, "Breakfast at the Frat" Source File — https://www.dunnhumby.com/source-files/ (© dunnhumby, 수업·사례 연구용으로 공개).

## 의존성 라이선스

| 패키지 | 라이선스 |
|---|---|
| duckdb | MIT |
| pandas | BSD-3-Clause |
| pyarrow | Apache-2.0 |
| openpyxl | MIT |
| certifi | MPL-2.0 |
| google-adk | Apache-2.0 |
| a2a-sdk | Apache-2.0 |
| pytest (dev) | MIT |
