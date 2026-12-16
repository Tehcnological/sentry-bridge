"""Defect-injection acceptance suite: every defect in catalog.json must be detected.

    python verification/defects/run.py [--only D01,D02] [--jobs 4] [--report FILE] [--catalog FILE]

For each defect: copy the trusted tree to a temporary directory, apply the defect, build, and run the gates:
  production   tools/run_tests.py (the existing suite; skips are judged by the integrity gate)
  fuzz         fuzz-core 100000 under ASan and UBSan (the existing corruption gate)
  verification verification/run.py (independent checks)
  integrity    verification/integrity/inventory.py check against a snapshot of the trusted tree
  sanitizers   tools/test_sanitizers.py, plain and --verification (ASan and UBSan, as CI runs them)
  ci           CI's lint (-Werror, clang analyzer) and libFuzzer replay, shared with the mutation runner
A defect is detected when any gate fails. An unmodified copy ("baseline") runs first under the same
conditions and must pass every gate, so a flaky gate cannot count as a detection. A defect with an 'expect'
list must also be caught for its intended reason: some failure ("gate:detail") contains one of its entries.
A defect whose tree does not build is a build rejection: no gate ran, so it is neither detected nor missed; it is
reported apart (build_rejected) and fails the run, as an invalid injection. Linux or macOS only.
Exit status 1 unless the baseline builds and passes and every defect builds and is detected as intended.
--catalog runs another catalog (for example a holdout set) whose entries may lack 'expect'; those are reported
as detected, missed or build-rejected.
"""
import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
import importlib.util
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CATALOG = Path(__file__).resolve().parent / "catalog.json"
IGNORE = shutil.ignore_patterns(".git", "build", "dist", "__pycache__", ".venv", ".local-tools", "local-signing",
                                ".claude", ".gradle")
GATES = ("production", "fuzz", "verification", "integrity", "sanitizers", "ci")
# the same gates the mutation runner applies, so a holdout and a mutation run judge with one gate set
_spec = importlib.util.spec_from_file_location("mutation_run", ROOT / "verification" / "mutation" / "run.py")
mutation_run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mutation_run)


def run(cmd, cwd, env, timeout, log):
    with open(log, "w") as fh:
        try:
            return subprocess.run(cmd, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            fh.write("\nTIMEOUT\n")
            return 124


def apply(tree, defect):
    for rel in defect.get("delete", []):
        (tree / rel).unlink()
    for rel, old, new in defect.get("edits", []):
        path = tree / rel
        text = path.read_bytes().decode()
        if text.count(old) != 1:
            raise RuntimeError(f"{defect['id']}: edit for {rel} matches {text.count(old)} times")
        path.write_bytes(text.replace(old, new).encode())


def environment(build):
    return dict(os.environ, PYTHONDONTWRITEBYTECODE="1", SBCORE_LIB=str(build / "libsbcore.so"),
                SBCORE256_LIB=str(build / "libsbcore256.so"), SENTRY_BRIDGE_BIN=str(build / "sentry-bridge"),
                SBDECODE_BIN=str(build / "sbdecode"), SENTRY_JNI_LIB=str(build / "libsbjni.so"),
                ASAN_OPTIONS="halt_on_error=1", UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1")


def build(tree, logdir):
    logdir.mkdir(parents=True, exist_ok=True)
    out = tree / "build" / "a"
    cfg = ["cmake", "-S", str(tree), "-B", str(out), "-DCMAKE_BUILD_TYPE=Release", "-DSB_FUZZ_ASAN=ON"]
    if run(cfg, tree, os.environ, 300, logdir / "cmake.log") or run(
            ["cmake", "--build", str(out), "--parallel", "4"], tree, os.environ, 600, logdir / "build.log"):
        return None
    if sys.platform == "darwin":
        for name in ("libsbcore", "libsbcore256", "libsbjni"):
            dylib = out / f"{name}.dylib"
            if dylib.exists():
                shutil.copy(dylib, out / f"{name}.so")
    return out


def failing(report_path):
    try:
        r = json.loads(Path(report_path).read_text())
    except (OSError, ValueError):
        return []
    return ((r.get("failed") or []) + (r.get("importErrors") or []) + (r.get("missingFromRun") or [])
            + [f"not in manifest: {t}" for t in r.get("notInManifest") or []] + [f"skipped: {t}" for t in r.get("skipped") or []])


def evaluate(defect, base_snapshot, workdir, gates):
    started = time.monotonic()
    tree = workdir / defect["id"]
    logdir = workdir / "logs" / defect["id"]
    logdir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT, tree, ignore=IGNORE)
    result = {"id": defect["id"], "description": defect["description"], "class": defect.get("class"),
              "coordinated": defect.get("coordinated", False), "gates": {}}
    try:
        apply(tree, defect)
    except (OSError, RuntimeError) as error:
        result["error"] = str(error)
        return result
    out = build(tree, logdir)
    if out is None:
        result["build_rejected"] = True   # no gate ran: not a behavioural detection
    else:
        env = environment(out)
        py = sys.executable
        if "production" in gates:
            rc = run([py, "tools/run_tests.py", "--report", str(logdir / "production.json"), "--allow-skips"],
                     tree, env, 1200, logdir / "production.log")
            result["gates"]["production"] = {"failed": rc != 0, "detail": failing(logdir / "production.json")}
        if "fuzz" in gates:
            rc = run([str(out / "fuzz-core"), "100000"], tree, env, 900, logdir / "fuzz.log")
            result["gates"]["fuzz"] = {"failed": rc != 0, "detail": [f"exit {rc}"] if rc else []}
        if "verification" in gates:
            rc = run([py, "verification/run.py", "--report", str(logdir / "verification.json")], tree, env, 900,
                     logdir / "verification.log")
            result["gates"]["verification"] = {"failed": rc != 0, "detail": failing(logdir / "verification.json")}
        if "integrity" in gates:
            rc = run([py, "verification/integrity/inventory.py", "check", "--base", str(base_snapshot), "--report",
                      str(logdir / "integrity.json")], tree, env, 600, logdir / "integrity.log")
            try:
                items = [f"{v['kind']}: {v['item']}" for v in json.loads((logdir / "integrity.json").read_text())]
            except (OSError, ValueError):
                items = ["no report"]
            result["gates"]["integrity"] = {"failed": rc != 0, "detail": items}
        if "sanitizers" in gates:
            failed = [m for m, extra in (("sanitizers", []), ("sanitizers-verification", ["--verification"]))
                      if run([py, "tools/test_sanitizers.py", *extra], tree, env, 1800, logdir / f"{m}.log")]
            result["gates"]["sanitizers"] = {"failed": bool(failed), "detail": failed}
        if "ci" in gates:
            status = mutation_run.ci_gates(tree)   # killed:lint, killed:replay, gate-timeout or survived
            result["gates"]["ci"] = {"failed": status.startswith("killed"),
                                     "detail": [status] if status != "survived" else []}
            if status == "gate-timeout":
                result["gate_timeout"] = True   # not a detection, as in the mutation runner
    result["detected"] = any(g["failed"] for g in result["gates"].values())
    failures = [f"{gate}:{item}" for gate, g in result["gates"].items() if g["failed"]
                for item in (g["detail"] or [""])]
    if "expect" in defect:
        result["as_intended"] = [f for f in failures if any(e in f for e in defect["expect"])][:6]
        result["detected_as_intended"] = bool(result["as_intended"])
    result["detected_by_existing_gates"] = any(result["gates"].get(g, {}).get("failed")
                                              for g in ("production", "fuzz", "sanitizers", "ci"))
    result["seconds"] = round(time.monotonic() - started, 1)
    shutil.rmtree(tree, ignore_errors=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", help="comma-separated defect IDs")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--gates", default=",".join(GATES))
    parser.add_argument("--report", type=Path, default=ROOT / "dist" / "defect-report.json")
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    args = parser.parse_args(argv)
    gates = set(args.gates.split(","))
    defects = json.loads(args.catalog.read_text())["defects"]
    if args.only:
        wanted = set(args.only.split(","))
        defects = [d for d in defects if d["id"] in wanted]
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="sb-defects-"))
    workdir.mkdir(parents=True, exist_ok=True)
    base_snapshot = workdir / "base-snapshot.json"
    base_build = build(ROOT, workdir / "logs") if not os.environ.get("SBCORE_LIB") else None
    env = environment(base_build) if base_build else dict(os.environ)
    subprocess.run([sys.executable, "verification/integrity/inventory.py", "snapshot", "--out", str(base_snapshot)],
                   cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL)
    baseline = evaluate({"id": "baseline", "description": "no defect"}, base_snapshot, workdir, gates)
    if baseline.get("detected") or baseline.get("build_rejected") or "error" in baseline:
        # no detection can count against a gate that already fails; stop before spending the defect runs
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps({"baseline_clean": False, "baseline": baseline}, indent=1) + "\n")
        print("baseline is not clean: " + ("does not build" if baseline.get("build_rejected") else
                                           json.dumps({g: v["detail"] for g, v in baseline["gates"].items() if v["failed"]})))
        return 1
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(lambda d: evaluate(d, base_snapshot, workdir, gates), defects))
    build_rejected = [r["id"] for r in results if r.get("build_rejected")]
    undetected = [r["id"] for r in results if not r.get("detected") and not r.get("build_rejected")]
    wrong_reason = [r["id"] for r in results if r.get("detected") and r.get("detected_as_intended") is False]
    report = {"baseline_clean": True, "baseline": baseline,
              "defects": results, "total": len(results), "detected": sum(1 for r in results if r.get("detected")),
              "build_rejected": build_rejected,
              "detected_by_existing_gates": sum(1 for r in results if r.get("detected_by_existing_gates")),
              "undetected": undetected, "detected_for_another_reason": wrong_reason, "gates": sorted(gates),
              "catalog": str(args.catalog)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1) + "\n")
    for r in results:
        hit = [g for g, v in r["gates"].items() if v["failed"]]
        why = "" if "detected_as_intended" not in r or r.get("build_rejected") else (" as intended" if r["detected_as_intended"] else
                                                          " BUT NOT FOR ITS INTENDED REASON")
        verdict = "DETECTED" if r.get("detected") else "BUILD REJECTED (no gate ran)" if r.get("build_rejected") else "MISSED"
        print(f"{r['id']}: {verdict} by {', '.join(hit) or 'nothing'}{why}"
              f"{' (' + r['error'] + ')' if 'error' in r else ''}")
    print(f"baseline clean: {report['baseline_clean']}; detected {report['detected']}/{report['total']}; "
          f"build rejected: {build_rejected or 'none'}; existing gates alone {report['detected_by_existing_gates']}/{report['total']}; "
          f"for another reason: {wrong_reason or 'none'}")
    return 0 if not undetected and not wrong_reason and not build_rejected else 1


if __name__ == "__main__":
    sys.exit(main())
