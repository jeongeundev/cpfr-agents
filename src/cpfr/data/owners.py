"""Split the source file into what each organization would own.

Retailer: full store-level POS for every brand it sells.
Manufacturer: its own products, its promotion plan at account level, and
shipments into the retailer. Derivation rules are documented in docs/business-rules.md.
"""

from pathlib import Path

import duckdb
import pandas as pd

OUR_MANUFACTURER = "KELLOGG"


def _own_upcs(products: pd.DataFrame, manufacturer: str) -> set[int]:
    return set(products.loc[products.manufacturer == manufacturer, "upc"])


def manufacturer_products(products: pd.DataFrame, manufacturer: str) -> pd.DataFrame:
    return products[products.manufacturer == manufacturer].reset_index(drop=True)


def promo_plan(products: pd.DataFrame, transactions: pd.DataFrame, manufacturer: str) -> pd.DataFrame:
    """Share of carrying stores on each mechanic, and mean discount depth on promoted stores."""
    tx = transactions[transactions.upc.isin(_own_upcs(products, manufacturer))].copy()
    tx["on_promo"] = (tx.feature | tx.display | tx.tpr_only).astype(bool)
    tx["discount"] = (1 - tx.price / tx.base_price).where(tx.on_promo)
    plan = (
        tx.groupby(["upc", "week_end_date"])
        .agg(
            feature_share=("feature", "mean"),
            display_share=("display", "mean"),
            tpr_share=("tpr_only", "mean"),
            avg_discount=("discount", "mean"),
        )
        .reset_index()
    )
    promoted = plan[["feature_share", "display_share", "tpr_share"]].sum(axis=1) > 0
    return plan[promoted].reset_index(drop=True)


def shipments(
    products: pd.DataFrame, transactions: pd.DataFrame, manufacturer: str, case_pack: int = 12
) -> pd.DataFrame:
    """Replenish last week's retailer-wide sales, rounded up to full cases."""
    tx = transactions[transactions.upc.isin(_own_upcs(products, manufacturer))]
    sold = tx.groupby(["upc", "week_end_date"]).units.sum().reset_index()
    sold["week_end_date"] = sold.week_end_date + pd.Timedelta(weeks=1)
    sold = sold[sold.week_end_date <= transactions.week_end_date.max()]
    sold["cases"] = -(-sold.units // case_pack)
    sold["units"] = sold.cases * case_pack
    return sold[["upc", "week_end_date", "cases", "units"]].reset_index(drop=True)


def build_retailer(
    stores: pd.DataFrame, products: pd.DataFrame, transactions: pd.DataFrame, db_path: Path
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.unlink(missing_ok=True)
    with duckdb.connect(str(db_path)) as con:
        for name, df in {"stores": stores, "products": products, "pos_weekly": transactions}.items():
            con.register("df", df)
            con.execute(f"create table {name} as select * from df")
            con.unregister("df")


def build_manufacturer(
    products: pd.DataFrame, transactions: pd.DataFrame, out_dir: Path, manufacturer: str
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    manufacturer_products(products, manufacturer).to_parquet(out_dir / "products.parquet")
    promo_plan(products, transactions, manufacturer).to_parquet(out_dir / "promo_plan.parquet")
    shipments(products, transactions, manufacturer).to_parquet(out_dir / "shipments.parquet")
