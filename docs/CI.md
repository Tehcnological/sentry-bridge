# Continuous integration

[`.github/workflows/ci.yml`](../.github/workflows/ci.yml) runs on every pull request to `master`, on
every push to `master`, and by hand from the Actions tab. It uses standard GitHub-hosted runners, which
are free for public repositories. The Windows and macOS jobs can instead run on Chris's own machines
(see Self-hosted runners below).

## Jobs

| Check | Runner | What it does |
|---|---|---|
| Lint | `ubuntu-latest` | Python syntax and pyflakes rules (ruff), C with warnings as errors (GCC), clang static analyzer with findings as errors |
| Linux (Python 3.10, 3.13) | `ubuntu-latest` | `tools/test_posix.py`: native build, full test suite, UDP smoke test, 100,000 corruption inputs under ASan and UBSan |
| Sanitizers | `ubuntu-latest` | `tools/test_sanitizers.py`: the tests that drive the C core (parity, traffic, firmware, CLI, sbdecode) against an AddressSanitizer and UndefinedBehaviorSanitizer build; any report or skip fails |
| Verification | `ubuntu-latest` | `verification/run.py`: checks against the GDL 90 ICD, the dump978 UAT decoder and pyModeS, whose expected values never come from this project's code; then, on pull requests, the test-integrity comparison with the base commit (removed tests, fewer assertions, looser tolerances, new skips, lowered thresholds, changed protected files), which passes on such changes only once the repository owner has approved the pull request's head commit (re-run the job after approving). Temporary exception: on a pull request the owner opened (which GitHub does not let the owner approve), the `verification-change-approved` label counts instead; anyone with write access can apply it and it is not tied to a commit, so it is not a secure approval and is to be removed once pull requests are opened by a separate agent identity. The checks also run under ASan and UBSan (`tools/test_sanitizers.py --verification`). See [verification/README.md](../verification/README.md) |
| libFuzzer | `ubuntu-latest` | The four `tools/libfuzzer` targets for 60 s each under ASan and UBSan, with GDL90 field-range invariants, from a corpus kept between runs on `master` |
| Windows | `windows-latest` | `tools/Test-Local.ps1`: MSVC build, full test suite, packaged control tool and GUI smoke tests, 100,000 corruption inputs under ASan |
| macOS | `macos-latest` | `tools/test_posix.py` |
| Android | `ubuntu-latest` | Unsigned release APK with the pinned SDK, NDK and Gradle; package name and JNI exports in all three ABIs; `tools/test_android_diagnostics.py` |
| iOS | `xcode-27` | Generated project is current; unsigned Sideload and Lite IPAs (the Sideload IPA and its build report kept as the `ios-release-ipa` download for releases); adapter tests; Swift worker on the host |
| iOS UI (1/2, 2/2) | `xcode-27` | UI tests on the simulator, Sideload build, split in two: shard 1 runs the slow tests in `UI_SHARD_1`, shard 2 all others (fails unless exactly the 7 Lite-only tests skip, all in shard 2) |
| iOS Lite UI | `xcode-27` | UI tests on the simulator, Lite build, except the shared-screen tests in `UI_LITE_SKIP` that the Sideload build runs (fails unless exactly the 1 Sideload-only test skips) |
| CI | `ubuntu-latest` | Passes only if everything above passed or was skipped as docs-only |

No test may be skipped on any runner: `tools/ci_report.py` fails the job if one is, and shows failed
tests as annotations on the pull request.

Nightly ([`.github/workflows/nightly.yml`](../.github/workflows/nightly.yml)): libFuzzer for 10 minutes per
target, the corruption harness with a new logged seed, and the CLI tests under ThreadSanitizer. Weekly
([`.github/workflows/weekly.yml`](../.github/workflows/weekly.yml)): the defect acceptance suite, which must detect
every deliberate defect in `verification/defects/catalog.json`, and mutation samples. Neither is a required check.

CodeQL ([`.github/workflows/codeql.yml`](../.github/workflows/codeql.yml)) analyzes the C and Python code
on every pull request, every push to `master` and weekly, and posts its findings under Security > Code
scanning. It is not part of the required check.

## Keeping runs down

- A new push to a pull request cancels its previous run. Runs on `master` are not cancelled.
- A change touching only `docs/` or `*.md` files runs Lint and Linux and skips the rest. Linux stays
  because tests read some of the documents.
- The iOS UI tests (iOS UI 1/2, 2/2 and iOS Lite UI, about 30 minutes) run on a pull request only when
  it changes `ios/` or this workflow. Other code changes, including the shared core, still get the iOS
  job (build, adapter tests, host worker). Every push to `master` and every manual run runs them all.

## Required check

Require the single check named **CI** in a ruleset on `master`, not the individual jobs: its name stays
fixed, and it passes when platforms are skipped, while a job that does not run would leave a required
check waiting forever. Do not require "up to date with the base branch": every push to `master` would
then rerun every open pull request.

Settings > Rules > Rulesets, on the default branch:

- Block force pushes, and restrict deletions
- Require status checks to pass: `CI`, from GitHub Actions, and `license/cla`, from CLA assistant. CLA assistant sets
  it on every pull request and passes the owner, `dependabot[bot]` and `github-actions[bot]` without a signature
  (see [CONTRIBUTING.md](../CONTRIBUTING.md))
- Bypass list: Repository admin, so that documentation can still be pushed straight to `master`. An
  admin's merge is not stopped by a red check either, so read the check before merging.

## Reviews

Cursor Bugbot and OpenAI Codex run from their own GitHub apps and are independent of this workflow.
They are not required checks: Bugbot often reports a neutral result, and neither runs on a direct push.

## Security

- The workflow token can only read the repository, and checkouts do not keep it.
- The workflow uses `pull_request`, never `pull_request_target`, so code from a fork runs without
  secrets or write access. First-time contributors need approval before their runs start.
- Actions are pinned to commits. Dependabot proposes updates monthly. Gradle and the org.json test
  dependency are checked against SHA-256 hashes.

## Self-hosted runners

The `pick-runner` job sends the Windows job to CMD1 (`self-hosted, cmd1, windows, x64`) and the macOS job to
the Mac mini (`self-hosted, macmini, macos, arm64`) only when all of these hold:

- the repository variable `SELF_HOSTED` is `on` (off by default; delete it or set it to anything else to stop);
- `Tehcnological` started the run (actor and triggering actor), by a push, by hand, or by a pull request from a
  branch of this repository, never from a fork;
- the machine's runner is online and idle, checked with the `RUNNER_STATUS_TOKEN` secret, a fine-grained token
  with only Administration: read on this repository.

Otherwise the job runs on `windows-latest` or `macos-latest` as before, so it never waits for a machine that is
off. The runners enforce the same rules in a job-started hook, so a fork that edits `runs-on` is refused there.

## Limits

- **Not tested here:** real hardware. Receiver traffic, Android background behavior and the app on a
  device still need the checks on real devices.
- **Signed releases stay local.** The signing key is not in Actions. CI builds an unsigned APK and
  unsigned IPAs, and keeps no artifacts. `tools/Validate-All.ps1` remains the release gate, and
  `tools/Publish-Release.ps1` refuses to publish if a workflow can start on a release or tag.
- **Small-board firmware is not built.** It needs ESP-IDF, pico-sdk and the Arm toolchain; see
  [Small-board firmware](Firmware.md). Its shared bridge loop is compiled and tested with the core.
- **Android lint is not a gate.** `abortOnError` is off because its target-SDK date rules would block
  builds of this sideloaded app.
- **`xcode-27` is a public preview image** and may change. `macos-latest` has only Xcode 26, and the app
  needs the iOS 27 SDK.
- **Time-sensitive tests** use real sockets and can be slower on shared runners. Rerun only after
  reading the failure.
