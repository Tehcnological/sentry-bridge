# Verification

Evidence about whether Sentry Bridge is correct, kept apart from the code it judges. Passing tests are not
proof of correctness; this directory records which evidence is independent and which is not, and tests the
tests themselves.

## Evidence classes

| Class | Meaning | Where |
|---|---|---|
| **Independent** | Expected values come from a specification or an implementation by someone else, never from this project's code | `verification/checks/` against `vectors/`, dump978, pyModeS, reedsolo |
| **Requirement** | Product behaviour no specification defines, checked against values the owner decided (`requirements.json`) or the user documentation and API contracts, with expected values computed independently; proves the decision still holds, not that it is right | `checks/test_requirements.py`, `checks/test_features.py` (ownship policy, callouts, flight log, range plot, ghost hint, feeds, core API), `checks/test_parsers.py` (IPv4, `--ref`, EFB announcement, Power Savings) |
| **Consistency** | Two implementations from the same author agree. Catches drift between them, not shared misunderstandings | `tests/test_core_parity.py`, `tests/test_jni.py`, `tests/test_web_route_sync.py`, Kotlin and Swift replays |
| **Regression pin** | A number observed from the code at some point (for example `modes_msgs == 8266` on the recording); detects change only | parts of `tests/test_traffic_semantics.py`, `tests/test_core_parity.py` |
| **Robustness** | No crash or sanitizer report on corrupt input; says nothing about values | `tools/fuzz_core.c`, `tools/libfuzzer/` (which now also checks ICD field ranges) |

Mixed modules: `tests/test_traffic_semantics.py` and `tests/test_sbdecode.py` hold a few independent checks
(the public 1090ES vectors, single-bit parity errors) among consistency checks; `tests/test_uat.py` uses
reedsolo independently for Reed-Solomon but decodes simulated payloads written by the same author;
`tests/test_bridge.py` checks the GDL90 heartbeat CRC example from the ICD but its report round trip uses the
project's own decoder.

## Contents

| Path | What |
|---|---|
| `sources.json` | Every specification and oracle relied on: URL, SHA-256, retrieval date, authority, and what is not in hand |
| `vectors/` | Values copied from those documents with section and page |
| `independent/` | Code written from the specifications only (ICD GDL90 reader, UAT and 1090ES input packers); may not import production code (`checks/test_independence.py`) |
| `oracles/dump978/` | The dump978 UAT decoder, fetched at a pinned commit with per-file SHA-256, never committed |
| `adjudications.json` | Every known disagreement with an oracle, with status (`oracle-defect`, `open`, `specification`). A new disagreement fails; an entry that explains nothing fails |
| `requirements.json` | Product requirements with their source, or marked provisional |
| `SPECIFICATION-DECISIONS.md` | Where the specifications are silent or not in hand: what they say, what the code does, measurements, decisions (coordinate rounding, ownship integrity, speed gate, expiry, open UAT questions) |
| `checks/` | The independent checks, run by `run.py` (fails on any skip and on a set of checks that differs from the manifest). Pass-4 modules `test_p4_*.py` were written by authors who never saw the implementation; each requirement and its evidence class (independent, documented, proposed) is listed in `checks/p4_requirements_*.json` |
| `integrity/` | Inventory of tests (IDs, assertion counts, tolerances, skips) and protected files; `check` compares a candidate with the base |
| `defects/` | Deliberate defects that must all be detected for their intended reason (`run.py`), including coordinated and tampering cases; `--catalog` runs a holdout set kept outside the repository. Its gates are the mutation runner's: the existing suite, fuzz-core, the independent checks, integrity, the sanitizer gate (plain and over the checks) and CI's lint and libFuzzer replay (`ci_gates`, shared), so a holdout and a mutation run judge with one gate set |
| `mutation/` | Mutation runner scoring against the existing suite (with the CI sanitizer gate for C) and with the independent checks (also under ASan and UBSan for C), then, for a surviving C mutant, CI's lint gates and the libFuzzer replay (`ci_gates`); `scope.json` (critical code, decided by behavioural consequence) and `score.py` (raw, approved and proposed scores per scope); reviewed equivalent mutants |
| `policy.json` | Protected paths and thresholds that may only rise |

## Tiers

| Tier | What runs | Measured cost (local, 16 cores; GitHub runners have 4) |
|---|---|---|
| Pull request | existing CI; `Verification` job (462 checks, also run under ASan and UBSan, integrity against the base commit); `libFuzzer`: the committed corpus replayed in exact-size buffers, every prefix with a strict `memchr`, ThreadSanitizer (`tools/libfuzzer/replay.sh`), then 60 s per target | checks about 40 s each way plus builds (about 5 min of runner time); libFuzzer about 12 min |
| Nightly | libFuzzer 600 s per target with a growing corpus; corruption harness with a new logged seed; ThreadSanitizer on the CLI tests | about 45 min of runner time |
| Weekly | defect acceptance suite (35 defects, intended reasons enforced); mutation samples of 200 per file | defects 32 min on 5 workers locally (estimate 1.5 to 2.5 h on a 4-core runner); mutation 10 to 20 min per file locally on 6 workers (estimate up to 80 min per file on GitHub) |
| Release | everything above on the release commit, plus the hardware checklist | |

## Running locally (Linux or WSL)

```
python verification/run.py                         # independent checks
python verification/integrity/inventory.py snapshot --out /tmp/base.json   # on the base tree
python verification/integrity/inventory.py --root . check --base /tmp/base.json
python verification/defects/run.py --jobs 4        # every defect must be detected
python verification/mutation/run.py core/sbdecode.c --sample 100
```

## Runner corrections and their reporting implications (2026-12)

Four defects in the runners were corrected after the final acceptance run on the production candidate
(`e1b4cae`). Its recorded reports are kept as they were written; none is rewritten.

| Runner | Was | Now | Effect on recorded results |
|---|---|---|---|
| `defects/run.py` | A defect whose tree did not build counted as detected when its entry had no `expect` list (holdout catalogs), although no gate ran | Reported apart as `build_rejected` (neither detected nor missed); any build rejection fails the run as an invalid injection; a baseline that does not build is not clean | None: no defect in either recorded holdout round failed to build, so 30/30 detected stands |
| `mutation/run.py` | A mutant that survived the existing suite and then timed out in the verification phase was recorded `existing: killed:timeout`, crediting the existing suite; `--resume` then skipped it | `status` is `killed:timeout` and `existing` keeps the finished verdict (`survived`) | Status-based scores (`score.py`: critical, overall, approved) are unchanged: a timeout counts as killed either way. The final run has 17 mutants recorded `killed:timeout` in both fields (sbcore.c 10, sbdecode.c 2, uat.py 5); the report cannot say which phase timed out, so its `score_existing` (existing suite alone, informational) may be overstated by at most those 17 |
| `mutation/run.py` equivalences | An `equivalent.json` entry is keyed without a line number, so where its line appears verbatim twice in one function it matched a surviving mutant on either copy | Such an entry must name its `occurrence` (1-based copy within the function); without it the entry is not applied and the mutant is flagged `ambiguous_equivalent` | None: two entries (`sb_uat_correct`, the repeated `nroots` loop) were judged on the first copy, now `occurrence: 1`; the second copy's mutants were killed in the final run. Scores unchanged |
| `mutation/run.py --checkpoint` | Reused when the repository fingerprint matched, ignoring which file the checkpoint was for; mutant identities (line, column, operator) repeat across files; a mismatching checkpoint was silently overwritten | The header binds the file, its SHA-256, the tree fingerprint and the run options (selection, CI gates, the `--resume` report's SHA-256); any other checkpoint is refused (exit 2) and left unchanged | Checkpoints in the earlier format are refused. No cross-file import in the final run: each of its 4,625 results is a site of its own file and carries that file's line text |
