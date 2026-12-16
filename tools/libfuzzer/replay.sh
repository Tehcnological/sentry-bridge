#!/bin/sh
# Deterministic memory-safety gates over the committed corpus (tools/libfuzzer/corpus), with ASan and UBSan:
#   1. every input through each libFuzzer target once, in a buffer of exactly its size (-runs=0)
#   2. every prefix of every fuzz_helpers input, each in an exact-size heap buffer, with a memchr that reads all
#      n bytes (prefix_replay.c): reads past the end of announcements, settings and flight logs at any length
#   3. ThreadSanitizer: sbd_decode_uat on four threads after the first call (tsan_uat.c)
# Needs Linux (or WSL) and clang with compiler-rt. Usage: tools/libfuzzer/replay.sh
# Env: OUT (default build/libfuzzer-replay), FUZZ_CC (default clang), CLANG_FLAGS (e.g. -resource-dir).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
out=${OUT:-$root/build/libfuzzer-replay}
corpus=$here/corpus
cc="${FUZZ_CC:-clang} ${CLANG_FLAGS:-}"
# -fstrict-flex-arrays=3: a trailing array of a structure (sbd_uat.callsign) is bounds-checked too
san="-g -O1 -fno-omit-frame-pointer -fsanitize=address,undefined -fstrict-flex-arrays=3 -fno-sanitize-recover=all"
mkdir -p "$out"
export ASAN_OPTIONS=detect_leaks=0 UBSAN_OPTIONS=print_stacktrace=1
status=0

$cc $san -fsanitize=fuzzer -I"$root/core" "$here/fuzz_feed.c" -lm -o "$out/fuzz_feed"
$cc $san -fsanitize=fuzzer -I"$root/core" -DSB_MAX_TARGETS=40 "$here/fuzz_feed.c" -lm -o "$out/fuzz_feed_40"
$cc $san -fsanitize=fuzzer -I"$root/core" "$here/fuzz_helpers.c" "$root/core/sbcore.c" -lm -o "$out/fuzz_helpers"
$cc $san -fsanitize=fuzzer -I"$root/core" -I"$root/ios/SentryBridge" "$here/fuzz_ws.c" "$root/core/sbcore.c" -lm -lz -lpthread \
    -o "$out/fuzz_ws"
for t in fuzz_feed fuzz_feed_40 fuzz_helpers fuzz_ws; do
    echo "== $t: corpus replay"
    "$out/$t" -runs=0 -timeout=20 "$corpus/$t" > "$out/$t.log" 2>&1 || { tail -40 "$out/$t.log"; status=1; }
done

echo "== fuzz_helpers: every prefix, strict memchr"
$cc $san -I"$root/core" -Dmemchr=sb_strict_memchr -c "$root/core/sbcore.c" -o "$out/sbcore-strict.o"
$cc $san -I"$root/core" "$here/prefix_replay.c" "$here/fuzz_helpers.c" "$out/sbcore-strict.o" -lm -o "$out/prefix_replay"
"$out/prefix_replay" "$corpus/fuzz_helpers" || status=1

echo "== ThreadSanitizer"
$cc -g -O1 -fsanitize=thread -I"$root/core" "$here/tsan_uat.c" "$root/core/sbcore.c" -lm -lpthread -o "$out/tsan_uat"
TSAN_OPTIONS=halt_on_error=1 "$out/tsan_uat" || status=1
exit $status
