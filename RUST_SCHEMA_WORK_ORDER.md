# Work order: schema layer for the Rust codec

Status: ready for implementation
Audience: an implementing agent working in this repository
Owner decisions are final unless this document says "ask".

## 0. How to use this document

Read this whole document before writing code. Then read, in order:

1. `CLAUDE.md` (project rules, build commands).
2. `.claude/CODEBASE_MAP.md` (where things are).
3. `wire-format-schema.md` sections: *Primitives*, *Enums*, *Booleans*, *Lists*,
   *Strings*, *Structs* (all subsections), *Encoding* up to and including
   *Structs → Construction and fitting*, and *Canonical encoding*.
4. `wire-format-codec.md` sections on `TABLE`, `DATA`, `LINKS`, and link traversal.
5. `rust/hashbuffers/src/codec/` (the whole codec; ~2.8k lines).
6. `c/hashbuf_sbr.c` (a C reader of the same subset; use it as a reference for
   validation logic, not as an API model).

Execute the phases in section 7 in order. Each phase ends with an acceptance
check. Do not start a phase before the previous one passes.

The specs are the source of truth. If this document contradicts a spec, the spec
wins: **stop and ask the owner** rather than choosing.

## 1. Goal

Add a schema layer to the Rust `hashbuffers` crate, and rewrite the Rust backend
of the code generator (`codegen/`) to target it. The supported schema subset is a
small superset of protobuf. Other schema features stay unsupported for now, but
the design must not block them.

## 2. Scope

### 2.1 In scope

| Feature | Notes |
|---|---|
| Structs | Members are required, `optional`, or have a `default`. Optional `struct_id`. `reserved` indices. |
| Integers | `u8 u16 u32 u64 i8 i16 i32 i64`. Compact encoding as struct members; fixed width as list elements. |
| `bool` | Built-in sealed enum, `u8`, values 0 and 1. |
| Enums | Unsigned reprs `u8`–`u64`. Sealed and `open`. |
| Strings | `utf8<..>`, `utf8<N>`, `utf8<..N>`, and the alias `string`. |
| Lists | One dimension only. Element is an integer, `bool`, enum, string, or struct. Ranges `<..>`, `<N>`, `<..N>`. `u8<…>` is a byte string. |
| Defaults | Integer, bool, enum, string defaults. `default=empty` for variable-size lists. |
| `inline` | Supported. The owner will start with every member `inline`. |
| Decoding | Embedded members, plus single-link outlinks resolved by the caller (section 4.4). |
| Encoding | No outlinking. Everything is embedded; a value that does not fit in one block is an error. |

### 2.2 Out of scope (must produce a clear error, not wrong behaviour)

- `f32`, `f64`.
- Tagged unions, maps.
- Multi-dimensional lists (a list whose element is a list; a string counts as a
  list here, so `utf8<..><..>` **is in scope**: a list of strings is explicitly
  supported. Any other list-of-list is out of scope).
- Link trees: following a `LINKS` *block*, or an embedded `LINKS` array with more
  than one link (see 4.5 for the exact behaviour).
- Outlinking during encoding (struct fitting steps 1–4).
- Recursive structs: the Rust backend MAY reject them. Reject them in codegen
  with a clear message.

The codegen Rust backend must reject out-of-scope schemas with
`codegen::error::Error::new("rust backend does not support <feature> yet")` (or
an equivalent message naming the member). It must never emit code that compiles
but behaves incorrectly.

### 2.3 Files you may change

- `rust/` (new code and codec additions listed in 5.1).
- `codegen/src/emit/rust.rs`, `codegen/src/layout.rs`, `codegen/src/check.rs`
  only as described in phase 2, `codegen/tests/vectors/*/schema.rs` (golden
  files, regenerated), `codegen/README.md`.
- `example/`.
- `.claude/CODEBASE_MAP.md` (must be updated at the end).

### 2.4 Files you must NOT change

- `wire-format-codec.md`, `wire-format-schema.md` (ask if you think they are wrong).
- Anything under `src/hashbuffers/` (Python), `tests/` (Python), `vectors_json/`.
- `c/`.

## 3. Hard constraints

1. The `hashbuffers` crate stays `#![no_std]`, allocation-free, and
   `#![forbid(unsafe_code)]`. Tests may use `alloc`/`std`.
2. `cargo check --target thumbv7em-none-eabihf` must keep passing for
   `rust/hashbuffers`.
3. **No synchronous block store.** The runtime never fetches blocks. Anything that
   depends on another block is handed back to the caller as a value the caller
   resolves later (section 4.4). Do not add a `BlockStore` trait or callback to
   the decode path.
4. Generated code is thin: types, getters, and calls into the runtime. Wire
   behaviour (compact integers, strides, counts, UTF-8, links, encoding) lives in
   the runtime crate, not in emitted code.
5. No `unsafe` in generated code.
6. MSRV is Rust 1.81 (see `rust/hashbuffers/Cargo.toml`). GATs are allowed.
7. Follow the existing codec style: `&'static str` reasons in errors, doc
   comments on every public item (`missing_docs` is a warning), tests in
   `mod tests` next to the code.

## 4. Design (normative)

The runtime goes in a new module `rust/hashbuffers/src/schema/`, exported from
`lib.rs` as `pub mod schema;`. Suggested files: `mod.rs`, `error.rs`,
`scalar.rs`, `list.rs`, `string.rs`, `member.rs` (validation and getter
helpers), `resolve.rs`, `encode.rs`. You may split differently.

### 4.1 Validation model: validate once per block

A struct view is created by `open`, which runs **all** spec validation (schema
§ *Structs → Validation*) for everything embedded in that block, recursively
through embedded sub-structs and list elements. After `open` succeeds, every
getter is infallible.

This mirrors `c/hashbuf_sbr.c`. Validation does not follow links (the spec says
following links is not part of validation); the linked block is validated when
the caller resolves it.

Per member, `open` checks (in this order, see the spec for exact wording):

1. Index `>= table.len()` is treated as `NULL`.
2. Required member: entry is not `NULL`. Optional or defaulted member: `NULL`
   means absent; skip the remaining checks.
3. Entry is `LINKS`: the member must be *outlinkable* (4.3). The array must have
   one link (more than one: see 4.5). The last link's `limit` (the element count) must be
   within the member's count range when the member is a list or string. Nothing
   else is checked.
4. Integer, enum, `bool` member: entry is `DATA`; byte length is `<=` the type
   width (compact integer). For signed types the value is sign-extended from the
   last byte. `bool` value is 0 or 1. Sealed enum value is a known member.
5. List of integers/enums/bools: entry is `DATA`; byte length is a multiple of
   the element width; element count is within the range; for `bool` and sealed
   enums every element is valid.
6. String: entry is `DATA`; byte count is within the range; bytes are valid
   UTF-8 (`core::str::from_utf8`).
7. Sub-struct: entry is `TABLE`; recursively valid.
8. List of strings or structs: entry is `TABLE`; element count within range; no
   `NULL` entries; each element is either a valid embedded element or, if the
   element type is outlinkable, a single-link `LINKS` array (count-checked as in
   step 3).
9. If the `TABLE`'s `struct_id` is specified (not `0xffff`) and differs from the
   schema's, reject. (Embedded tables report `Unspecified`; verify what the codec
   returns for them.)

Extra members beyond the schema are ignored. `reserved` indices are ignored.

The range check uses `min..=max` from `ir::Range` (`Fixed(n)`: `n..=n`;
`Max(n)`: `0..=n`; `Variable`: `0..=u32::MAX`). Exact size and maximum size use
the same code.

### 4.2 Errors

```rust
pub enum Error {            // in schema::error
    Codec(DecodeError),
    MissingRequired { index: u16 },
    WrongArrayType { index: u16 },
    CountOutOfRange { index: u16 },
    IntegerTooWide { index: u16 },
    BadStride { index: u16 },
    InvalidValue { index: u16, reason: &'static str }, // bool, enum, utf8
    UnexpectedLink { index: u16 },                       // link in non-outlinkable member
    StructIdMismatch,
    Unsupported(&'static str),                           // link trees etc.
}
```

The exact variant set may change; keep the member index in every per-member
error. Implement `Display`, `core::error::Error`, `From<DecodeError>`. For errors
inside a list element, the index refers to the list member (element index
optional, your choice).

`ResolveError` (4.4): `DigestMismatch`, `Decode(DecodeError)`,
`Mismatch(&'static str)` (wrong block type, count differs from link limit),
`Schema(Error)`. Reuse or wrap `codec::FollowError` if it fits.

### 4.3 Outlinkability (decides getter return types)

A member is **outlinkable** unless one of:

- it is marked `inline`;
- it is an integer, enum, or `bool`;
- it is a list or string whose maximum encoded byte size is known and `<= 36`
  (`max_count * element_width`; for strings `max_count` bytes). `<..>` is
  unbounded and therefore outlinkable.

**Struct-typed members (and lists of structs) are always outlinkable unless
`inline`.** This matches the Python implementation
(`StructType.is_outlinkable() -> True`) and the spec's § *Inlining* rule about
statically small structs at maximum nesting depth.

The same rule applies to list *elements*: a struct element or string element of
a `TABLE` list may be a single-link `LINKS` iff the element type is outlinkable
by the rule above (`inline` does not apply to elements; there is no element-level
`inline` modifier).

A `LINKS` entry in a non-outlinkable member is `Error::UnexpectedLink`.

**Codegen must use exactly this rule**, which differs from the current
`codegen::layout::must_embed`. See phase 2, task 2.1.

### 4.4 `Resolvable` and caller-driven resolution

```rust
/// A family of views: lets a link resolved later produce a view with a new lifetime.
pub trait SchemaType {
    type View<'a>: Copy;
    /// Entry type of a block holding this value (`TABLE` for structs and string/struct lists, `DATA` otherwise).
    const LEAF: EntryType;
    /// Validate and wrap an array (embedded or a block's payload).
    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error>;
}

#[non_exhaustive]
pub enum Resolvable<'a, T: SchemaType> {
    /// Embedded in the block we already have.
    Ready(T::View<'a>),
    /// In another block; the caller fetches it and calls `resolve`.
    Link(Outlink<T>),
}

#[derive(Clone, Copy)]
pub struct Outlink<T: SchemaType> { link: Link, _t: PhantomData<T> }

impl<T: SchemaType> Outlink<T> {
    pub fn link(&self) -> &Link;
    pub fn digest(&self) -> Digest;
    /// SHA-256 of `block` equals the digest; `Block::parse`; block entry type is
    /// `T::LEAF` (a `LINKS` block → `Unsupported`); element count equals
    /// `link.limit()`; `T::open` on the payload.
    pub fn resolve<'b>(&self, block: &'b [u8]) -> Result<T::View<'b>, ResolveError>;
}
```

Required properties:

- `Outlink` **copies** the 36-byte `Link`; it does not borrow the parent block.
  The caller must be able to drop the parent buffer and fetch the child into the
  same memory. Add a unit test that does this (parent buffer reused for the
  child).
- Digest verification uses the existing `sha2` dependency
  (`default-features = false`). Add a small codec helper, e.g.
  `Link::verify(&self, block: &[u8]) -> bool` or `fn digest_of(&[u8]) -> Digest`.
- When the resolved value is a struct with a `struct_id`, `open` checks it
  (4.1 step 9).

Families provided by the runtime:

| Family | `View<'a>` |
|---|---|
| `ScalarList<'static, T>` or a marker `ScalarListOf<T>` | `ScalarList<'a, T>` |
| `Utf8` (marker) | `&'a str` |
| `StructListOf<S>` / `Utf8ListOf` (markers) | `StructList<'a, S>` / `StrList<'a>` |

Generated structs implement `SchemaType` on `Foo<'static>` with
`type View<'a> = Foo<'a>`. (No second generated name is needed. If this turns out
to be awkward in practice, a generated marker type is acceptable; record the
choice in the codegen README.)

### 4.5 Link trees (not supported yet)

- An embedded `LINKS` array with more than one link is valid per spec, so
  `open` **accepts** it (count check against the range only, 4.1 step 3). The
  getter returns a third variant, `Resolvable::Tree(Links<'a>)`, which exposes
  only the raw `Links` view and offers no resolution helpers. Because the enum
  is `#[non_exhaustive]`, proper tree support can replace this later.
  Consequently step 3 of 4.1 reads "one link → `Link`, more → `Tree`", not
  "exactly one link".
- `Outlink::resolve` on a block whose type is `LINKS` returns
  `ResolveError::Schema(Error::Unsupported("link trees"))`.

### 4.6 Runtime read types

- `trait Scalar: Copy` for `u8`…`i64`, `bool`, and generated enums. Provides
  `const WIDTH: usize`, `fn from_compact(&[u8]) -> Option<Self>` (fails on too
  many bytes and on invalid enum/bool values), `fn from_fixed(&[u8]) -> Option<Self>`
  (exactly `WIDTH` bytes, little-endian). Signed compact: sign-extend from bit 7
  of the last byte; zero bytes means `0`.
- Open enums: the getter returns `Open<E>` (`Known(E) | Unknown(raw)`) or
  `Result<E, Repr>`; pick one and use it everywhere. Sealed enums return `E`.
- `ScalarList<'a, T>` over a `Data` with stride `T::WIDTH`: `len`, `is_empty`,
  `get(i) -> Option<T>`, `iter()`. For `u8`, also `as_bytes() -> &'a [u8]`.
  Embedded `DATA` has stride 1 on the wire. Rebuild it with
  `Data::new(slot.data(), T::WIDTH as u16)`. An outlinked `DATA` block's header
  stride must equal `T::WIDTH`.
- `StrList<'a>` and `StructList<'a, S>` over a `Table`: `len`, `get(i)`,
  `iter()`. If the element type is outlinkable, items are
  `Resolvable<'a, Elem>`; otherwise they are the view directly.
- Empty views for `default=empty`: add `Table::empty()` / `Data::empty(stride)`
  constructors to the codec if none exist.

### 4.7 Generated read API

For `struct Foo @7 { … }` emit:

```rust
#[derive(Clone, Copy)]
pub struct Foo<'a> { table: Table<'a> }

impl<'a> Foo<'a> {
    pub const STRUCT_ID: Option<u16> = Some(7);
    /// Validate an embedded or block table.
    pub fn open(table: Table<'a>) -> Result<Self, schema::Error>;
    /// `Block::parse`, must be a `TABLE` block, then `open`.
    pub fn decode(block: &'a [u8]) -> Result<Self, schema::Error>;
    pub fn table(&self) -> Table<'a>;
    // getters…
}
impl schema::SchemaType for Foo<'static> { … }
```

Getter return types (`T` is the value view: integer, enum, `bool`, `&'a str`,
`ScalarList<'a, _>`, `StrList<'a>`, `StructList<'a, _>`, or a struct view):

| Member | Not outlinkable | Outlinkable |
|---|---|---|
| required | `T` | `Resolvable<'a, F>` |
| `optional`, no default | `Option<T>` | `Option<Resolvable<'a, F>>` |
| `default=<value>` (scalars, strings) | `T` (returns the default when absent) | `Resolvable<'a, F>`, with `Ready(default)` when absent |
| `default=empty` (lists) | `T` (empty view when absent) | `Resolvable<'a, F>`, `Ready(empty)` when absent |

Removing an `inline` modifier therefore changes the getter's type, which is
intended: the compiler finds all call sites.

Getters are implemented by calling runtime helpers. Because `open` has already
validated, helpers may use `expect("validated by open")` internally; that is
the only permitted source of panics.

Enums: keep the existing enum emission in `emit/rust.rs` (`#[repr]`, `from_raw`,
`TryFrom`) and add the `Scalar` impl.

### 4.8 Encoding (no outlinking)

For each struct emit a plain value type that borrows its contents:

```rust
pub struct FooEnc<'a> {
    pub a: u32,                       // required
    pub b: Option<i16>,               // optional
    pub c: u8,                        // default=5 (omitted when == 5)
    pub name: &'a str,                // string, required
    pub tags: &'a [&'a str],          // list of strings, default=empty (omitted when empty)
    pub nums: Option<&'a [u32]>,      // optional list, no default
    pub sub: BarEnc<'a>,              // required struct, by value
    pub opt_sub: Option<&'a BarEnc<'a>>,
    pub subs: &'a [BarEnc<'a>],
}
impl codec::ArrayToBytes for FooEnc<'_> { … }   // TABLE; build_metadata = struct_id or 0xffff
impl schema::Encode for FooEnc<'_> { fn nesting_depth(&self) -> u8; }
```

Runtime pieces:

- `CompactInt` (≤ 8 bytes stack buffer) implementing `ArrayToBytes` as `DATA`,
  stride 1, **shortest** encoding (zero is empty; signed keeps the sign bit).
- `ScalarListEnc<'a, T>` over `&'a [T]`: `DATA`, stride `WIDTH`, little-endian.
- `BytesEnc<'a>` for `&'a str` / `&'a [u8]`: `DATA`, stride 1.
- `TableListEnc<'a, E>` over `&'a [E]` where `E: ArrayToBytes`: `TABLE`, no
  `NULL` entries. `TableEncoder` takes a slice of trait objects; for runtime-length
  lists either factor its loop into a reusable codec helper or implement the loop
  directly. Do not duplicate the entry-writing logic more than once.
- `encode_root(value: &impl Encode, out: &mut [u8]) -> Result<usize, EncodeError>`:
  checks `nesting_depth() <= NESTING_DEPTH_MAX` and size `<= SIZE_MAX`, then
  `codec::block::encode_block`.

Encoding rules (canonical encoding, schema § *Canonical encoding*):

- Required members are always written; a required zero integer is an **empty
  `DATA`**, not `NULL`.
- A member equal to its default is written as `NULL`. An empty list with
  `default=empty` is `NULL`. `Some(&[])` for an optional list without default is
  an empty array, not `NULL`.
- Trailing `NULL` entries are truncated; an all-absent struct is an empty `TABLE`.
- Embedded struct tables carry no metadata; only the root block stores
  `struct_id`.
- The encoder checks the schema's count range for lists and strings and returns
  `EncodeError` on violation. It does not need to re-validate UTF-8 (`&str` is
  already valid).
- `inline` is irrelevant here (nothing is ever outlinked). A value too large for
  one block fails with `EncodeError`.

`byte_size()` may be computed recursively each time it is called; quadratic cost
in nesting depth is acceptable for now.

## 5. Changes to existing code

### 5.1 Codec (`rust/hashbuffers/src/codec/`)

Add only what is needed, with tests:

- Digest helper (4.4).
- `Table::empty()`, `Data::empty(stride)` (or equivalent) for empty-list defaults.
- Optionally a reusable table-entry writer for runtime-length item lists (4.8).

Do not change existing behaviour. All existing tests must keep passing.

### 5.2 Codegen

The current `codegen/src/emit/rust.rs` targets a runtime API that no longer
exists (`data_types::locate`, `TableBlock`, `Handle`, `BlockData`). Rewrite the
struct emission completely, keep enum emission, and make unions, maps, floats,
multi-dimensional lists and recursive structs errors (2.2).

## 6. Testing requirements

1. **Runtime unit tests** in `rust/hashbuffers/src/schema/*` (`mod tests`):
   compact ints for every width and sign (including min/max, zero, too wide),
   bool/enum validation, stride and count checks, UTF-8 rejection, required
   missing, unexpected link, struct_id mismatch, `Resolvable` with digest match
   and mismatch, buffer reuse for resolution, encoder canonical output.
   Hand-write small `open` implementations in tests (as the generator would) so
   the runtime is tested independently of codegen.
2. **Conformance crate** `rust/schema-tests/` (add to `rust/Cargo.toml`
   workspace members, not to `default-members` if it slows the default build;
   your call). Its `build.rs`:
   - reads `../../vectors_json/positive-schema.json` and `negative-schema.json`;
   - for every vector whose schema is in scope, compiles the `schema` field (it is
     the JSON IR; use `hashbuffers_build::parse_json` + the Rust emitter) into a
     module named after the vector;
   - generates a dispatch `fn open_root(vector: &str, block: &[u8]) -> Result<(), Error>`;
   - writes a list of skipped vectors with the reason (so the skip list is
     reviewable).
   Tests:
   - every in-scope positive vector opens successfully (resolve single-link
     outlinks from the vector's `store`, verifying digests);
   - every in-scope negative vector is rejected;
   - for every in-scope positive vector with no outlinks, hand-written tests
     compare decoded values with the vector's `message`, and encode the same
     message with the `Enc` types and compare bytes with `store[root_digest]`
     **exactly**. Hand-writing these per vector is expected (about 25 vectors).
3. **Codegen golden files**: regenerate with `UPDATE_VECTORS=1 cargo test` in
   `codegen/` and review the diff. Add a golden vector covering every getter
   shape in the table in 4.7.
4. `example/` builds and runs: fix `example/Cargo.toml` to depend on
   `../rust/hashbuffers`, update `src/main.rs` to the new API, and show both an
   embedded member and a resolved outlink.

## 7. Phases

### Phase 1: runtime read path, embedded only

Implement 4.1, 4.2, 4.6 and the codec helpers needed for them. `Resolvable` can
exist with only `Ready` used. Test with hand-written `open` functions.

**Acceptance:** `cargo test` in `rust/` passes; thumbv7em check passes; unit
tests from 6.1 for everything except resolution and encoding exist.

### Phase 2: codegen read path

- 2.1 Implement the outlinkability rule of 4.3 in `codegen/src/layout.rs`
  (structs are outlinkable unless `inline`; lists/strings by maximum encoded
  size). **Before changing `must_embed`, check every caller** (`check.rs` uses it
  for size and depth checks, the C backend may use it). If changing it would
  change behaviour of the C backend or break `codegen` tests in a way that is not
  obviously correct, add a separate function for the Rust backend instead and
  **ask the owner**.
- 2.2 Rewrite `emit/rust.rs` per 4.7 (read side only). Reject out-of-scope
  features.
- 2.3 Regenerate golden files; add the getter-shapes golden vector.

**Acceptance:** `cargo test` in `codegen/` passes; generated code for every
golden vector in scope compiles against the runtime (add a compile test, e.g.
the conformance crate from phase 3, or a `trybuild`-free `include!` test).

### Phase 3: conformance, decode

Build `rust/schema-tests/` (6.2) without the encode comparisons. Outlinked
vectors are skipped until phase 4 (list them in the skip list).

**Acceptance:** all in-scope positive vectors open; all in-scope negative
vectors are rejected; skip list reviewed and each skip has a reason from 2.2.

### Phase 4: outlinks

Implement 4.4 and 4.5. Generated getters for outlinkable members return
`Resolvable`. Un-skip the single-link outlink vectors in the conformance crate.

**Acceptance:** outlink vectors (e.g. `nested_struct_outlink`, and any other
single-link vector) pass, resolving from `store` with digest verification; a
tampered store byte makes resolution fail with `DigestMismatch`.

### Phase 5: encoding

Implement 4.8 in the runtime and the emitter. Add the exact-bytes comparisons to
the conformance crate.

**Acceptance:** every in-scope, non-outlinked positive vector re-encodes to
identical bytes from its `message`. Encoding a value over `SIZE_MAX` or nested
too deep returns an error.

### Phase 6: wrap-up

- `example/` (6.4).
- `codegen/README.md`: update the backend coverage section (what the Rust
  backend supports, the `SchemaType`/`Resolvable` model).
- `.claude/CODEBASE_MAP.md`: add the `schema` module, the conformance crate, and
  correct the codegen/example notes.
- Run `cargo fmt` and `cargo clippy` in `rust/` and `codegen/`; fix new warnings.

## 8. Definition of done

- [ ] All phase acceptance checks pass.
- [ ] `cargo test` passes in `rust/` and `codegen/`.
- [ ] `cargo check --target thumbv7em-none-eabihf -p hashbuffers` passes.
- [ ] `uv run pytest tests/ -q` still passes (nothing in Python should change).
- [ ] Every out-of-scope feature in 2.2 produces a codegen error, covered by a
      test.
- [ ] No `unsafe`, no allocation in `rust/hashbuffers/src`.
- [ ] CODEBASE_MAP and codegen README updated.

## 9. When to stop and ask the owner

- A spec rule seems to contradict this document or the vectors.
- A vector you believe is in scope fails and the cause looks like a vector or
  spec bug rather than your code.
- Task 2.1 would change behaviour outside the Rust backend.
- You want to add a dependency to `rust/hashbuffers`.
- A design element in section 4 is unworkable in Rust as specified (e.g.
  lifetime problems with `SchemaType`). Describe the problem and a proposed
  alternative; do not silently redesign.
