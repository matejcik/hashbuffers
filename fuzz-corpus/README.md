# Shared fuzzing corpus

This directory is language-neutral. It is generated from `vectors_json/` by
`scripts/gen_fuzz_corpus.py` and is meant to seed fuzzers for both the Rust and
the C codec. Do not edit the files by hand; re-run the generator instead.

```sh
uv run python scripts/gen_fuzz_corpus.py
```

## `blocks/*.bin`

Each file is exactly one block: a 4-byte header followed by an array payload.
The bytes can be passed directly to a single-block parser such as Rust's
`hashbuffers::codec::Block::parse` or the C `hashbuf_block_open` +
`hashbuf_block_decode` pair.

The seeds cover the positive codec vectors (including all outlinked store
blocks), every malformed block from the negative codec vectors, and the root
block of each bomb. File names are
`<vector-name>__<digest-prefix>.bin`.

## `graphs/*.bin`

Each file is a sequence of length-prefixed blocks:

```text
repeat {
    u16_le length
    length bytes of block
}
```

The first block is the root of the graph. Digests are not stored: a reader
resolves links by hashing the blocks, exactly as it must for an untrusted block
store. A file with a truncated length prefix or a truncated block is malformed
and should be rejected (or ignored) by the fuzzer harness.

This format is enough to exercise link traversal, including missing blocks,
digest mismatches, leaf-type mismatches, and non-decreasing descent depth.

## Running the Rust fuzzer

```sh
cd rust
cargo fuzz run block ../fuzz-corpus/blocks
cargo fuzz run graph ../fuzz-corpus/graphs
```

Both targets also work with the default `rust/fuzz/corpus/<target>` symlinks,
which point at the directories above.
