# Spec Update Checklist

When `wire-format-codec.md` or `wire-format-schema.md` is modified, use this checklist
to propagate changes through the codebase.

## 1. Understand the change

- [ ] Identify which spec sections changed (diff the modified spec file)
- [ ] Classify the change: new feature, behavioral change, constraint change, clarification-only
- [ ] If clarification-only with no behavioral impact, skip to step 6

## 2. Update core codec (`src/hashbuffers/codec.py`)

Changes to block encoding, headers, tagged values, links, or validation rules.

- [ ] `Entry` / `EntryType` — 3-bit type + 13-bit value, reserved `0b100`–`0b111`
- [ ] `BlockHeader` — entry plus type-specific 16-bit metadata
- [ ] `Link` — digest size, limit field size (currently 36 bytes: 32 + 4)
- [ ] `Slot` / `Array` — TABLE entry encoding and offsets
- [ ] `TableBlock` / `DataBlock` / `LinksBlock` — block structure, validation
- [ ] `Block.validate()` methods — alignment, size, and structural constraints
- [ ] `Reader` / `check_bounds` — low-level read primitives

Also check: `src/hashbuffers/util.py` — `align_up`, `chunk_even_sized`,
`pack_flat_array`/`unpack_flat_array`.

## 3. Update fitting and array logic

Changes to how values are placed in blocks, or how arrays/link trees work.

### Fitting (`src/hashbuffers/codec.py`)
- [ ] `fit_struct()` — member outlinking, nesting depth, largest-first ordering
- [ ] `fit_table()` — table-array packing, max block size (currently 8 KiB)
- [ ] `_outlink_mandatory()` / `_outlink_pointer()` — mandatory outlinks and depth
- [ ] Alignment scoring and entry ordering

### Arrays (`src/hashbuffers/arrays.py`)
- [ ] `LinkTree` — link tree navigation, binary search, depth and leaf-type checks
- [ ] `build_data_array()` / `build_data_array_from_buffer()` / `build_table_array()` — array construction
- [ ] `linktree_reduce()` — link tree construction
- [ ] `TreeArray` — array reader
- [ ] Limit encoding (cumulative vs individual)

## 4. Update data model and schema layers

Changes to type system, struct encoding, or schema semantics.

### Data model (`src/hashbuffers/data_model/`)
- [ ] `common.py` — `FieldType`, `FixedFieldType`, `FetchFn`, outlink helpers
- [ ] `primitive.py` — compact integers, floats, and their sizes
- [ ] `struct.py` — `StructType`, `LazyStructMapping`, `LazyLink`, field indexing
- [ ] `array.py` — `FixedArrayType`, `DataArrayType`, `BytestringType`, `TableArrayType`
- [ ] `adapter.py` — type adapters (Bool, String, Enum conversions)

### Schema DSL (`src/hashbuffers/schema.py`)
- [ ] `Field` descriptor, `HashBuffer` base class
- [ ] `Array`, `Bytes`, `String`, `Bool`, `EnumType`
- [ ] `encode()` / decode logic

### Schema JSON (`src/hashbuffers/schema_json.py`)
- [ ] `dump_schema()` / `load_schema()` — if schema serialization format changed

### Codegen (`codegen/`)
- [ ] `src/ir.rs` — the resolved AST every backend consumes
- [ ] `src/wire.rs` — the compact JSON IR and `resolve`/`to_wire`
- [ ] `src/kdl.rs` — KDL dialect parsing
- [ ] `src/check.rs` — static checks the spec requires
- [ ] `src/layout.rs` — fixed size, alignment, `DATA` element, nesting depth
- [ ] `src/emit/rust.rs`, `src/emit/python.rs`, `src/emit/json.rs` — one per target
- [ ] `tests/codegen.rs` — the spec-example and example-schema conformance tests

### Block store (`src/hashbuffers/codec.py`)
- [ ] `BlockStore` / `OutlinkedBlock` — block lookup and digest handling
      (`fetch` currently does not verify digests; see `KNOWN_ISSUES.md` § 2)

## 5. Update tests

### Find affected tests

Map spec changes to test files:

| Spec area | Test files |
|---|---|
| Block encoding/structure | `tests/codec/test_entries.py`, `tests/codec/test_table.py`, `tests/codec/test_data.py`, `tests/codec/test_links.py` |
| Block metadata | split across `tests/codec/test_data.py`, `tests/codec/test_table.py`, `tests/codec/test_links.py` |
| Primitives | `tests/codec/test_entries.py`, `tests/data_model/test_primitive.py` |
| Alignment / padding | `tests/test_util.py`, `tests/codec/test_fitting.py` |
| Table fitting | `tests/codec/test_fitting.py` |
| Block store / hashing | `tests/codec/test_store.py` |
| Arrays (building) | `tests/arrays/test_build.py`, `tests/arrays/test_linktree_reduce.py` |
| Arrays (reading) | `tests/arrays/test_tree_array.py`, `tests/arrays/test_linktree.py` |
| Link trees | `tests/arrays/test_linktree.py`, `tests/arrays/test_linktree_reduce.py` |
| Data model types | `tests/data_model/test_*.py` |
| Schema DSL | `tests/schema/test_*.py` |
| Schema JSON | `tests/tools/test_schema_json.py` |
| Trezor bridge | `tests/tools/test_trezorproto.py` |
| Inspector / CLI | `tests/tools/test_inspector.py`, `tests/tools/test_main.py` |

### Update tests

- [ ] Modify existing tests to match new spec behavior
- [ ] Add new tests for any new spec features or constraints
- [ ] Add negative tests for any new invalid states the spec defines

### Regenerate test vectors

If the change affects encoding, block layout, or validation:

```bash
uv run python vectors_json/generate_vectors.py
```

- [ ] Update `vectors_json/generate_vectors.py` if vector generation logic needs changes
- [ ] Regenerate `vectors_json/positive-codec.json`, `positive-schema.json`,
      `negative-codec.json`, `negative-schema.json`, and `bombs.json`
- [ ] Verify vectors pass: `uv run pytest tests/test_vectors_codec.py tests/test_vectors_schema.py -v`

## 6. Verify everything

Run in this order:

```bash
# Format and type-check
make style

# Run full test suite with coverage
make test

# Check coverage report if needed
make coverage
```

- [ ] `make style` passes (ruff check, ruff format, pyright)
- [ ] `make test` passes (all tests green, coverage >= 80%)
- [ ] No pyright type errors introduced

## 7. Update supporting docs

- [ ] `explained.md` — if the high-level explanation needs updating
- [ ] `inspector.md` — if inspector output or options changed
- [ ] `CLAUDE.md` — if build/test instructions changed
- [ ] `.claude/CODEBASE_MAP.md` — if modules, tests, or navigation changed
- [ ] `README.md` — if project overview needs updating

## Quick reference: commands

```bash
# Style & type checking
make style

# All tests
uv run pytest tests/ -v

# Specific test file
uv run pytest tests/codec/test_fitting.py -v

# Regenerate test vectors
uv run python vectors_json/generate_vectors.py

# Full test suite with coverage
make test

# HTML coverage report
make coverage
```
