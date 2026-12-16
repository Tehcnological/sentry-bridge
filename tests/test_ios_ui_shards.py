"""tools/ios_ui_shards.py: the shard split keeps every test, and balances as well as an exhaustive search."""
import itertools
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ios_ui_shards  # noqa: E402


class TestShards(unittest.TestCase):
    def test_matches_brute_force_and_keeps_every_test(self):
        rng = random.Random(7)
        for n in range(1, 11):
            d = {f"test{i}": rng.uniform(10, 400) for i in range(n)}
            shard1 = ios_ui_shards.balance(d)
            self.assertLessEqual(set(shard1), set(d))
            got = max(sum(d[k] for k in shard1), sum(d.values()) - sum(d[k] for k in shard1))
            best = min(max(sum(d[k] for k in c), sum(d.values()) - sum(d[k] for k in c))
                       for r in range(n + 1) for c in itertools.combinations(d, r))
            self.assertAlmostEqual(got, best, places=6)

    def test_skipped_tests_never_go_to_shard_1_and_medians_are_used(self):
        runs = [[{"name": "testA()", "seconds": 100, "result": "Passed"}, {"name": "testB", "seconds": 10, "result": "Passed"},
                 {"name": "testLite", "seconds": 0, "result": "Skipped"}],
                [{"name": "testA", "seconds": 300, "result": "Passed"}, {"name": "testB", "seconds": 30, "result": "Passed"}],
                [{"name": "testA", "seconds": 200, "result": "Passed"}, {"name": "testB", "seconds": 20, "result": "Passed"}]]
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, r in enumerate(runs):
                p = Path(tmp) / f"{i}.json"
                p.write_text(json.dumps(r))
                paths.append(str(p))
            durations, skipped = ios_ui_shards.load(paths)
        self.assertEqual(durations, {"testA": 200, "testB": 20})
        self.assertEqual(skipped, {"testLite"})
        self.assertNotIn("testLite", ios_ui_shards.balance(durations))


if __name__ == "__main__":
    unittest.main()
