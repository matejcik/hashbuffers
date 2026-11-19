Hashbuffers Schema
==================

## Overview

This document maps logical types onto the wire format defined in
[wire-format-codec.md](wire-format-codec.md). The codec defines blocks, arrays,
links, and the checks that make a byte string structurally valid. A schema
defines what those arrays mean.

This document does not relax any values or requirements of the codec: all data
structures encoded by the schema MUST be codec-valid, including fields and bytes
that are unused or unspecified by the schema.

In certain cases, the writer can choose an encoding of a value from multiple
valid options. The section on [canonical encoding](#canonical-encoding)
specifies a deterministic encoding, however, readers MUST accept any valid
encoding choice.

## Schema language

The schema language is based on [KDL](https://kdl.dev/).

A schema definition starts with a version specifier. The current version is
"0.1", to be upgraded to "1.0" when schema properties are stabilized.

```kdl
hashbuffers-schema "0.1"
```

## Data types

The following logical types are supported by the schema.

### Primitives

Primitive integers and floats up to 64 bits are supported. The following table gives type names, byte sizes, and value ranges.

| Type  | Width | Minimum                  | Maximum                 |
| ----- | ----- | ------------------------ | ----------------------- |
| `u8`  | 1     | 0                        | 255                     |
| `u16` | 2     | 0                        | 65535                   |
| `u32` | 4     | 0                        | 4294967295              |
| `u64` | 8     | 0                        | 18446744073709551615    |
| `i8`  | 1     | -128                     | 127                     |
| `i16` | 2     | -32768                   | 32767                   |
| `i32` | 4     | -2147483648              | 2147483647              |
| `i64` | 8     | -9223372036854775808     | 9223372036854775807     |
| `f32` | 4     | -3.4028234663852886e+38  | 3.4028234663852886e+38  |
| `f64` | 8     | -1.7976931348623157e+308 | 1.7976931348623157e+308 |

### Enums

An enum is a value chosen from a fixed set of options. It is encoded as an
unsigned integer of the declared size.

```kdl
enum Color u8 {
    @0 RED
    @1 GREEN
    @2 BLUE
}
```

By default, an enum is "sealed", and readers MUST reject received values that
are not enumerated. Schema can optionally declare an "open" enum, which allows
receiving and returning unknown values as integers.

```kdl
enum Color u8 open {
    @0 RED
    @1 GREEN
    @2 BLUE
}
```

### Booleans

`bool` is a built-in enum whose definition is:

```kdl
enum bool u8 {
    @0 FALSE
    @1 TRUE
}
```

### Lists

A list is a sequence of values of the same type. We use the name "list" to avoid
confusion with the codec notion of an "array".

Any type can be an element of a list, including other lists. However, "the same
list" cannot recursively be an element of itself. (Such list type could not be
named.)

In the schema language, lists are specified as `list_type<element_range>`.

The range can be:

* variable number of elements: `bool<..>`
* fixed number of elements: `u16<100>`
* maximum number of elements: `Color<..4>`

Ranges are evaluated right-to-left. That is, in a nested / multi-dimensional
list, the *last* range applies to the type definition that precedes it as a
whole. A declaration `u16<10><..><4>` parses as:

* a list of 4 elements of type `u16<..><..>`, which is
* a variable-size list of type `u16<10>`, which is
* a list of 10 elements of type `u16`.

### Strings

A string is a list of bytes that are well-formed UTF-8. Same as any other list,
a string can have a fixed or variable number of bytes, optionally constrained by
a maximum.

Size of a string is counted in _bytes of the UTF-8 encoding_, not characters or
codepoints.

In the schema language, a special virtual type `utf8` is introduced, which is
`u8` that is well-formed UTF-8. To specify a string type:

* `utf8<..>` is a variable-size string.
* `utf8<100>` is a fixed-size string of 100 UTF-8 bytes.
* `utf8<..100>` is a string of at most 100 UTF-8 bytes.

To support typical usecases, a built-in type alias `string` means `utf8<..256>`.
The size limit is chosen in order to support string [maps](#maps); when an
arbitrarily long string is needed, use `utf8<..>` instead.

```kdl
struct StringExample {
    @1 explicit utf8<..>     // variable-size string
    @2 limited utf8<..100>   // string of at most 100 UTF-8 bytes
    @3 list utf8<..><..64>   // list of at most 64 variable-size strings

    @4 aliased string        // a string of at most 256 UTF-8 bytes
    @5 list_of string<..64>  // at most 64 *strings*
}
```

### Structs

A struct is a sequence of named _members_. A member can be of any type.

```kdl
struct Example {
    @0 number u8
    @1 name string
}
```

Recursive structs (whose members are of the struct's type, or that form a loop)
are supported by the schema language but not required by this spec:
implementations MAY either allow or reject such structs.

```kdl
struct RecursiveExample {
    @0 self RecursiveExample
}
```

Each member has a unique non-negative 0-based index. Indices need not be
consecutive, in order to support schema evolution: fields can be removed and new
ones added without breaking compatibility. The `reserved` symbol can be used to
list unused indices, either individually or as an inclusive range written
`N to M`.

Note however that this feature is NOT designed for code organization, skipped
indices still take up space in the encoding.

```kdl
struct Example {
    @0 number u8
    @1 name string
    reserved 2 3 4  // 1 or more unused indices
    @5 foo u16
    reserved 6 to 10  // an inclusive range of unused indices
    @11 bar u32
}
```

Structs cannot have arbitrarily many members, nor arbitrarily high indices.
Maximum possible member index is `(SIZE_MAX / 2) - 1 = 4093`, but such struct
cannot be encoded unless all members are empty or omitted. There is no exact
limit on the number of members: implementations MUST statically check and reject
structs too large to encode.

#### Optional members and default values

By default, all members are required to be supplied to the struct. Any member
can be marked as `optional`, allowing the reader to accept a struct where this
member is not present.

Integer, float, enum, boolean, and string members can have a default value. If
specified, and the member is not present in the encoding, the reader will
instead see the default value.

Variable-size lists can be set so that their default value is an empty list. No
other default values are supported.

Providing a default value or setting automatically makes the member optional.

Other member types cannot have default values.

```kdl
struct Example {
    // required member
    @0 number u8
    // optional member
    @1 name string optional

    // member with default value
    @2 description string default="No description"
    // also valid for explicit string type:
    @3 description2 utf8<..> default="No description"

    // optional list
    @4 tags string<..> optional
    // optional list with default=empty
    @5 optional_list u32<..> default=empty
    // INVALID: fixed-size list cannot be empty
    @6 tags u16<10> default=empty
}
```

#### Inlining

By default, any member whose encoded size is larger than 36 bytes can be
outlinked to a separate block. To selectively prevent this behavior for a
member, add an `inline` modifier to it. Note that if the member's actual value
ends up either (a) too large to fit, or (b) exceeds maximum nesting depth,
encoding will fail.

(Codegen implementations can statically detect structs that are unconditionally
too deep, and MUST reject the schema in such cases. However, it is possible to
construct a schema whose depth depends on data -- e.g., by using optional or
recursive structs.)

Primitive integers, enums, booleans, and floats, are inline implicitly, because
their size cannot exceed 36 bytes.

```kdl
struct Example {
    @0 nested NestedStruct inline
}
```

#### Struct IDs

Structs can have an optional `struct_id` specified after the struct name. This
value SHOULD be unique across the `struct_id` namespace, which is all structs
and all tagged unions in the schema.

```kdl
struct Example @123 {
    @0 number u8
    @1 name string
}
```

The purpose of the struct ID is a hint to a reader receiving a `TABLE` block.
E.g., in case of a root block, the reader can use the ID to identify which of
the possible messages the writer is sending.

### Tagged unions

A union is a type that is exactly one of a fixed set of types. Each variant has
a unique index of type `u32`.

Any type can be a union member, implementations MAY either allow or reject
recursive unions.

```kdl
union Example {
    @0 number u8
    @1 name string
    @2 tags string<..>
    @3 struct SomeStruct
    @4000000 self Example
}
```

Internally, unions are structs, so they can also specify a `struct_id`. The
space of IDs is shared with structs.

```kdl
union Example @134 {
    @0 number u8
    @1 name string
    @2 tags string<..>
    @3 struct SomeStruct
    @4 self Example
}
```

### Maps

Implementations MAY support key-value maps, allowing lookup of a value by key.

A map has a key type and a value type: `map<key_type,value_type>`.

The key type can be an integer, enum, boolean, a list of `u8` (or a string) of
maximum length 256 bytes.

The value type can be any type.

A type expression is a single KDL token and MUST NOT contain whitespace.
Write `map<string,Foo>`; to use whitespace for readability, quote the whole
expression: `"map<string, Foo>"`.

```kdl
struct Foo {
    @0 name string
    @1 value u64
}

struct StructWithMap {
    @0 map map<string,Foo>
    @1 map_of_maps map<string,map<string,u64>>
    @2 list_of_maps map<u64,Foo><4>
}
```

### Type aliases

Users may define a type alias for any type:

```kdl
type Digest u8<32>
type Alias StructExample
type AliasOfAlias Alias
type ListOfAliases AliasOfAlias<..>
```

An alias MUST NOT name itself, and thus cannot be recursive.

```kdl
type ListOfSelf ListOfSelf<..>  // INVALID
```

## Encoding

This section describes how schema data types map onto the codec types.

The root of any Hashbuffers data structure is a [struct](#structs), encoded as a
`TABLE`. A `TABLE` is an array of arrays, so every possible member of a struct
must be encodeable as an array.

### Primitive64

The wire format does not support 64-bit primitives. In order to encode types
`u64`, `i64`, and `f64`, a common composite type `Primitive64` is introduced.

In Rust-like syntax:

```rust
struct Primitive64 {
    u32 low;
    u32 high;
}
```

Per composite rules, `Primitive64` has alignment 4 and size 8. The order of
`low` and `high` is chosen to match the codec's little-endian byte order: a
`Primitive64` `memcpy`'d into a properly aligned buffer can then be accessed as
a valid 64-bit integer or float.


### Integer and enum scalars

Integer values that are directly members of a struct are encoded as *compact
integers*:

1. Determine the number of bytes required to represent the value (including
   possible sign bit).
2. Copy that many bytes of the integer value, in little-endian order, into a
   `DATA1` array with stride 1.

The size of the encoding is at least 0 bytes (representing zero) and at most the
width of the integer type. Encodings larger than the expected integer MUST be
rejected.

In order to read the value efficiently, the reader can:

1. Allocate a variable of the expected integer type,
2. if signed, pre-fill with the sign bit (that is bit 7 of the rightmost byte of
   the array),
3. `memcpy` the array into the variable, left-to-right (little-endian order),
4. access the variable as its integer value.

Enums and booleans are encoded as their integer representation, which is part of
the enum's definition. If an enum is sealed, and the received value is not a
known enum member, the reader MUST reject the encoding.

When integers or scalars are part of a list, refer to
[lists of fixed-size elements](#lists-of-fixed-size-elements).

### Floating-point types

`f32` type is encoded as a single-element `DATA4` array with stride 4.

`f64` type is encoded as a single-element `DATA4` array of the `Primitive64`
type.

### Lists of fixed-size elements

As elements of a list, integer-like types and floats of up to 32 bits are
encoded as fixed-size primitives, with size and alignment equal to their width.
64-bit integers and floats are encoded as the `Primitive64` composite.

A list of fixed-size elements (integer-like types, floats, certain fixed-size
lists) is encoded as a `DATA` array of the appropriate alignment and stride.

In all cases, element size equals stride. This is because the schema does not
support mixed-primitive composites and so the size is always a multiple of the
primitive's alignment.

#### Fixed-size list as a fixed-size element

Of note: a fixed-size list of fixed-size elements, whose byte size is at most
`SIZE_MAX`, can itself be considered a fixed-size element. Its alignment is the
element's alignment, and its size is the `element_count * element_size`.

A (fixed- or variable-size) list of such fixed-size lists SHOULD be flattened
into a `DATA` array per the above encoding, and the `DATA` array split into a
`DATA` tree when required.

#### Data array construction

Building the appropriate `DATA` array is straightforward byte-packing of
elements one after another. No padding is needed because all allowed element
sizes are multiples of their primitive's alignment.

If the array's byte size is at most `SIZE_MAX`, it is the list's encoding. If it
is larger, build a [link tree](wire-format-codec.md#tree-construction) of `DATA`
arrays. The elements are equal-sized, so the tree uses the codec's [fair
chunking](wire-format-codec.md#fair-chunking).

### String encoding

A string is encoded as a `DATA` array of `u8`, with the additional constraint
that any encoded sequence MUST be well-formed UTF-8. In particular, this applies
to individual `DATA` subarrays in a link tree.

This makes the codec's basic fair chunking algorithm inapplicable. Instead, the
following chunking algorithm SHOULD be used.

The algorithm guarantees that the size of the largest chunk differs from the
smallest by at most 7 bytes. Note that it does NOT achieve minimum number of
chunks, due to intentionally leaving 3 bytes of free space per chunk for
overflowing UTF-8 byte sequences.

```python
PAYLOAD_MAX = SIZE_MAX - 3

def chunk_string(input_bytes: bytes) -> Iterator[bytes]:
    # Python-like pseudo-code.
    # Assumes that input_bytes is a well formed UTF-8 sequence.
    total = len(input_bytes)

    if total == 0:
        # no chunks for an empty sequence
        return

    if total <= SIZE_MAX:
        # single chunk for a sequence that fits in one block
        yield input_bytes
        return

    # Count of chunks. Equivalent of math.ceil(len(input_bytes) / PAYLOAD_MAX)
    chunk_count = (total + PAYLOAD_MAX - 1) // PAYLOAD_MAX

    # End of the previous chunk.
    prev_cut = 0
    chunk_no = 1
    while chunk_no <= chunk_count:
        # Ideal start of the next chunk.
        cut = total * chunk_no // chunk_count
        # Note: this deliberately ignores `prev_cut`.
        # Setting `cut = prev_cut + target_cut` would consume more bytes
        # per chunk than expected, the difference would accumulate and
        # imbalance the final chunk.

        # Find the first non-continuation byte at or after the ideal position:
        steps = 0
        while cut < total and is_utf8_continuation_byte(input_bytes[cut]):
            cut += 1
            steps += 1
            if steps > 3:
                # More than 3 continuation bytes follow the ideal position,
                # which means the input UTF-8 sequence is not well-formed.
                raise ValueError("Continuation sequence too long")

        # boundary ends up at most cut + 3, that is, at most
        # (PAYLOAD_MAX + 3) = SIZE_MAX
        yield input_bytes[prev_cut:cut]

        prev_cut = cut
        chunk_no += 1
```

### Lists of other types

A list whose elements are either variable-sized, or exceed `SIZE_MAX`, is
encoded as a `TABLE` array whose members are arrays that encode the individual
elements. The `TABLE` entries MUST all be of the same logical type, either
`DATA` or `TABLE`, according to the element type's encoding rules. `LINKS`
arrays representing trees of the appropriate logical type are also allowed. The
`TABLE` MUST NOT have any `NULL` entries.

Such a `TABLE` is split into a `TABLE` tree when its byte size exceeds
`SIZE_MAX`.

#### Table array construction

Encode each element first, by the rules for its type. That encoding is one
array of at most `SIZE_MAX` bytes: a `DATA` array, a `TABLE`, or a link tree's
root `LINKS` array.

An element consumes more space in a `TABLE` than its byte size: there is also a
2-byte entry slot and up to 3 bytes of alignment padding. In particular,
elements close to `SIZE_MAX` may not fit _as the only element_ of a `TABLE`:

* 1- or 2-aligned elements can be at most `SIZE_MAX - 2` bytes, to account for
  the single 2-byte entry,
* 4-aligned elements can be at most `SIZE_MAX - 4` bytes, to account for the
  2-byte entry and 2 bytes of alignment padding.

Elements larger than these limits MUST be outlinked.

(N.b., this requirement can never affect `LINKS` arrays, because the maximum
byte size of a link array is `227 * 36 = 8172 = SIZE_MAX - 16` bytes.)

If the sequence then fits in one `TABLE` of at most `SIZE_MAX` bytes, that
`TABLE` is the list's encoding. If it does not, build a link tree with
`leaf_type = TABLE`, using the codec's greedy packing. The list's encoding is
that tree's root `LINKS` array.

Writers MAY outlink further elements that would have fit, for example so a
reader can fetch one element without receiving its neighbors. That encoding
is valid. [Canonical encoding](#canonical-encoding) keeps every element that
fits.

### Structs

A struct is encoded as a `TABLE` array, whose array member at index N
corresponds to the struct member `@N`. Encoding of the struct member is stored
as the respective array in the struct; by implication, every member can be a
different array type.

Indices unused by the struct's definition are set to `NULL`. Likewise, optional
members not present are set to `NULL`.

Readers MUST accept `TABLE`s longer than the schema definition -- the extra
members are ignored.

Readers MUST also accept `TABLE`s that are shorter. When accessing member at
index N, if `N >= element_count`, the member MUST be treated as `NULL`.

Writers SHOULD truncate the table after the last non-`NULL` entry.

For implementation simplicity, structs MUST NOT be split into link trees; a
single struct `TABLE` MUST fit into one block. Implementations MUST reject
struct definitions known to be unencodeable under this rule; ideally,
implementations SHOULD reject or warn about definitions whose encodeability
depends on data.

This does not limit the total size of the struct: the individual members can be
outlinked. The procedure is [struct fitting](#construction-and-fitting).

When a `struct_id` is specified, it is stored in the `TABLE`'s `struct_id`
auxilliary variable. When unspecified, value `0xffff` is used (per codec rules).

#### Validation

When encountering a `TABLE` for a given struct definition, the reader MUST
verify that the `TABLE` is valid per codec rules.

Then, for each struct member:

1. If the member is required, its entry MUST NOT be `NULL`.
2. If the member is optional and its entry is `NULL`, the member is absent;
   further checks are skipped.
3. If the entry is a `LINKS` array:
   * the member MUST be _outlinkable_, that is, its data _can_ be larger
     than 36 bytes,
   * if the schema specifies an array size (either fixed or upper bound), the
     array's element count MUST match.
   * Following links is not a required part of validation, so further checks
     have to be deferred until data is available.
4. If the member is an integer-like type or a float, its array MUST be `DATA` of
   the appropriate alignment, stride, and element count (if specified in schema).
5. The same SHOULD apply for fixed-size lists of fixed-size elements, per
   [Fixed-size list as a fixed-size
   element](#fixed-size-list-as-a-fixed-size-element).
6. If the member is another type, its array MUST be a `TABLE` with an element
   count matching the schema.

The reader SHOULD additionally verify that if `struct_id` is present, it matches
the schema's `struct_id`.

Alternately, if the received `TABLE` is a root block, the reader MAY use the
`struct_id` to determine which schema type to apply for the encoding.

#### Construction and fitting

Members are encoded before the struct that contains them. The table's size
depends on the members' encoded sizes.

The input is the truncated entry list from above: one slot for every index
from 0 through the last present member. Missing members and `reserved` indices
are `NULL`.

Proceed with outlinking as follows:

1. **Nesting.** Outlink every embedded `TABLE` whose `nesting_depth` is
   `NESTING_DEPTH_MAX`. (Embedding it would give this struct `nesting_depth =
   `NESTING_DEPTH_MAX + 1`, which the codec rejects.) Afterwards, recompute
   `nesting_depth`; the result MUST be at most `NESTING_DEPTH_MAX`.

   Any `TABLE` of depth `NESTING_DEPTH_MAX` is larger than 36 bytes: a chain of
   minimum nested tables is 4 bytes per level (2 byte entry + 2 byte padding to
   get to alignment 4), so depth 16 is at least 64. This step never outlinks an
   entry of 36 bytes or less.

2. **Outlinkable entries.** An entry MAY be outlinked when (a) its byte size is
   greater than 36, and (b) schema does not mark it `inline`. A member of 36
   bytes or less, and `inline` members, MUST stay embedded.

   Note: a `LINKS` array whose `descent_depth` is `DESCENT_DEPTH_MAX` or greater
   is not outlinkable, because the outlinked block would have illegal
   `descent_depth`. However, a properly constructed link tree cannot reach that
   depth.

3. **Block size.** Compute the total byte size of the `TABLE`, accounting for
   entry table and alignment padding. If the result is at most `SIZE_MAX`, stop.

4. **Outlink the largest.** If there are outlinkable members, sort them in
   descending order by the triple of `(byte_size, alignment, index)`. Outlink
   the first member in the sorted list. Then retry from step (3).

5. If no outlinkable entry remains and the `TABLE` is still larger than
   `SIZE_MAX`, this value cannot be encoded as one struct. Implementations MUST
   fail; a struct is not split across a link tree.

Readers MUST accept any other set of outlinks, provided that all non-outlinkable
members stay embedded (i.e., those tagged `inline`, or whose encoding is 36
bytes or less).

### Tagged unions

A tagged union is encoded as a two-element `TABLE` array. The first element is
the `u32` tag, encoded as [compact integer](#integer-and-enum-scalars). The
second element is the union member, encoded per the member's type.

When a `struct_id` is specified, it is stored in the `TABLE`'s `struct_id`
auxilliary variable. When unspecified, value `0xffff` is used (per codec rules).
The reader, upon encountering `struct_id`, SHOULD verify that it matches the
schema.

If the encoded `TABLE`'s byte size is over `SIZE_MAX`, the second element is
outlinked.

### Maps

**This section is unfinished and non-normative.**

A map is a tree structure whose nodes are `TABLE`s.

For both inner node and leaf `TABLE`s, the first member is a distinguishing tag
of the following enum:

```kdl
enum MapTag u8 {
    @0 LEAF
    @1 INNER
}
```

The remaining members are grouped into pairs: the first of each pair is a `key`,
encoded as the key type. The pairs MUST be in ascending order by key (integer
value for integers, lexicographic for bytes and strings).

In leaf `TABLE`s, the second member of each pair is the associated `value`,
encoded as the value type.

If the whole map does not fit into a single leaf block, it is chunked into
multiple block-sized `TABLE`s, each of which is a complete leaf (that is, has `1
+ 2*N` members, for some N). Then one or more inner node `TABLE`s are created,
linking to the leaves.

In an inner node, the second member of the pair is a single-element `LINKS`
array, linking to the node under it. The `key` is a "limit key", that is, the
largest key of the tree underneath (which is the same as the largest key of the
linked `TABLE`).

Note a difference from `LINKS`: link limits are _exclusive_, while the limit
keys are _inclusive_. I.e., every `key` is in fact a member of the map, and its
`value` can be found by following the tree of links into a leaf.

TODO: maps, being tree-like structures, should also specify descent depth. In
the first member?

TODO: construction (the impl must choose good branching factor), traversal,
validation.

## Canonical encoding

Readers MUST accept any encoding that this document and the codec accept. The
rules below fix the choices a writer still has, so two encoders produce the same
bytes.

### Compact integers and floats

A compact integer, whether a struct member or a union tag, uses the shortest
possible encoding from [Integer and enum scalars](#integer-and-enum-scalars).
Zero is the empty array.

`f32` and `f64` use the IEEE 754 binary representation in the layouts above.
Distinct NaN payloads are distinct encodings; this section does not pick one.

### Defaults

When a member's value equals its default, the canonical encoding omits the
member. The reader fills in the default. Floats compare as IEEE 754 bit
patterns, so `-0` and `+0` differ, and NaNs match only when their payloads
match. An empty-list default matches only the empty list.

An optional member with no default is omitted only when the value is absent.

### Structs

Follow [Construction and fitting](#construction-and-fitting), including the
specified sort order. Omit trailing `NULL` entries. A struct whose members are
all absent is an empty `TABLE`. Store the assigned `struct_id`, or `0xffff` when
the schema assigns none.

### Padding

Every padding byte MUST be zero.

### Lists and trees

Build lists with [data array construction](#data-array-construction) or [table
array construction](#table-array-construction), and keep every element that fits
in the `TABLE`. Chunking follows the codec: fair chunking for equal-sized
elements, [UTF-8 chunking for strings](#string-encoding), greedy packing for a
`TABLE` of variable-size elements. The algorithms prescribed in the relevant
spec sections MUST be used.

A `LINKS` block stores the smallest legal `descent_depth`: one greater than
its deepest child `LINKS` block, or 0 when every child is a leaf. An embedded
`LINKS` array does not store a depth. The codec starts it at
`DESCENT_DEPTH_MAX`.

### Unions

A tagged union is canonical when its tag, its payload, and its table follow
the rules above.

Map canonicalization is not defined. The [maps](#maps) section is
non-normative.
