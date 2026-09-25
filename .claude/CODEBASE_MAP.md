# Hashbuffers Codebase Map

Quick-reference for navigating the project. Read this instead of exploring from scratch.

## Architecture Overview

Hashbuffers is a content-addressed wire format that splits data into ≤8 KiB blocks linked by SHA256 digests. This Python implementation provides encode/decode for the format, with a schema DSL on top.

**Layer stack** (bottom to top):

1. **codec/** — Raw block types: `TableBlock`, `DataBlock`, `LinksBlock`, plus `Tagged16`, `TableEntry`, `Link`, `Reader`, `Writer`
2. **util.py** — `padded_element_size`, `pack_flat_array`, `unpack_flat_array`, `bit_length`
3. **store.py** — `BlockStore`: content-addressed storage with SHA256
4. **fitting.py** — Packing fields into TABLE blocks: `Table`, `SpanEntry`, `BlockEntry`, `LinkEntry`, `NullEntry`
5. **arrays.py** — Array representations + link trees: `LinkTree`, `DataArray`, `BytestringArray`, `TableArray`, `BytestringTree`, plus builders `build_data_array`, `build_bytestring_array`, `build_table_array`, `build_bytestring_tree`, `linktree_reduce`
6. **data_model/** — Typed field encode/decode layer
7. **schema.py** — DSL: `HashBuffer` base class, `Field` descriptor, `Array()`, `Bool`, `String`, `Bytes`, `EnumType`
8. **schema_json.py** — JSON schema serialization: `dump_schema`, `load_schema`, `LoadedSchema`
9. **trezorproto.py** — Bridge from trezorlib protobuf `MessageType` to hashbuffers

## Source Files

### `src/hashbuffers/codec/`
Core binary format. Block types: `TABLE=0, DATA=1, LINKS=3` (`0b10` reserved, was SLOTS). Each block has `encode()`, `decode()`, `validate()`. Key constants: `SIZE_MAX = 0x1FFF` (8191).

- `TableBlock` — vtable + optional sentinel + heap. Entry types: `NULL`, `INLINE`, `SPAN2`, `SPAN4`, `BLOCK`, `LINK`, `SPAN1` (`0b111` reserved). Every offset-bearing entry stores the end of the previous one; the reader align-ups by the type's alignment (1/2/4). `INLINE` is not an offset. A NULL sentinel (offset = block size) is present only when the last logical entry is a SPAN. Empty table is 4 bytes. `depth` field (max 7) bounds embedded sub-table nesting.
- `DataBlock` — self-describing flat array: `elem_info` t16 with stride. Used for primitive arrays and bytestrings
- `LinksBlock` — array of `Link` (digest + cumulative limit). Depth field max 4. Minimum 2 links.
- `Link` — 36 bytes: 32-byte digest + u32 limit
- `SpanEntry` — packed heap span; alignment 1/2/4 from the type tag; length is distance to the next offset (or sentinel)

### `src/hashbuffers/fitting.py`
Table packing. `Table.block_size()` walks the sequential cursor (align-up by entry alignment); `Table.fit()` outlinks largest blocks/spans when full; `Table.build()` writes unaligned previous-end offsets. Entry types include `SpanEntry`.

### `src/hashbuffers/arrays.py`
**Read side**: `LinkTree` navigates LINKS blocks via binary search. `DataArray`, `BytestringArray`, `TableArray` extend `TreeArray` (implements `Sequence[T]`). `BytestringTree` handles single large bytestrings split across blocks.

**Write side**: `build_data_array()`, `build_bytestring_array()`, `build_table_array()`, `build_bytestring_tree()` chunk data into blocks and call `linktree_reduce()` to build the tree.

### `src/hashbuffers/data_model/`
- **abc.py** — `FieldType[T]` (encode/decode), `FixedFieldType[T]` (+ get_size/get_alignment/encode_bytes/decode_bytes), `BlockDecoderType[T]` (+ block_decoder)
- **primitive.py** — `PrimitiveInt`, `PrimitiveFloat`. Singletons: `U8`, `U16`, `U32`, `U64`, `I8`, `I16`, `I32`, `I64`, `F32`, `F64`. Integers are `INLINE` if they fit in 13 bits, otherwise a declared-size span. Floats are `SPAN4`.
- **array.py** — `FixedArrayType` (known count, packed as a span when it fits), `DataArrayType` (variable count of fixed-size elements, same), `BytestringArrayType` (variable-length byte entries), `BlockArrayType` (array of structs)
- **struct.py** — `StructType`, `StructField`, `LazyStructMapping`
- **adapter.py** — `AdapterCodec[Outer, Inner]` for type transformations

### `src/hashbuffers/schema.py`
User-facing DSL. `HashBuffer` subclasses use `Field(index, type)` descriptors. `Array(element, count=)` dispatches to the right array type. Adapters: `Bool` (U8→bool), `String` (Bytes→str), `EnumType(cls, repr)`.

### `src/hashbuffers/schema_json.py`
Dump/load schema as JSON. `dump_schema(root_cls)` walks `HashBuffer` hierarchy. `load_schema(dict)` builds `StructType` trees with topo-sorted struct resolution. `LoadedSchema` has `decode_root()`.

### `src/hashbuffers/store.py`
Simple `BlockStore()`: `store(block) → digest`, `fetch(digest) → Block`. Plain SHA256. In-memory dict backend.

### `src/hashbuffers/inspector.py`
Block inspector: `inspect_block()`, `inspect_and_format()`. Fault-tolerant decoding with human-readable text or JSON output. Used by the CLI. Sub-block descent is **bounded**: it stops at `max_depth` levels (default `DEFAULT_MAX_DEPTH=8`) and does not descend into `BLOCK` entries that are not correctly positioned on the heap (`_entry_heap_size` tracks the sequential cursor). This keeps malformed blocks — deeply nested or overlapping — from causing unbounded/exponential recursion.

### `src/hashbuffers/__main__.py`
CLI entry point (`hashbuffers` script). Decodes hex/base64 args or stdin, calls `inspect_and_format()`. Flags: `--json`, `--max-depth`.

### `src/hashbuffers/trezorproto.py`
Converts trezorlib `protobuf.MessageType` ↔ hashbuffers. Maps protobuf field tags to vtable indices (tag-1). Type mapping: uint32→U32, sint32→I32, enum→EnumType(U16), message→recursive. `message_from_json(type_name, payload)` rebuilds a MessageType from a `tests/protobuf_corpus` JSON record.

### `scripts/corpus_stats.py`
Standalone stats runner: encodes a Trezor protobuf corpus with protobuf and hashbuffers, reports size loss (totals, per-type, min/median/p90/max), and BLE-packet crossings (payload > 210 B in one encoding but not the other). Walks the new `codec.entry` tables for per-entry-type byte costs. Also totals heap bytes of scalar integers that fit in 13 bits but are stored as DATA1 (payload plus padding before the next item): the space enabling INLINE would save. Saves a tagged JSON snapshot under `stats/<tag>.json` for comparison across hashbuffers revisions (`--compare OLD NEW`).

## Test Organization

### Unit tests (by module)
| Test file | Tests for |
|---|---|
| `tests/test_block_base.py` | `Block` base class, header encode/decode |
| `tests/test_table_block.py` | `TableBlock` encode/decode/validate, vtable access, heap reads |
| `tests/test_data_block.py` | `DataBlock` encode/decode, array packing |
| `tests/test_slots_block.py` | SPAN tables (old SLOTS equivalent) + SPAN+LINK mix |
| `tests/test_links_block.py` | `LinksBlock` encode/decode/validate |
| `tests/test_primitives.py` | `Tagged16`, `VTableEntry`, `Link` encode/decode |
| `tests/test_util.py` | `padded_element_size`, `pack_flat_array`, `unpack_flat_array`, `bit_length` |
| `tests/test_fitting.py` | Table packing, alignment, outlink logic |
| `tests/test_store.py` | `BlockStore` store/fetch/digest verification |
| `tests/test_inspector.py` | `inspect_block`, `inspect_and_format` (uses JSON vectors) |
| `tests/test_main.py` | CLI smoke tests (`__main__`) |

### Array tests (`tests/arrays/`)
| Test file | Tests for |
|---|---|
| `tests/arrays/conftest.py` | Shared fixtures: `store`, helper builders |
| `tests/arrays/test_build.py` | `build_*` functions (bytestring_tree, data_array, bytestring_array, table_array) |
| `tests/arrays/test_data_array.py` | `DataArray` read: len, getitem, slices, equality |
| `tests/arrays/test_bytestring_array.py` | `BytestringArray` read + oversized elements |
| `tests/arrays/test_bytestring_tree.py` | `BytestringTree` leaf_length |
| `tests/arrays/test_table_array.py` | `TableArray` read |
| `tests/arrays/test_linktree.py` | `LinkTree` find_leaf, collect_leaves, size mismatches |
| `tests/arrays/test_linktree_reduce.py` | `linktree_reduce` edge cases |
| `tests/arrays/test_helpers.py` | `limits_to_cumulative`, `limits_to_individual` |

### Data model tests (`tests/data_model/`)
| Test file | Tests for |
|---|---|
| `tests/data_model/conftest.py` | Shared fixtures |
| `tests/data_model/test_primitive.py` | `PrimitiveInt`, `PrimitiveFloat` encode/decode |
| `tests/data_model/test_fixed_array_type.py` | `FixedArrayType` init, encode_bytes, decode from blocks/links |
| `tests/data_model/test_var_array_types.py` | `DataArrayType`, `BytestringArrayType`, `BlockArrayType` |
| `tests/data_model/test_struct.py` | `StructType`, `LazyStructMapping` |
| `tests/data_model/test_adapter.py` | `AdapterCodec` |
| `tests/data_model/test_bytestring_type.py` | `BytestringType` |

### Schema tests (`tests/schema/`)
| Test file | Tests for |
|---|---|
| `tests/schema/conftest.py` | Shared fixtures, sample `HashBuffer` subclasses |
| `tests/schema/test_struct.py` | `HashBuffer` encode/decode roundtrip |
| `tests/schema/test_field_types.py` | `Field` descriptor, type resolution |
| `tests/schema/test_arrays.py` | `Array()` dispatch to correct array type |
| `tests/schema/test_fixed_arrays.py` | Fixed-count arrays via schema DSL |
| `tests/schema/test_adapters.py` | `Bool`, `String`, `EnumType` adapters |
| `tests/schema/test_decode.py` | Decode edge cases |
| `tests/schema/test_lazy.py` | Lazy LINK resolution |

### Integration tests
| Test file | Tests for |
|---|---|
| `tests/test_vectors_json.py` | JSON test vectors (positive: decode + encode roundtrip + exact bytes; negative: expected failures; link-DAG bombs: valid-per-block, memoized-traversal check) |
| `tests/test_schema_json.py` | `dump_schema` / `load_schema` roundtrip |
| `tests/test_schema_coverage.py` | Schema coverage checks |
| `tests/test_trezorproto.py` | trezorlib ↔ hashbuffers bridge |

## JSON Test Vectors

Located in `vectors_json/`. Generated by `vectors_json/generate_vectors.py`.

### Positive vectors (`positive.json`)
Each vector has: `name`, `schema` (JSON schema dict), `message` (JSON data), `root_digest`, `store` (digest→hex block map).

Tests: `test_decode` (store→decode→compare), `test_encode_roundtrip` (encode→decode→compare), `test_encode_exact` (encode→compare bytes+digests).

Vector names: `inline_int`, `all_primitives`, `signed_negative`, `bool_field`, `string_field`, `bytes_field`, `enum_default_repr`, `enum_u16_repr`, `nested_struct`, `all_null`, `required_fields`, `fixed_array`, `var_data_array`, `string_array`, `bytes_array`, `struct_array`, `struct_array_with_count`, `large_data_outlink`, `large_array_linktree`, `nested_struct_outlink`, `sparse_indices`

### Negative vectors (`negative.json`)
Each vector has same shape plus `error` description. Test: `test_decode_fails` (decode must raise).

Vector names: `reserved_header_bit`, `table_too_small`, `table_depth_violation`, `entry_offset_oob`, `link_not_4_aligned`, `link_limit_zero`, `block_not_4_aligned`, `subblock_exceeds_parent`, `slots_bad_sentinel`, `slots_decreasing_offsets`, `links_reserved_nonzero`, `links_not_increasing`, `wrong_block_type`, `direct4_not_4_aligned`, `direct8_not_4_aligned`, `fixed_array_block_misaligned`, `data_align_power_reserved`, `data_elem_info_reserved_bit`, `table_overlapping_entries`, `table_layout_gap`, `table_trailing_padding`

Adversarial negatives (resource-exhaustion / off-by-one bounds; all must be rejected, cheaply and safely): `deep_nested_table` (1023 embedded TABLEs, depth limit ignored → stack-overflow trap), `table_overlap_dag_bomb` (8-level nest that **upholds** the depth limit but each level's 508 BLOCK entries all point at the same child → 508⁸ paths; rejected at the second overlapping entry via the non-overlap rule), `self_embedding_block` (BLOCK offset 0 → self-recursion), `data_elem_size_zero` (stride 0 → divide-by-zero), `table_last_entry_overrun_by_one`, `table_trailing_byte`, `table_count_overflow_by_one`, `slots_sentinel_over_by_one`, `slots_sentinel_under_by_one`, `data_length_off_by_one`, `links_size_off_by_one`, `direct4_overflows_size_max` (DIRECT4 at offset 8188 in a max-size 8191-byte block → read ends at 8192, 1 past SIZE_MAX). Note: DATA/SLOTS/LINKS-defect vectors (including the pre-existing `slots_*`/`links_*`/`data_too_small`) are **embedded as a BLOCK entry of a root TABLE** (via `embed_in_table`), because the harness decodes the root as a TABLE — a bare sub-block as root would reject only for being the wrong block type.

### Link-DAG bombs (`link-dag-bomb.json`)
Well-formed *per block* (each block decodes + validates standalone, digests match) but the link graph is a resource-exhaustion trap: each block links to one shared child with high fan-out, so the store holds `levels + 1` blocks yet there are `fanout ** levels` root→leaf paths. Test class `TestLinkDagBombs`: `test_root_validates` + `test_memoized_traversal_is_linear` (a digest-memoizing whole-graph walk visits each unique block once). These cannot be negatives: a single-block validator correctly accepts every block and does not follow links.

Vector names: `table_link_dag_bomb` (20 TABLEs, each with 24 LINK entries to the same next block), `links_dag_bomb` (20 LINKS blocks, each with 24 links to the same next block, **all depth 4** — also ignores the link-tree depth limit, so a naive recursive traverser descends 20 levels past the depth-4 bound). Both: 21 unique blocks, 24²⁰ ≈ 4×10²⁷ paths.

## TABLE Heap Layout Rule

`TABLE` vtable ends with a sentinel (offset = block size) only when the last
logical entry is a SPAN. Every offset-bearing entry (`NULL`, `SPAN1`/`SPAN2`/`SPAN4`,
`BLOCK`, `LINK`) stores the **end of the previous entry** (the running cursor).
`INLINE` is skipped in the chain. The reader align-ups that stored offset to the type's alignment (1, 2, or 4;
`NULL` is 1 and never forces an align-up). Span length is the distance to the next
offset (or the sentinel / block size) and must be a multiple of the alignment.
A table of only SPAN1s is the old SLOTS block; a `LINK` can sit between spans.

## Key Concepts Quick Reference

- **Span1/2/4**: packed heap bytes with alignment 1/2/4; large integers/floats are 1-element spans
- **Inline**: 13-bit integer stored in the vtable entry (not an offset)
- **Null**: empty field; offset participates in the chain; alignment 1 (never forces align-up)
- **Block entry**: sub-block embedded on heap
- **Link entry**: 36-byte hash reference to an external block
- **Sentinel**: extra vtable NULL whose offset equals block size; required only when the last entry is a SPAN
- **Outlink**: converting an embedded block to a link when it doesn't fit
- **Link tree**: recursive `LinksBlock` for arrays > 8 KiB. Max depth 4.
- **TABLE nesting depth**: embedded sub-tables bounded by 3-bit `depth` (max 7)
- **BytestringArray**: TABLE of SPAN entries, with LINK/BLOCK mixed in for oversized strings
- **TableArray**: array of structs via TABLE blocks, possibly in a link tree
