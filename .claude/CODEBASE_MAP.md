# Hashbuffers Codebase Map

Quick-reference for navigating the project. Read this instead of exploring from scratch.

## What it is

Hashbuffers is a content-addressed wire format: a value is split into blocks of at
most 8 KiB linked by SHA-256 digests. This repo holds a Python implementation
(codec, schema DSL, JSON schema, inspector/CLI), a C single-block codec, a Rust code
generator, test vectors, and corpus statistics.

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

**Vectors (`vectors_json/`).** `generate_vectors.py` writes five corpora:
`positive-codec.json` (20 hand-built codec vectors), `positive-schema.json`
(34 schema vectors), `negative-codec.json` (46 codec/graph negatives),
`negative-schema.json` (9 schema-level negatives), and `bombs.json` (6 link-DAG
bombs). `tests/test_vectors_codec.py` and `tests/test_vectors_schema.py` split
the tests by level; `tests/tools/test_inspector.py` smoke-checks the inspector on
every block in every corpus. The only remaining `xfail` is the `inline` encode gap;
see [KNOWN_ISSUES.md](../KNOWN_ISSUES.md) § 1.

## C single-block codec (`c/`)

Reader and builder for one block, separate from the Python codec.
`hashbuf_types.h` holds the little-endian and `may_alias` helpers, compact-integer
memcpy, block overlay, per-array views, and the `hashbuf_array` union.
`hashbuf_read.c` validates and opens one block or embedded array.
`hashbuf_*_open` runs the spec checks; `hashbuf_*_open_trusted` checks only the
bounds needed to touch those bytes and calls the host `hashbuf_panic` (noreturn)
when a bound fails.
`hashbuf_build.c` encodes a data, links, or table block. No block store, link
following, or array splitting. `make test` builds and runs `test_hashbuf`;
`make sanitize` runs it under ASan/UBSan.

## C unaligned experiment (`c-unaligned/`)

Port of `c/` to the **unaligned** wire format, written before the spec adopted it.
Entry offsets are plain start offsets, there is no padding, and any non-zero stride
is legal, all as in the spec. Not yet updated: it still tags `DATA` as `0b100`
(the spec uses `0b011`). The deltas are in `c-unaligned/README.md`. The API mirrors `c/`, but blocks, tables, and links are
views read through byte-assembled `hb_rd_*` loads: no overlays or `may_alias`,
and no host byte-order requirement. `hashbuf_data_open` drops the `type` argument
and the data builder drops `align`. Tests run at buffer offsets 0–3.
`make arm` cross-compiles the reader for Cortex-M33.

## Rust codegen (`codegen/`)

`hashbuffers-build` reads a KDL schema (per [wire-format-schema.md](../wire-format-schema.md))
or its JSON IR, runs the spec's static checks, and emits Rust accessor types, Python
DSL classes, or the JSON IR. Generated code is dumb: it declares types and accessors
and calls into the runtime, which owns all wire behaviour.

- `src/lib.rs` — public API: `parse_kdl`, `parse_kdl_syntax`, `parse_json`,
  `parse_file`, `compile`, `compile_to`, `emit`, `Target`
- `src/ir.rs` — resolved AST every backend consumes
- `src/wire.rs` — compact JSON IR, `resolve`/`to_wire`
- `src/kdl.rs` — KDL front end: parse, expand aliases
- `src/check.rs` — static checks: indices, reserved, defaults, ids, size, depth
- `src/layout.rs` — fixed size, alignment, `DATA` element, nesting depth
- `src/emit/{json,rust,python}.rs` — backends; `src/emit/mod.rs` — `Target`
- `src/names.rs` — reserved words and identifier handling per target
- `src/error.rs` — `Error`/`Result`
- `src/bin/hashbuffers-codegen.rs` — `hashbuffers-codegen` CLI
- `tests/codegen.rs` — walks `tests/vectors/` (10 golden vectors) plus spec and
  example conformance
- `README.md` — KDL dialect, JSON IR shape, backend coverage

`example/` is the end-to-end demo: `build.rs` compiles `schema.kdl`;
`src/main.rs` decodes the `nested_struct` vector. Its `hashbuffers` runtime
dependency is currently commented out and the `../rust` symlink is absent, so the
example does not build as checked in.

## Corpus stats (`scripts/`, `stats/`)

`scripts/corpus_stats.py` encodes a Trezor protobuf corpus both ways, weights by
sighting count, and writes a tagged JSON snapshot to `stats/*.json` for before/after
comparison. Run it with the firmware venv (see the module docstring).

## Docs

[inspector.md](../inspector.md) — block inspector CLI and output format.
[SPEC_UPDATE_CHECKLIST.md](../SPEC_UPDATE_CHECKLIST.md) — steps for syncing code to a
spec change. [KNOWN_ISSUES.md](../KNOWN_ISSUES.md) — deliberately unfixed spec gaps.
