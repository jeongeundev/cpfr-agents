"""Static boundary check: manufacturer agent code never imports retailer or evaluator/builder
modules, and never builds retailer or raw data paths.

Every .py under src/cpfr/manufacturer/ and agents/manufacturer/ is parsed with ast, so new modules
are checked automatically. The checker is the retailer one with the manufacturer's rule sets.
The English word "retailer" in prose is fine; only data path strings and path-part constants are
flagged.
"""

from pathlib import Path

import pytest

from cpfr.manufacturer.forecast import PROMO_THRESHOLD
from test_retailer_boundary import _package_for, check_source

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = [
    (ROOT / "src" / "cpfr" / "manufacturer", "cpfr.manufacturer"),
    (ROOT / "agents" / "manufacturer", "agents.manufacturer"),
]
FORBIDDEN_MODULES = {"cpfr.retailer", "cpfr.evaluation"} | {f"cpfr.data.{m}" for m in ("inject", "backtest", "owners", "build", "fetch")}
FORBIDDEN_PATH_PARTS = {"raw", "retailer"}
FORBIDDEN_PATH_STRINGS = ("data/raw", "data/retailer")
KNOWN_MODULES = {"store", "tools", "agent", "policy", "audit", "responder", "server", "forecast"}


def check_manufacturer_source(source: str, package: str) -> list[str]:
    return check_source(
        source,
        package,
        forbidden_modules=FORBIDDEN_MODULES,
        forbidden_path_parts=FORBIDDEN_PATH_PARTS,
        forbidden_path_strings=FORBIDDEN_PATH_STRINGS,
    )


def _scanned_files() -> list[tuple[Path, str]]:
    files = []
    for scan_dir, scan_package in SCAN_DIRS:
        for path in sorted(scan_dir.rglob("*.py")):
            files.append((path, _package_for(path, scan_dir, scan_package)))
    return files


def test_walk_finds_known_modules():
    files = _scanned_files()
    stems = {p.stem for p, _ in files if (ROOT / "src" / "cpfr" / "manufacturer") in p.parents}
    assert KNOWN_MODULES <= stems
    assert ROOT / "agents" / "manufacturer" / "agent.py" in {p for p, _ in files}


@pytest.mark.parametrize("path,package", _scanned_files(), ids=lambda v: str(v))
def test_module_respects_boundary(path, package):
    assert check_manufacturer_source(path.read_text(encoding="utf-8"), package) == []


FORBIDDEN_SNIPPETS = [
    "from cpfr.retailer import tools",
    "import cpfr.retailer.store",
    "import cpfr.retailer",
    "from cpfr import retailer",
    "from cpfr.retailer.policy import decide",
    "from ..retailer import policy",
    "from ..retailer.store import RetailerStore",
    "import cpfr.data.inject",
    "from cpfr.data import build",
    "from cpfr.data import *",
    "from ..data.backtest import mask",
    "import importlib\nimportlib.import_module('cpfr.retailer.store')",
    "__import__('cpfr.data.owners')",
    "import cpfr.evaluation",
    "import cpfr.evaluation.metrics as m",
    "from cpfr.evaluation import backtest",
    "from cpfr import evaluation",
    "from ..evaluation.metrics import wape",
    "import importlib\nimportlib.import_module('cpfr.evaluation.metrics')",
    "p = 'data/retailer/retailer.duckdb'",
    "p = '/abs/data/raw/transactions.csv'",
    "def f():\n    '''Reads data/retailer/retailer.duckdb.'''",
    "from pathlib import Path\np = Path(d) / 'retailer'",
    "from pathlib import Path\np = Path('data') / 'raw' / 'x.csv'",
    "import os\np = os.path.join(d, 'raw')",
    "from pathlib import Path\np = Path(d).joinpath('retailer', 'retailer.duckdb')",
]


@pytest.mark.parametrize("snippet", FORBIDDEN_SNIPPETS)
def test_checker_flags_forbidden_pattern(snippet):
    assert check_manufacturer_source(snippet + "\n", "cpfr.manufacturer") != []


def test_checker_passes_clean_module():
    source = (
        '"""Asks the retailer for weekly sales; the retailer answers under its own policy."""\n'
        "from pathlib import Path\n"
        "from cpfr.manufacturer.store import ManufacturerStore\n"
        "from . import store\n"
        "PROMPT = 'Please answer weekly sales of these products at the retailer.'\n"
        "def f(data_dir, retailer_url):\n"
        "    client = dict(name='retailer', url=retailer_url)\n"
        "    return client, Path(data_dir) / 'manufacturer' / 'products.parquet'\n"
    )
    assert check_manufacturer_source(source, "cpfr.manufacturer") == []


def test_promo_threshold_matches_retailer_value():
    # The retailer side holds the same constant; each side pins it to 0.5 in its own test.
    assert PROMO_THRESHOLD == 0.5


def test_organization_code_never_calls_lift_sources():
    # lift_sources only counts lift sources for the evaluation; responder, server and the retailer's
    # consensus never call it, so a source name cannot reach a return, a message or an export table.
    org_files = [p for p, _ in _scanned_files() if p.name != "forecast.py"]
    org_files += sorted((ROOT / "src" / "cpfr" / "retailer").rglob("*.py"))
    assert any(p.name == "responder.py" for p in org_files) and any(p.name == "consensus.py" for p in org_files)
    assert [p for p in org_files if "lift_sources" in p.read_text(encoding="utf-8")] == []
