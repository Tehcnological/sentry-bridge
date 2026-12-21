"""Mutation testing for the C core and the Python protocol modules, with before/after suites.

    python verification/mutation/run.py FILE [--sample N --seed S | --all] [--jobs 4] [--report PATH]

Mutants come from simple source operators (relational boundary and negation, arithmetic swap, integer
constant +/-1, logical and/or swap) in code only: never in comments, docstrings, strings, C character
constants or C preprocessor lines. tests/test_mutation_runner.py holds the known answers. Each mutant is applied to a private copy of the tree, built when it is a
C file, and run against two suites:
  existing      the production modules that exercise the protocol code (tests/)
  verification  existing + the independent checks (verification/run.py)
so the report shows what the new verification adds. A C mutant that survives both also meets the rest of
CI's memory-safety gates (ci_gates: the lint job's warnings-as-errors build and clang static analyzer, and the
libFuzzer job's deterministic replay, tools/libfuzzer/replay.sh), unless --no-ci-gates. A mutant listed in equivalent.json (file, function, line
text, column and operator, with a written reason, bound to the SHA-256 of its function and of the functions its
argument depends on) is reported as equivalent; nothing else is. An entry whose function or dependencies have
changed is stale: the mutant counts as a survivor and is flagged for review. The summary gives the raw score
(equivalents counted as survivors) and the approved score (approved equivalents excluded).
"""
import argparse
import concurrent.futures
import hashlib
import json
import queue
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
EXISTING = ["test_core_parity", "test_traffic_semantics", "test_sbdecode", "test_uat", "test_bridge_uat",
            "test_firmware_common", "test_bridge", "test_ownship_policy"]
IGNORE = shutil.ignore_patterns(".git", "build", "dist", "__pycache__", ".venv", ".local-tools", "local-signing",
                                ".claude", ".gradle")

C_OPS = [
    ("rel_boundary", r"(?<![<>=!-])<(?![<=])", "<="), ("rel_boundary", r"(?<![<>=!-])>(?![>=])", ">="),
    ("rel_boundary", r"<=", "<"), ("rel_boundary", r">=", ">"),
    ("rel_negate", r"==", "!="), ("rel_negate", r"!=", "=="),
    ("arith", r"(?<=[\w)\]] )\+(?= [\w(])", "-"), ("arith", r"(?<=[\w)\]] )-(?= [\w(])", "+"),
    ("arith", r"(?<=[\w)\]] )\*(?= [\w(])", "/"),
    ("logic", r"&&", "||"), ("logic", r"\|\|", "&&"),
]
PY_OPS = [
    ("rel_boundary", r"(?<![<>=!])<(?![<=])", "<="), ("rel_boundary", r"(?<![<>=!-])>(?![>=])", ">="),
    ("rel_boundary", r"<=", "<"), ("rel_boundary", r">=", ">"),
    ("rel_negate", r"==", "!="), ("rel_negate", r"!=", "=="),
    ("arith", r"(?<=[\w)\]] )\+(?= [\w(])", "-"), ("arith", r"(?<=[\w)\]] )-(?= [\w(])", "+"),
    ("arith", r"(?<=[\w)\]] )\*(?= [\w(])", "/"),
    ("logic", r"\band\b", "or"), ("logic", r"\bor\b", "and"),
]
CONST = re.compile(r"(?<![\w.])(\d+)(?![\w.])")


def c_code(line, in_comment):
    """The line with comments, strings and character constants blanked (same length), and whether a block
    comment is still open at its end. One left-to-right scan, so "//" in a string or a quote in a comment
    is read correctly."""
    out, i, n = list(line), 0, len(line.rstrip("\n"))
    while i < n:
        if in_comment:
            j = line.find("*/", i, n)
            j = n if j < 0 else j + 2
            in_comment = j == n and not line.startswith("*/", n - 2)
            out[i:j] = " " * (j - i)
            i = j
        elif line.startswith("//", i):
            out[i:n] = " " * (n - i)
            i = n
        elif line.startswith("/*", i):
            out[i:i + 2] = "  "
            in_comment, i = True, i + 2
        elif line[i] in "\"'":
            j = i + 1
            while j < n and line[j] != line[i]:
                j += 2 if line[j] == "\\" else 1
            j = min(j + 1, n)
            out[i:j] = " " * (j - i)
            i = j
        else:
            i += 1
    return "".join(out), in_comment


STRING_START = re.compile(r"(?i)(?<![\w])([rbuf]{0,2})(['\"])")


def py_code(line):
    """The code of one Python line with comments and string literals blanked (same length), except the
    expressions inside f-string replacement fields, which are code (their format specs are blanked)."""
    out, i, n = list(line), 0, len(line.rstrip("\n"))
    while i < n:
        if line[i] == "#":
            out[i:n] = " " * (n - i)
            break
        m = STRING_START.match(line, i) if (i == 0 or not (line[i - 1].isalnum() or line[i - 1] == "_")) else None
        if not m or (line[i] not in "'\"" and not m.group(1)):
            i += 1
            continue
        prefix, q = m.group(1).lower(), m.group(2)
        j, start = m.end(), m.start(2)   # the prefix letters stay: "+ f'..'" is still an operand
        keep = []   # spans inside the literal that are code
        while j < n and line[j] != q:
            if line[j] == "\\":
                j += 2
            elif "f" in prefix and line.startswith("{{", j):
                j += 2
            elif "f" in prefix and line[j] == "{":
                k, depth = j + 1, 0
                while k < n and not (depth == 0 and line[k] in "}:!" and not line.startswith("!=", k)):
                    if line[k] in "([{":
                        depth += 1
                    elif line[k] in ")]}":
                        depth -= 1
                    elif line[k] in "'\"" and line[k] != q:   # a nested string: not code
                        e = line.find(line[k], k + 1)
                        k = n if e < 0 else e
                    k += 1
                keep.append((j + 1, k))
                while k < n and line[k] != "}":
                    k += 1
                j = k + 1
            else:
                j += 1
        end = min(j + 1, n)
        for k in range(start, end):
            if not any(a <= k < b for a, b in keep):
                out[k] = " "
        for a, b in keep:   # nested strings inside a replacement field
            seg = re.sub(r"'[^']*'|\"[^\"]*\"", lambda x: " " * len(x.group(0)), line[a:b])
            out[a:b] = seg
        i = end
    return "".join(out)


def sites(path):
    lines = path.read_text().splitlines(keepends=True)
    is_c = path.suffix in (".c", ".h")
    ops = C_OPS if is_c else PY_OPS
    out = []
    in_doc = False
    in_comment = False   # inside a C block comment that spans lines
    for i, line in enumerate(lines):
        s = line.strip()
        if not is_c and s.count('"""') == 1:
            in_doc = not in_doc
            continue
        if is_c:
            code, in_comment = c_code(line, in_comment)
            if not code.strip() or code.strip().startswith("#"):
                continue
        else:
            if in_doc or not s or s.startswith(("#", '"""')):
                continue
            code = py_code(line)
        for name, rx, rep in ops:
            for m in re.finditer(rx, code):
                out.append((i, m.start(), m.end(), rep, f"{name} {m.group(0)}->{rep}"))
        for m in CONST.finditer(code):
            v = int(m.group(1))
            for nv in (v + 1, v - 1):
                if nv >= 0:
                    out.append((i, m.start(), m.end(), str(nv), f"const {v}->{nv}"))
    return lines, out


def apply(lines, mutant):
    """The source with one mutant applied: mutant = (line index, start, end, replacement, label)."""
    i, a, b, rep, _ = mutant
    mutated = lines[:]
    mutated[i] = lines[i][:a] + rep + lines[i][b:]
    return "".join(mutated)


def key(mutant):
    """A mutant's identity in reports: 1-based line and column, and the operator label."""
    return mutant[0] + 1, mutant[1] + 1, mutant[4]


def resume_match(picked, previous_results, candidates=None):
    """For each picked mutant, its result in an earlier report, or None. Matched by (line, col, op). A result
    without a column (older reports) is used only when the file has exactly one site with that line and
    operator (candidates: every site, default the picked ones), since it cannot say which one it was."""
    exact = {(r["line"], r.get("col"), r["op"]): r for r in previous_results}
    no_col = {(r["line"], r["op"]): r for r in previous_results if r.get("col") is None}
    sites_per = {}
    for m in candidates if candidates is not None else picked:
        line, _, op = key(m)
        sites_per[(line, op)] = sites_per.get((line, op), 0) + 1
    out = []
    for m in picked:
        line, col, op = key(m)
        hit = exact.get((line, col, op))
        if hit is None and sites_per.get((line, op)) == 1:
            hit = no_col.get((line, op))
        out.append(hit)
    return out


def run_suite(tree, env, modules, with_verification, sanitizers=False):
    """sanitizers: also run the existing CI gate tools/test_sanitizers.py (ASan and UBSan over the C core), as
    the required CI check does, so a C mutant that only corrupts memory is judged as CI would judge it."""
    if modules:
        r = subprocess.run([sys.executable, "-m", "unittest", *modules], cwd=tree / "tests", env=env,
                           capture_output=True, text=True, timeout=600)
        if r.returncode:
            return "killed:existing"
    if modules and sanitizers:
        r = subprocess.run([sys.executable, "tools/test_sanitizers.py"], cwd=tree, capture_output=True, text=True,
                           timeout=900)
        if r.returncode:
            return "killed:sanitizers"
    if with_verification:
        r = subprocess.run([sys.executable, "verification/run.py", "--report", str(tree / "dist" / "v.json")],
                           cwd=tree, env=env, capture_output=True, text=True, timeout=600)
        if r.returncode:
            return "killed:verification"
        if sanitizers:   # the CI Verification job also runs the checks under ASan and UBSan
            r = subprocess.run([sys.executable, "tools/test_sanitizers.py", "--verification"], cwd=tree,
                               capture_output=True, text=True, timeout=900)
            if r.returncode:
                return "killed:verification"
    return "survived"


CI_GATES = True
LINT_FILES = ["core/sbcore.c", "cli/sbdecode.c", "cli/sentry_bridge.c", "firmware/common/fw_bridge.c"]


def ci_gates(tree):
    """The CI gates beyond the suites, as .github/workflows/ci.yml runs them: a C mutant that only one of them
    catches is killed as CI would kill it. Lint (warnings as errors, then the clang static analyzer with findings
    as errors), then the libFuzzer job's replay (committed corpus, every prefix, ThreadSanitizer)."""
    lint = [["cmake", "-S", ".", "-B", "build/lint", "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_C_FLAGS=-Werror"],
            ["cmake", "--build", "build/lint", "--parallel", "2"]]
    lint += [["clang", "--analyze", "-std=c99", "-Icore", "-Xclang", "-analyzer-werror", f, "-o", "/dev/null"]
             for f in LINT_FILES]
    try:
        for cmd in lint:
            if subprocess.run(cmd, cwd=tree, capture_output=True, timeout=900).returncode:
                return "killed:lint"
        r = subprocess.run(["sh", "tools/libfuzzer/replay.sh"], cwd=tree, capture_output=True, timeout=3600,
                           env=dict(os.environ, OUT=str(tree / "build" / "replay")))
    except subprocess.TimeoutExpired:
        return "gate-timeout"   # a slow machine is not a CI failure: scored as a survivor, reported apart
    return "killed:replay" if r.returncode else "survived"


def worker_tree(workdir, n):
    tree = workdir / f"w{n}"
    if not tree.exists():
        shutil.copytree(ROOT, tree, ignore=IGNORE)
        subprocess.run(["cmake", "-S", str(tree), "-B", str(tree / "build" / "m"), "-DCMAKE_BUILD_TYPE=Release"],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["cmake", "--build", str(tree / "build" / "m"), "--parallel", "2"], check=True,
                       stdout=subprocess.DEVNULL)
    return tree


def _env(build):
    return dict(os.environ, PYTHONDONTWRITEBYTECODE="1", SBCORE_LIB=str(build / "libsbcore.so"),
                SBCORE256_LIB=str(build / "libsbcore256.so"), SENTRY_BRIDGE_BIN=str(build / "sentry-bridge"),
                SBDECODE_BIN=str(build / "sbdecode"), SENTRY_JNI_LIB=str(build / "libsbjni.so"))


def baseline(workdir, sanitizers=False):
    """The unmutated tree must pass both suites (and the sanitizer gate for a C file), or every mutant would
    count as killed."""
    tree = worker_tree(workdir, "base")
    env = _env(tree / "build" / "m")
    return (run_suite(tree, env, EXISTING, False, sanitizers) == "survived"
            and run_suite(tree, env, [], True, sanitizers) == "survived"
            and (not (sanitizers and CI_GATES) or ci_gates(tree) == "survived"))


SLOTS = queue.Queue()
CHECKPOINT_LOCK = threading.Lock()


def evaluate(job):
    n = SLOTS.get()   # each worker tree is used by one mutant at a time
    try:
        return _evaluate(job, n)
    finally:
        SLOTS.put(n)


def _evaluate(job, n):
    workdir, rel, lines, mutant, previous = job
    line, col, label = key(mutant)
    entry = {"line": line, "col": col, "op": label, "text": lines[mutant[0]].strip()}
    if previous and previous.get("existing", previous["status"]) != "survived":
        return dict(entry, status=previous["status"], existing=previous.get("existing", previous["status"]))
    tree = worker_tree(workdir, n)
    path = tree / rel
    # The unmutated file comes from the source tree, not the worker tree, so a mutant left behind by an
    # interrupted run in a reused workdir cannot carry over into later verdicts.
    original = (ROOT / rel).read_bytes()
    path.write_bytes(apply(lines, mutant).encode())
    build = tree / "build" / "m"
    env = _env(build)
    try:
        if rel.endswith((".c", ".h")) and subprocess.run(
                ["cmake", "--build", str(build), "--parallel", "2", "--target", "sbcore_shared", "sbcore256_shared",
                 "sbdecode", "sentry-bridge"], cwd=tree, capture_output=True).returncode:
            entry["status"] = "stillborn"
        else:
            try:
                existing = previous["existing"] if previous else run_suite(tree, env, EXISTING, False,
                                                                           rel.endswith((".c", ".h")))
                entry["existing"] = existing
                entry["status"] = existing if existing != "survived" else run_suite(
                    tree, env, [], True, rel.endswith((".c", ".h")))
                if entry["status"] == "survived" and CI_GATES and rel.endswith((".c", ".h")):
                    entry["status"] = ci_gates(tree)
            except subprocess.TimeoutExpired:
                entry["status"] = "killed:timeout"
                entry.setdefault("existing", "killed:timeout")   # a finished existing-suite verdict stays its own
    finally:
        path.write_bytes(original)
    return entry


def fingerprint():
    """SHA-256 over everything that decides a verdict: the production sources and both suites."""
    h = hashlib.sha256()
    for path in sorted(p for pattern in ("*.py", "core/*", "cli/*", "firmware/common/*", "tests/**/*", "verification/**/*",
                                         "CMakeLists.txt", "tools/test_sanitizers.py",
                                         "tools/libfuzzer/**/*")
                       for p in ROOT.glob(pattern)
                       if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc",)):
        h.update(path.relative_to(ROOT).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


def checkpoint_header(rel, fp, config):
    """What a checkpoint's verdicts depend on: the mutated file, its content (SHA-256, so uncommitted edits count),
    the tree's fingerprint (production sources and both suites) and the run configuration."""
    return {"fingerprint": fp, "file": rel, "file_sha256": hashlib.sha256((ROOT / rel).read_bytes()).hexdigest(),
            "config": config}


def occurrence(lines, owner, line):
    """Which of the verbatim copies of a 1-based line within its function this one is (1-based), and how many
    copies there are. An equivalent.json entry is keyed without a line number, so where the line repeats it
    must name its occurrence."""
    same = [i for i in range(1, len(lines) + 1) if owner.get(i) == owner.get(line) and lines[i - 1] == lines[line - 1]]
    return same.index(line) + 1, len(same)


def load_checkpoint(path, header):
    """Finished results of an interrupted run with the same header, keyed by mutant identity. A checkpoint written
    for another file, source, tree or configuration raises ValueError: its results are never reused (mutant
    identities repeat across files) and it is never overwritten."""
    if not path or not path.exists():
        return {}
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if not rows:
        return {}
    if rows[0] != header:
        differ = sorted(k for k in set(rows[0]) | set(header) if rows[0].get(k) != header.get(k))
        raise ValueError(f"checkpoint {path} belongs to another run (differs in: {', '.join(differ)}); "
                         "use a new checkpoint path")
    return {(r["line"], r["col"], r["op"]): r for r in rows[1:]}


def in_lines(cands, spec):
    """Mutants whose line is in a spec like "540-720,917" (inclusive ranges)."""
    keep = set()
    for part in spec.split(","):
        lo, _, hi = part.partition("-")
        keep.update(range(int(lo), int(hi or lo) + 1))
    return [m for m in cands if m[0] + 1 in keep]   # m[0] is 0-based


def shard_slice(items, spec):
    """Return the K-th of N disjoint shards (1-based, e.g. '1/2') by striding so each shard gets a balanced mix."""
    if not spec:
        return items
    part, sep, total = spec.partition("/")
    if not sep:
        raise ValueError(f"invalid --shard {spec!r}: expected K/N (1-based)")
    k, n = int(part), int(total)
    if not (1 <= k <= n):
        raise ValueError(f"invalid --shard {spec!r}: expected 1 <= K <= N")
    return items[k - 1::n]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file")
    parser.add_argument("--sample", type=int, default=60)
    parser.add_argument("--seed", type=int, default=20261211)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--lines", help="targeted run: only sites on these lines, e.g. 540-720,917 (all of them)")
    parser.add_argument("--shard", help="run only shard K/N (1-based, e.g. 1/2) of the selected mutants")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--resume", type=Path, help="earlier report: reuse its results for the existing suite")
    parser.add_argument("--no-ci-gates", action="store_true",
                        help="skip ci_gates (lint and the libFuzzer replay) for surviving C mutants")
    parser.add_argument("--checkpoint", type=Path, help="append each finished result here; a rerun of the same file, "
                                                        "tree and options skips mutants already finished; a checkpoint "
                                                        "of any other run is refused")
    args = parser.parse_args(argv)
    global CI_GATES
    CI_GATES = not args.no_ci_gates
    rel = Path(args.file).as_posix()
    lines, cands = sites(ROOT / rel)
    if args.lines:
        cands = in_lines(cands, args.lines)
    picked = cands if args.all or args.lines else random.Random(args.seed).sample(cands, min(args.sample, len(cands)))
    try:
        picked = shard_slice(picked, args.shard)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    equivalent = {(e["file"], e["function"], e["text"], e["op"], e["col"]): e
                  for e in json.loads((HERE / "equivalent.json").read_text())["equivalent"]}
    # sample and seed select nothing with --all or --lines
    config = {"all": args.all, "lines": args.lines, "sample": None if args.all or args.lines else args.sample,
              "seed": None if args.all or args.lines else args.seed, "shard": args.shard, "ci_gates": CI_GATES,
              "resume_sha256": hashlib.sha256(args.resume.read_bytes()).hexdigest() if args.resume else None}
    header = checkpoint_header(rel, fingerprint(), config)
    try:
        done = load_checkpoint(args.checkpoint, header)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="sb-mut-"))
    if not baseline(workdir, rel.endswith((".c", ".h"))):
        print("The unmutated tree fails a suite; no score is valid", file=sys.stderr)
        return 1
    previous = json.loads(args.resume.read_text())["results"] if args.resume else []
    for n in range(args.jobs):
        SLOTS.put(n)
    if args.checkpoint and not done:
        args.checkpoint.write_text(json.dumps(header) + "\n")
    todo = [(m, hit) for m, hit in zip(picked, resume_match(picked, previous, cands)) if key(m) not in done]
    jobs = [(workdir, rel, lines, m, hit) for m, hit in todo]

    def run_and_record(job):
        entry = evaluate(job)
        if args.checkpoint:
            with CHECKPOINT_LOCK, args.checkpoint.open("a") as fh:
                fh.write(json.dumps(entry) + "\n")
        return entry

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as pool:
        fresh = {key(m): r for (m, _), r in zip(todo, pool.map(run_and_record, jobs))}
    results = [done.get(key(m)) or fresh[key(m)] for m in picked]
    owner = score.functions(ROOT / rel)   # the same line text in another function is a different mutant
    for r in results:
        entry = equivalent.get((rel, owner.get(r["line"]), r["text"], r["op"], r.get("col")))
        if entry and r["status"] == "survived":
            nth, copies = occurrence(lines, owner, r["line"])
            if copies > 1 and entry.get("occurrence") != nth:
                if "occurrence" not in entry:   # cannot tell which copy was judged: never applied
                    r["ambiguous_equivalent"] = entry["reason"]
                continue
            if score.equivalence_valid(entry, ROOT):
                r["status"], r["equivalent_reason"] = "equivalent", entry["reason"]
            else:
                r["stale_equivalent"] = entry["reason"]
    scored = [r for r in results if r["status"] not in ("stillborn", "equivalent")]
    n_eq = sum(r["status"] == "equivalent" for r in results)
    killed_after = sum(r["status"].startswith("killed") for r in scored)
    killed_before = sum(r.get("existing", "").startswith("killed") for r in scored)
    summary = {"file": rel, "sites": len(cands), "sampled": len(picked), "seed": None if args.all else args.seed,
               "shard": args.shard,
               "scored": len(scored), "stillborn": sum(r["status"] == "stillborn" for r in results),
               "equivalent": n_eq, "stale_equivalent": sum("stale_equivalent" in r for r in results),
               "ambiguous_equivalent": sum("ambiguous_equivalent" in r for r in results),
               "gate_timeout": sum(r["status"] == "gate-timeout" for r in results),
               "score_existing": round(killed_before / len(scored), 3) if scored else None,
               "score_with_verification": round(killed_after / len(scored), 3) if scored else None,
               "score_raw": round(killed_after / (len(scored) + n_eq), 3) if scored or n_eq else None}
    report = args.report or ROOT / "dist" / f"mutation-{Path(rel).name}.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps({"summary": summary, "results": results}, indent=1) + "\n")
    print(json.dumps(summary))
    for r in results:
        if r["status"] == "gate-timeout":
            print(f"  CI gates timed out (counted as a survivor) {rel}:{r['line']}:{r.get('col', '?')} {r['op']}: {r['text']}")
        if r["status"] == "survived":
            stale = " (stale equivalence: its code changed, review again)" if "stale_equivalent" in r else ""
            print(f"  survived{stale} {rel}:{r['line']}:{r.get('col', '?')} {r['op']}: {r['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
