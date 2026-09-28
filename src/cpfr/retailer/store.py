"""Read-only query layer over the retailer's own store, bounded by an optional as-of week.

Only `<data_dir>/retailer/retailer.duckdb` is opened, always read-only. When `as_of` is set,
the bound is a SQL predicate, so rows after the as-of week are never read into the process.
Frames returned here stay in-process for policy code; they are never handed to an LLM.
"""

import datetime as dt
from collections.abc import Sequence
from pathlib import Path

import duckdb
import pandas as pd

POS_COLUMNS = (
    "store_num",
    "upc",
    "week_end_date",
    "units",
    "spend",
    "price",
    "base_price",
    "feature",
    "display",
    "tpr_only",
    "segment",
    "manufacturer",
    "category",
)

_POS_SQL = """
select p.store_num, p.upc, p.week_end_date, p.units, p.spend, p.price, p.base_price,
       p.feature, p.display, p.tpr_only,
       s.seg_value_name as segment, pr.manufacturer, pr.category
from pos_weekly p
left join products pr on pr.upc = p.upc
left join stores s on s.store_id = p.store_num
"""

Day = dt.date | str


def _to_date(value: Day | None) -> dt.date | None:
    """Accept a date or a YYYY-MM-DD string."""
    if value is None or isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(value)


def db_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "retailer" / "retailer.duckdb"


def connect_readonly(data_dir: Path | str) -> duckdb.DuckDBPyConnection:
    """Open the retailer DB read-only. Fails (without creating a file) if it does not exist."""
    return duckdb.connect(str(db_path(data_dir)), read_only=True)


class RetailerStore:
    """Queries on the retailer DB that never see rows after `as_of` (inclusive; None = all weeks)."""

    def __init__(self, data_dir: Path | str, as_of: Day | None = None):
        self.data_dir = Path(data_dir)
        self.as_of = _to_date(as_of)

    def products(self) -> pd.DataFrame:
        """The whole products table."""
        with connect_readonly(self.data_dir) as con:
            return con.execute("select * from products").df()

    def pos(
        self,
        *,
        upcs: Sequence[int] | None = None,
        category: str | None = None,
        start: Day | None = None,
        end: Day | None = None,
    ) -> pd.DataFrame:
        """Store-level POS rows for either a UPC list or a whole category, start/end inclusive.

        Exactly one of `upcs` and `category` must be given. Columns are exactly POS_COLUMNS.
        """
        if (upcs is None) == (category is None):
            raise ValueError("give exactly one of upcs or category")
        where, params = [], []
        if upcs is not None:
            where.append("list_contains(?::BIGINT[], p.upc)")
            params.append([int(u) for u in upcs])
        else:
            where.append("pr.category = ?")
            params.append(category)
        for op, value in ((">=", _to_date(start)), ("<=", _to_date(end)), ("<=", self.as_of)):
            if value is not None:
                where.append(f"p.week_end_date {op} ?")
                params.append(value)
        sql = f"{_POS_SQL} where {' and '.join(where)} order by p.upc, p.week_end_date, p.store_num"
        with connect_readonly(self.data_dir) as con:
            return con.execute(sql, params).df()
