"""Deterministic export policy for requests from a manufacturer.

`decide` judges a request from the product list alone (no POS access), so denied or
approval-pending requests never touch sales data. `compute` runs only for allowed
requests and applies minimum-selling-store suppression, complementary suppression and
the competitor dominance rule. `store_rows` builds the per-store rows of an owner-approved
store-level request (the one documented exception to minimum-store suppression). Rules are specified in docs/business-rules.md.
"""

import re
from datetime import date

import pandas as pd

K_MIN_STORES = 5
DOMINANCE_THRESHOLD = 0.6

OWN_CHAIN = "own_chain_weekly"
OWN_SEGMENT = "own_segment_weekly"
OWN_STORE = "own_store_weekly"
CATEGORY = "category_weekly"
KINDS = {OWN_CHAIN, OWN_SEGMENT, OWN_STORE, CATEGORY}

DECISIONS = {"allow", "deny", "needs_approval"}
REASONS = {
    "ok",
    "unknown_requester",
    "invalid_request",
    "not_own_product",
    "not_own_category",
    "store_level_requires_approval",
}

SALES_COLUMNS = ["units", "spend", "avg_price", "avg_base_price", "feature_share", "display_share", "tpr_share"]
CATEGORY_COLUMNS = ["category_units", "category_spend", "own_units_share", "own_spend_share"]

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def parse_date(value) -> date | None:
    """A YYYY-MM-DD string as a date (None passes through); raises ValueError otherwise."""
    if value is None:
        return None
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise ValueError(value)
    return date.fromisoformat(value)


def _parse_upc(value) -> int:
    if isinstance(value, bool):
        raise ValueError(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        return int(value.strip())
    raise ValueError(value)


def _parse_args(kind: str, args: dict) -> dict:
    """Normalize request args; raises ValueError on any malformed value."""
    start, end = parse_date(args.get("start")), parse_date(args.get("end"))
    if start and end and start > end:
        raise ValueError("start > end")
    parsed = {"start": start, "end": end, "upcs": [], "category": None}
    if kind == CATEGORY:
        category = args.get("category")
        if category is not None and not isinstance(category, str):
            raise ValueError(category)
        parsed["category"] = category
    else:
        upcs = args.get("upcs")
        if upcs is not None and not isinstance(upcs, (list, tuple)):
            raise ValueError(upcs)
        parsed["upcs"] = [_parse_upc(u) for u in upcs or []]
    return parsed


def own_products(products: pd.DataFrame, requester: str) -> pd.DataFrame:
    """The requester's own rows of the products table."""
    return products[products.manufacturer == requester]


def decide(requester: str, kind: str, args: dict, products: pd.DataFrame) -> tuple[str, str]:
    """Judge a request without reading POS. The first matching rule wins."""
    if kind not in KINDS:
        raise ValueError(f"unknown request kind: {kind}")
    own = own_products(products, requester)
    if own.empty:
        return "deny", "unknown_requester"
    try:
        parsed = _parse_args(kind, args)
    except ValueError:
        return "deny", "invalid_request"
    if not set(parsed["upcs"]) <= set(own.upc):
        return "deny", "not_own_product"
    if parsed["category"] is not None and parsed["category"] not in set(own.category):
        return "deny", "not_own_category"
    if kind == OWN_STORE:
        return "needs_approval", "store_level_requires_approval"
    return "allow", "ok"


def compute(
    requester: str, kind: str, args: dict, products: pd.DataFrame, pos: pd.DataFrame
) -> tuple[pd.DataFrame, int | None, int | None]:
    """Rows to export for an allowed request, plus suppressed cell / week counts.

    `pos` must already be limited to the as-of week. Returns
    (rows, suppressed_cells, suppressed_weeks); the count that does not apply is None.
    """
    if decide(requester, kind, args, products) != ("allow", "ok"):
        raise ValueError("compute is only for allowed requests")
    parsed = _parse_args(kind, args)
    pos = _in_period(pos, parsed["start"], parsed["end"])
    own = own_products(products, requester)
    if kind == CATEGORY:
        categories = [parsed["category"]] if parsed["category"] else sorted(set(own.category))
        rows, hidden = _category_weekly(pos[pos.category.isin(categories)], requester)
        return rows, None, hidden
    upcs = parsed["upcs"] or list(own.upc)
    pos = pos[pos.upc.isin(upcs)]
    if kind == OWN_CHAIN:
        rows, hidden = _chain_weekly(pos)
    else:
        rows, hidden = _segment_weekly(pos)
    return rows, hidden, None


def store_rows(requester: str, args: dict, products: pd.DataFrame, pos: pd.DataFrame) -> pd.DataFrame:
    """Per-store weekly rows for an owner-approved store-level request.

    The only export with real store numbers and single-store values; it is released only
    after an owner approved the request, so no minimum-store or complementary suppression
    applies. Keys store_num, upc, week_end_date; own UPCs only (the requested ones, or all);
    period filtered; sorted by keys. `pos` must already be limited to the as-of week.
    """
    if decide(requester, OWN_STORE, args, products) != ("needs_approval", "store_level_requires_approval"):
        raise ValueError("store_rows is only for store-level requests pending approval")
    parsed = _parse_args(OWN_STORE, args)
    pos = _in_period(pos, parsed["start"], parsed["end"])
    pos = pos[pos.upc.isin(parsed["upcs"] or list(own_products(products, requester).upc))]
    keys = ["store_num", "upc", "week_end_date"]
    out = pd.DataFrame(
        {
            **{k: pos[k] for k in keys},
            "units": pos.units,
            "spend": pos.spend,
            "avg_price": (pos.spend / pos.units).where(pos.units != 0),
            "avg_base_price": pos.base_price.astype(float),
            "feature_share": (pos.feature == 1).astype(float),
            "display_share": (pos.display == 1).astype(float),
            "tpr_share": (pos.tpr_only == 1).astype(float),
        }
    )
    return out[keys + SALES_COLUMNS].sort_values(keys, kind="stable").reset_index(drop=True)


def _in_period(pos: pd.DataFrame, start: date | None, end: date | None) -> pd.DataFrame:
    if start:
        pos = pos[pos.week_end_date >= pd.Timestamp(start)]
    if end:
        pos = pos[pos.week_end_date <= pd.Timestamp(end)]
    return pos


def _sales(pos: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """Sales values per cell plus the number of selling stores (`n_stores`)."""
    tx = pos.assign(
        feature=(pos.feature == 1).astype(float),
        display=(pos.display == 1).astype(float),
        tpr_only=(pos.tpr_only == 1).astype(float),
    )
    out = (
        tx.groupby(keys, dropna=False)
        .agg(
            units=("units", "sum"),
            spend=("spend", "sum"),
            avg_base_price=("base_price", "mean"),
            feature_share=("feature", "mean"),
            display_share=("display", "mean"),
            tpr_share=("tpr_only", "mean"),
            n_stores=("store_num", "nunique"),
        )
        .reset_index()
    )
    out["avg_price"] = (out.spend / out.units).where(out.units != 0)
    return out.sort_values(keys, kind="stable").reset_index(drop=True)


def _chain_weekly(pos: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    keys = ["upc", "week_end_date"]
    cells = _sales(pos, keys)
    shown = cells.n_stores >= K_MIN_STORES
    return cells.loc[shown, keys + SALES_COLUMNS].reset_index(drop=True), int((~shown).sum())


def _segment_weekly(pos: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    keys = ["upc", "week_end_date", "segment"]
    cells = _sales(pos, keys)
    hidden = pd.Series(False, index=cells.index)
    for _, group in cells.groupby(["upc", "week_end_date"]):
        hidden[_complementary_hide(group)] = True
    return cells.loc[~hidden, keys + SALES_COLUMNS].reset_index(drop=True), int(hidden.sum())


def _complementary_hide(group: pd.DataFrame) -> list:
    """Index labels to hide in one (upc, week): small cells, then the smallest others
    until at least two cells with a combined K_MIN_STORES selling stores are hidden."""
    order = group.assign(_seg=group.segment.astype(str)).sort_values(["n_stores", "_seg"], kind="stable")
    hidden = list(order.index[order.n_stores < K_MIN_STORES])
    if not hidden:
        return hidden
    remaining = [i for i in order.index if i not in hidden]
    while remaining and not (len(hidden) >= 2 and group.n_stores[hidden].sum() >= K_MIN_STORES):
        hidden.append(remaining.pop(0))
    return hidden


def _category_weekly(pos: pd.DataFrame, requester: str) -> tuple[pd.DataFrame, int]:
    keys = ["category", "week_end_date"]
    columns = keys + CATEGORY_COLUMNS
    if pos.empty:
        return pd.DataFrame(columns=columns), 0
    total = pos.groupby(keys).agg(category_units=("units", "sum"), category_spend=("spend", "sum"))
    own_pos = pos[pos.manufacturer == requester]
    own = own_pos.groupby(keys)[["units", "spend"]].sum()
    own = own.reindex(total.index, fill_value=0)
    total["own_units_share"] = (own.units / total.category_units).where(total.category_units > 0)
    total["own_spend_share"] = (own.spend / total.category_spend).where(total.category_spend > 0)
    # A week where ① hides any own (upc, week) would give that cell back as ④ own total − ①.
    own_cells = _sales(own_pos, ["category", "week_end_date", "upc"])
    thin = (own_cells.n_stores < K_MIN_STORES).groupby([own_cells.category, own_cells.week_end_date]).any()

    comp = pos[pos.manufacturer != requester].groupby(keys + ["manufacturer"])[["units", "spend"]].sum()
    comp_total = comp.groupby(level=keys).sum()
    share = comp / comp_total.reindex(comp.index.droplevel("manufacturer")).to_numpy()
    dominated = (share > DOMINANCE_THRESHOLD).any(axis=1).groupby(level=keys).any()
    comp_total = comp_total.reindex(total.index, fill_value=0)
    safe = (comp_total.units > 0) & (comp_total.spend > 0)
    safe &= ~dominated.reindex(total.index, fill_value=False)
    safe &= ~thin.reindex(total.index, fill_value=False)

    rows = total[safe].reset_index().sort_values(keys, kind="stable").reset_index(drop=True)
    return rows[columns], int((~safe).sum())
