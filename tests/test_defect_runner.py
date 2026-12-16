"""Known answers for verification/defects/run.py: a defect whose tree does not build is a build rejection, not a
detection (no gate ran), and the report and exit status say so."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("defect_run", ROOT / "verification" / "defects" / "run.py")
defects = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(defects)


class Patch:
    """Replace module attributes for one block."""

    def __init__(self, **attrs):
        self.attrs = attrs

    def __enter__(self):
        self.saved = {k: getattr(defects, k) for k in self.attrs}
        for k, v in self.attrs.items():
            setattr(defects, k, v)

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            setattr(defects, k, v)


class BuildRejection(unittest.TestCase):
    def test_a_tree_that_does_not_build_is_rejected_not_detected(self):
        copy = type("S", (), {"copytree": staticmethod(lambda src, dst, **_: Path(dst).mkdir(parents=True)),
                              "rmtree": staticmethod(lambda *a, **k: None)})
        with Patch(build=lambda tree, logdir: None, shutil=copy):
            r = defects.evaluate({"id": "D1", "description": "breaks the build", "expect": ["verification:"]},
                                 None, Path(tempfile.mkdtemp()), set(defects.GATES))
        self.assertTrue(r["build_rejected"])
        self.assertFalse(r["detected"])
        self.assertNotIn("build", r["gates"])                 # no gate ran
        self.assertFalse(r["detected_by_existing_gates"])
        self.assertFalse(r["detected_as_intended"])

    def run_main(self, results):
        """main() over a two-entry catalog (no 'expect', as a holdout catalog) with evaluate() replaced."""
        d = Path(tempfile.mkdtemp())
        catalog, report = d / "catalog.json", d / "report.json"
        catalog.write_text(json.dumps({"defects": [{"id": i, "description": i} for i in results if i != "baseline"]}))
        no_run = type("P", (), {"run": staticmethod(lambda *a, **k: None), "DEVNULL": None})
        with Patch(build=lambda *a: Path("."), subprocess=no_run, evaluate=lambda defect, *a: dict(results[defect["id"]], id=defect["id"])):
            rc = defects.main(["--catalog", str(catalog), "--report", str(report), "--workdir", str(d / "w")])
        return rc, json.loads(report.read_text())

    CLEAN = {"gates": {"production": {"failed": False, "detail": []}}, "detected": False}
    CAUGHT = {"gates": {"verification": {"failed": True, "detail": ["x"]}}, "detected": True}
    REJECTED = {"gates": {}, "build_rejected": True, "detected": False}

    def test_the_report_counts_build_rejections_apart_and_the_run_fails(self):
        rc, report = self.run_main({"baseline": self.CLEAN, "R1": self.REJECTED, "R2": self.CAUGHT})
        self.assertEqual(rc, 1)
        self.assertEqual((report["detected"], report["total"]), (1, 2))
        self.assertEqual(report["build_rejected"], ["R1"])
        self.assertEqual(report["undetected"], [])

    def test_every_defect_detected_by_a_gate_passes(self):
        rc, report = self.run_main({"baseline": self.CLEAN, "R1": self.CAUGHT, "R2": self.CAUGHT})
        self.assertEqual((rc, report["detected"], report["build_rejected"]), (0, 2, []))

    def test_a_baseline_that_does_not_build_is_not_clean(self):
        rc, report = self.run_main({"baseline": self.REJECTED, "R1": self.CAUGHT})
        self.assertEqual(rc, 1)
        self.assertFalse(report["baseline_clean"])


if __name__ == "__main__":
    unittest.main()
