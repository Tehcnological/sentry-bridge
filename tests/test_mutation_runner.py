"""Known answers for verification/mutation/run.py: which mutants it generates, that each mutant changes exactly
its own site, how --resume matches earlier results, and that it covers every mutable source line.

Coverage is checked against oracles written independently of the runner's regular expressions: Python's own
tokenize module, and a character-level C scanner below that knows comments, strings and character constants.
"""
import io
import json
import re
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "verification" / "mutation"))

import run as mutation   # noqa: E402

C_FIXTURE = """\
#define LIMIT 32
/* a < b && 7 */ int f(int a, int b) {   // 9 > 1
    const char *s = "x < 3 || y";
    char c = '<';
    /* spans
       lines: a == 4 */
    int r = a < b;
    *out = a - 1;
    return p->q >= 2 ? r : 0; /* 5 */
}
"""
# (1-based line, operator label) the runner must produce for C_FIXTURE, and nothing else
# (lines 1-6 have none: a preprocessor line, comments, a string and a character constant)
C_EXPECTED = sorted([
    (7, "rel_boundary <-><="),
    (8, "arith -->+"), (8, "const 1->2"), (8, "const 1->0"),
    (9, "rel_boundary >=->>"), (9, "const 2->3"), (9, "const 2->1"), (9, "const 0->1"),
])

PY_FIXTURE = '''\
"""Module docstring with a < b and 3."""
LIMIT = 10  # 5 > 4


def f(a, b):
    """Docstring
    a == 1 and b
    """
    s = "x < 3 or y"
    if a <= b and b != 0:
        return a * 2
    return -1


def g(a):
    return f"{a - 1:>4} {{a < 2}} {'x' if a else 'y<3'}" + 'z<4'  # 5
'''
PY_EXPECTED = sorted([
    (2, "const 10->11"), (2, "const 10->9"),
    (10, "rel_boundary <=-><"), (10, "logic and->or"), (10, "rel_negate !=->=="), (10, "const 0->1"),
    (11, "arith *->/"), (11, "const 2->3"), (11, "const 2->1"),
    (12, "const 1->2"), (12, "const 1->0"),
    # f-string replacement fields are code; their format specs, {{ }} and nested strings are not
    (16, "arith -->+"), (16, "const 1->2"), (16, "const 1->0"),
])


def write(text, suffix):
    d = Path(tempfile.mkdtemp())
    p = d / f"fixture{suffix}"
    p.write_text(text)
    return p


def labels(path):
    _, out = mutation.sites(path)
    return sorted((m[0] + 1, m[4]) for m in out)


def c_code_mask(text):
    """Per character: True where it is code, False inside comments, strings and character constants."""
    mask, i, n = [True] * len(text), 0, len(text)
    while i < n:
        two = text[i:i + 2]
        if two == "//":
            j = text.find("\n", i)
            j = n if j < 0 else j
        elif two == "/*":
            j = text.index("*/", i + 2) + 2
        elif text[i] in "\"'":
            q, j = text[i], i + 1
            while text[j] != q:
                j += 2 if text[j] == "\\" else 1
            j += 1
        else:
            i += 1
            continue
        for k in range(i, j):
            if text[k] != "\n":
                mask[k] = False
        i = j
    return mask


# relational, equality and logical operators, and decimal integer literals (not parts of 1.5, 0x1F or u8)
C_MUTABLE = re.compile(r"<=|>=|==|!=|&&|\|\||(?<![-<>])[<>](?![<>=])|(?<![\w.])\d+(?![\w.])")


class Generation(unittest.TestCase):
    def test_c_fixture(self):
        self.assertEqual(labels(write(C_FIXTURE, ".c")), C_EXPECTED)

    def test_python_fixture(self):
        self.assertEqual(labels(write(PY_FIXTURE, ".py")), PY_EXPECTED)

    def test_each_mutant_changes_exactly_its_own_site(self):
        for text, suffix in ((C_FIXTURE, ".c"), (PY_FIXTURE, ".py")):
            path = write(text, suffix)
            lines, out = mutation.sites(path)
            for m in out:
                mutated = mutation.apply(lines, m).splitlines(keepends=True)
                i, a, b, rep, _ = m
                self.assertEqual([k for k in range(len(lines)) if lines[k] != mutated[k]], [i], m)
                self.assertEqual(mutated[i], lines[i][:a] + rep + lines[i][b:], m)
                self.assertNotEqual(lines[i][a:b], rep, m)

    def test_identities_are_unique_in_the_real_sources(self):
        for rel in ("core/sbcore.c", "core/sbdecode.c", "gdl90.py", "uat.py", "bridge.py"):
            _, out = mutation.sites(ROOT / rel)
            keys = [mutation.key(m) for m in out]
            self.assertEqual(len(keys), len(set(keys)), rel)


class Targeting(unittest.TestCase):
    def test_lines_selects_exactly_the_sites_on_those_lines(self):
        _, out = mutation.sites(write(C_FIXTURE, ".c"))
        self.assertEqual(sorted((mutation.key(m)[0], mutation.key(m)[2]) for m in mutation.in_lines(out, "8-9")),
                         [e for e in C_EXPECTED if e[0] in (8, 9)])
        self.assertEqual([mutation.key(m)[0] for m in mutation.in_lines(out, "7")], [7])
        self.assertEqual(mutation.in_lines(out, "1-6,10"), [])


class Gates(unittest.TestCase):
    """run_suite: existing tests, then (C files) the CI sanitizer gate, then the verification checks; first failure wins."""

    def run_with(self, failing, **kw):
        calls = []

        def fake(argv, **_):
            name = ("asan-verification" if "--verification" in argv else
                    "sanitizers" if "tools/test_sanitizers.py" in argv else
                    "verification" if "verification/run.py" in argv else "existing")
            calls.append(name)
            return type("R", (), {"returncode": 1 if name in failing else 0})()
        real = mutation.subprocess.run
        mutation.subprocess.run = fake
        try:
            status = mutation.run_suite(Path("."), {}, ["m"], True, **kw)
        finally:
            mutation.subprocess.run = real
        return status, calls

    def test_order_and_labels(self):
        self.assertEqual(self.run_with(set(), sanitizers=True),
                         ("survived", ["existing", "sanitizers", "verification", "asan-verification"]))
        self.assertEqual(self.run_with({"asan-verification"}, sanitizers=True)[0], "killed:verification")
        self.assertEqual(self.run_with({"existing"}, sanitizers=True), ("killed:existing", ["existing"]))
        self.assertEqual(self.run_with({"sanitizers"}, sanitizers=True), ("killed:sanitizers", ["existing", "sanitizers"]))
        self.assertEqual(self.run_with({"verification"}, sanitizers=True)[0], "killed:verification")
        self.assertEqual(self.run_with({"sanitizers", "asan-verification"}),
                         ("survived", ["existing", "verification"]))   # Python files: no sanitizer gates

    def test_a_resumed_verdict_never_touches_a_worker_tree(self):
        """A mutant whose earlier result already killed it returns before any tree is written (a mutant written
        and not restored would pollute every later verdict in that tree)."""
        real = mutation.worker_tree
        mutation.worker_tree = lambda *a: self.fail("worker tree used for a resumed verdict")
        try:
            lines, out = mutation.sites(write(C_FIXTURE, ".c"))
            got = mutation._evaluate((Path("."), "x.c", lines, out[0], {"status": "killed:existing"}), 0)
        finally:
            mutation.worker_tree = real
        self.assertEqual(got["status"], "killed:existing")

    def timeout_in(self, phase):
        """_evaluate on a Python mutant whose suite run `phase` (0 existing, 1 verification) times out."""
        calls = []

        def fake_suite(tree, env, modules, with_verification, sanitizers=False):
            calls.append(with_verification)
            if len(calls) - 1 == phase:
                raise mutation.subprocess.TimeoutExpired("suite", 600)
            return "survived"
        real_tree, real_suite = mutation.worker_tree, mutation.run_suite
        mutation.worker_tree = lambda *a: Path(tempfile.mkdtemp())
        mutation.run_suite = fake_suite
        try:
            lines, out = mutation.sites(ROOT / "gdl90.py")
            return mutation._evaluate((Path("."), "gdl90.py", lines, out[0], None), 0)
        finally:
            mutation.worker_tree, mutation.run_suite = real_tree, real_suite

    def test_a_verification_timeout_keeps_the_existing_suite_verdict(self):
        """The existing suite finished and the mutant survived it: a later timeout is the verification phase's
        result, never the existing suite's (score_existing and --resume read 'existing')."""
        got = self.timeout_in(1)
        self.assertEqual((got["status"], got["existing"]), ("killed:timeout", "survived"))
        got = self.timeout_in(0)
        self.assertEqual((got["status"], got["existing"]), ("killed:timeout", "killed:timeout"))

    def test_the_sanitizer_gate_is_in_the_fingerprint(self):
        self.assertIn("tools/test_sanitizers.py", Path(mutation.__file__).read_text())


class Scope(unittest.TestCase):
    """score.py: each mutant goes to its containing function, and scope.json decides critical or not."""
    SRC = "int crit(int a) {\n    return a < 1;\n}\nvoid logf_(int x) {\n    x = 2;\n}\n"

    def test_attribution_and_scores(self):
        sys.path.insert(0, str(ROOT / "verification" / "mutation"))
        import score
        root = Path(tempfile.mkdtemp())
        (root / "core").mkdir()
        (root / "core" / "sbcore.c").write_text(self.SRC)
        report = {"summary": {"file": "core/sbcore.c"}, "results": [
            {"line": 2, "col": 14, "op": "a", "status": "killed:existing"},
            {"line": 2, "col": 16, "op": "b", "status": "survived"},
            {"line": 2, "col": 16, "op": "c", "status": "equivalent"},
            {"line": 2, "col": 16, "op": "d", "status": "stillborn"},
            {"line": 5, "col": 9, "op": "e", "status": "survived"}]}
        acc = score.tally([report], {("core/sbcore.c", 2, 16, "b")}, root=root)
        crit = acc["critical"]
        self.assertEqual((crit["scored"], crit["killed"], crit["approved_eq"], crit["proposed_eq"]), (3, 1, 1, 1))
        self.assertAlmostEqual(crit["raw"], 1 / 3)
        self.assertAlmostEqual(crit["approved"], 1 / 2)
        self.assertAlmostEqual(crit["proposed"], 1.0)
        self.assertEqual((acc["non-critical"]["scored"], acc["non-critical"]["killed"]), (1, 0))   # logf_ is listed
        self.assertEqual(acc["core/sbcore.c:crit"]["scored"], 3)

    def test_an_equivalence_is_retired_by_an_edit_to_its_function_or_dependencies(self):
        """equivalent.json binding: valid while its function and every depends_on function hash as approved."""
        sys.path.insert(0, str(ROOT / "verification" / "mutation"))
        import score
        root = Path(tempfile.mkdtemp())
        (root / "core").mkdir()
        src = root / "core" / "sbcore.c"
        src.write_text(self.SRC)
        entry = {"file": "core/sbcore.c", "function": "crit", "function_sha256": score.function_hash(src, "crit"),
                 "depends_on": {"logf_": score.function_hash(src, "logf_")}}
        self.assertTrue(score.equivalence_valid(entry, root))
        src.write_text(self.SRC.replace("x = 2", "x = 3"))           # a dependency changes
        self.assertFalse(score.equivalence_valid(entry, root))
        src.write_text(self.SRC.replace("a < 1", "a < 2"))           # its own function changes
        self.assertFalse(score.equivalence_valid(entry, root))
        src.write_text("/* moved */\n" + self.SRC)                   # only line numbers move: still valid
        self.assertTrue(score.equivalence_valid(entry, root))
        self.assertFalse(score.equivalence_valid(dict(entry, function="nosuch", function_sha256=score.function_hash(
            src, "nosuch")), root))                                    # a name with no lines never binds

    def test_every_equivalent_entry_is_bound(self):
        """Every approved equivalence names its column and function hash, and still matches the source."""
        sys.path.insert(0, str(ROOT / "verification" / "mutation"))
        import score
        for e in json.loads((ROOT / "verification" / "mutation" / "equivalent.json").read_text())["equivalent"]:
            self.assertTrue({"file", "function", "text", "col", "op", "function_sha256", "reason"} <= set(e), e)
            self.assertTrue(score.equivalence_valid(e, ROOT), f"stale: {e['file']} {e['function']} {e['text']}")
            # where the same site exists on several copies of the line, the entry names the copy that was judged
            lines, cands = mutation.sites(ROOT / e["file"])
            owner = score.functions(ROOT / e["file"])
            hits = sorted({m[0] + 1 for m in cands if owner.get(m[0] + 1) == e["function"]
                           and lines[m[0]].strip() == e["text"] and mutation.key(m)[1:] == (e["col"], e["op"])})
            self.assertTrue(hits, e)
            if len(hits) > 1:
                self.assertIn(e.get("occurrence"), [mutation.occurrence(lines, owner, h)[0] for h in hits], e)

    def test_occurrence_counts_verbatim_copies_within_the_function(self):
        lines = ["int f(void) {\n", "    return 0;\n", "    return 0;\n", "}\n", "int g(void) {\n", "    return 0;\n", "}\n"]
        owner = {1: "f", 2: "f", 3: "f", 4: "f", 5: "g", 6: "g", 7: "g"}
        self.assertEqual(mutation.occurrence(lines, owner, 3), (2, 2))
        self.assertEqual(mutation.occurrence(lines, owner, 6), (1, 1))   # another function's copy does not count

    def test_every_non_critical_name_exists(self):
        """A listed name that matches no function would silently exclude nothing (or a future function)."""
        sys.path.insert(0, str(ROOT / "verification" / "mutation"))
        import score
        scope = json.loads((ROOT / "verification" / "mutation" / "scope.json").read_text())["non_critical"]
        for rel, names in scope.items():
            present = set(score.functions(ROOT / rel).values())
            self.assertEqual(sorted(set(names) - present), [], rel)


class Resume(unittest.TestCase):
    MUTANTS = [(9, 4, 5, "<=", "rel_boundary <-><="), (9, 12, 13, "<=", "rel_boundary <-><="),
               (20, 7, 9, "1", "const 0->1")]

    def test_matches_line_column_and_operator(self):
        prev = [{"line": 10, "col": 13, "op": "rel_boundary <-><=", "status": "killed:existing"},
                {"line": 10, "col": 5, "op": "rel_boundary <-><=", "status": "survived", "existing": "survived"}]
        got = mutation.resume_match(self.MUTANTS, prev)
        self.assertEqual([g and g["status"] for g in got], ["survived", "killed:existing", None])

    def test_a_result_without_a_column_is_used_only_when_unambiguous(self):
        prev = [{"line": 10, "op": "rel_boundary <-><=", "status": "killed:existing"},
                {"line": 21, "op": "const 0->1", "status": "killed:existing"}]
        got = mutation.resume_match(self.MUTANTS, prev)
        self.assertEqual([g and g["status"] for g in got], [None, None, "killed:existing"])

    def test_a_result_for_another_column_is_never_used(self):
        prev = [{"line": 21, "col": 99, "op": "const 0->1", "status": "killed:existing"}]
        self.assertEqual(mutation.resume_match(self.MUTANTS, prev), [None, None, None])


class Checkpoint(unittest.TestCase):
    CONFIG = {"all": True, "lines": None, "sample": 60, "seed": 1, "ci_gates": True, "resume_sha256": None}

    def test_finished_results_are_reused_only_for_the_same_tree(self):
        """A checkpoint is bound to its file, the file's content, the tree and the run configuration; one written
        for anything else is rejected (never reused, never overwritten)."""
        path = Path(tempfile.mkdtemp()) / "cp.jsonl"
        header = mutation.checkpoint_header("core/sbdecode.c", "abc", self.CONFIG)
        row = {"line": 309, "col": 16, "op": "const 0->1", "status": "killed:existing"}
        path.write_text(json.dumps(header) + "\n" + json.dumps(row) + "\n")
        self.assertEqual(mutation.load_checkpoint(path, header), {(309, 16, "const 0->1"): row})
        self.assertEqual(mutation.load_checkpoint(path.with_name("missing"), header), {})
        # the same (line, col, op) exists in sbcore.c: another file's checkpoint must not supply its verdict
        for other in (mutation.checkpoint_header("core/sbcore.c", "abc", self.CONFIG),
                      mutation.checkpoint_header("core/sbdecode.c", "other tree", self.CONFIG),
                      mutation.checkpoint_header("core/sbdecode.c", "abc", dict(self.CONFIG, ci_gates=False)),
                      mutation.checkpoint_header("core/sbdecode.c", "abc", dict(self.CONFIG, all=False)),
                      dict(header, file_sha256="0" * 64)):
            with self.assertRaises(ValueError):
                mutation.load_checkpoint(path, other)
        old = Path(tempfile.mkdtemp()) / "old.jsonl"   # the earlier format (fingerprint and file only)
        old.write_text('{"fingerprint": "abc", "file": "core/sbdecode.c"}\n' + json.dumps(row) + "\n")
        with self.assertRaises(ValueError):
            mutation.load_checkpoint(old, header)

    def test_the_header_holds_the_file_content_hash(self):
        header = mutation.checkpoint_header("core/sbdecode.c", "abc", self.CONFIG)
        self.assertEqual(header["file"], "core/sbdecode.c")
        self.assertRegex(header["file_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotEqual(header["file_sha256"], mutation.checkpoint_header("core/sbcore.c", "abc",
                                                                              self.CONFIG)["file_sha256"])

    def test_an_incompatible_checkpoint_stops_the_run_and_is_left_unchanged(self):
        path = Path(tempfile.mkdtemp()) / "cp.jsonl"
        text = '{"fingerprint": "abc", "file": "core/sbcore.c"}\n{"line": 1, "col": 1, "op": "x", "status": "survived"}\n'
        path.write_text(text)
        real = mutation.baseline
        mutation.baseline = lambda *a: self.fail("baseline run before the checkpoint was checked")
        try:
            self.assertEqual(mutation.main(["core/sbdecode.c", "--all", "--checkpoint", str(path)]), 2)
        finally:
            mutation.baseline = real
        self.assertEqual(path.read_text(), text)

    def test_fingerprint_is_a_sha256(self):
        self.assertRegex(mutation.fingerprint(), r"^[0-9a-f]{64}$")

    def test_shard_slice_partitions_disjointly(self):
        items = list(range(11))
        self.assertEqual(mutation.shard_slice(items, None), items)
        self.assertEqual(mutation.shard_slice(items, "1/1"), items)
        a, b = mutation.shard_slice(items, "1/2"), mutation.shard_slice(items, "2/2")
        self.assertEqual(sorted(a + b), items)
        self.assertEqual(set(a) & set(b), set())
        for bad in ("0/2", "3/2", "1/0", "2"):
            with self.assertRaises(ValueError):
                mutation.shard_slice(items, bad)


class Coverage(unittest.TestCase):
    """Every site lies in code, and every code line with a relational or logical operator or an integer
    literal has at least one site (C preprocessor lines excepted: the runner does not mutate them)."""

    def test_c_sources(self):
        for rel in ("core/sbcore.c", "core/sbdecode.c"):
            text = (ROOT / rel).read_text()
            mask = c_code_mask(text)
            starts = [0]
            for line in text.splitlines(keepends=True):
                starts.append(starts[-1] + len(line))
            lines, out = mutation.sites(ROOT / rel)
            for m in out:
                i, a, b = m[0], m[1], m[2]
                self.assertTrue(all(mask[starts[i] + k] for k in range(a, b)), (rel, mutation.key(m)))
            have = {m[0] for m in out}
            missing = []
            for i, line in enumerate(lines):
                code = "".join(c if mask[starts[i] + k] else " " for k, c in enumerate(line))
                if not code.strip().startswith("#") and C_MUTABLE.search(code) and i not in have:
                    missing.append((i + 1, line.strip()))
            self.assertEqual(missing, [], rel)

    def test_python_sources(self):
        for rel in ("gdl90.py", "uat.py", "bridge.py"):
            text = (ROOT / rel).read_text()
            want = set()
            docstring_lines = set()
            prev_significant = None
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.STRING and prev_significant in (None, tokenize.INDENT, tokenize.NEWLINE,
                                                                       tokenize.DEDENT):
                    docstring_lines.update(range(tok.start[0], tok.end[0] + 1))
                if tok.type == tokenize.NUMBER and re.fullmatch(r"\d+", tok.string):
                    want.add(tok.start[0])
                if tok.type == tokenize.OP and tok.string in ("<", ">", "<=", ">=", "==", "!="):
                    want.add(tok.start[0])
                if tok.type == tokenize.NAME and tok.string in ("and", "or"):
                    want.add(tok.start[0])
                if tok.type not in (tokenize.COMMENT, tokenize.NL):
                    prev_significant = tok.type
            lines, out = mutation.sites(ROOT / rel)
            have = {m[0] + 1 for m in out}
            self.assertEqual(sorted(want - have), [], rel)              # code lines never mutated
            self.assertEqual(sorted(have & docstring_lines), [], rel)    # mutants inside docstrings


if __name__ == "__main__":
    unittest.main()
