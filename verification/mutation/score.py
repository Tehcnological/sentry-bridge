"""Score mutation reports against the critical-code scope (scope.json).

    python verification/mutation/score.py REPORT.json [REPORT.json ...] [--proposed PROPOSED.json]

Each mutant is attributed to the top-level function (C) or top-level def/class (Python) that contains its line;
lines before the first function count as "(top)". A function is critical unless scope.json lists it as
non-critical. Scores, each over scored mutants (stillborn excluded):
  raw       every equivalent mutant counts as a survivor
  approved  mutants in equivalent.json (status "equivalent") are excluded
  proposed  also excludes the mutants listed in --proposed (owner decision pending)
Targets: 95% for critical code, 90% overall (policy.json thresholds are separate and only rise).
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
_C_HEAD = re.compile(r"(\w+)\s*\(")


def functions(path):
    """Line number -> containing top-level function name."""
    lines = Path(path).read_text(encoding="utf-8").split("\n")
    out, cur = {}, "(top)"
    for i, line in enumerate(lines, 1):
        if path.suffix == ".py":
            m = re.match(r"(?:async\s+)?def\s+(\w+)|class\s+(\w+)", line)
            if m:
                cur = m.group(1) or m.group(2)
        elif line and not line[0].isspace() and line[0] not in "#/}*" and "(" in line \
                and not line.rstrip().endswith(";"):
            m = _C_HEAD.search(line)
            if m:
                cur = m.group(1)
        out[i] = cur
    return out


def function_hash(path, name):
    """SHA-256 of the lines functions() attributes to name. An approved equivalence is bound to it (and to the
    functions its argument depends on): any edit there retires the approval until it is reviewed again."""
    path = Path(path)
    fn = functions(path)
    lines = path.read_text(encoding="utf-8").split("\n")
    body = [l for i, l in enumerate(lines, 1) if fn[i] == name]
    # no line belongs to name (misspelt, or a Python method, which belongs to its top-level class): never valid
    return hashlib.sha256("\n".join(body).encode()).hexdigest() if body else None


def equivalence_valid(entry, root=ROOT):
    """Whether an equivalent.json entry still describes the code: its function and every function in
    depends_on hash as when it was approved."""
    path = root / entry["file"]
    bound = {entry["function"]: entry["function_sha256"], **entry.get("depends_on", {})}
    return all(h is not None and function_hash(path, name) == h for name, h in bound.items())


def tally(reports, proposed=frozenset(), root=ROOT):
    scope = json.loads((HERE / "scope.json").read_text())["non_critical"]
    acc = {}
    for report in reports:
        rel = report["summary"]["file"]
        fn = functions(root / rel)
        non_critical = scope.get(rel, {})
        for r in report["results"]:
            if r["status"] == "stillborn":
                continue
            name = fn.get(r["line"], "(top)")
            klass = "non-critical" if name in non_critical else "critical"
            killed = r["status"].startswith("killed")
            approved_eq = r["status"] == "equivalent"
            proposed_eq = (rel, r["line"], r.get("col"), r["op"]) in proposed
            for bucket in (klass, "overall", f"{rel}:{klass}", f"{rel}:{name}"):
                a = acc.setdefault(bucket, {"scored": 0, "killed": 0, "approved_eq": 0, "proposed_eq": 0})
                a["scored"] += 1
                a["killed"] += killed
                a["approved_eq"] += approved_eq
                a["proposed_eq"] += proposed_eq and not killed and not approved_eq
    for a in acc.values():
        a["raw"] = a["killed"] / a["scored"]
        n = a["scored"] - a["approved_eq"]
        a["approved"] = a["killed"] / n if n else 1.0
        n -= a["proposed_eq"]
        a["proposed"] = a["killed"] / n if n else 1.0
    return acc


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("reports", nargs="+", type=Path)
    p.add_argument("--proposed", type=Path, help='{"proposed": [{"file", "line", "col", "op", ...}]}')
    p.add_argument("--functions", action="store_true", help="also list every function")
    args = p.parse_args(argv)
    proposed = set()
    if args.proposed:
        proposed = {(e["file"], e["line"], e.get("col"), e["op"])
                    for e in json.loads(args.proposed.read_text())["proposed"]}
    acc = tally([json.loads(r.read_text()) for r in args.reports], proposed)
    keys = ["critical", "non-critical", "overall"] + sorted(k for k in acc if ":" in k and k.count(":") == 1
                                                             and k.split(":")[1] in ("critical", "non-critical"))
    if args.functions:
        keys += sorted((k for k in acc if ":" in k and k.split(":")[1] not in ("critical", "non-critical")),
                       key=lambda k: acc[k]["raw"])
    print(f"{'scope':48} {'scored':>6} {'killed':>6} {'raw':>7} {'approved':>8} {'proposed':>8}")
    for k in keys:
        if k in acc:
            a = acc[k]
            print(f"{k:48} {a['scored']:6} {a['killed']:6} {a['raw']:7.1%} {a['approved']:8.1%} {a['proposed']:8.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
