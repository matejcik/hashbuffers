# Hashbuffers Codebase Map

Quick-reference for navigating the project. Read this instead of exploring from scratch.

## What it is

Hashbuffers is a content-addressed wire format: a value is split into blocks of at
most 8 KiB linked by SHA-256 digests. This repo holds a Python implementation
(codec, schema DSL, JSON schema, inspector/CLI), a C single-block codec, a Rust
`no_std` codec, a Rust code generator, test vectors, and corpus statistics.

## Wire format in brief

A block is a 4-byte header (2-byte tagged entry + 16-bit `metadata`) followed by a
headerless array. `entry.value` is the payload size. `SIZE_MAX = 8188`, so header +
payload fit in 8192 bytes.

- Entry types: `NULL` `0b000`, `TABLE` `0b001`, `LINKS` `0b010`, `DATA` `0b011`;
  every type with the high bit set (`0b100`–`0b111`) is reserved.
- No alignment and no padding: an entry's `value` is its span's start offset, and
  spans are packed back to back. `DATA` elements are opaque; stride is their size.
- Metadata is type-specific: DATA `stride` (low 13 bits, upper 3 reserved); TABLE
  `struct_id` (`0xffff` = unspecified, `0xff00-0xfffe` reserved); LINKS `leaf_type`
  (3b) + `descent_depth` (3b) + 10 reserved bits.
- `NESTING_DEPTH_MAX = 16`, `DESCENT_DEPTH_MAX = 5`, `Link.SIZE = 36`.

Specs: [wire-format-codec.md](../wire-format-codec.md) (wire) and
[wire-format-schema.md](../wire-format-schema.md) (schema). [explained.md](../explained.md)
is the prose introduction.

## Python package (`src/hashbuffers/`)

Core layers, bottom-up:

| Module | Responsibility |
|---|---|
| `util.py` | `chunk_even_sized` (generic fair chunking), `pack_flat_array`/`unpack_flat_array` (plain concatenation / split), `bit_length` |
| `codec.py` | Single-block codec: `Entry`/`EntryType`, `BlockHeader`, `Link`, arrays (`Data`, `Table` of `Slot`, `Links`), `Block`/`DataBlock`/`TableBlock`/`LinksBlock`, `OutlinkedBlock`, `BlockStore`, `BlockTree`, and fitting (`fit_struct`, `fit_table`) |
| `arrays.py` | `LinkTree` (binary search over cumulative limits, one-link roots, descent-depth and leaf-type checks), `TreeArray`, builders `build_data_array`, `build_data_array_from_buffer`, `build_utf8_data_array` (self-contained codepoint-aware chunking, `UTF8_PAYLOAD_MAX`), `build_table_array`, `linktree_reduce` |
| `data_model/` | Typed field encode/decode. `common.py`: `FieldType`, `FixedFieldType`, `FetchFn`, `is_outlink`/`resolve_outlink`. `primitive.py`: compact `PrimitiveInt`, fixed-size `PrimitiveFloat`, singletons `U8`…`U64`, `I8`…`I64`, `F32`/`F64`. `array.py`: `FixedArrayType`, `DataArrayType`, `BytestringType`, `Utf8Type` (per-leaf UTF-8 chunking), `TableArrayType`. `struct.py`: `StructType`, `StructField`, `LazyStructMapping`, `LazyLink`. `adapter.py`: `AdapterCodec`, `AdapterFieldType` |
| `schema.py` | DSL: `HashBuffer`, `Field(index, type, required=, inline=)`, `Array`, `Bool`, `Bytes`, `String` (backed by `Utf8Type`), `EnumType`, primitive singletons; `STRUCT_ID` classvar |
| `schema_json.py` | JSON IR: `dump_schema`/`dump_schema_json`, `load_schema`/`load_schema_json`, `LoadedSchema.decode_root`, `FieldConstraints` |
| `trezorproto.py` | Bridge from trezorlib protobuf `MessageType`: `serialize`, `deserialize`, `message_from_json`; protobuf tags become field indices (`tag - 1`) |
| `inspector.py` | Fault-tolerant block dump: `inspect_block`, `inspect_and_format`, `InspectionResult`; decodes without validation, then validates separately; stops descending at `max_depth` |
| `__main__.py` | `hashbuffers` CLI: hex/base64 args or stdin, `--json`, `--max-depth` |

**Schema-supplied aux variables.** A `DATA` block carries `stride` in its header; an
embedded `DATA` span does not. `FieldType.configure(entry)` lets a type fill in
schema-derived values before decode (`DataArrayType.configure` sets `Data.stride`;
until then an embedded span decodes with stride 1). `DataArrayType.decode` rejects a
mismatched stride and a byte size that is not a multiple of it. `configure` is called
only for embedded arrays (struct members and `TableArrayType` elements), never for an
outlinked block, whose header stride is checked as-is. One-link outlinks are resolved
by `is_outlink`/`resolve_outlink`; a non-`inline` struct member becomes a
`LazyLink` that stores `fetch` and resolves on `get()`. Encoding does not yet enforce
`inline` — see [KNOWN_ISSUES.md](../KNOWN_ISSUES.md) § 1.

## Tests

Run `uv run pytest tests/ -v`; per-module coverage mapping is in [CLAUDE.md](../CLAUDE.md).

- `tests/codec/` — dedicated suite for `codec.py`: `test_entries.py`,
  `test_data.py`, `test_table.py`, `test_links.py`, `test_fitting.py`,
  `test_store.py`.
- `tests/data_model/` — `test_primitive.py`, `test_fixed_array_type.py`,
  `test_array_types.py`, `test_struct.py`, `test_lazy.py`.
- `tests/schema/` — `test_structs.py`, `test_lists.py`, `test_scalars.py`,
  `test_inline.py` (one `xfail(strict=True)` for the `inline` encode gap),
  `test_struct_id.py`, `test_outlinks.py`, `test_lazy.py`.
- `tests/arrays/` — `test_build.py`, `test_linktree.py`, `test_tree_array.py`,
  `test_linktree_reduce.py`.
- `tests/tools/` — `test_inspector.py`, `test_main.py`, `test_schema_json.py`,
  `test_trezorproto.py`.
- Top level: `test_util.py`, `test_vectors_codec.py`, `test_vectors_schema.py`,
  `vector_helpers.py`.

**Vectors (`vectors_json/`).** `generate_vectors.py` writes six corpora:
`positive-codec.json` (20 hand-built codec vectors), `positive-schema.json`
(32 canonical schema vectors), `noncanonical-schema.json` (2 valid schema
vectors whose blocks a conformant encoder would not produce: explicit `NULL`
entries and an undeclared member — decode-only), `negative-codec.json` (46
codec/graph negatives), `negative-schema.json` (9 schema-level negatives), and
`bombs.json` (6 link-DAG bombs). `tests/test_vectors_codec.py` and
`tests/test_vectors_schema.py` split the tests by level; the schema test decodes
both positive corpora and only compares re-encoding for the canonical one.
`tests/tools/test_inspector.py` smoke-checks the inspector on every block in
every corpus. The only remaining `xfail` is the `inline` encode gap; see
[KNOWN_ISSUES.md](../KNOWN_ISSUES.md) § 1.

## C single-block reader (`c/`)

Reader and builder for one block, plus a schema layer. See `c/README.md`.
Codec: `hashbuf_types.h` (little-endian byte-assembled `hb_rd_*` loads, entry and
view structs, compact integers, status codes), `hashbuf_read.c` (`hashbuf_*_open`
runs the spec checks; `hashbuf_table_span` is the raw entry lookup the schema layer reads through; `_open_trusted` checks only bounds and calls the host's
`hashbuf_panic`), `hashbuf_build.c` (encodes a data, links, or table block).
Unaligned format as in the spec: no padding, any non-zero stride, `DATA` is
`0b011`. `make test` runs `test_hashbuf` at buffer offsets 0-3.

Schema layer (SBR, single-block reader): `hashbuf_sbr.[ch]` walks `hb_sbr_type`
descriptors, and `hb_sbr_open` validates the whole value (any `LINKS` entry is
`HASHBUF_ERR_LINK_UNSUPPORTED`); accessors are infallible afterwards. Lists
(including nested lists) use one `hb_sbr_list` view over flat `DATA` or a
`TABLE`. Enums are unsigned only (spec). `test_sbr.c` tests against `test_sbr_schema.h`, which is generated from
`test_sbr.kdl` (`make regen`). `make arm` cross-compiles for Cortex-M33.

## Rust codec (`rust/hashbuffers/`)

`no_std`, allocation-free, `#![forbid(unsafe_code)]`, built on `zerocopy`. The
crate re-exports `pub mod codec`. Implementation lives under `src/codec/`, and
the public items are re-exported from `codec` itself.

- `constants.rs` — size, count, depth, and `struct_id` limits.
- `entry.rs` — `EntryType` and the tagged 13-bit `Entry`. Wire structs are
  `repr(C, packed)` and derive zerocopy's `Unaligned`.
- `error.rs` — `DecodeError`, `ConstructionError`, `EncodeError`, `FollowError`,
  each with a stable `as_str` sentence that matches the JSON vectors.
- `slice.rs` — `SizeMaxSlice`, a payload slice no longer than `SIZE_MAX`.
- `data.rs` — `Data`, its stride rules, and `Data::empty`.
- `table.rs` — `Slot`, `Table`, `StructId`, and the table encoders. Entry spans
  are packed with no padding; nested heights are derived from the payloads.
- `links.rs` — `Digest`, `Link`, `Links`, `digest_of`, and the link encoders.
- `block.rs` — `Block`/`BlockHeader`. `Block::parse` runs the schema-less
  checks, including recursive tables and embedded links; `encode_block` writes
  a header plus payload.
- `mod.rs` — the `Array` enum and the `ArrayFromBytes`/`ArrayToBytes` traits.

Focused tests are `mod tests` inside each of those files. `tests/vectors.rs`
has 5 integration tests, including exact re-encoding of every positive root
block. `cargo check --target thumbv7em-none-eabihf` verifies the no_std build,
and `cargo +1.81 check` the MSRV.

### Rust schema layer (`rust/hashbuffers/src/schema/`)

Typed views on top of the schema-less codec, and the runtime half of generated
code. `open` runs every check the schema requires for the values embedded in one
block (array types, strides, counts and ranges, `bool`/enum values, UTF-8,
`struct_id`), recursively, and never follows links. After `open` succeeds every
getter is infallible.

- `mod.rs` — module docs, re-exports, `OUTLINK_THRESHOLD`.
- `error.rs` — `Error` and `ResolveError`, both `Copy` with `&'static str`
  reasons; per-member errors carry the member index.
- `range.rs` — `Range` (`min..=max`) and `UNBOUNDED`.
- `scalar.rs` — `Scalar` (integers, `bool`, generated enums), `Open<E>` for open
  enums, and the `ScalarOf`/`ScalarListOf` families.
- `string.rs` — the `Utf8<MIN, MAX>` family and the string-list families.
- `list.rs` — `ScalarList`, `StructList`, `StrList`, `StrListEmbedded`.
- `resolve.rs` — `SchemaType` (family + `View<'a>` + `LEAF` + `RANGE`),
  `Resolvable` (`Ready`/`Link`/`Tree`), and `Outlink::resolve`.
- `member.rs` — the per-member helpers generated `open`/getters call.
- `encode.rs` — `Encode`, `encode_root`, `CompactInt`, `ScalarListEnc`,
  `BytesStr`-style encoders, `TableListEnc`, `encode_table`.
- `fixtures.rs` (`#[cfg(test)]`) — hand-written versions of what codegen emits,
  so the runtime is tested without the generator.

There is no block store and no callback: a member that may be outlinked decodes
to `Resolvable`, which the caller resolves against a block it fetched itself.

## Rust fuzzing (`rust/fuzz/`, `fuzz-corpus/`)

Two libFuzzer targets: `block` (raw block bytes) and `graph` (length-prefixed
block stores plus link traversal). The language-neutral corpus is generated
from `vectors_json/` by `scripts/gen_fuzz_corpus.py` into `fuzz-corpus/blocks/`
and `fuzz-corpus/graphs/`; `rust/fuzz/corpus/{block,graph}` are symlinks to it,
so the C implementation can consume the same seeds. See
`rust/fuzz/README.md` for formats and commands.

## Rust codegen (`codegen/`)

`hashbuffers-build` reads a KDL schema (per [wire-format-schema.md](../wire-format-schema.md))
or its JSON IR, runs the spec's static checks, and emits Rust accessor types, Python
DSL classes, a C single-block-reader header (`c-sbr`), or the JSON IR. Generated code is dumb: it declares types and accessors
and calls into the runtime, which owns all wire behaviour.

- `src/lib.rs` — public API: `parse_kdl`, `parse_kdl_syntax`, `parse_json`,
  `parse_file`, `compile`, `compile_to`, `emit`, `Target`
- `src/ir.rs` — resolved AST every backend consumes
- `src/wire.rs` — compact JSON IR, `resolve`/`to_wire`
- `src/kdl.rs` — KDL front end: parse, expand aliases
- `src/check.rs` — static checks: indices, reserved, defaults, ids, size, depth
- `src/layout.rs` — fixed size, alignment, `DATA` element, nesting depth, and
  the two inlining policies: `must_embed` (C, cannot follow links) and
  `is_outlinkable` (Rust, the spec's *Inlining* rule)
- `src/emit/{json,rust,python,c}.rs` — backends (`c.rs` is `c-sbr`: interned `hb_sbr_type` descriptors plus inline accessors; rejects recursion and maps; `--prefix`); `src/emit/mod.rs` — `Target`. The Rust backend emits a read view (`Foo<'a>`, `open`/`decode`/getters, `SchemaType`) and a value type (`FooEnc<'a>`, `ArrayToBytes`/`Encode`); out-of-scope features (floats, unions, maps, multi-dimensional lists, recursive structs) are hard errors naming the member
- `src/names.rs` — reserved words and identifier handling per target
- `src/error.rs` — `Error`/`Result`
- `src/bin/hashbuffers-codegen.rs` — `hashbuffers-codegen` CLI
- `tests/codegen.rs` — walks `tests/vectors/` (10 golden vectors) plus spec and
  example conformance
- `README.md` — KDL dialect, JSON IR shape, backend coverage

`example/` is the end-to-end demo: `build.rs` compiles `schema.kdl`; `src/main.rs`
encodes an `Inner` value as a block, builds a parent block by hand with one
embedded member and one `LINKS` entry, then decodes it and resolves the outlink —
including a tampered-bytes digest check. It depends on `../rust/hashbuffers` and
runs with `cargo run`.

## Rust conformance crate (`rust/schema-tests/`)

Compiles real generated code against the runtime. A workspace member but not a
default member (see `rust/Cargo.toml`): run it with
`cargo test -p hashbuffers-schema-tests`. Because it depends on `codegen`, which
needs edition 2024, a 1.81 toolchain cannot load the whole workspace; the
runtime's own MSRV is checked by building `hashbuffers` on its own.

`build.rs`:

- includes every `codegen/tests/vectors/*/schema.rs` golden as a module, so a
  golden that stops compiling fails the build;
- compiles every schema in `vectors_json/positive-schema.json`,
  `negative-schema.json` and `noncanonical-schema.json` that the Rust backend
  supports, generating `open_root(vector, block)`, a `NONCANONICAL` name list
  (decode-only vectors), and a reviewable `SKIPPED` list with one reason per
  rejected vector (the corpora use the Python dialect, so `build.rs` normalizes
  `str`/`bytes`, `version`, enum member maps, and the defaulted
  `required`/`inline` flags).

`tests/conformance.rs` opens every in-scope positive vector, opens the
non-canonical corpus too (a reader must accept those blocks), rejects every
negative one (including the two that only fail when a link is resolved), resolves
single-link outlinks with digest checks, and pins the skip list.
`tests/encode.rs` re-encodes every canonical in-scope vector, requires
byte-identical output, and checks that `nesting_depth` equals the encoded block's
table height; the three outlinked vectors are listed explicitly and pinned. `tests/codegen.rs` pins every emitted getter signature (from the inline
getter-shape schema in `build.rs`), the defaults the backend must reject, and the
out-of-scope features it refuses.

## Corpus stats (`scripts/`, `stats/`)

`scripts/corpus_stats.py` encodes a Trezor protobuf corpus both ways, weights by
sighting count, and writes a tagged JSON snapshot to `stats/*.json` for before/after
comparison. Run it with the firmware venv (see the module docstring).

## Docs

[inspector.md](../inspector.md) — block inspector CLI and output format.
[SPEC_UPDATE_CHECKLIST.md](../SPEC_UPDATE_CHECKLIST.md) — steps for syncing code to a
spec change. [KNOWN_ISSUES.md](../KNOWN_ISSUES.md) — deliberately unfixed spec gaps.
