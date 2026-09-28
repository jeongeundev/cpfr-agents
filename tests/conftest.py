import numpy as np
import pandas as pd
import pytest

WEEKS = pd.date_range("2009-01-14", periods=30, freq="7D")


@pytest.fixture
def products() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "upc": [1, 2, 3],
            "description": ["KELL A", "KELL B", "GM C"],
            "manufacturer": ["KELLOGG", "KELLOGG", "GENERAL MI"],
            "category": ["COLD CEREAL"] * 3,
            "sub_category": ["KIDS CEREAL"] * 3,
            "product_size": ["12 OZ"] * 3,
        }
    )


@pytest.fixture
def stores() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "store_id": [10, 20, 30, 40],
            "store_name": ["A", "B", "C", "D"],
            "address_state_prov_code": ["OH", "OH", "TX", "TX"],
            "seg_value_name": ["VALUE", "MAINSTREAM", "UPSCALE", "MAINSTREAM"],
        }
    )


@pytest.fixture
def transactions(products, stores) -> pd.DataFrame:
    """Store x upc x week POS with a true promo lift of 2x and poisson noise."""
    rng = np.random.default_rng(0)
    rows = []
    for week in WEEKS:
        for store in stores.store_id:
            for upc in products.upc:
                promo = rng.random() < 0.2
                base_price = 3.0
                price = 2.4 if promo else base_price
                units = int(rng.poisson(20 * (2 if promo else 1)))
                rows.append(
                    {
                        "week_end_date": week,
                        "store_num": store,
                        "upc": upc,
                        "units": units,
                        "visits": units,
                        "hhs": units,
                        "spend": round(units * price, 2),
                        "price": price,
                        "base_price": base_price,
                        "feature": int(promo),
                        "display": 0,
                        "tpr_only": 0,
                    }
                )
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Retailer agent fixtures (store query layer, export policy, tools).
# ---------------------------------------------------------------------------

RETAILER_WEEKS = pd.date_range("2011-01-05", periods=6, freq="7D")

# Per-UPC base units per store-week and shelf price.
_RETAILER_BASE = {
    1001: (12, 3.0),  # KELLOGG, cold cereal
    1002: (9, 3.5),  # KELLOGG, cold cereal
    2001: (10, 3.2),  # GENERAL MI, cold cereal
    3001: (8, 3.1),  # POST, cold cereal
    4001: (6, 2.0),  # PRIVATE LABEL, cold cereal
    5001: (15, 1.5),  # FRITO LAY, bag snacks
}


@pytest.fixture
def retailer_stores() -> pd.DataFrame:
    """Three segments: VALUE 101-106 (6 stores), MAINSTREAM 201-208 (8), UPSCALE 301-303 (3)."""
    ids = [*range(101, 107), *range(201, 209), *range(301, 304)]
    seg = {1: "VALUE", 2: "MAINSTREAM", 3: "UPSCALE"}
    return pd.DataFrame(
        {
            "store_id": ids,
            "store_name": [f"S{i}" for i in ids],
            "address_state_prov_code": ["OH" if i < 200 else "TX" for i in ids],
            "seg_value_name": [seg[i // 100] for i in ids],
        }
    )


@pytest.fixture
def retailer_products() -> pd.DataFrame:
    """Cold cereal: KELLOGG 1001/1002, GENERAL MI 2001, POST 3001, PRIVATE LABEL 4001.
    Bag snacks: FRITO LAY 5001."""
    return pd.DataFrame(
        {
            "upc": [1001, 1002, 2001, 3001, 4001, 5001],
            "description": ["KELL FLAKES", "KELL LOOPS", "GM OS", "POST BRAN", "PL FLAKES", "FL CHIPS"],
            "manufacturer": ["KELLOGG", "KELLOGG", "GENERAL MI", "POST", "PRIVATE LABEL", "FRITO LAY"],
            "category": ["COLD CEREAL"] * 5 + ["BAG SNACKS"],
            "sub_category": ["ADULT CEREAL", "KIDS CEREAL", "ALL FAMILY CEREAL", "ADULT CEREAL", "ADULT CEREAL", "CHIPS"],
            "product_size": ["12 OZ", "10 OZ", "12 OZ", "15 OZ", "12 OZ", "10 OZ"],
        }
    )


@pytest.fixture
def retailer_pos(retailer_stores, retailer_products) -> pd.DataFrame:
    """Deterministic store x upc x week POS over RETAILER_WEEKS (6 weeks, 2011-01-05 .. 2011-02-09).

    units = base units of the UPC + store_id % 3; spend = units * price; visits = hhs = units.
    Every store sells every UPC every week, except:
    - gap: UPC 1001, week 2 (2011-01-19), stores 101 and 102 missing -> VALUE has 4 selling
      stores (< 5); MAINSTREAM keeps 8, UPSCALE 3.
    - gap: UPC 1002, week 1 (2011-01-12), all UPSCALE stores missing -> no UPSCALE cell.
    - gap: UPC 2001, week 0 (2011-01-05), store 205 missing.
    UPSCALE (3 stores) is always < 5 selling stores; VALUE (6) and MAINSTREAM (8) are >= 5
    except the first gap above.
    Promotion: UPC 1001 week 1 on feature at price 2.4 (base 3.0) in every store.
    Null price: UPC 1002, store 201, week 3 has price and base_price NaN (spend stays units * 3.5).
    Competitor dominance in COLD CEREAL (requester KELLOGG excluded):
    - week 4: GENERAL MI units x4 -> GENERAL MI > 0.6 of competitor units and spend.
    - week 5: GENERAL MI price 10.0 -> > 0.6 of competitor spend only (units share ~0.42).
    - other weeks: no competitor above 0.6.
    """
    gaps = {
        (1001, 2, 101), (1001, 2, 102),
        (1002, 1, 301), (1002, 1, 302), (1002, 1, 303),
        (2001, 0, 205),
    }
    rows = []
    for w, week in enumerate(RETAILER_WEEKS):
        for store in retailer_stores.store_id:
            for upc in retailer_products.upc:
                if (upc, w, store) in gaps:
                    continue
                base_units, base_price = _RETAILER_BASE[upc]
                units = base_units + store % 3
                price = base_price
                feature = 0
                if upc == 1001 and w == 1:
                    price, feature = 2.4, 1
                if upc == 2001 and w == 4:
                    units *= 4
                if upc == 2001 and w == 5:
                    price = base_price = 10.0
                spend = round(units * price, 2)
                if upc == 1002 and store == 201 and w == 3:
                    price = base_price = np.nan
                rows.append(
                    {
                        "week_end_date": week,
                        "store_num": store,
                        "upc": upc,
                        "units": units,
                        "visits": units,
                        "hhs": units,
                        "spend": spend,
                        "price": price,
                        "base_price": base_price,
                        "feature": feature,
                        "display": 0,
                        "tpr_only": 0,
                    }
                )
    return pd.DataFrame(rows)


@pytest.fixture
def retailer_data_dir(tmp_path, retailer_stores, retailer_products, retailer_pos):
    """A data_dir holding only retailer/retailer.duckdb built from the retailer fixtures."""
    from cpfr.data import owners

    owners.build_retailer(
        retailer_stores, retailer_products, retailer_pos, tmp_path / "retailer" / "retailer.duckdb"
    )
    return tmp_path
