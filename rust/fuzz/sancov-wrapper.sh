#!/bin/sh
# Add LLVM sanitizer-coverage instrumentation to the codec and fuzz targets.
#
# The fuzz crate is a separate workspace, and Cargo build scripts must not be
# instrumented (they would fail to link without the coverage callbacks). This
# wrapper inspects rustc's source path and only instruments the hashbuffers
# crate and the fuzz targets.
rustc="$1"
shift

instrument=0
for arg in "$@"; do
    case "$arg" in
        */hashbuffers/src/*|*/fuzz_targets/*) instrument=1 ;;
    esac
done

if [ "$instrument" -eq 1 ]; then
    exec "$rustc" "$@" \
        -Cpasses=sancov-module \
        -Cllvm-args=-sanitizer-coverage-level=4 \
        -Cllvm-args=-sanitizer-coverage-inline-8bit-counters \
        -Cllvm-args=-sanitizer-coverage-pc-table \
        -Cllvm-args=-sanitizer-coverage-trace-compares \
        -Cllvm-args=-simplifycfg-branch-fold-threshold=0
fi

exec "$rustc" "$@"
