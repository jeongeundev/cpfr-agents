"""Build each organization's store from the raw parquet files."""

import sys
from pathlib import Path

import pandas as pd

from cpfr.data import owners


def build(raw_dir: Path, data_dir: Path) -> None:
    stores = pd.read_parquet(raw_dir / "stores.parquet")
    products = pd.read_parquet(raw_dir / "products.parquet")
    transactions = pd.read_parquet(raw_dir / "transactions.parquet")
    owners.build_retailer(stores, products, transactions, data_dir / "retailer" / "retailer.duckdb")
    owners.build_manufacturer(products, transactions, data_dir / "manufacturer", owners.OUR_MANUFACTURER)


if __name__ == "__main__":
    data = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data")
    build(data / "raw", data)
