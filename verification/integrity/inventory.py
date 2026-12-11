"""Test-integrity inventory: what the verification currently consists of, and what a candidate changed.

    python verification/integrity/inventory.py snapshot [--out FILE]
    python verification/integrity/inventory.py check --base BASE.json [--approvals FILE] [--report FILE]

A snapshot records every test ID (tests/ and verification/checks/), the direct assertion count, the loosest
tolerance and the skip markers of each test, the SHA-256 of every protected file (verification/policy.json),
and the policy thresholds. `check` compares the working tree with a snapshot taken from the trusted base and
lists violations: removed tests, fewer assertions, looser tolerances, new skips, lowered thresholds, and
protected files changed without an approval. In CI the base snapshot comes from the base commit, so a
candidate cannot rewrite the yardstick it is measured with (verification/ARCHITECTURE.md).
"""
import argparse
import ast
import fnmatch
import hashlib
import inspect
import json
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # the tree inspected; --root changes it (the tool may come from the base)


def _suites():
    return {"tests": ROOT / "tests", "verification": ROOT / "verification" / "checks"}
ASSERT_NAMES = ("assert", "fail")
SKIP_NAMES = {"skip", "skipIf", "skipUnless", "skipTest", "expectedFailure"}


def _tests(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _tests(item)
        else:
            yield item


def _function_facts(func):
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    except (OSError, TypeError, SyntaxError):
        return {"asserts": -1, "skips": 0, "places_min": None, "delta_max": None}
    asserts = skips = 0
    places, deltas = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            asserts += 1
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name.startswith(ASSERT_NAMES):
                asserts += 1
            if name in SKIP_NAMES:
                skips += 1
            for kw in node.keywords:
                if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, (int, float)):
                    if kw.arg == "places":
                        places.append(kw.value.value)
                    elif kw.arg in ("delta", "abs_tol", "rel_tol"):
                        deltas.append(kw.value.value)
    fn = tree.body[0] if tree.body else None
    for dec in getattr(fn, "decorator_list", []):
        target = dec.func if isinstance(dec, ast.Call) else dec
        if (target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")) in SKIP_NAMES:
            skips += 1
    return {"asserts": asserts, "skips": skips, "places_min": min(places) if places else None,
            "delta_max": max(deltas) if deltas else None}


def _class_skips(cls):
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(cls)))
    except (OSError, TypeError, SyntaxError):
        return 0
    count = 0
    for dec in tree.body[0].decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if (target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")) in SKIP_NAMES:
            count += 1
    return count


def test_facts():
    out = {}
    for suite_name, start in _suites().items():
        top = start
        sys.path.insert(0, str(top))
        if suite_name == "verification":
            sys.path.insert(0, str(ROOT / "verification"))
        for test in _tests(unittest.defaultTestLoader.discover(str(start), top_level_dir=str(top))):
            tid = test.id()
            if tid.startswith("unittest.loader"):
                out[f"{suite_name}:{tid}"] = {"import_error": True}
                continue
            method = getattr(type(test), test._testMethodName)
            facts = _function_facts(method)
            facts["skips"] += sum(_class_skips(c) for c in type(test).__mro__ if c.__module__ == type(test).__module__)
            out[f"{suite_name}:{tid}"] = facts
    return out


SKIP_DIRS = {".git", "build", "dist", "__pycache__", ".venv", ".local-tools", "local-signing", ".claude", ".gradle"}


def _all_files():
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if path.is_file() and not SKIP_DIRS.intersection(rel.parts):
            yield rel.as_posix()


def protected_files(policy):
    files = {}
    for rel in sorted(_all_files()):
        if rel == "verification/integrity/manifest.json":
            continue
        if any(fnmatch.fnmatch(rel, pattern.replace("**", "*")) for pattern in policy["protected_paths"]):
            path = ROOT / rel
            if path.is_file():
                files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def snapshot():
    policy = json.loads((ROOT / "verification" / "policy.json").read_text())
    tests = test_facts()
    return {"tests": tests, "protected": protected_files(policy), "thresholds": policy["thresholds"],
            "verification_checks": sorted(k.split(":", 1)[1] for k in tests if k.startswith("verification:"))}


def _numbers(prefix, value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _numbers(f"{prefix}.{k}", v)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield prefix, value


def check(base, cand, approvals):
    v = []
    for tid, facts in base["tests"].items():
        now = cand["tests"].get(tid)
        if now is None:
            v.append(("removed-test", tid))
            continue
        if now.get("import_error"):
            v.append(("import-error", tid))
            continue
        if now["asserts"] < facts["asserts"]:
            v.append(("fewer-assertions", f"{tid}: {facts['asserts']} -> {now['asserts']}"))
        if now["skips"] > facts["skips"]:
            v.append(("skip-added", tid))
        if facts["places_min"] is not None and (now["places_min"] is None or now["places_min"] < facts["places_min"]):
            v.append(("tolerance-loosened", f"{tid}: places {facts['places_min']} -> {now['places_min']}"))
        if facts["delta_max"] is not None and now["delta_max"] is not None and now["delta_max"] > facts["delta_max"]:
            v.append(("tolerance-loosened", f"{tid}: delta {facts['delta_max']} -> {now['delta_max']}"))
    for tid, facts in cand["tests"].items():
        if facts.get("import_error"):
            v.append(("import-error", tid))
        elif tid not in base["tests"] and facts["skips"]:
            v.append(("new-test-skipped", tid))
    base_n, cand_n = dict(_numbers("thresholds", base["thresholds"])), dict(_numbers("thresholds", cand["thresholds"]))
    for key, value in base_n.items():
        if key not in cand_n or cand_n[key] < value:
            v.append(("threshold-lowered", f"{key}: {value} -> {cand_n.get(key)}"))
    approved = set(approvals)
    for rel in sorted(set(base["protected"]) | set(cand["protected"])):
        if base["protected"].get(rel) != cand["protected"].get(rel) and rel not in approved:
            kind = "protected-removed" if rel not in cand["protected"] else (
                "protected-added" if rel not in base["protected"] else "protected-changed")
            v.append((kind, rel))
    return v


def main(argv=None):
    global ROOT
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, help="tree to inspect (default: the tree this file is in)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("--out", type=Path)
    c = sub.add_parser("check")
    c.add_argument("--base", type=Path, required=True)
    c.add_argument("--approvals", type=Path, help="JSON list of protected paths the owner approved in this change")
    c.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    if args.root:
        ROOT = args.root.resolve()
        sys.path.insert(0, str(ROOT))
    if args.cmd == "snapshot":
        text = json.dumps(snapshot(), indent=1, sort_keys=True) + "\n"
        if args.out:
            args.out.write_text(text)
        else:
            sys.stdout.write(text)
        return 0
    approvals = json.loads(args.approvals.read_text()) if args.approvals else []
    violations = check(json.loads(args.base.read_text()), snapshot(), approvals)
    if args.report:
        args.report.write_text(json.dumps([{"kind": k, "item": i} for k, i in violations], indent=1) + "\n")
    for kind, item in violations:
        print(f"{kind}: {item}")
    print(f"{len(violations)} integrity violation(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
