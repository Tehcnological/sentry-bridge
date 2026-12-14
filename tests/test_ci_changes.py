"""tools/ci_changes.sh, the CI "Detect changes" step: which jobs a change needs. Regression test for the
large-diff defect: under bash -e -o pipefail (GitHub's default shell), piping a long file list into grep -q made
the writer fail with SIGPIPE, which read as "no match", so a large change was taken for docs only and every code
job was skipped while CI reported success."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "ci_changes.sh"
BASH = shutil.which("bash")


def load_tests(loader, tests, pattern):
    """The script runs on the Linux CI runner only; Windows has no POSIX bash to run it with (Git Bash or WSL is
    not the CI shell), and the Windows suite allows no skips, so the module adds nothing there."""
    return unittest.TestSuite() if os.name == "nt" or BASH is None else tests


class TestCiChanges(unittest.TestCase):
    def run_script(self, files, event="pull_request"):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("\n".join(files) + "\n")
        self.addCleanup(os.remove, f.name)
        env = dict(os.environ, EVENT=event, FILES_FROM=f.name)
        out = subprocess.run([BASH, "-eo", "pipefail", str(SCRIPT)], env=env, capture_output=True, text=True,
                             timeout=60, check=True).stdout
        return dict(line.split("=", 1) for line in out.split())

    def test_a_large_code_change_runs_everything(self):
        """More than a pipe buffer of file names (5,000 names, about 170 KB), a code file first, last, or alone
        among documents: every one runs the code jobs."""
        corpus = [f"tools/libfuzzer/corpus/fuzz_feed/{i:040x}" for i in range(5000)]
        docs = [f"docs/page{i}.md" for i in range(5000)]
        for files in (["core/sbcore.c"] + corpus, corpus + ["core/sbcore.c"], docs + ["core/sbcore.c"],
                      ["core/sbcore.c"] + docs):
            self.assertGreater(len("\n".join(files)), 65536)
            self.assertEqual(self.run_script(files)["code"], "true", files[:1] + files[-1:])

    def test_documentation_only(self):
        self.assertEqual(self.run_script([f"docs/page{i}.md" for i in range(5000)]),
                         {"code": "false", "ios_ui": "false"})
        self.assertEqual(self.run_script(["README.md"]), {"code": "false", "ios_ui": "false"})

    def test_protected_documents_and_tests_run_the_code_jobs(self):
        for name in ("verification/README.md", "docs/Decoder-Spec.md", ".github/CODEOWNERS.md", "tests/notes.md",
                     "ios/tests/notes.md"):
            self.assertEqual(self.run_script(["docs/a.md", name])["code"], "true", name)

    def test_ios_ui_tests(self):
        self.assertEqual(self.run_script(["core/sbcore.c"]), {"code": "true", "ios_ui": "false"})
        self.assertEqual(self.run_script(["ios/SentryBridge/BridgeWorker.swift"])["ios_ui"], "true")
        self.assertEqual(self.run_script([".github/workflows/ci.yml"])["ios_ui"], "true")
        self.assertEqual(self.run_script(["core/sbcore.c"], event="push")["ios_ui"], "true")

    def test_no_file_list_runs_everything(self):
        env = dict(os.environ, EVENT="workflow_dispatch", RANGE="")
        env.pop("FILES_FROM", None)
        out = subprocess.run([BASH, "-eo", "pipefail", str(SCRIPT)], env=env, capture_output=True, text=True,
                             timeout=60, check=True).stdout
        self.assertEqual(out.split(), ["code=true", "ios_ui=true"])

    def test_a_failing_git_diff_runs_everything(self):
        """A range git cannot resolve (new or rewritten history) runs every job."""
        env = dict(os.environ, EVENT="pull_request", RANGE="0000000000000000000000000000000000000000..1111111111111111111111111111111111111111")
        env.pop("FILES_FROM", None)
        out = subprocess.run([BASH, "-eo", "pipefail", str(SCRIPT)], env=env, cwd=ROOT, capture_output=True, text=True,
                             timeout=60, check=True).stdout
        self.assertEqual(out.split(), ["code=true", "ios_ui=true"])


if __name__ == "__main__":
    unittest.main()
