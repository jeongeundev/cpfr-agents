# 엔지니어링 노트

## 함정

**다운로드가 SSL 인증서 오류로 실패한다.**
- 증상: `fetch` 가 `CERTIFICATE_VERIFY_FAILED` 로 멈춘다.
- 원인: python.org 배포판 Python 은 시스템 인증서 저장소를 쓰지 않는다.
- 대응: `fetch` 는 `certifi` 번들로 SSL 컨텍스트를 만든다. 새로 외부 HTTPS 호출을 추가할 때도 같은 방식으로 한다. `certifi` 를 의존성에서 빼면 이 오류가 다시 난다.

**`fetch` 와 `build` 의 경로 인자 뜻이 다르다.**
- `python -m cpfr.data.fetch X` 의 X 는 raw 디렉터리 자체다(기본 `data/raw`).
- `python -m cpfr.data.build X` 의 X 는 data 루트다(기본 `data`). `X/raw` 를 읽고 `X/retailer`, `X/manufacturer` 에 쓴다.
- 같은 경로를 두 명령에 넘기면 build 가 `X/raw/` 를 찾지 못해 실패한다.

**매장 키 이름이 테이블마다 다르다.**
- `stores` 는 `store_id`, 거래(`pos_weekly`)는 `store_num` 이다. 원본 파일이 그렇다. 조인할 때 `store_id = store_num` 으로 맞춘다.

**원본 xlsx 의 헤더는 두 번째 행이다.**
- 각 시트의 첫 행이 비어 있어 `header=1` 로 읽는다. 컬럼명은 소문자로 바꾼다. `week_end_date` 는 거래 시트에만 있고 datetime 으로 변환된다.

**가격 결측이 있다.**
- 전체 거래 중 `base_price` 결측 185행, `price` 결측 23행. Kellogg 는 `base_price` 결측 2행이다.
- 할인율(1 − price/base_price)은 이 행에서 NaN 이 되고, `promo_plan.avg_discount` 평균에서는 조용히 빠진다. 가격으로 나누는 새 계산은 결측을 어떻게 다룰지 먼저 정한다.

**`build` 는 유통사 DB 를 지우고 다시 만든다.**
- `retailer.duckdb` 를 먼저 unlink 한다. 파일에 손으로 추가한 테이블이나 다른 프로세스가 열어 둔 연결은 build 후 남지 않는다. build 중 다른 프로세스가 DB 를 열고 있으면 실패할 수 있다.

**백테스트 때 출고로 가림 구간이 샌다.**
- `backtest.split` 은 POS 만 자른다. 제조사 `shipments` 에는 분할 개념이 없다.
- 주 w 출고 = 주 w−1 체인 전체 판매의 12개 단위 올림이므로, 가림 시작 주 c 이후(c+1~)의 출고를 에이전트에게 주면 가림 구간 판매가 거의 그대로 드러난다.
- 백테스트를 돌릴 때는 제조사에게 주 c 까지의 출고만 준다(주 c 출고는 주 c−1 판매로만 계산돼 안전하다). `promo_plan` 은 미래 계획이라는 설정이므로 가림 구간 것도 줄 수 있다.

**주입 결과로 조직 저장소를 다시 만들면 promo_plan 모양이 달라진다.**
- `inject.promo_lift` 는 `feature` 만 1로 바꾸고 `price` 는 정가 그대로 둔다. 이 POS 로 `owners.promo_plan` 을 만들면 주입 행은 전단 비율을 올리지만 할인율 0 인 판촉으로 평균에 들어간다.
- 현재 주입은 POS DataFrame 만 돌려주고 조직 저장소 재생성은 연결돼 있지 않다. 주입 데이터로 두 조직을 모두 평가하려면 두 저장소를 같은 주입 POS 에서 만들어야 한다. 한쪽만 원본에서 만들면 두 조직이 서로 다른 세계를 보게 된다.

**주입된 판촉 행은 눈에 띈다.**
- `promo_lift` 가 만든 행은 전단만 있고 가격은 정가다(`feature=1`, `display=0`, `tpr_only=0`, `price == base_price`). 실제 Kellogg 데이터에서 이 패턴은 전단 단독 1,995행 중 103행뿐이라, 300행을 심으면 이 패턴의 약 74%가 주입 행이 된다.
- 주입 POS 를 에이전트에게 줄 때 에이전트가 이 패턴으로 주입 위치를 찾으면 truth 격리가 무의미해진다. 주입 설계를 바꿀지는 정하지 않았다.

**경로 기본값은 현재 작업 디렉터리 기준이다.**
- `fetch`·`build` 의 기본 경로 `data/raw`, `data` 는 저장소 루트가 아니라 실행 위치 기준이다. 다른 디렉터리에서 실행하면 그곳에 `data/` 가 생긴다. 실데이터 테스트는 파일 위치 기준으로 저장소 루트의 `data/raw/` 를 보므로, 다른 곳에 받으면 테스트가 skip 된다.

**다운로드 링크가 깨질 수 있다.**
- `fetch.URL` 은 dunnhumby 파일 호스팅(CDN)의 직접 링크다. 404 등으로 실패하면 https://www.dunnhumby.com/source-files/ 에서 "Breakfast at the Frat" zip 의 새 링크를 찾아 `URL` 을 바꾼다. 받은 xlsx 는 `fetch.convert(xlsx, raw_dir)` 로 변환만 따로 돌릴 수 있다.

**`realdata` 테스트는 마커가 아니라 파일 존재로 skip 된다.**
- `tests/test_build.py` 는 저장소 루트의 `data/raw/transactions.parquet` 가 없으면 skip 한다. 파일이 있으면 매번 원본 전체(52만 행)로 build 까지 돈다.
- 빠르게 돌리려면 `uv run pytest -m "not realdata"`.

## 추정 기준선의 성질

- "매장·상품별 비판촉 주 판매 중앙값" 기준선으로 주입 lift 를 추정하면 1.5 주입 시 seed 0~2 에서 1.43~1.50, seed 7 에서 1.57 이 나온다. 편향 방향은 확인되지 않았다. 새 추정 방법은 이 기준선과 비교한다.
- 원본의 실제 판촉 주 평균 판매 배수: Kellogg 3.3, Quaker 3.2, General Mills 2.3. 주입 lift 1.5 는 이보다 훨씬 약한 효과를 찾아내는 시험이다.

## 반복 작업 체크리스트

**조직 저장소에 테이블·컬럼을 추가할 때**
1. 소유자가 누구인지, 상대 조직이 갖지 않는 이유를 `docs/business-rules.md` 에 적는다.
2. 미래 판매를 쓰는 파생이면 백테스트 누수 경로를 적고, 백테스트 때 자를 기준을 정한다.
3. `tests/test_owners.py` 의 파일·테이블 기대 집합과 `store_num`·UPC 검사를 갱신한다.
4. 확인: `uv run pytest` 전체 통과, 실데이터가 있으면 `tests/test_build.py` 도 통과.
