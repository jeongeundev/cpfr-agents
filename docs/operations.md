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
uv run pytest                     # 전체
uv run pytest -m "not realdata"   # 합성 데이터 테스트만(빠름)
```

## 환경 변수

없다. 배포 절차도 없다(로컬 실행 전용).
