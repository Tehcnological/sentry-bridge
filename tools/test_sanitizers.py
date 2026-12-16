"""Run the tests that drive the C core under AddressSanitizer and UndefinedBehaviorSanitizer (Linux, gcc).

    python tools/test_sanitizers.py [--verification]

Builds the core libraries, the bridge and sbdecode with -fsanitize=address,undefined and runs the parity,
traffic, firmware, CLI and sbdecode tests against them. Any sanitizer report, from the tests or from a
bridge or sbdecode process they start, fails the run, and so does any skip. With --verification it runs the
independent checks (verification/run.py) against the same build instead, so the inputs they construct (for
example 8-character call signs and every field boundary) are also checked for memory errors.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build" / "sanitizers"
MODULES = ["test_core_parity", "test_traffic_semantics", "test_firmware_common", "test_sbdecode", "test_cli"]
# UBSan stays recoverable: its fatal mode writes to stderr only, never to log_path. No core structure has a
# flexible array member, so a trailing array (sbd_uat.callsign) is bounds-checked like any other
FLAGS = "-fsanitize=address,undefined -fstrict-flex-arrays=3 -fno-omit-frame-pointer -g -O1"


def main(argv=None):
    verification = "--verification" in (sys.argv[1:] if argv is None else argv)
    if not sys.platform.startswith("linux"):
        sys.exit("Linux only: Python loads the core with ctypes, so libasan is preloaded with LD_PRELOAD")
    subprocess.run(["cmake", "-S", ROOT, "-B", BUILD, "-DCMAKE_BUILD_TYPE=Debug", "-DCMAKE_C_COMPILER=gcc",
                    f"-DCMAKE_C_FLAGS={FLAGS}", "-DCMAKE_EXE_LINKER_FLAGS=-fsanitize=address,undefined",
                    "-DCMAKE_SHARED_LINKER_FLAGS=-fsanitize=address,undefined"], check=True)
    subprocess.run(["cmake", "--build", BUILD, "--parallel", "--target", "sbcore_shared", "sbcore256_shared",
                    "sentry-bridge", "sbdecode"], check=True)
    asan = subprocess.check_output(["gcc", "-print-file-name=libasan.so"], text=True).strip()
    # Every process writes its sanitizer reports here, so one from a bridge or sbdecode subprocess fails the
    # run even when the test only reads that process's output or it fails while shutting down
    reports = BUILD / "reports"
    shutil.rmtree(reports, ignore_errors=True)
    reports.mkdir(parents=True)
    env = {"SBCORE_LIB": BUILD / "libsbcore.so", "SBCORE256_LIB": BUILD / "libsbcore256.so",
           "SENTRY_BRIDGE_BIN": BUILD / "sentry-bridge", "SBDECODE_BIN": BUILD / "sbdecode",
           # Python itself is not instrumented: it must load libasan first, and its own allocations
           # would show up as leaks at exit
           "LD_PRELOAD": asan, "ASAN_OPTIONS": f"detect_leaks=0:halt_on_error=1:abort_on_error=1:log_path={reports}/asan",
           "UBSAN_OPTIONS": f"print_stacktrace=1:log_path={reports}/ubsan", "PYTHONDONTWRITEBYTECODE": "1"}
    for name, value in env.items():
        if name.endswith(("_LIB", "_BIN")) and not Path(value).is_file():
            sys.exit(f"Sanitizer build missing: {value}")
    # A child Python started with the preload is where the core gets loaded; this process stays plain
    code = ("import sys, unittest; sys.path.insert(0, 'tests');"
            "r = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:]));"
            "print(f'{r.testsRun} tests, {len(r.skipped)} skipped: {[str(t) for t, _ in r.skipped]}');"
            "sys.exit(0 if r.wasSuccessful() and r.testsRun and not r.skipped else 1)")
    argv = [sys.executable, "verification/run.py"] if verification else [sys.executable, "-c", code, *MODULES]
    result = subprocess.run(argv, cwd=ROOT, env=dict(os.environ, **{k: str(v) for k, v in env.items()}))
    found = sorted(reports.iterdir())
    for report in found:
        print(f"--- {report.name}", report.read_text(errors="replace"), sep="\n", file=sys.stderr)
    if found:
        print(f"{len(found)} sanitizer report(s)", file=sys.stderr)
    return result.returncode or (1 if found else 0)


if __name__ == "__main__":
    sys.exit(main())
