# CLAUDE.md

제조사(Kellogg)와 유통사가 원본 데이터를 넘기지 않고 수요 예측을 맞추는 CPFR 을, 조직별 데이터 에이전트 간 A2A 협업으로 구현한다. AI 엔지니어·데이터 직군 포트폴리오용 저장소다. 개요는 [README.md](README.md), 데이터는 [docs/DATA.md](docs/DATA.md).

## 명령

```bash
uv sync
uv run python -m cpfr.data.fetch   # 원본 받기 → data/raw/*.parquet
uv run python -m cpfr.data.build   # data/retailer/retailer.duckdb, data/manufacturer/*.parquet
uv run pytest                      # data/raw 가 없으면 realdata 테스트는 skip
```

## 지켜야 할 불변식

- **소유 경계.** 유통사 코드는 `data/retailer/` 만, 제조사 코드는 `data/manufacturer/` 만 읽는다. 상대 조직 데이터는 상대 에이전트를 통해서만 받는다. 경계는 테스트로 강제한다(`tests/test_owners.py`, `tests/test_build.py`).
- **반출 정책은 결정론적 코드다.** LLM 판단이나 프롬프트로 정책을 지키게 하지 않는다. 정책을 통과하지 않은 데이터는 외부 요청을 처리하는 LLM 의 컨텍스트에도 들어가지 않아야 한다.
- **정답(truth)은 평가자만 읽는다.** `cpfr.data.inject` 가 돌려주는 truth 와 백테스트 가림 구간을 에이전트 코드가 읽지 못하게 한다.
- **원본 데이터는 커밋하지 않는다.** dunnhumby 파일은 재배포 불가라 `/data/` 전체가 `.gitignore` 에 있다. 테스트 픽스처는 `tests/conftest.py` 의 합성 데이터를 쓴다.
- 시스템은 정답 없이 동작해야 한다. 평가는 백테스트(실데이터) + 반합성 주입(관측 불가능한 효과) 두 층이다.

## 작업 방식

- task 하나씩 설계 → 합의 → 구현 → 결과를 보고 다음 task 설계. 뒤 task 를 미리 확정하지 않는다.
- 설계 논의 중에는 파일을 고치지 않는다. 사용자가 확정하거나 반영을 요청할 때 수정한다.
- 라이브러리 API(ADK, a2a-sdk 등)는 기억에 의존하지 말고 설치된 버전의 소스나 문서로 확인한다.
- 새 의존성을 추가하면 README 의 라이선스 표도 갱신한다.

## 관례

- Python 3.13, `src/cpfr/` 패키지, 테스트는 `tests/`. 실데이터가 필요한 테스트는 `@pytest.mark.realdata`.
- 코드 주석·docstring 은 영어, 문서(`docs/`, README)와 커밋 메시지는 한국어. 커밋은 `feat(data): ...` 형식.
- 데이터 파생 규칙이나 한계를 새로 정하면 `docs/DATA.md` 에 기록한다.
