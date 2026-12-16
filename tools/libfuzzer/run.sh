#!/bin/sh
# libFuzzer audit of the C core, its decoders and the iOS receiver I/O, with ASan and UBSan.
# Needs Linux (or WSL) and clang with compiler-rt. Usage: tools/libfuzzer/run.sh [seconds per target]
# Env: OUT (default build/libfuzzer), JOBS (parallel workers per target), FUZZ_CC (default clang; must be
# clang, which has -fsanitize=fuzzer), CLANG_FLAGS (e.g. -resource-dir).
# With JOBS > 1, libFuzzer passes paths through a shell: OUT must not contain spaces.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
out=${OUT:-$root/build/libfuzzer}
secs=${1:-60}
jobs=${JOBS:-1}
case "$out" in *" "*) if [ "$jobs" -gt 1 ]; then echo "JOBS > 1 needs an OUT path without spaces" >&2; exit 2; fi ;; esac
cc="${FUZZ_CC:-clang} ${CLANG_FLAGS:-} -g -O1 -fno-omit-frame-pointer -fsanitize=fuzzer,address,undefined -fno-sanitize-recover=all"
mkdir -p "$out/crashes"
cp "$here/fuzz.dict" "$out/fuzz.dict"
$cc -I"$root/core" "$here/fuzz_feed.c" -lm -o "$out/fuzz_feed"
# 40 slots: just over the 32 protected acquiring targets, so eviction and refusals happen in short inputs
$cc -I"$root/core" -DSB_MAX_TARGETS=40 "$here/fuzz_feed.c" -lm -o "$out/fuzz_feed_40"
$cc -I"$root/core" "$here/fuzz_helpers.c" "$root/core/sbcore.c" -lm -o "$out/fuzz_helpers"
$cc -I"$root/core" -I"$root/ios/SentryBridge" "$here/fuzz_ws.c" "$root/core/sbcore.c" -lm -lz -lpthread -o "$out/fuzz_ws"
status=0
for t in fuzz_feed fuzz_feed_40 fuzz_helpers fuzz_ws; do
    mkdir -p "$out/corpus/$t"
    fork=""
    [ "$jobs" -gt 1 ] && fork="-fork=$jobs"
    dict=""
    [ "$t" = fuzz_helpers ] || [ "$t" = fuzz_ws ] && dict="$out/fuzz.dict"
    len=16384
    [ "$t" = fuzz_ws ] && len=20000 # past the 16 KiB handshake limit, plus the mode byte
    echo "== $t ($secs s)"
    "$out/$t" $fork ${dict:+"-dict=$dict"} -max_total_time="$secs" -max_len="$len" -timeout=10 -print_final_stats=1 \
        -artifact_prefix="$out/crashes/$t-" "$out/corpus/$t" || status=1
done
exit $status
