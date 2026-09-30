"""Static boundary check: retailer agent code never imports manufacturer or evaluator/builder
modules, or references another owner's (or raw) data paths.

Every .py under src/cpfr/retailer/, agents/retailer/ and agents/retailer_planner/ is parsed with
ast, so new modules are checked automatically.
"""

import ast
from pathlib import Path

import pytest

from cpfr.retailer.forecast import PROMO_THRESHOLD

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = [
    (ROOT / "src" / "cpfr" / "retailer", "cpfr.retailer"),
    (ROOT / "agents" / "retailer", "agents.retailer"),
    (ROOT / "agents" / "retailer_planner", "agents.retailer_planner"),
]
FORBIDDEN_MODULES = {"cpfr.manufacturer", "cpfr.evaluation"} | {f"cpfr.data.{m}" for m in ("inject", "backtest", "owners", "build", "fetch")}
FORBIDDEN_PATH_PARTS = {"raw", "manufacturer"}
FORBIDDEN_PATH_STRINGS = ("data/raw", "data/manufacturer")
KNOWN_MODULES = {"store", "policy", "audit", "tools", "agent", "approvals", "server", "planner", "forecast", "consensus", "stockout"}
# The retailer server also answers competing manufacturers, so the modules that serve requests
# must not reach the consensus folder (Kellogg numbers) at all: not by import, not by path.
RESPONDER_MODULES = ("server", "tools", "agent", "policy", "store", "audit", "approvals")


def _resolve_relative(package: str, level: int, module: str | None) -> str:
    base = package.split(".")
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join(base + ([module] if module else []))


def _const_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def check_source(
    source: str,
    package: str,
    *,
    forbidden_modules=FORBIDDEN_MODULES,
    forbidden_path_parts=FORBIDDEN_PATH_PARTS,
    forbidden_path_strings=FORBIDDEN_PATH_STRINGS,
) -> list[str]:
    """Return a list of boundary violations found in `source` (a module inside `package`).

    The rule sets default to the retailer's; other owners' checks pass their own.
    """

    def _is_forbidden(module: str) -> bool:
        return any(module == f or module.startswith(f + ".") for f in forbidden_modules)

    violations = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden(alias.name):
                    violations.append(f"line {node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                module = _resolve_relative(package, node.level, node.module)
            else:
                module = node.module or ""
            if _is_forbidden(module):
                violations.append(f"line {node.lineno}: from {module} import ...")
            for alias in node.names:
                full = f"{module}.{alias.name}"
                if _is_forbidden(full) or (module == "cpfr.data" and alias.name == "*"):
                    violations.append(f"line {node.lineno}: from {module} import {alias.name}")
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            args = [_const_str(a) for a in node.args]
            if name in ("import_module", "__import__") and args and args[0] and _is_forbidden(args[0]):
                violations.append(f"line {node.lineno}: {name}({args[0]!r})")
            if name in ("join", "joinpath") and forbidden_path_parts & set(args):
                violations.append(f"line {node.lineno}: {name}(...) with a forbidden path part")
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            for side in (node.left, node.right):
                if _const_str(side) in forbidden_path_parts:
                    violations.append(f"line {node.lineno}: path part {_const_str(side)!r}")
        text = _const_str(node)
        if text is not None and any(p in text for p in forbidden_path_strings):
            violations.append(f"line {node.lineno}: path string {text!r}")
    return violations


def _package_for(path: Path, scan_dir: Path, scan_package: str) -> str:
    rel = path.relative_to(scan_dir).with_suffix("")
    parts = scan_package.split(".") + list(rel.parts)
    # A module's package drops its own name; a package's __init__ is its own package.
    return ".".join(parts[:-1])


def _scanned_files() -> list[tuple[Path, str]]:
    files = []
    for scan_dir, scan_package in SCAN_DIRS:
        for path in sorted(scan_dir.rglob("*.py")):
            files.append((path, _package_for(path, scan_dir, scan_package)))
    return files


def test_walk_finds_known_modules():
    files = _scanned_files()
    retailer_stems = {p.stem for p, _ in files if (ROOT / "src" / "cpfr" / "retailer") in p.parents}
    assert KNOWN_MODULES <= retailer_stems
    assert ROOT / "agents" / "retailer" / "agent.py" in {p for p, _ in files}
    assert ROOT / "agents" / "retailer_planner" / "agent.py" in {p for p, _ in files}


@pytest.mark.parametrize("path,package", _scanned_files(), ids=lambda v: str(v))
def test_module_respects_boundary(path, package):
    assert check_source(path.read_text(encoding="utf-8"), package) == []


FORBIDDEN_SNIPPETS = [
    "import cpfr.manufacturer",
    "from cpfr.manufacturer import tools",
    "from cpfr.manufacturer.policy import decide",
    "from cpfr import manufacturer",
    "from ..manufacturer.store import ManufacturerStore",
    "import importlib\nimportlib.import_module('cpfr.manufacturer.store')",
    "import cpfr.data.inject",
    "import cpfr.data.backtest as bt",
    "import cpfr.data.owners.sub",
    "from cpfr.data import build",
    "from cpfr.data import fetch as f",
    "from cpfr.data.inject import truth",
    "from cpfr.data import *",
    "from ..data import owners",
    "from ..data.backtest import mask",
    "import importlib\nimportlib.import_module('cpfr.data.inject')",
    "from importlib import import_module\nimport_module('cpfr.data.fetch')",
    "__import__('cpfr.data.build')",
    "import cpfr.evaluation",
    "import cpfr.evaluation.metrics as m",
    "from cpfr.evaluation import backtest",
    "from cpfr import evaluation",
    "from ..evaluation.metrics import wape",
    "import importlib\nimportlib.import_module('cpfr.evaluation.metrics')",
    "p = 'data/raw/transactions.csv'",
    "p = '/abs/data/manufacturer/manufacturer.duckdb'",
    "from pathlib import Path\np = Path('data') / 'raw'",
    "from pathlib import Path\np = Path(d) / 'manufacturer' / 'x.duckdb'",
    "import os\np = os.path.join(d, 'raw')",
]


@pytest.mark.parametrize("snippet", FORBIDDEN_SNIPPETS)
def test_checker_flags_forbidden_pattern(tmp_path, snippet):
    module = tmp_path / "bad.py"
    module.write_text(snippet + "\n", encoding="utf-8")
    assert check_source(module.read_text(encoding="utf-8"), "cpfr.retailer") != []


def test_checker_passes_clean_module(tmp_path):
    module = tmp_path / "clean.py"
    module.write_text(
        "from pathlib import Path\n"
        "import pandas as pd\n"
        "from cpfr.retailer.store import RetailerStore\n"
        "from . import policy\n"
        "def f(df: pd.DataFrame, products, requester, data_dir):\n"
        "    own = df[df['manufacturer'] == requester]\n"
        "    mine = products[products.manufacturer == requester]\n"
        "    cols = ['upc', 'manufacturer']\n"
        "    return own, mine, cols, Path(data_dir) / 'retailer' / 'retailer.duckdb'\n",
        encoding="utf-8",
    )
    assert check_source(module.read_text(encoding="utf-8"), "cpfr.retailer") == []


def check_no_consensus(source: str) -> list[str]:
    """Flag every line that mentions `consensus` (import of cpfr.retailer.consensus in any form,
    or a consensus path string or path part). Responder code has no reason to name it at all."""
    return [
        f"line {n}: {line.strip()}" for n, line in enumerate(source.splitlines(), 1) if "consensus" in line.lower()
    ]


def _responder_files() -> list[Path]:
    src = ROOT / "src" / "cpfr" / "retailer"
    return [src / f"{m}.py" for m in RESPONDER_MODULES] + sorted((ROOT / "agents" / "retailer").rglob("*.py"))


def test_responder_files_exist():
    assert all(p.exists() for p in _responder_files())
    assert ROOT / "agents" / "retailer" / "agent.py" in _responder_files()


@pytest.mark.parametrize("path", _responder_files(), ids=lambda v: str(v))
def test_responder_never_reaches_consensus(path):
    assert check_no_consensus(path.read_text(encoding="utf-8")) == []


CONSENSUS_SNIPPETS = [
    "import cpfr.retailer.consensus",
    "import cpfr.retailer.consensus as c",
    "from cpfr.retailer import consensus",
    "from cpfr.retailer.consensus import run_consensus",
    "from . import consensus",
    "from .consensus import run_consensus",
    "import importlib\nimportlib.import_module('cpfr.retailer.consensus')",
    "from pathlib import Path\np = Path(data_dir) / 'retailer' / 'consensus'",
    "p = 'data/retailer/consensus/latest.json'",
    "import os\np = os.path.join(d, 'consensus')",
]


@pytest.mark.parametrize("snippet", CONSENSUS_SNIPPETS)
def test_consensus_checker_flags_forbidden_pattern(snippet):
    assert check_no_consensus(snippet + "\n") != []


def test_consensus_checker_passes_clean_module():
    source = (
        "from pathlib import Path\n"
        "from cpfr.retailer import audit, policy\n"
        "from cpfr.retailer.store import RetailerStore\n"
        "def f(data_dir):\n"
        "    return Path(data_dir) / 'retailer' / 'retailer.duckdb'\n"
    )
    assert check_no_consensus(source) == []


STOCKOUT_MODULE = "cpfr.retailer.stockout"


def check_no_stockout(source: str, package: str) -> list[str]:
    """Flag any import of the staff-side stockout module (absolute, relative or dynamic)."""
    return check_source(
        source, package, forbidden_modules={STOCKOUT_MODULE}, forbidden_path_parts=set(), forbidden_path_strings=()
    )


def _responder_files_with_package() -> list[tuple[Path, str]]:
    responders = set(_responder_files())
    return [(p, pkg) for p, pkg in _scanned_files() if p in responders]


def test_responder_package_list_covers_responder_files():
    assert {p for p, _ in _responder_files_with_package()} == set(_responder_files())


@pytest.mark.parametrize("path,package", _responder_files_with_package(), ids=lambda v: str(v))
def test_responder_never_imports_stockout(path, package):
    # The responder server also answers competing manufacturers; store-level stockout
    # estimates are a retailer staff-side tool only.
    assert check_no_stockout(path.read_text(encoding="utf-8"), package) == []


STOCKOUT_SNIPPETS = [
    "import cpfr.retailer.stockout",
    "import cpfr.retailer.stockout as s",
    "from cpfr.retailer import stockout",
    "from cpfr.retailer import stockout as s",
    "from cpfr.retailer.stockout import estimate",
    "from . import stockout",
    "from .stockout import estimate, MAX_GAP_WEEKS",
    "from ..retailer import stockout",
    "import importlib\nimportlib.import_module('cpfr.retailer.stockout')",
    "__import__('cpfr.retailer.stockout')",
]


@pytest.mark.parametrize("snippet", STOCKOUT_SNIPPETS)
def test_stockout_checker_flags_forbidden_pattern(snippet):
    assert check_no_stockout(snippet + "\n", "cpfr.retailer") != []


def test_stockout_checker_passes_clean_module():
    source = (
        "from cpfr.retailer import audit, policy\n"
        "from cpfr.retailer.store import RetailerStore\n"
        "from . import forecast\n"
        "def stockout_free(x):\n"
        "    return x\n"
    )
    assert check_no_stockout(source, "cpfr.retailer") == []


def test_promo_threshold_matches_manufacturer_value():
    # The manufacturer side holds the same constant; each side pins it to 0.5 in its own test.
    assert PROMO_THRESHOLD == 0.5
