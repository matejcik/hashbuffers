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
| `src/layout.rs` | Static layout facts: fixed size, alignment, `DATA` element, nesting depth |
| `src/emit/json.rs` | `to_wire` + `serde_json` |
| `src/emit/rust.rs` | Resolved IR -> Rust accessor types over the `hashbuffers` runtime |
| `src/emit/python.rs` | Resolved IR -> `hashbuffers.schema` DSL classes |
| `src/names.rs` | Reserved words and identifier handling per target |
| `src/bin/hashbuffers-codegen.rs` | The `hashbuffers-codegen` CLI |

## Backend coverage

| Construct | Rust | Python |
|---|---|---|
| Primitives, `bool`, strings | yes | yes |
| Enums (open and sealed) | yes | yes |
| Lists (fixed, variable, maximum) | yes | yes |
| Structs, `struct_id`, `reserved` | yes | yes |
| `optional`, `inline` | yes | yes |
| `default` values | ignored (runtime fills) | `default=` |
| Tagged unions | yes | no (DSL has no unions yet) |
| Maps | no (runtime has none yet) | no (DSL has none yet) |
| 64-bit list elements | no (runtime has no wrapper yet) | yes (`Array(U64)`) |

Unsupported constructs are a hard error, never silently wrong code.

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
