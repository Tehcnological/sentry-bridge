"""Run the independent verification checks (verification/checks) with a machine-readable report.

    python verification/run.py [--report PATH] [-k PATTERN]

Fails closed: any failure, error or skip fails, and so does a run whose set of test IDs differs from
verification/integrity/manifest.json (a check that disappears or was never registered is not a pass).
Needs the C core (SBCORE_LIB or a C compiler), pyModeS, reedsolo, and network access the first time the
dump978 oracle is fetched (cached under build/oracles or SB_ORACLE_CACHE).
"""
import argparse
import json
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "checks"))


def _flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _flatten(item)
        else:
            yield item


def test_ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_ids(item)
        else:
            yield item.id()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--report", type=Path, default=ROOT / "dist" / "verification-report.json")
    parser.add_argument("-k", dest="pattern", help="run only test IDs containing this text (never for gating)")
    args = parser.parse_args(argv)
    started = time.monotonic()
    suite = unittest.defaultTestLoader.discover(str(HERE / "checks"), top_level_dir=str(HERE / "checks"))
    ids = sorted(test_ids(suite))
    broken = [i for i in ids if i.startswith("unittest.loader")]
    if args.pattern:
        suite = unittest.TestSuite(t for t in _flatten(suite) if args.pattern in t.id())
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    manifest = json.loads((HERE / "integrity" / "manifest.json").read_text())["verification_checks"]
    missing, unregistered = sorted(set(manifest) - set(ids)), sorted(set(ids) - set(manifest))
    passed = (result.wasSuccessful() and result.testsRun > 0 and not result.skipped and not broken
              and (args.pattern or (not missing and not unregistered)))
    report = {"passed": bool(passed), "testsRun": result.testsRun,
              "failed": [t.id() for t, _ in result.failures + result.errors],
              "skipped": [t.id() for t, _ in result.skipped], "importErrors": broken,
              "missingFromRun": missing, "notInManifest": unregistered, "filtered": bool(args.pattern),
              "seconds": round(time.monotonic() - started, 2)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    if missing or unregistered:
        print(f"Manifest mismatch: missing {missing}, not registered {unregistered}", file=sys.stderr)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
