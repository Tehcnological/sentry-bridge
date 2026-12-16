"""The independent side must stay independent: nothing under verification/independent/ or the oracle adapters
may import production code or the production test helpers, and expected-value modules may not either."""
import ast
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
PRODUCTION = {"gdl90", "bridge", "uat", "sim", "capture", "sentry_ctl", "ws_probe", "sbcore_ffi", "tools", "tests",
              "test_traffic_semantics", "test_core_parity", "test_sbdecode", "test_uat", "test_bridge"}
INDEPENDENT = sorted((HERE / "independent").glob("*.py")) + sorted((HERE / "oracles").rglob("*.py")) + [
    HERE / "uat_cases.py"]


def imported(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module.split(".")[0]


class TestIndependence(unittest.TestCase):
    def test_independent_modules_import_no_production_code(self):
        self.assertGreaterEqual(len(INDEPENDENT), 5)
        bad = {p.name: sorted(set(imported(p)) & PRODUCTION) for p in INDEPENDENT}
        self.assertEqual({k: v for k, v in bad.items() if v}, {})

    def test_oracle_adapter_includes_only_dump978_and_libc(self):
        text = (HERE / "oracles" / "dump978" / "uat_oracle.c").read_text()
        includes = [line.split()[1] for line in text.splitlines() if line.startswith("#include")]
        self.assertEqual(sorted(includes), sorted(['<stdio.h>', '<string.h>', '<ctype.h>', '"uat_decode.h"']))


if __name__ == "__main__":
    unittest.main()
