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
uv run pytest -m llm                         # 실제 Gemini 테스트만. 키가 없으면 모두 skip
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

## 환경 변수

| 이름 | 필수 | 뜻 |
|---|---|---|
| `GOOGLE_API_KEY` (또는 `GEMINI_API_KEY`) | 에이전트 실행·`llm` 테스트 | Gemini API 키. 둘 다 있으면 `GOOGLE_API_KEY` 가 쓰인다 |
| `CPFR_REQUESTER` | 에이전트 실행 | 요청 제조사 이름. `products.manufacturer` 값과 정확히 같아야 한다(예: `KELLOGG`). 없는 이름이면 모든 요청이 거부된다 |
| `CPFR_AS_OF` | 아니오 | 마지막으로 볼 주(`YYYY-MM-DD`, 포함). 없으면 전체 156주 |
| `CPFR_DATA_DIR` | 아니오 | data 루트. 기본 `data` |
| `CPFR_MODEL` | 아니오 | Gemini 모델 이름. 기본 `gemini-2.5-flash` |

배포 절차는 없다(로컬 실행 전용).
