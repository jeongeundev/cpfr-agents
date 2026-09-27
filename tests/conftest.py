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
