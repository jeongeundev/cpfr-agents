# cpfr-agents

제조사와 유통사가 원본 데이터를 넘기지 않고 수요 예측을 맞추는 CPFR(Collaborative Planning, Forecasting and Replenishment)을, 조직마다 따로 띄운 데이터 에이전트 간 A2A 협업으로 구현한다.

- 각 조직의 에이전트는 자기 데이터 플랫폼만 본다.
- 다른 조직의 요청에는 소유자가 정한 반출 정책(필드, 집계, 경쟁 정보 보호, 승인)을 코드로 강제한 결과만 돌려준다.
- 예측이 크게 어긋나는 상품·주차는 조직끼리 근거(유통사 판매 기준선, 제조사 판촉 계획)를 주고받고, 코드가 정한 규칙으로 합의 예측을 낸다. 판촉이 계획된 주는 그걸 아는 제조사 숫자, 아닌 주는 판매 원본을 가진 유통사 숫자를 택한다.

## 평가 결과

과거 11개 시점에서 합의 절차 전체를 돌려 Kellogg 3개 상품의 13주 예측을 실제 판매와 비교했다(429칸, 모든 칸을 합친 WAPE). 제조사 예측의 판촉 배수를 판촉 종류(전단·진열 / 가격 인하)별로 나눈 새 모델과 이전 모델을 함께 적는다.

| | 유통사 예측 | 제조사 예측 | 합의 | 단순 기준(직전 주 그대로) |
|---|---:|---:|---:|---:|
| 새 모델 | 45.3% | 31.7% | 31.7% | 44.4% |
| 이전 모델 | 45.3% | 33.0% | 33.0% | 44.4% |

합의는 유통사 예측보다 오차가 14%p 작고, 개선은 모두 판촉이 계획된 주에서 나왔다. 다만 판촉 계획이 실제 진행된 판촉에서 만들어져 현실보다 유리한 조건이다. 새 모델의 조정값은 앞쪽 7개 시점에서 고르고 뒤쪽 4개 시점(2011)은 한 번만 채점했는데, 개선은 앞쪽에서만 나왔고 뒤쪽 WAPE 는 27.0% → 28.4% 로 조금 나빠졌다. 방법·집단별 결과·한계는 [docs/evaluation.md](docs/evaluation.md).

판촉 효과를 되찾는지도 쟀다. 판촉이 없던 주 99개에 실제 캠페인 주의 모양을 복사해 1.5배·3배 효과를 하나씩 심고, 두 조직의 기준선으로 추정했다. 중앙값으로 효과를 약 3% 작게 잡았고, 절대 오차 중앙값은 11~12% 였다. 이 오차는 심은 배수와 무관하게 "판촉이 없었다면 팔렸을 양"을 기준선이 얼마나 맞히는가를 보여 준다.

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
