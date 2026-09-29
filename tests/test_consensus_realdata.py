"""Consensus on the real data at the backtest as-of week. Skipped until the data has been fetched and built.

The as-of week is the week before the first held-out week of `cpfr.data.backtest.split`. Both
organizations' real files are symlinked into a temp data_dir so audit lines and saved results
land in tmp_path, never under data/. Only counts and cell equality are asserted; no real value is
printed.
"""

import datetime as dt
import json
import math
from pathlib import Path

import pandas as pd
import pytest
from fakes import ScriptedLlm
from test_a2a_consensus_flow import run_consensus
from test_a2a_reverse_flow import answer_template

from cpfr.data import backtest
from cpfr.manufacturer import audit as m_audit
from cpfr.manufacturer import forecast as m_forecast
from cpfr.manufacturer.store import ManufacturerStore
from cpfr.retailer import audit as r_audit
from cpfr.retailer import forecast as r_forecast
from cpfr.retailer import policy
from cpfr.retailer.store import RetailerStore

DATA = Path(__file__).parents[1] / "data"
RAW = DATA / "raw" / "transactions.parquet"
DB = DATA / "retailer" / "retailer.duckdb"
M_FILES = ("products.parquet", "shipments.parquet", "promo_plan.parquet")
NAME = "KELLOGG"

pytestmark = [
    pytest.mark.realdata,
    pytest.mark.skipif(
        not (RAW.exists() and DB.exists() and all((DATA / "manufacturer" / f).exists() for f in M_FILES)),
        reason="real data not built",
    ),
]


@pytest.fixture(scope="module")
def as_of() -> dt.date:
    """The last visible week: the first held-out week of the backtest split minus 7 days."""
    pos = pd.read_parquet(RAW, columns=["week_end_date"])
    _, held_out = backtest.split(pos)
    return (pd.Timestamp(held_out.week_end_date.min()) - pd.Timedelta(days=7)).date()


@pytest.fixture
def data_dir(tmp_path):
    (tmp_path / "retailer").mkdir()
    (tmp_path / "retailer" / "retailer.duckdb").symlink_to(DB)
    (tmp_path / "manufacturer").mkdir()
    for name in M_FILES:
        (tmp_path / "manufacturer" / name).symlink_to(DATA / "manufacturer" / name)
    return tmp_path


def _weeks(as_of):
    return {as_of + dt.timedelta(days=7 * k) for k in range(1, 14)}


def test_both_forecasts_cover_every_cell(data_dir, as_of):
    m_store = ManufacturerStore(data_dir, as_of)
    upcs = sorted(int(u) for u in m_store.products().upc)
    assert len(upcs) == 3

    r_store = RetailerStore(data_dir, as_of)
    products = r_store.products()
    assert sorted(int(u) for u in products.loc[products.manufacturer == NAME, "upc"]) == upcs
    assert policy.decide(NAME, policy.OWN_CHAIN, {}, products) == ("allow", "ok")
    rows, _, _ = policy.compute(NAME, policy.OWN_CHAIN, {}, products, r_store.pos(upcs=upcs))
    retailer, evidence = r_forecast.forecast(rows, upcs, as_of)

    manufacturer = m_forecast.forecast(m_store.shipments(), m_store.promo_plan(), upcs, as_of)

    cells = {(u, w) for u in upcs for w in _weeks(as_of)}
    for frame, column in ((retailer, "retailer_forecast"), (manufacturer, "forecast_units")):
        assert len(frame) == 39
        assert {(int(r.upc), r.week_end_date.date()) for r in frame.itertuples()} == cells
        assert all(math.isfinite(v) and v >= 0 for v in frame[column])
    assert [e["upc"] for e in evidence] == upcs
    # Only window rows up to the as-of week feed the retailer forecast.
    window_start = as_of - dt.timedelta(days=7 * 12)
    assert all(window_start.isoformat() <= w["week_end_date"] <= as_of.isoformat() for e in evidence for w in e["weeks"])


def test_full_flow_on_real_data(data_dir, as_of):
    manufacturer = ScriptedLlm(script=[answer_template, "forecast sent", answer_template, "plan sent"])
    out = run_consensus(data_dir, manufacturer, as_of=as_of.isoformat())

    assert (out["status"], out["reason"], out["delivered"]) == ("completed", "ok", True), out
    assert len(out["cells"]) == 39
    [r_path] = sorted((data_dir / "retailer" / "consensus").glob("*.json"))
    [m_path] = sorted((data_dir / "manufacturer" / "consensus").glob("*.json"))
    assert json.loads(r_path.read_text())["cells"] == json.loads(m_path.read_text())["cells"]

    m_requests = [l["request"] for l in map(json.loads, m_audit.audit_path(data_dir).read_text().splitlines())]
    expected = ["forecast_weekly"] + (["promo_plan_weekly"] if out["flagged_cells"] else []) + ["consensus_receive"]
    assert m_requests == expected
    r_requests = [l["request"] for l in map(json.loads, r_audit.audit_path(data_dir).read_text().splitlines())]
    assert r_requests == ["consensus_push"]
    assert not (DATA / "retailer" / "consensus").exists() and not (DATA / "manufacturer" / "consensus").exists()
