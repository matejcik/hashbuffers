# hashbuffers-build

Code generator for the [hashbuffers wire format](../wire-format-codec.md). It reads a
schema in the KDL dialect defined by
[wire-format-schema.md](../wire-format-schema.md) or the JSON IR that schema
serializes to, and emits Rust accessor types, Python DSL classes, a C
single-block-reader header, or the JSON IR.

Generated code is deliberately dumb: it declares types and accessors and calls into
the runtime, which owns all wire behaviour (compact integers, fitting, chunking,
link trees). The codegen only parses the schema, runs the spec's static checks,
and picks the right accessor shape per target. This keeps one implementation of
the wire rules per language instead of one per generated schema.

## Usage

From `build.rs`:

```rust
fn main() {
    hashbuffers_build::compile("schema.kdl").expect("hashbuffers codegen failed");
}
```

then in the crate:

```rust
mod schema {
    include!(concat!(env!("OUT_DIR"), "/hashbuffers_schema.rs"));
}
```

`compile` accepts both `.kdl` and `.json` inputs, chosen by extension.

From the command line:

```console
$ hashbuffers-codegen --emit json,rust,python --out gen/ schema.kdl
gen/schema.json
gen/schema.rs
gen/schema.py
```

Targets: `json`, `rust`, `python`, `c-sbr` (default: `rust`).

`c-sbr` emits one header for the single-block reader in [`../c`](../c/README.md).
`--prefix P_` prefixes every public name. It rejects recursive types and maps,
and the reader it targets rejects any link at runtime.

## The KDL dialect

The schema language is KDL v2 with these conventions:

```kdl
hashbuffers-schema "0.1"   // required, current version

enum Color u8 {            // repr, optional `open`
    @0 RED
    @1 GREEN
}

struct Nested @123 {       // optional struct id
    @0 inner Inner
    @1 tag u16 optional    // optional member
    @2 desc string default="none"
    @3 tags string<..> default=empty
    @4 inner Inner inline
    reserved 5 6           // unused indices
    reserved 7 to 10       // inclusive range
}

union Outcome @134 {
    @0 ok Inner
    @1 fail u8
    @2 self Outcome
}

type Digest u8<32>          // non-recursive alias, expanded at parse time
```

Type expressions are single KDL tokens and MUST NOT contain whitespace. Use
`map<string,Foo>`; quote the whole expression to use whitespace:
`"map<string, Foo>"`.

List ranges follow the spec: `<..>` variable, `<N>` fixed, `<..N>` maximum.
Ranges are read right-to-left, so `u16<10><..><4>` desugars to nested lists.

There is no `root` in a schema: the root is a property of a test vector, not of
the schema.

### Extensions beyond the spec

* `struct`/`union`/`enum` member names are used for codegen only. Union
  variants follow `@N name type`.
* `reserved 7 to 10` spells a range as three tokens, because `7..10` is not
  valid KDL. The range is inclusive.
* `map<K,V>` takes no whitespace inside the angle brackets.

## The IRs

There are two layers, deliberately:

* [`wire.rs`](src/wire.rs) is the **compact JSON IR**: a type is either a bare
  name or an object with a `kind`. This is what the `json` backend writes and
  what `compile`/`parse_json` reads.
* [`ir.rs`](src/ir.rs) is the **resolved AST** every backend consumes: a type
  is `Primitive`, `Utf8`, `Enum`, `Struct`, `Union`, `List`, or `Map`. Names
  are resolved against the schema's known definitions by `wire::resolve`, which
  runs once for both front ends. `string` is dealiased to `utf8<..256>` here, so
  it never reaches the backends.

```json
{
  "version": "0.1",
  "enums": {
    "Color": {
      "repr": "u8",
      "open": false,
      "members": [{ "name": "RED", "value": 0 }]
    }
  },
  "structs": {
    "Nested": {
      "struct_id": 123,
      "fields": [
        {
          "index": 0,
          "name": "inner",
          "type": "Inner",
          "required": true,
          "inline": false
        },
        {
          "index": 1,
          "name": "tag",
          "type": { "kind": "list", "element": "u16", "range": { "kind": "fixed", "value": 10 } },
          "required": true,
          "inline": false,
          "default": { "integer": 5 }
        }
      ],
      "reserved": [2, 3]
    }
  },
  "unions": {
    "Outcome": {
      "struct_id": 134,
      "variants": [{ "index": 0, "name": "ok", "type": "Inner" }]
    }
  }
}
```

A `type` is either a bare string or an object with a `kind`:

| Schema | JSON |
|---|---|
| `u16` | `"u16"` |
| `bool` | `"bool"` |
| `utf8<..>` | `"utf8"` |
| `string` | `"string"` (the built-in alias for `utf8<..256>`) |
| `Foo` | `"Foo"` |
| `utf8<100>` | `{ "kind": "utf8", "range": { "kind": "fixed", "value": 100 } }` |
| `u16<10>` | `{ "kind": "list", "element": "u16", "range": { "kind": "fixed", "value": 10 } }` |
| `map<string,Foo>` | `{ "kind": "map", "key": "string", "value": "Foo" }` |

## Module layout

| Module | Purpose |
|---|---|
| `src/wire.rs` | The compact JSON IR, plus `resolve`/`to_wire` |
| `src/ir.rs` | The resolved AST every backend consumes |
| `src/kdl.rs` | KDL dialect front end: parse, expand aliases |
| `src/check.rs` | Static checks the spec requires (indices, reserved, defaults, ids, size, depth) |
| `src/layout.rs` | Static layout facts: fixed size, alignment, `DATA` element, nesting depth, and the two inlining policies (`must_embed` for C, `is_outlinkable` for Rust) |
| `src/emit/json.rs` | `to_wire` + `serde_json` |
| `src/emit/rust.rs` | Resolved IR -> Rust read views and value types over the `hashbuffers` runtime |
| `src/emit/python.rs` | Resolved IR -> `hashbuffers.schema` DSL classes |
| `src/names.rs` | Reserved words and identifier handling per target |
| `src/bin/hashbuffers-codegen.rs` | The `hashbuffers-codegen` CLI |

## Backend coverage

| Construct | Rust (read) | Rust (write) | Python |
|---|---|---|---|
| Primitives, `bool`, strings | yes | yes | yes |
| Enums, sealed and `open` | yes (`E`, `Open<E>`) | yes | yes |
| Lists: `<N>`, `<..>`, `<..N>` | yes | yes | `<..N>` unsupported |
| Lists of strings | yes | yes | yes |
| Lists of structs | yes | yes | yes |
| Structs, `struct_id`, `reserved` | yes | yes | yes |
| `optional`, `inline` | yes | `inline` is irrelevant | yes |
| `default` values | yes | omitted when equal | `default=` |
| `f64`/`f32` | no | no | yes |
| Tagged unions | no | no | no (DSL has no unions yet) |
| Maps | no | no | no (DSL has no maps yet) |
| Multi-dimensional lists | no (except a list of strings) | no (except a list of strings) | yes |
| Recursive structs | no (rejected) | no (rejected) | yes |

Unsupported constructs are a hard error naming the member, never silently wrong
code.

### The Rust backend

Generated code is a typed view over the `hashbuffers::schema` layer. For
`struct Foo @7 { @0 number u8 }` it emits:

* `Foo<'a>`, a `Table` wrapper with `open` (validate), `decode` (parse a block,
  then validate), `table`, and one getter per member;
* `impl schema::SchemaType for Foo<'static>` with `View<'a> = Foo<'a>`, so the
  type can appear inside `Resolvable`, lists, and links;
* `FooEnc<'a>`, a plain value struct for writing, with `ArrayToBytes` (the
  `TABLE` wire form) and `schema::Encode` (nesting depth) implementations.

Validation runs once, in `open`. It checks every member the spec requires —
required members present, array types, strides, element counts and ranges,
`bool`/enum values, UTF-8, `struct_id` — recursively through embedded members and
list elements. After `open` succeeds every getter is infallible, so it reuses the
same helper as `open` and unwraps the result. Links are *not* followed during
validation: the spec treats that as a separate step, and the runtime has no block
store.

A member that the schema may outlink decodes to `schema::Resolvable`:

```rust
match foo.member() {
    Resolvable::Ready(value) => { /* embedded in this block */ }
    Resolvable::Link(outlink) => {
        let block = fetch(outlink.digest());        // the caller's job
        let value = outlink.resolve(&block)?;       // digest, type, count, schema
    }
    Resolvable::Tree(links) => { /* link trees: not resolvable yet */ }
}
```

`Outlink` copies the 36-byte link, so the parent buffer can be dropped (or reused
for the fetched block) before resolving.

Whether a member is outlinkable follows the spec's *Inlining* rule
(`layout::is_outlinkable`), which differs from the C backend's
`layout::must_embed`:

* `inline` members are never outlinked;
* integers, enums, and `bool` are always embedded;
* a list or string whose maximum encoded size is known and at most 36 bytes is
  always embedded;
* a struct member, or a list of structs, is always outlinkable.

The two policies coexist because the C single-block reader cannot follow links
at all: it needs everything whose size is unknown to stay embedded, while the
Rust backend lets those outlink. Removing `inline` therefore changes a Rust
getter's type from a value to `Resolvable`, which is intended: the compiler finds
the call sites.

Encoding never outlinks: one value is one block, and a value that does not fit
fails with an error. That is why `FooEnc::encode` has no fitting step and why
`FooEnc` is a plain struct rather than a builder. `Encode::nesting_depth` reports
the `TABLE` height the block will have, counting every table-valued member
(string lists included), so a value too deep to read back is refused before it is
written.

Compact integers are the shortest little-endian run that decodes back to the same
bits, matching the Python writer byte for byte: `u16` 255 is `[0xff]`, `i16` -1 is
`[0xff]`, and `i16` 255 is `[0xff, 0x00]` because the bare byte would read as -1.
An unsigned reader zero-fills and a signed one sign-fills, so the same byte is
255 for `u16` and -1 for `i16`. The runtime's encode tests assert whole blocks
byte-for-byte against the Python implementation, and read the same Python block
back as each signedness.

The Python backend emits `T` annotations, with `| None` only for members that
may be absent (no default), and `default=` for defaulted members. It imports
only the DSL symbols the schema actually uses. A list of `u8` is `Bytes`/`bytes`
whatever its range; a list of `utf8` is `Array(String)`/`Sequence[str]`. Aliases
are expanded before the IR exists, so they are not emitted as Python type aliases.

The DSL's `Bytes` carries no count, so a fixed-size byte string is not
length-checked by the generated Python; the writer still has to satisfy the schema.

## Tests

`tests/vectors/` holds the golden schema vectors. Each vector is a directory
with a `schema.kdl` and, per target, either a `schema.<ext>` golden output or a
`schema.<target>.error` expected error. `tests/codegen.rs` walks the directory,
round-trips every vector through JSON, and compares every target. Regenerate the
goldens with `UPDATE_VECTORS=1 cargo test`.

The same file also covers the parse rejection cases, all 17 KDL blocks from
`wire-format-schema.md`, and `example/schema.kdl` / `example/schema.json`.

`../rust/schema-tests` compiles the generated Rust for every golden vector, so a
vector whose output stops compiling fails that crate's build. It also compiles
every in-scope schema from `../vectors_json/`. For the canonical corpus it
asserts, per vector, that the generated code opens the block, that
`nesting_depth` matches the block's actual table height, and that re-encoding
reproduces the bytes exactly; the three vectors that need outlinks or link trees
are listed explicitly in `tests/encode.rs` and pinned by a test. Vectors whose
blocks a conformant encoder would not produce live in a separate corpus,
`noncanonical-schema.json`, and are decoded but not re-encoded. Its
`tests/codegen.rs` asserts that every out-of-scope feature is a hard error naming
itself.

That crate is a workspace member but not a default member, because it depends on
this one (edition 2024) and compiling every vector schema is slow.

Getter coverage lives there rather than in a golden vector: `build.rs` holds a
getter-shape schema inline, generates it, compiles it, and `tests/codegen.rs`
asserts each emitted signature plus the defaults the backend refuses (a string
default outside its range) and the ones it maps to enum members.
