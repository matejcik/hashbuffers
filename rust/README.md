# Hashbuffers Rust codec

A `no_std`, allocation-free implementation of the Hashbuffers wire format,
built on [`zerocopy`]. The codec lives in `hashbuffers::codec`.

The current scope is the schema-less codec described by
[`wire-format-codec.md`](../wire-format-codec.md): blocks, tables, data arrays,
link arrays, nesting/descent limits, untrusted link traversal, and encoding of
all three array types. Schema features (field types, structs, fitting/outlinking
policies) will be added later.

## Properties

- `#![no_std]`, no `alloc` dependency.
- No `unsafe` in this crate (`#![forbid(unsafe_code)]`).
- No alignment assumptions. Wire structs are `repr(C, packed)` and derive
  zerocopy's `Unaligned`; all multi-byte fields are little-endian.
- Parsed blocks are zero-copy views. Re-encoding a parsed block writes the
  original header and payload into a caller buffer.
- `encode_data_block`, `encode_links_block`, `encode_links_payload`,
  `encode_table_block`, and `encode_table_payload` build new blocks/arrays in
  caller buffers. Table entry offsets are packed with no padding, nested table
  heights are derived from the supplied payloads, and link limits are validated.
- `Links::follow` treats the block store as untrusted: it verifies SHA-256,
  re-parses the fetched block, checks leaf type, element count, and descent
  depth.

## Usage

```rust
use hashbuffers::codec::{Array, Block, Error};

fn dump(bytes: &[u8]) -> Result<(), Error> {
    let block = Block::parse(bytes)?;
    match block.array() {
        Array::Table(table) => {
            for slot in table.iter() {
                let _value = slot.array()?;
            }
        }
        Array::Links(links) => {
            // `links.follow(i, &store)?` fetches and validates a child block.
        }
        Array::Data(data) => {
            for element in data.iter() {
                let _ = element;
            }
        }
    }
    Ok(())
}
```

Embedded `DATA` arrays do not carry a stride on the wire. The schema-less
`Slot::array` uses a stride of 1; schema-aware code should validate the real
stride with `Data::new(bytes, stride)`. Embedded `LINKS` arrays likewise have no
leaf type; call `Links::with_leaf_type(...)` before following them.

Encoding uses caller-provided buffers:

```rust
use hashbuffers::codec::{encode_table_block, TableElement};

let payload = b"\x2a";
let elements = [
    TableElement::null(),
    TableElement::data(payload),
    TableElement::data(b"\x01\x02"),
];
let mut out = [0u8; 8192];
let encoded = encode_table_block(&elements, 0xffff, &mut out)?;
let block = hashbuffers::codec::Block::parse(&out[..encoded.byte_size])?;
assert_eq!(block.array().as_table().unwrap().len(), 3);
```

## Tests

```sh
cd rust
cargo test
cargo test --test vectors       # JSON vectors
cargo clippy --all-targets -- -D warnings
RUSTDOCFLAGS="-D warnings" cargo doc --no-deps
cargo check --target thumbv7em-none-eabihf  # no_std check
```

`tests/codec.rs` covers the codec primitives, validation rules, and encoding
round-trips (25 tests). `tests/vectors.rs` reads
`vectors_json/positive-codec.json`, `negative-codec.json`, and `bombs.json`,
verifying every block in every store, all in-block errors, graph/traversal
errors, the bomb graphs, and exact re-encoding of every positive root block
(5 tests).

## Fuzzing

The shared, language-neutral corpus lives in [`../fuzz-corpus`](../fuzz-corpus).
See [`fuzz/README.md`](fuzz/README.md) for targets and commands.
