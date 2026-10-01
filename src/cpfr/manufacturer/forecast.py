"""The manufacturer's weekly demand forecast from its own shipments and promotion plan.

A pure function: it reads nothing from disk, and the same inputs give the same output. The
responder tool and the server's receive-side check both call it, so they agree cell by cell.

Shipments of week w replenish the retailer's chain sales of week w - 7 days, so the sales
proxy of sales week s is the `units` of shipment week s + 7 days, and sales week s has the
promotion kind of plan week s (T = PROMO_THRESHOLD). A promotion week has a plan row whose
largest of feature/display/tpr share is >= T; its sub-kind is:

- both: feature_share >= T and display_share >= T.
- display: display_share >= T, feature_share < T.
- feature: feature_share >= T, display_share < T.
- price: any other promotion week.

both, display and feature together are "strong". none: no plan row, or the largest share < T.
The baseline, level week, post-promotion detection and `promo_planned` only ask whether a week is
a promotion week, so they do not depend on LIFT_KINDS.

Only sales weeks up to the effective as-of week are used, so shipments after as-of + 7 days
never enter, also in the per-week bases and the post-promotion factor. Per UPC:

- baseline at week a: the window is the WINDOW_WEEKS sales weeks ending at a, using only proxies
  of sales weeks <= a.
  - M: median proxy of the most recent BASELINE_WEEKS non-promoted window weeks with a proxy (all
    of them when fewer), or of all window weeks when none is non-promoted. No proxy in the
    window -> no baseline (no forecast for that UPC at the as-of week).
  - L: the most recent non-promoted window week whose previous week (w - 7 days) is not promoted
    by the plan (no plan row = not promoted). A post-promotion week is never a level week.
  - baseline = LEVEL_WEIGHT x L + (1 - LEVEL_WEIGHT) x M; M when there is no L.
- the current baseline is the baseline at the as-of week.
- base of a past week w, by LIFT_BASE: "current" -> the current baseline; "per_week" -> the
  baseline at w - 7 days. A week whose base is missing or 0 is skipped.
- lift of a planned sub-kind k: the first defined median of proxy / base over the UPC's sales weeks
  up to the as-of week that have a proxy, in this order, by LIFT_KINDS; 1 when none is defined
  (with "current", every ratio is skipped when the current baseline is 0):
  - "two": the weeks of k's two-way kind (strong or price) -> every promotion week.
  - "four": the weeks of k -> (k strong only) every strong week -> every promotion week.
  - "four_pooled": as "four", with one more step right after the weeks of k: the median over the
    weeks of k of every UPC in `shipments` pooled together (whatever `upcs` is; each UPC's ratios
    use its own base).
  A single week is enough for a median. This is the "kinds lift".
- continuous lift, by LIFT_MODEL: "kinds" -> every promotion week takes the kinds lift (the other
  LIFT_* switches are ignored). "display", "display_feature" and "display_feature_discount" fit
  log(ratio) = intercept + sum(slope x input) by least squares, the inputs being the plan row's
  [display_share], [display_share, feature_share] or [display_share, feature_share, avg_discount]:
  - fit weeks: the promotion weeks (any sub-kind) up to the as-of week of every UPC in `shipments`
    (whatever `upcs` is) whose ratio is defined and > 0, without weeks missing an input; each UPC's
    ratios use its own base.
  - LIFT_INTERCEPT "pooled": one intercept; "per_upc": one per UPC with fit weeks (shared slopes).
    p = number of intercepts + number of inputs. The fit is used only when the number of fit weeks
    is >= LIFT_MIN_WEEKS_PER_COEF x p and the design matrix has rank p (both without weights).
  - LIFT_HALF_LIFE_WEEKS: None -> ordinary least squares; H -> weighted least squares, a fit week
    weighing 0.5 ** (age / H), age = (as-of week - its sales week) in days / 7.
  - LIFT_SMEAR: False -> smear factor 1; True -> the (same-weighted) mean of exp(residual) over the
    fit weeks, residual = log(ratio) - fitted value.
  - lift of a promotion forecast week: exp(fitted value at that week's plan inputs) x smear factor,
    then clamped to [min, max] of the fit ratios (unweighted). The week takes the kinds lift instead
    (no smear) when there is no usable fit, the UPC has no fit week ("per_upc"), or an input of that
    week is missing.
  - LIFT_PRICE: "regression" -> price weeks are fitted like the others; "kinds" -> a price forecast
    week always takes the kinds lift. Price weeks stay fit weeks either way.
  - LIFT_SHARE_STEP: None, or s -> display_share and feature_share are rounded to the nearest
    multiple of s (round(x / s) x s) as fit and forecast inputs only; promotion weeks and sub-kinds
    keep the raw shares.
- post-promotion week: kind none, and the previous week is a promotion week. Post-promotion factor:
  median of proxy / base over the UPC's post-promotion weeks up to the as-of week; when it has none,
  the same median pooled over every UPC in `shipments` (whatever `upcs` is); 1 when none at all.
- forecast week f (as-of + 7 days x k, k = 1..HORIZON_WEEKS): when plan week f is of sub-kind k, lift
  is k's lift; when POST_PROMO is on and f is a post-promotion week (f - 7 days may be the as-of
  week), lift is the post-promotion factor; otherwise 1. The forecast is the current baseline x
  lift. `lift` is the multiplier applied that week; `promo_planned` says whether plan week f is a
  promotion week (post-promotion weeks are False). Sub-kind names never leave this module.

The promotion weeks are the same under every LIFT_MODEL, so only the promotion weeks' `lift` and
`forecast_units` depend on the LIFT_* switches. `lift_sources` reports, per forecast row, which lift
a week took ("none" off promotion, "kinds" as the fallback or under LIFT_MODEL "kinds", "regression",
or "price" for a price week that took the kinds lift because LIFT_PRICE is "kinds"); it shares the
computation with `forecast` and only the evaluation calls it.

BASELINE_WEEKS, LIFT_BASE, POST_PROMO, LEVEL_WEIGHT, LIFT_KINDS, LIFT_MODEL, LIFT_INTERCEPT,
LIFT_MIN_WEEKS_PER_COEF, LIFT_SHARE_STEP, LIFT_PRICE, LIFT_SMEAR and LIFT_HALF_LIFE_WEEKS are read at
call time, so an evaluation can patch the module attributes.

Rules are specified in docs/business-rules.md.
"""

import datetime as dt
from collections.abc import Iterable

import numpy as np
import pandas as pd

PROMO_THRESHOLD = 0.5
WINDOW_WEEKS = 13
HORIZON_WEEKS = 13
BASELINE_WEEKS = 13
LIFT_BASE = "per_week"  # "current" or "per_week"
POST_PROMO = False
LEVEL_WEIGHT = 0.25
LIFT_KINDS = "four_pooled"  # "two", "four" or "four_pooled"
LIFT_MODEL = "display_feature_discount"  # "kinds", "display", "display_feature" or "display_feature_discount"
LIFT_INTERCEPT = "pooled"  # "pooled" or "per_upc"
LIFT_MIN_WEEKS_PER_COEF = 3
LIFT_SHARE_STEP = None  # None or a positive step for the fit's display/feature shares
LIFT_PRICE = "regression"  # "regression" or "kinds" (price promotion weeks take the kinds lift)
LIFT_SMEAR = False  # True multiplies the fitted lift by the retransformation (smearing) factor
LIFT_HALF_LIFE_WEEKS = None  # None or a positive half-life in weeks for the fit weights

COLUMNS = ["upc", "week_end_date", "forecast_units", "baseline_units", "lift", "promo_planned"]
SHARES = ["feature_share", "display_share", "tpr_share"]
STRONG = ("both", "display", "feature")
PROMO_KINDS = (*STRONG, "price")
LIFT_INPUTS = {
    "display": ["display_share"],
    "display_feature": ["display_share", "feature_share"],
    "display_feature_discount": ["display_share", "feature_share", "avg_discount"],
}
SOURCE_COLUMNS = ["upc", "week_end_date", "lift_source"]

_WEEK = pd.Timedelta(days=7)


def _promo_kinds(promo_plan: pd.DataFrame) -> dict[int, dict[pd.Timestamp, str]]:
    """Sub-kind (both, display, feature, price) of each meaningful promotion week, per UPC."""
    feature = promo_plan.feature_share >= PROMO_THRESHOLD
    display = promo_plan.display_share >= PROMO_THRESHOLD
    kind = np.select([feature & display, display, feature], ["both", "display", "feature"], "price")
    promoted = (promo_plan[SHARES].max(axis=1) >= PROMO_THRESHOLD).to_numpy()
    rows = promo_plan[promoted]
    out: dict[int, dict[pd.Timestamp, str]] = {}
    for upc, week, k in zip(rows.upc, pd.to_datetime(rows.week_end_date), kind[promoted]):
        out.setdefault(int(upc), {})[week] = str(k)
    return out


def _median(values) -> float | None:
    return float(np.median(values)) if len(values) else None


def _baseline(own: pd.DataFrame, kinds: dict[pd.Timestamp, str], as_of: pd.Timestamp) -> float | None:
    """Baseline of one UPC at `as_of` from its proxies of sales weeks <= `as_of`; None without any."""
    window = own[(own.sales_week >= as_of - (WINDOW_WEEKS - 1) * _WEEK) & (own.sales_week <= as_of)]
    if window.empty:
        return None
    plain = window[window.kind == "none"].sort_values(["sales_week", "units"], ascending=False)
    recent = plain.units.iloc[:BASELINE_WEEKS]
    median = float(np.median(recent if len(recent) else window.units))
    level = plain.units[[w - _WEEK not in kinds for w in plain.sales_week]]
    if level.empty:
        return median
    return LEVEL_WEIGHT * float(level.iloc[0]) + (1 - LEVEL_WEIGHT) * median


def _week_ratios(own: pd.DataFrame, selected, kinds: dict[pd.Timestamp, str], baseline: float | None) -> list:
    """(sales week, kind, proxy / base) of each selected week; the base follows LIFT_BASE, missing or 0 is skipped."""
    rows = own[selected]
    if LIFT_BASE == "per_week":
        bases = [_baseline(own, kinds, w - _WEEK) for w in rows.sales_week]
    else:
        bases = [baseline] * len(rows)
    return [(w, k, u / b) for w, k, u, b in zip(rows.sales_week, rows.kind, rows.units, bases) if b]


def _ratios(own: pd.DataFrame, selected, kinds: dict[pd.Timestamp, str], baseline: float | None) -> list:
    """(kind, proxy / base) of each selected week; the base follows LIFT_BASE, missing or 0 is skipped."""
    return [(k, r) for _, k, r in _week_ratios(own, selected, kinds, baseline)]


def _lift(ratios: list, kind: str, pooled: dict[str, float | None]) -> float:
    """Lift of planned sub-kind `kind` from the UPC's (sub-kind, ratio) pairs, by LIFT_KINDS."""

    def median_of(kinds) -> float | None:
        return _median([r for k, r in ratios if k in kinds])

    if LIFT_KINDS == "two":
        steps = [median_of(STRONG if kind in STRONG else ("price",))]
    else:
        steps = [median_of((kind,))]
        if LIFT_KINDS == "four_pooled":
            steps.append(pooled.get(kind))
        if kind in STRONG:
            steps.append(median_of(STRONG))
    steps.append(median_of(PROMO_KINDS))
    return next((v for v in steps if v is not None), 1.0)


def _lift_inputs(promo_plan: pd.DataFrame) -> dict[tuple[int, pd.Timestamp], np.ndarray]:
    """LIFT_MODEL's inputs per (UPC, promotion plan week), shares rounded by LIFT_SHARE_STEP."""
    promo_plan = promo_plan[(promo_plan[SHARES].max(axis=1) >= PROMO_THRESHOLD).to_numpy()]
    names = LIFT_INPUTS[LIFT_MODEL]
    values = promo_plan[names].to_numpy(dtype=float, copy=True)
    if LIFT_SHARE_STEP is not None:
        for j, name in enumerate(names):
            if name in ("display_share", "feature_share"):
                values[:, j] = np.round(values[:, j] / LIFT_SHARE_STEP) * LIFT_SHARE_STEP
    keys = zip(promo_plan.upc.astype("int64"), pd.to_datetime(promo_plan.week_end_date))
    return {(int(u), w): v for (u, w), v in zip(keys, values)}


def _fit(every: dict[int, list], inputs: dict, as_of: pd.Timestamp) -> dict | None:
    """(Weighted) least-squares fit of log(ratio) on LIFT_MODEL's inputs; None when it may not be used.

    The week count and the rank are checked without weights; LIFT_HALF_LIFE_WEEKS only weights the fit
    and the smearing factor.
    """
    rows = [
        (upc, inputs[(upc, w)], r, (as_of - w).days / 7)
        for upc, ratios in every.items()
        for w, _, r in ratios
        if r > 0 and not np.isnan(inputs[(upc, w)]).any()
    ]
    fit_upcs = sorted({upc for upc, _, _, _ in rows})
    groups = fit_upcs if LIFT_INTERCEPT == "per_upc" else [None]
    p = len(groups) + len(LIFT_INPUTS[LIFT_MODEL])
    if len(rows) < LIFT_MIN_WEEKS_PER_COEF * p:
        return None
    design = np.array(
        [[float(LIFT_INTERCEPT != "per_upc" or upc == g) for g in groups] + list(x) for upc, x, _, _ in rows]
    )
    if np.linalg.matrix_rank(design) != p:
        return None
    ratios = np.array([r for _, _, r, _ in rows])
    target = np.log(ratios)
    if LIFT_HALF_LIFE_WEEKS is None:
        weights = np.ones(len(rows))
        coef = np.linalg.lstsq(design, target, rcond=None)[0]
    else:
        weights = 0.5 ** (np.array([age for _, _, _, age in rows]) / LIFT_HALF_LIFE_WEEKS)
        root = np.sqrt(weights)
        coef = np.linalg.lstsq(design * root[:, None], target * root, rcond=None)[0]
    smear = 1.0
    if LIFT_SMEAR:
        smear = float(np.average(np.exp(target - design @ coef), weights=weights))
    return {
        "intercepts": dict(zip(groups, coef[: len(groups)])),
        "slopes": coef[len(groups) :],
        "smear": smear,
        "low": float(ratios.min()),
        "high": float(ratios.max()),
    }


def _fit_lift(fit: dict | None, inputs: dict, upc: int, week: pd.Timestamp) -> float | None:
    """The fitted lift of a promotion forecast week, or None when the week takes the kinds lift."""
    if fit is None:
        return None
    intercept = fit["intercepts"].get(upc if LIFT_INTERCEPT == "per_upc" else None)
    x = inputs[(upc, week)]
    if intercept is None or np.isnan(x).any():
        return None
    return float(np.clip(np.exp(intercept + float(fit["slopes"] @ x)) * fit["smear"], fit["low"], fit["high"]))


def _post_ratios(own: pd.DataFrame, kinds: dict[pd.Timestamp, str], baseline: float | None) -> list[float]:
    """proxy / base of each post-promotion week (kind none, previous week promoted)."""
    post = (own.kind == "none") & np.array([w - _WEEK in kinds for w in own.sales_week], dtype=bool)
    return [r for _, r in _ratios(own, post, kinds, baseline)]


def _rows(
    shipments: pd.DataFrame, promo_plan: pd.DataFrame, upcs: Iterable[int], effective_as_of: dt.date
) -> list[tuple]:
    """(upc, week, forecast, baseline, lift, promo_planned, lift source) per forecast row, in order."""
    as_of = pd.Timestamp(effective_as_of)
    sales = pd.DataFrame(
        {
            "upc": shipments.upc.astype("int64"),
            "sales_week": pd.to_datetime(shipments.week_end_date) - _WEEK,
            "units": shipments.units.astype(float),
        }
    ).dropna(subset=["units"])
    sales = sales[sales.sales_week <= as_of]
    promo = _promo_kinds(promo_plan)

    def own_rows(upc: int) -> tuple[pd.DataFrame, dict[pd.Timestamp, str]]:
        kinds = promo.get(upc, {})
        own = sales[sales.upc == upc]
        return own.assign(kind=[kinds.get(w, "none") for w in own.sales_week]), kinds

    post: dict[int, list[float]] = {}
    if POST_PROMO:
        for upc in sorted({int(u) for u in sales.upc}):
            own, kinds = own_rows(upc)
            post[upc] = _post_ratios(own, kinds, _baseline(own, kinds, as_of))
    pooled = _median([r for ratios in post.values() for r in ratios])
    every: dict[int, list] = {}
    if LIFT_KINDS == "four_pooled" or LIFT_MODEL != "kinds":
        for upc in sorted({int(u) for u in sales.upc}):
            own, kinds = own_rows(upc)
            every[upc] = _week_ratios(own, own.kind != "none", kinds, _baseline(own, kinds, as_of))
    kind_pool: dict[str, float | None] = {}
    if LIFT_KINDS == "four_pooled":
        pairs = [(k, r) for ratios in every.values() for _, k, r in ratios]
        kind_pool = {c: _median([r for k, r in pairs if k == c]) for c in PROMO_KINDS}
    inputs: dict = {}
    fit = None
    if LIFT_MODEL != "kinds":
        inputs = _lift_inputs(promo_plan)
        fit = _fit(every, inputs, as_of)
    rows = []
    for upc in sorted({int(u) for u in upcs}):
        own, kinds = own_rows(upc)
        baseline = _baseline(own, kinds, as_of)
        if baseline is None:
            continue
        ratios = _ratios(own, own.kind != "none", kinds, baseline)
        lifts = {"none": 1.0} | {c: _lift(ratios, c, kind_pool) for c in PROMO_KINDS}
        post_lift = _median(post.get(upc, []))
        if post_lift is None:
            post_lift = 1.0 if pooled is None else pooled
        for k in range(1, HORIZON_WEEKS + 1):
            week = as_of + k * _WEEK
            kind = kinds.get(week, "none")
            lift, source = lifts[kind], "none" if kind == "none" else "kinds"
            if POST_PROMO and kind == "none" and week - _WEEK in kinds:
                lift = post_lift
            if source == "kinds" and LIFT_MODEL != "kinds" and LIFT_PRICE == "kinds" and kind == "price":
                source = "price"
            elif source == "kinds" and (fitted := _fit_lift(fit, inputs, upc, week)) is not None:
                lift, source = fitted, "regression"
            rows.append((upc, week, baseline * lift, baseline, lift, week in kinds, source))
    return rows


def forecast(
    shipments: pd.DataFrame, promo_plan: pd.DataFrame, upcs: Iterable[int], effective_as_of: dt.date
) -> pd.DataFrame:
    """Forecast rows for the HORIZON_WEEKS weeks after `effective_as_of`, sorted by (upc, week_end_date).

    `shipments` and `promo_plan` are the manufacturer's own rows; only `upcs` are forecast. The
    pooled post-promotion factor, the "four_pooled" sub-kind pool and the continuous-lift fit read
    every UPC in `shipments`, so a UPC's rows do not depend on which other UPCs are asked. A UPC
    without a sales proxy in the recent window has no rows.
    """
    rows = [row[:-1] for row in _rows(shipments, promo_plan, upcs, effective_as_of)]
    out = pd.DataFrame(rows, columns=COLUMNS)
    return out.astype(
        {
            "upc": "int64",
            "week_end_date": "datetime64[ns]",
            "forecast_units": float,
            "baseline_units": float,
            "lift": float,
            "promo_planned": bool,
        }
    )


def lift_sources(
    shipments: pd.DataFrame, promo_plan: pd.DataFrame, upcs: Iterable[int], effective_as_of: dt.date
) -> pd.DataFrame:
    """The lift each `forecast` row took: "none" (not a promotion week), "kinds", "regression" or "price".

    Same inputs, rows and order as `forecast`, from the same computation. For the evaluation only;
    organization code does not call it, so source names never reach a return or a message.
    """
    rows = [(r[0], r[1], r[-1]) for r in _rows(shipments, promo_plan, upcs, effective_as_of)]
    out = pd.DataFrame(rows, columns=SOURCE_COLUMNS)
    return out.astype({"upc": "int64", "week_end_date": "datetime64[ns]", "lift_source": object})
