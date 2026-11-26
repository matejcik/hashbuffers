# Rust fuzz targets

Two libFuzzer targets exercise the codec:

- `block` feeds arbitrary bytes to `Block::parse`, then re-encodes every
  accepted block through both the byte-copy path and the high-level array
  encoders, reparses it, and walks its accessors.
- `graph` parses the length-prefixed block-store corpus, then follows links
  through an untrusted in-memory store until an error, with a bounded work
  budget.

The corpus is shared with the (future) C fuzzer; the formats are documented in
[`../../fuzz-corpus/README.md`](../../fuzz-corpus/README.md). Regenerate it with:

```sh
uv run python scripts/gen_fuzz_corpus.py
```

## Standard usage

```sh
cd rust
cargo fuzz run block ../fuzz-corpus/blocks
cargo fuzz run graph ../fuzz-corpus/graphs
```

The default corpus directories `fuzz/corpus/block` and `fuzz/corpus/graph` are
symlinks to the shared corpus, so plain `cargo fuzz run block` works too.

## Local toolchain note

`cargo fuzz` needs a Clang-compatible C++ toolchain to build libFuzzer. On the
machine this was developed on, the Homebrew LLVM binary requires macOS 27.2
while the host is 27.0.1, and the Command Line Tools compiler is blocked by the
agent sandbox. The fallback used for the verification runs below is to build
libFuzzer with GCC and instrument only workspace crates:

```sh
cd rust
CC=/opt/homebrew/bin/gcc-16 CXX=/opt/homebrew/bin/g++-16 \
RUSTC_WRAPPER="$PWD/fuzz/sancov-wrapper.sh" \
RUSTFLAGS="--cfg fuzzing -Cdebug-assertions -Ccodegen-units=1 \
  -Clink-arg=/opt/homebrew/lib/gcc/16/libstdc++.dylib \
  -Clink-arg=/opt/homebrew/lib/gcc/16/libgcc_s.1.1.dylib \
  -Clink-arg=-Wl,-rpath,/opt/homebrew/lib/gcc/16" \
cargo build --manifest-path fuzz/Cargo.toml --release --bin block
./fuzz/target/release/block -max_total_time=60 ../fuzz-corpus/blocks
```

`sancov-wrapper.sh` only adds sanitizer-coverage flags to the codec and fuzz
targets, so Cargo build scripts are not instrumented. On a host with a working Clang, the
standard `cargo fuzz run` commands are preferred.

## Verification runs

On 2026-11-19, with a fresh copy of the corpus in `/tmp`:

- `block` with the encoder round-trip checks: 49,076,353 executions in 20 s,
  `cov: 148`, 116 new corpus units, no crash artifacts.
- `graph`: 6,329,122 executions in 20 s, 715 new corpus units, no crash
  artifacts.

Earlier decoder-only runs also completed without artifacts: `block` 133,803,546
executions in 61 s and `graph` 5,460,691 executions in 61 s. All runs used
`-artifact_prefix=/tmp/...`; the artifact directories were empty afterward.
