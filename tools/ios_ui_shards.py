"""Balance the Sideload iOS UI shards from measured test durations.

    python tools/ios_ui_shards.py DURATIONS.json [DURATIONS.json ...]

Each file is the ios-ui-durations artifact of a CI run (shard 1 and shard 2 of the same commit, or several
runs): a list of {"name", "seconds", "result"}. A test's duration is its median over the files. Tests that
are skipped in the Sideload build (Lite-only) stay in shard 2, whose skip count CI checks. Prints the
UI_SHARD_1 list for .github/workflows/ci.yml and the predicted shard totals. Every test still runs in exactly
one shard: shard 1 runs the listed tests, shard 2 everything else.
"""
import json
import statistics
import sys


def load(paths):
    seconds, skipped = {}, set()
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            for t in json.load(fh):
                name = t["name"].removesuffix("()")
                if t.get("result") == "Skipped":
                    skipped.add(name)
                elif t.get("seconds") is not None:
                    seconds.setdefault(name, []).append(float(t["seconds"]))
    return {k: statistics.median(v) for k, v in seconds.items()}, skipped


def balance(durations):
    """Two shards with the smallest larger total: exact over subsets for up to 24 tests, else greedy (LPT)."""
    names = sorted(durations, key=lambda n: (-durations[n], n))
    total = sum(durations.values())
    if len(names) <= 24:
        best = None
        for mask in range(1 << (len(names) - 1)):   # the longest test stays in shard 2: halves the search
            s1 = sum(durations[n] for i, n in enumerate(names[1:]) if mask >> i & 1)
            worst = max(s1, total - s1)
            if best is None or worst < best[0]:
                best = (worst, mask)
        shard1 = [n for i, n in enumerate(names[1:]) if best[1] >> i & 1]
    else:
        shard1, s1, s2 = [], 0.0, 0.0
        for n in names:
            if s1 <= s2:
                shard1.append(n)
                s1 += durations[n]
            else:
                s2 += durations[n]
    return sorted(shard1)


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    durations, skipped = load(argv)
    shard1 = balance(durations)
    s1 = sum(durations[n] for n in shard1)
    s2 = sum(durations.values()) - s1
    print("UI_SHARD_1: >-\n    " + " ".join(shard1))
    print(f"predicted test time: shard 1 {s1 / 60:.1f} min, shard 2 {s2 / 60:.1f} min "
          f"({len(shard1)} and {len(durations) - len(shard1)} tests, plus {len(skipped)} skipped in shard 2)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
