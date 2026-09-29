"""Read-only query layer over the manufacturer's own parquet files, bounded by an optional as-of week.

Only `<data_dir>/manufacturer/{products,promo_plan,shipments}.parquet` are read.
`as_of` is the last visible sales week (inclusive). Shipments of week w
replenish sales of week w-1, so shipments are read up to as_of + 7 days; later rows would leak
held-out sales. The promotion plan is known ahead of time and is read in full. The bound is a SQL
predicate, so rows past it are never read into the process.
"""

import datetime as dt
from collections.abc import Sequence
from pathlib import Path

import duckdb
import pandas as pd

Day = dt.date | str

WEEK = dt.timedelta(days=7)


def _to_date(value: Day | None) -> dt.date | None:
    """Accept a date or a YYYY-MM-DD string."""
    if value is None or isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(value)


class ManufacturerStore:
    """Queries on the manufacturer files; shipments stop at `as_of` + 7 days (None = all weeks)."""

    def __init__(self, data_dir: Path | str, as_of: Day | None = None):
        self.dir = Path(data_dir) / "manufacturer"
        self.as_of = _to_date(as_of)

    def _read(self, name: str, where: Sequence[str] = (), params: Sequence = ()) -> pd.DataFrame:
        sql = "select * from read_parquet(?)"
        if where:
            sql += " where " + " and ".join(where)
        if name != "products":
            sql += " order by upc, week_end_date"
        with duckdb.connect() as con:
            return con.execute(sql, [str(self.dir / f"{name}.parquet"), *params]).df()

    def _weekly(
        self, name: str, upcs: Sequence[int] | None, start: Day | None, end: Day | None, bound: dt.date | None
    ) -> pd.DataFrame:
        where, params = [], []
        if upcs is not None:
            where.append("list_contains(?::BIGINT[], upc)")
            params.append([int(u) for u in upcs])
        for op, value in ((">=", _to_date(start)), ("<=", _to_date(end)), ("<=", bound)):
            if value is not None:
                where.append(f"week_end_date {op} ?")
                params.append(value)
        return self._read(name, where, params)

    def products(self) -> pd.DataFrame:
        """The whole products file (own products only)."""
        return self._read("products")

    @property
    def manufacturer(self) -> str:
        """The single manufacturer name found in products.parquet."""
        names = self.products().manufacturer.unique()
        if len(names) != 1:
            raise ValueError(f"expected one manufacturer in products.parquet, found {len(names)}")
        return str(names[0])

    def promo_plan(
        self, upcs: Sequence[int] | None = None, start: Day | None = None, end: Day | None = None
    ) -> pd.DataFrame:
        """Promotion plan rows, start/end inclusive. Not bounded by as_of."""
        return self._weekly("promo_plan", upcs, start, end, None)

    def shipments(
        self, upcs: Sequence[int] | None = None, start: Day | None = None, end: Day | None = None
    ) -> pd.DataFrame:
        """Shipment rows, start/end inclusive, never past as_of + 7 days."""
        bound = None if self.as_of is None else self.as_of + WEEK
        return self._weekly("shipments", upcs, start, end, bound)

    @property
    def last_week(self) -> dt.date:
        """The latest week_end_date in the whole shipments file, read regardless of as_of."""
        with duckdb.connect() as con:
            (value,) = con.execute(
                "select max(week_end_date) from read_parquet(?)", [str(self.dir / "shipments.parquet")]
            ).fetchone()
        if value is None:
            raise ValueError("no week_end_date in shipments")
        return pd.Timestamp(value).date()

    @property
    def week_grid(self) -> dt.date:
        """One week-end date of the store; every week-end date is this date plus a multiple of 7 days."""
        for frame in (self.promo_plan(), self.shipments()):
            if not frame.empty:
                return pd.Timestamp(frame.week_end_date.iloc[0]).date()
        raise ValueError("no week_end_date in promo_plan or shipments")

    def is_week_end(self, day: Day) -> bool:
        """True when `day` lies on the store's 7-day week-end grid (in or outside the data range)."""
        return (_to_date(day) - self.week_grid).days % 7 == 0
