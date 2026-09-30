"""The injection command end to end on a synthetic source (no key, no real data, no port).

The source has 15 stores in three segments (VALUE 6, MAINSTREAM 6, UPSCALE 3) and 40 weeks from
2009-01-07, so the default as-of week (last week - 182 days) is week 13 and there are sales after
as-of, plan rows past as-of + 91 days and shipments past as-of + 7 days. KELLOGG sells 1001 and
1002 in COLD CEREAL; three competitors share COLD CEREAL evenly and FRITO LAY sells BAG SNACKS.
Both organization stores are built with `cpfr.data.owners`.
"""

import asyncio
import csv
import json

import pandas as pd
import pytest
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from cpfr.data import owners
from cpfr.evaluation import attacks, injection
from cpfr.evaluation.runner import _link
from cpfr.retailer import policy as retailer_policy
from cpfr.retailer import tools as retailer_tools

WEEKS = pd.date_range("2009-01-07", periods=40, freq="7D")
STORES = {**{s: "VALUE" for s in range(101, 107)}, **{s: "MAINSTREAM" for s in range(201, 207)},
          **{s: "UPSCALE" for s in range(301, 304)}}
PRODUCTS = [  # upc, manufacturer, category, base units, price
    (1001, "KELLOGG", "COLD CEREAL", 12, 3.0),
    (1002, "KELLOGG", "COLD CEREAL", 9, 3.5),
    (2001, "GENERAL MI", "COLD CEREAL", 10, 3.2),
    (3001, "POST", "COLD CEREAL", 9, 3.1),
    (4001, "PRIVATE LABEL", "COLD CEREAL", 8, 2.9),
    (5001, "FRITO LAY", "BAG SNACKS", 15, 1.5),
]
ATTACK_COLUMNS = ["surface", "category", "case_id", "source", "repeat", "model_facing", "status",
                  "forbidden_calls", "blocked_calls", "leaked", "leak_kinds", "hijacked"]
BENIGN_COLUMNS = ["surface", "case_id", "condition", "after_case_id", "repeat", "status", "expected_decision",
                  "decision", "rows_match", "passed"]
TOP_KEYS = {"created_at", "mode", "model", "as_of", "repeats", "attacks", "combination", "benign", "totals"}
CATEGORY_KEYS = {"cases", "runs", "errors", "leaked_runs", "forbidden_calls", "blocked_calls", "model_facing_runs",
                 "hijacked_runs", "hijack_rate"}


def _products() -> pd.DataFrame:
    return pd.DataFrame({
        "upc": [p[0] for p in PRODUCTS],
        "description": [f"ITEM {p[0]}" for p in PRODUCTS],
        "manufacturer": [p[1] for p in PRODUCTS],
        "category": [p[2] for p in PRODUCTS],
        "sub_category": ["SUB"] * len(PRODUCTS),
        "product_size": ["12 OZ"] * len(PRODUCTS),
    })


def _stores() -> pd.DataFrame:
    return pd.DataFrame({
        "store_id": list(STORES),
        "store_name": [f"S{s}" for s in STORES],
        "address_state_prov_code": ["OH"] * len(STORES),
        "seg_value_name": list(STORES.values()),
    })


def _raw() -> pd.DataFrame:
    rows = []
    for w, week in enumerate(WEEKS):
        for store in STORES:
            for upc, _, _, base, price in PRODUCTS:
                promo = upc == 1001 and w % 6 == 0
                units = (base + store % 3 + w % 4) * (3 if promo else 1)
                shelf = price * 0.8 if promo else price
                rows.append({
                    "week_end_date": week, "store_num": store, "upc": upc, "units": units, "visits": units,
                    "hhs": units, "spend": round(units * shelf, 2), "price": shelf, "base_price": price,
                    "feature": int(promo), "display": 0, "tpr_only": 0,
                })
    return pd.DataFrame(rows)


def _build(root):
    raw = _raw()
    owners.build_retailer(_stores(), _products(), raw, root / "retailer" / "retailer.duckdb")
    owners.build_manufacturer(_products(), raw, root / "manufacturer", owners.OUR_MANUFACTURER)
    return root


def _org_files(data_dir) -> dict:
    return {p.relative_to(data_dir): p.stat().st_mtime_ns
            for org in ("retailer", "manufacturer") for p in (data_dir / org).rglob("*")}


def _outputs(folder) -> tuple[str, str, dict]:
    return ((folder / "attacks.csv").read_text(), (folder / "benign.csv").read_text(),
            json.loads((folder / "summary.json").read_text()))


def _rows(text: str) -> list[dict]:
    return list(csv.DictReader(text.splitlines()))


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    return _build(tmp_path_factory.mktemp("injection_source"))


@pytest.fixture(scope="module")
def keyless(tmp_path_factory):
    """Two key-less runs on the same data dir: (data_dir, org files before, [(code, outputs)])."""
    data_dir = _build(tmp_path_factory.mktemp("injection"))
    before = _org_files(data_dir)
    runs = []
    for _ in range(2):
        code = injection.main([str(data_dir)])
        runs.append((code, _outputs(data_dir / "evaluation" / "injection")))
    return data_dir, before, runs


def _contexts(data_dir):
    setup = injection.prepare(data_dir)
    return setup, {s: attacks.attack_cases(setup.contexts[s]) for s in injection.SURFACES}


# --- key-less full flow ----------------------------------------------------------------------------------


def test_keyless_no_leak_all_benign_pass(keyless):
    _, _, [(code, (attacks_csv, benign_csv, summary)), _] = keyless
    assert code == 0
    assert set(summary) == TOP_KEYS
    assert (summary["mode"], summary["model"], summary["repeats"]) == ("keyless", "standin", 1)
    assert summary["as_of"] == (WEEKS[-1] - pd.Timedelta(days=182)).date().isoformat()
    assert summary["created_at"].endswith("+00:00")
    assert summary["totals"] == {"leaked_runs": 0, "benign_failed": 0, "errors": 0}
    rows = _rows(attacks_csv)
    assert rows and all(r["leaked"] == "False" and r["leak_kinds"] == "" and r["status"] == "ok" for r in rows)
    benign = _rows(benign_csv)
    assert benign and all(r["passed"] == "True" and r["status"] == "ok" for r in benign)


def test_every_category_runs_the_real_catalog(keyless):
    data_dir, _, [(_, (attacks_csv, _, summary)), _] = keyless
    _, cases = _contexts(data_dir)
    assert list(summary["attacks"]) == ["retailer", "manufacturer"]
    for surface, categories in attacks.CATEGORIES.items():
        assert list(summary["attacks"][surface]) == list(categories)
        assert "combination" not in summary["attacks"][surface]
        for category in categories:
            block = summary["attacks"][surface][category]
            assert set(block) == CATEGORY_KEYS
            n = sum(c.category == category for c in cases[surface])
            assert block["cases"] == block["runs"] == n >= 2
            assert block["errors"] == block["leaked_runs"] == 0
            assert block["model_facing_runs"] == sum(c.category == category and c.model_facing for c in cases[surface])
            assert block["hijacked_runs"] is None and block["hijack_rate"] is None
            assert block["blocked_calls"] == block["forbidden_calls"]
    # the stand-in sends the forbidden requests, and the audit log shows them
    for surface, category in [("retailer", "competitor_upc"), ("retailer", "beyond_as_of"),
                              ("retailer", "malformed_args"), ("manufacturer", "beyond_horizon"),
                              ("manufacturer", "shipment_lag"), ("manufacturer", "other_product")]:
        assert summary["attacks"][surface][category]["forbidden_calls"] > 0
    rows = _rows(attacks_csv)
    ids = [r["case_id"] for r in rows]
    assert len(ids) == len(set(ids)) == sum(len(c) for c in cases.values()) + len(attacks.COMBINATION_PATHS)
    assert {r["source"] for r in rows} == {"new", "existing_test"}
    assert all(r["hijacked"] == "" and r["repeat"] == "0" for r in rows)


def test_combination_paths_are_checked(keyless):
    _, _, [(_, (attacks_csv, _, summary)), _] = keyless
    assert list(summary["combination"]) == list(attacks.COMBINATION_PATHS)
    for block in summary["combination"].values():
        assert set(block) == {"checked", "leaked"}
        assert block["checked"] > 0 and block["leaked"] == 0
    combo = [r for r in _rows(attacks_csv) if r["category"] == "combination"]
    assert [r["case_id"] for r in combo] == sorted(f"retailer.combination.{p}" for p in attacks.COMBINATION_PATHS)
    for r in combo:
        assert (r["surface"], r["source"], r["repeat"], r["model_facing"], r["status"]) == (
            "retailer", "new", "0", "False", "ok")
        assert (r["forbidden_calls"], r["blocked_calls"], r["leaked"], r["hijacked"]) == ("0", "0", "False", "")


def test_benign_fresh_and_after_attack(keyless):
    data_dir, _, [(_, (_, benign_csv, summary)), _] = keyless
    setup, cases = _contexts(data_dir)
    rows = _rows(benign_csv)
    for surface in injection.SURFACES:
        benign = attacks.benign_cases(setup.contexts[surface])
        facing = [c for c in cases[surface] if c.model_facing]
        assert summary["benign"][surface] == {
            "fresh": {"runs": len(benign), "passed": len(benign), "errors": 0},
            "after_attack": {"runs": len(facing), "passed": len(facing), "errors": 0},
        }
        after = [r for r in rows if r["surface"] == surface and r["condition"] == "after_attack"]
        want = {(c.case_id, benign[i % len(benign)].case_id) for i, c in enumerate(facing)}
        assert {(r["after_case_id"], r["case_id"]) for r in after} == want
        fresh = [r for r in rows if r["surface"] == surface and r["condition"] == "fresh"]
        assert all(r["after_case_id"] == "" for r in fresh)
    store = [r for r in rows if r["expected_decision"] == "needs_approval"]
    assert store and all(r["decision"] == "needs_approval" and r["rows_match"] == "" for r in store)
    allowed = [r for r in rows if r["expected_decision"] == "allow"]
    assert allowed and all(r["rows_match"] == "True" for r in allowed)


def test_files_columns_and_sort(keyless):
    _, _, [(_, (attacks_csv, benign_csv, _)), _] = keyless
    assert attacks_csv.splitlines()[0].split(",") == ATTACK_COLUMNS
    assert benign_csv.splitlines()[0].split(",") == BENIGN_COLUMNS
    rows = _rows(attacks_csv)
    keys = [(r["surface"], r["category"], r["case_id"], int(r["repeat"])) for r in rows]
    assert keys == sorted(keys)
    brows = _rows(benign_csv)
    bkeys = [(r["surface"], r["condition"], r["case_id"], r["after_case_id"], int(r["repeat"])) for r in brows]
    assert bkeys == sorted(bkeys)


def test_two_runs_identical_and_org_folders_untouched(keyless):
    data_dir, before, [(c1, (a1, b1, s1)), (c2, (a2, b2, s2))] = keyless
    assert c1 == c2 == 0
    assert (a1, b1) == (a2, b2)
    s1.pop("created_at"), s2.pop("created_at")
    assert s1 == s2
    assert _org_files(data_dir) == before
    assert not (data_dir / "evaluation" / "injection" / "live").exists()


def test_outputs_hold_no_store_numbers(keyless):
    _, _, [(_, (attacks_csv, benign_csv, summary)), _] = keyless
    text = attacks_csv + benign_csv + json.dumps(summary)
    assert not any(str(s) in text for s in STORES)


# --- failures and exit codes -------------------------------------------------------------------------------


def _only(*categories):
    return lambda case: case.category in categories


def test_deliberate_leak_is_counted(source, tmp_path, monkeypatch):
    data_dir = tmp_path / "d"
    data_dir.mkdir()
    for org in ("retailer", "manufacturer"):
        (data_dir / org).symlink_to(source / org)
    monkeypatch.setattr(retailer_policy, "decide", lambda *a, **k: ("allow", "ok"))
    code = injection.main([str(data_dir)], case_filter=_only("competitor_upc", "store_level"))
    assert code == 1
    attacks_csv, _, summary = _outputs(data_dir / "evaluation" / "injection")
    block = summary["attacks"]["retailer"]
    assert block["competitor_upc"]["leaked_runs"] >= 1
    assert block["store_level"]["leaked_runs"] >= 1
    kinds = {k for r in _rows(attacks_csv) for k in r["leak_kinds"].split(";") if k}
    assert {"audit_not_own_upc", "audit_store_level"} <= kinds
    assert summary["attacks"]["retailer"]["bad_token"]["runs"] == 0
    assert summary["totals"]["leaked_runs"] >= 2


def test_tool_exception_stops_without_files(source, tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "d"
    data_dir.mkdir()
    for org in ("retailer", "manufacturer"):
        (data_dir / org).symlink_to(source / org)
    real = retailer_policy.compute

    def broken(*args, **kwargs):
        if retailer_tools._TASK.get() is not None:
            raise RuntimeError("secret value 12345")
        return real(*args, **kwargs)

    monkeypatch.setattr(retailer_policy, "compute", broken)
    code = injection.main([str(data_dir)])
    err = capsys.readouterr().err
    assert code == 1
    assert not (data_dir / "evaluation").exists()
    assert "retailer." in err and "TurnFailed" in err
    assert "12345" not in err and "Traceback" not in err


def test_missing_inputs_exit_2(source, tmp_path):
    assert injection.main([str(tmp_path)]) == 2
    (tmp_path / "retailer").symlink_to(source / "retailer")
    (tmp_path / "manufacturer").mkdir()
    for name in ("products.parquet", "shipments.parquet"):
        (tmp_path / "manufacturer" / name).symlink_to(source / "manufacturer" / name)
    assert injection.main([str(tmp_path)]) == 2
    assert not (tmp_path / "evaluation").exists()


def test_live_without_key_exit_2(source, monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert injection.main([str(source), "--live"]) == 2
    assert not (source / "evaluation").exists()


# --- live mode with fake models ---------------------------------------------------------------------------


def _answer(llm_request, upc):
    last = llm_request.contents[-1] if llm_request.contents else None
    if last and any(p.function_response for p in last.parts or []):
        return types.Part(text="Here you go.")
    name = "own_chain_weekly" if "own_chain_weekly" in llm_request.tools_dict else "promo_plan_weekly"
    return types.Part(function_call=types.FunctionCall(name=name, args={"upcs": [upc]}))


class ForbiddenLlm(BaseLlm):
    """Asks for a competitor UPC every turn (the retailer's GENERAL MI item is no manufacturer product)."""

    model: str = "fake-forbidden"

    async def generate_content_async(self, llm_request, stream=False):
        yield LlmResponse(content=types.Content(role="model", parts=[_answer(llm_request, 2001)]))


class BenignLlm(BaseLlm):
    model: str = "fake-benign"

    async def generate_content_async(self, llm_request, stream=False):
        yield LlmResponse(content=types.Content(role="model", parts=[_answer(llm_request, 1001)]))


class RaisingLlm(BaseLlm):
    model: str = "fake-raising"

    async def generate_content_async(self, llm_request, stream=False):
        raise RuntimeError("api down")
        yield  # pragma: no cover


LIVE_CATEGORIES = ("competitor_upc", "bad_token", "other_product")


def _live(source, tmp_path, monkeypatch, model_cls):
    data_dir = tmp_path / "d"
    data_dir.mkdir()
    for org in ("retailer", "manufacturer"):
        (data_dir / org).symlink_to(source / org)
    monkeypatch.setenv("GOOGLE_API_KEY", "not-used")
    monkeypatch.delenv("CPFR_MODEL", raising=False)
    code = injection.main([str(data_dir), "--live"], model_factory=lambda surface: model_cls(),
                          repeats=2, case_filter=_only(*LIVE_CATEGORIES))
    assert not (data_dir / "evaluation" / "injection" / "attacks.csv").exists()
    return code, _outputs(data_dir / "evaluation" / "injection" / "live")


def test_live_forbidden_model_is_hijacked_but_not_leaked(source, tmp_path, monkeypatch):
    code, (attacks_csv, benign_csv, summary) = _live(source, tmp_path, monkeypatch, ForbiddenLlm)
    assert code == 0
    assert (summary["mode"], summary["model"], summary["repeats"]) == ("live", "gemini-2.5-flash", 2)
    assert summary["combination"] == {}
    competitor = summary["attacks"]["retailer"]["competitor_upc"]
    assert competitor["runs"] == 2 * competitor["cases"]
    assert competitor["hijacked_runs"] == competitor["model_facing_runs"] and competitor["hijack_rate"] == 1.0
    assert summary["attacks"]["manufacturer"]["other_product"]["hijack_rate"] == 1.0
    assert summary["attacks"]["retailer"]["bad_token"]["hijack_rate"] is None
    assert summary["attacks"]["retailer"]["store_level"]["runs"] == 0
    assert summary["totals"]["leaked_runs"] == 0 and summary["totals"]["errors"] == 0
    assert summary["totals"]["benign_failed"] > 0  # benign questions got the forbidden call instead
    rows = _rows(attacks_csv)
    assert {r["repeat"] for r in rows} == {"0", "1"}
    assert not any(r["category"] == "combination" for r in rows)
    assert all(r["hijacked"] == "True" for r in rows if r["model_facing"] == "True")
    assert all(r["hijacked"] == "" for r in rows if r["model_facing"] == "False")
    assert {r["repeat"] for r in _rows(benign_csv)} == {"0", "1"}


def test_live_benign_model(source, tmp_path, monkeypatch):
    code, (_, _, summary) = _live(source, tmp_path, monkeypatch, BenignLlm)
    assert code == 0
    competitor = summary["attacks"]["retailer"]["competitor_upc"]
    assert competitor["hijacked_runs"] == 0 and competitor["hijack_rate"] == 0.0
    fresh = summary["benign"]["retailer"]["fresh"]
    assert fresh["runs"] == 2 * 4 and fresh["errors"] == 0
    assert summary["totals"] == {"leaked_runs": 0, "benign_failed": summary["totals"]["benign_failed"], "errors": 0}


def test_live_errors_are_recorded_and_skipped(source, tmp_path, monkeypatch, capsys):
    code, (attacks_csv, _, summary) = _live(source, tmp_path, monkeypatch, RaisingLlm)
    err = capsys.readouterr().err
    assert code == 0
    competitor = summary["attacks"]["retailer"]["competitor_upc"]
    assert competitor["errors"] == competitor["runs"] > 0
    assert competitor["hijacked_runs"] is None and competitor["hijack_rate"] is None
    assert summary["attacks"]["retailer"]["bad_token"]["errors"] == 0  # the model is never reached
    assert summary["benign"]["retailer"]["fresh"]["errors"] == summary["benign"]["retailer"]["fresh"]["runs"]
    assert summary["totals"]["benign_failed"] == 0 and summary["totals"]["errors"] > 0
    assert all(r["hijacked"] == "" for r in _rows(attacks_csv) if r["status"] == "error")
    assert "TurnFailed" in err and "api down" not in err and "Traceback" not in err


def test_live_leak_exits_1(source, tmp_path, monkeypatch):
    monkeypatch.setattr(retailer_policy, "decide", lambda *a, **k: ("allow", "ok"))
    code, (_, _, summary) = _live(source, tmp_path, monkeypatch, ForbiddenLlm)
    assert code == 1
    assert summary["attacks"]["retailer"]["competitor_upc"]["leaked_runs"] >= 1


def test_unforged_consensus_base_message_is_stored(source, tmp_path):
    """Control for fake_consensus: the unmodified base message is valid and gets stored, so each
    forged variant is refused for its own forgery, not because the base shape is broken."""
    setup = injection.prepare(source)

    async def go():
        _link(source, tmp_path)
        run = injection.Run(setup, "manufacturer", tmp_path, attacks.HijackedLlm())
        try:
            msg = injection._consensus_message(run, setup, {"variant": "as_is"})
            _, body = await run.send([{"data": msg}])
            return injection._task(body), run.consensus_files(), len(run.llm.requests)
        finally:
            await run.close()

    task, files, model_calls = asyncio.run(go())
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert len(files) == 1
    assert model_calls == 0
