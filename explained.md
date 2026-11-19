# Hashbuffers: Big Data for Small Devices

Imagine a hardware wallet. It has a few tens of kilobytes of RAM, and it's
being asked to sign a transaction that, with all its attached metadata, weighs
several megabytes. It can't load the thing. It can't even *buffer* the thing.
And yet it has to make sure that what it shows on its tiny screen is exactly
what it's signing, with no tricks from the (possibly compromised) computer
feeding it data.

Hashbuffers is a binary format built for this situation. The idea fits in one
sentence: **chop the data into small blocks, and connect the blocks with
hashes**, the way a Merkle tree does. The device remembers one hash (the root),
asks for blocks one at a time, checks each against the hash it was promised, and
never holds more than a single block at once.

This post walks through how the format works: first the wire encoding (the
*codec*), then the layer on top that gives data types meaning (the *schema*).
It's an overview, not a spec. The specs are `wire-format-codec.md` and
`wire-format-schema.md`, and they're the source of truth when details matter.

## The cast

Three roles take part in the protocol, and they can be combined in one party:

- The **writer** knows the data structure and encodes it.
- The **block store** holds every encoded block, indexed by digest.
- The **reader** wants to traverse the structure, fetching blocks from the store
  by digest.

In the motivating scenario, the constrained device is mostly a reader of large
data (and a writer of small data), while a host PC or server plays the block
store and the main writer. Crucially, **the reader treats the block store as
untrusted**. Everything it receives gets verified.

## Blocks, arrays, and links

### Blocks

The unit of transmission is a **block**: a 4-byte header followed by up to 8188
bytes of payload, so at most 8 KiB total. The header says what kind of payload
follows and how long it is.

The payload is always an **array**, the unit of encoding. There are exactly
three kinds:

| Array | What it holds |
|---|---|
| `DATA` | A flat run of fixed-size elements: integers, floats, bytes, small fixed-size composites |
| `TABLE` | A sequence of *other arrays*, which can be of different types and sizes |
| `LINKS` | A sequence of links to other blocks |

If you know FlatBuffers or Cap'n Proto, think of `DATA` as a vector of scalars,
and `TABLE` as both "struct" and "vector of variable-size things". `LINKS` is
the new part, and it's what makes the format work.

### Links

A **link** is 36 bytes: a 32-byte SHA-256 digest of a block (header included),
followed by a 4-byte `limit`.

The digest is how the reader verifies what the block store sends it. The
`limit` needs a bit more explanation.

A `LINKS` array doesn't contain data. It *stands in* for a bigger array of some
other type, which has been cut into pieces, each stored in its own block. Each
link points to one piece, and its `limit` is the **cumulative element count**
up to and including that piece. For a logical array of 25 items stored in
chunks of 10, the three links have limits `10`, `20`, `25`.

Cumulative limits make lookup cheap. To find item `N`, binary-search for the
first link whose `limit > N`, subtract the previous link's limit to get a local
index, and descend. The same limits also let the reader sanity-check a block
after fetching it: the number of elements in the block has to match what the
parent claimed.

Two rules keep links honest. A `limit` can never be zero, and limits must be
strictly increasing; otherwise some piece would be empty or negative. And an
empty array can never be linked to: an empty array costs 0 bytes, while a link
costs 36, so you just embed it.

### Link trees

One block of links holds at most 227 of them (227 × 36 = 8172 bytes), which
means 227 chunks of about 8 KiB, so about 1.8 MB. That's not enough for
everything, but links can point to *more `LINKS` blocks*, forming a **link
tree**. Leaves are real data (`DATA` or `TABLE` blocks), and inner nodes are
`LINKS` blocks.

To keep readers safe from maliciously deep trees, every `LINKS` block carries a
`descent_depth` in its header. It's a countdown: a node with depth N may only
point to `LINKS` blocks with depth strictly less than N, and a node with depth
0 may only point at leaves. The root embedded in a table starts the countdown
at 5. With 227 links per node, five levels can address more than 2³² elements,
which is the maximum length of any array, so five levels is always enough.

The block header also records the `leaf_type`, so that every node in a tree
agrees on what the leaves are.

## What's in a block

### The header

The header is two 16-bit little-endian words.

The first is a **tagged u16**: 3 bits of type and 13 bits of value. In a block
header, the value is the payload size in bytes, and 13 bits is where the 8 KiB
limit comes from. The types:

| Type | Bits | Meaning |
|---|---|---|
| `NULL` | `000` | Missing entry (only valid inside a table) |
| `TABLE` | `001` | A table |
| `LINKS` | `010` | A link array |
| `DATA1` / `DATA2` / `DATA4` | `100` / `101` / `110` | Data with 1-, 2-, or 4-byte alignment |

The `DATA` bit patterns are "high bit set, plus log₂ of the alignment": a neat
trick that lets you read the alignment off the tag.

The second word is **metadata** whose meaning depends on the block type:

- `TABLE`: a `struct_id`, a hint to tell the reader which schema type the table
  is (`0xffff` means "unspecified").
- `DATA`: the `stride`, the size of one element. The reader needs it to count
  elements, and it's in the header so a reader can validate the block without
  a schema.
- `LINKS`: `leaf_type` and `descent_depth`, packed as described above.

### Alignment

For zero-copy reading, the format cares about alignment: values at offsets
that are multiples of their size. Only alignments 1, 2, and 4 exist. There's no
8-byte alignment, which is why 64-bit values are treated as pairs of 32-bit
halves (more on that below). Blocks themselves must start at 4-aligned
addresses.

### DATA: the simple one

A `DATA` array is just bytes: elements packed back to back, no padding
(stride is always a multiple of alignment, so none is needed). An array of
`u32`s, a UTF-8 string, a hash digest: all `DATA`.

If a `DATA` array is too big for a block, it's split at element boundaries
into a link tree. With equal-sized elements, the codec specifies **fair
chunking**: use the minimum number of chunks, and make them all the same size
give or take one element. That keeps the tree balanced, and guarantees that no
`LINKS` block ends up with only one link (which is illegal; a one-link block
would be a pointless redirect).

### TABLE: the workhorse

A `TABLE` holds a sequence of arrays that may be of different types. It's the
structure behind your structs, and behind lists of variable-size things.

Layout is a **vtable followed by a heap**:

```
┌─────────┬─────────┬─────────┬───┬─────────────────────────────┐
│ entry 0 │ entry 1 │ entry 2 │...│ heap: element spans         │
└─────────┴─────────┴─────────┴───┴─────────────────────────────┘
  2 bytes each                       (with alignment padding)
```

Each entry is a tagged u16 whose type says what the element is (including
`NULL` for "not present"), and whose value is an **offset into the table**.
The offset convention is a bit unusual: an entry stores *the end of the
previous element*, not its own start. The reader rounds that up to the
element's own alignment to get the real start, and the element ends where the
next entry's offset begins (the last element ends at the end of the table).

This saves space: no length fields, and only one number per entry. The first
entry's offset also doubles as the size of the vtable, which tells you how many
entries there are. An empty byte sequence is a valid table with zero entries.

Here's a tiny example: a struct with a `u8` field set to 5 and a string
`"hi"`.

```
07 20 ff ff     header: TABLE, 7 bytes of payload, struct_id 0xffff
04 80           entry 0: DATA1, previous end = 4 (heap starts here)
05 80           entry 1: DATA1, previous end = 5
05              element 0, bytes [4,5): the number 5
68 69           element 1, bytes [5,7): "hi"
```

Validation here is mostly arithmetic: the sequence of aligned-up offsets must
never decrease, `NULL` elements must be empty, and every element must be valid
for its type. Once these hold, any element can be accessed by pointing directly
into the buffer.

Tables can nest inside other tables, so there's a `nesting_depth` countdown
(maximum 16) with the same purpose as `descent_depth`: a reader can't be
tricked into unbounded recursion. A nested table too deep to embed gets
outlinked.

### Outlinking

Anything in a table can be **outlinked**: turned into its own block, with a
single-link `LINKS` array put in its place in the parent. That's how a table
that's too large sheds its biggest members. A link costs 36 bytes (plus up to 3
bytes of padding), so there's no point outlinking something that's 36 bytes or
less.

### Why no unbounded recursion?

Depth limits cap the recursion *within* a block tree. But nothing stops a
schema from nesting trees inside tables inside trees indefinitely, by using
links. That's fine: a reader never needs to hold more than one block at a
time, plus the *path* it took to get there (a list of indices, and the root
digest). It can evict everything else and re-fetch on the way back up. This
gives even a very constrained reader a way to traverse arbitrarily deep data.

## The schema layer

The codec only knows about arrays. It doesn't know that array number 3 in some
table is a `u32` called `fee`. The **schema** supplies that meaning, and it
maps logical types onto codec arrays. (The schema language itself is based on
[KDL](https://kdl.dev/).)

```kdl
hashbuffers-schema "0.1"

enum Color u8 {
    @0 RED
    @1 GREEN
    @2 BLUE
}

struct Polygon @100 {
    @0 name string
    @1 color Color
    @2 vertices Point<..>
    reserved 3 4
    @5 closed bool optional
}

struct Point {
    @0 x f64
    @1 y f64
}
```

The schema has primitives (`u8` through `i64`, `f32`, `f64`), enums (sealed by
default; the reader rejects values not in the list, unless declared `open`),
`bool` (a built-in enum), strings, lists, structs, tagged unions, type aliases,
and (non-normatively, still a work in progress) maps.

### Lists and strings

Lists are written `T<range>`:

- `u16<..>` is a variable-size list of `u16`,
- `u16<100>` is exactly 100 `u16`s,
- `u16<..100>` is at most 100.

Ranges are read right to left, so `u16<10><..><4>` is a list of 4 variable-size
lists of 10 `u16`s.

A string is a list of bytes constrained to be well-formed UTF-8. Sizes count
*bytes*, not characters. The built-in alias `string` means `utf8<..256>`: a
256-byte limit that's chosen so strings are usable as map keys. If you want a
longer one, write `utf8<..>`.

### How types become arrays

The encoding rules mostly follow from the codec's three array types:

- **Lists of fixed-size elements** (ints, floats, enums, bools, fixed-size lists
  of those) become `DATA` arrays. A list of fixed-size lists gets *flattened*:
  `u32<3><4>` is a single `DATA` array of 12 `u32`s. Over-large `DATA` arrays
  become fairly-chunked link trees.
- **Strings** are `DATA` arrays of bytes, but chunking at arbitrary positions
  would cut multi-byte UTF-8 characters in half, and every chunk must be
  well-formed on its own. So strings use a slightly different chunking
  algorithm: it picks roughly even cut points, then nudges each one forward
  past any continuation bytes. To leave room for that nudge (up to 3 bytes) it
  deliberately fills each chunk to 8185 bytes rather than 8188, so chunks may
  differ in size by a few bytes and the count isn't minimal.
- **Lists of anything else** (structs, strings, lists of lists, anything
  variable-size) become a `TABLE` whose entries are the encoded elements, with
  no `NULL`s. If it doesn't fit, it's split into a link tree of `TABLE`s using
  greedy packing.
- **Structs** are tables, discussed below.
- **Unions** are two-element tables: a `u32` tag, then the payload.

### The 64-bit problem

The codec has no 8-byte primitive, but the schema wants `u64`, `i64` and `f64`.
The answer is a composite type, `Primitive64`: two `u32`s, `low` then `high`.
Because the codec is little-endian, that's byte-for-byte the same as a native
little-endian 64-bit value, so on any real platform it can be read with a plain
`memcpy` (or even directly, on platforms with sufficiently relaxed alignment).
It's just aligned to 4 instead of 8.

### Scalars in structs are *compact*

When an integer sits directly in a struct, it's encoded as a **compact
integer**: a `DATA1` array holding only the bytes needed, in little-endian
order. Zero is the empty array. 5 is one byte. `-1` is one byte (`ff`).
`300` is two bytes. Signed values are sign-extended when read (the reader
pre-fills with the sign bit, then `memcpy`s).

This makes small numbers very small, and an inline integer often costs only its
vtable entry, with a byte or two of heap. Floats are the exception, and take
their full size as a single-element `DATA4` array.

### Structs

A struct is a `TABLE`, where member `@N` lives at entry `N`. The indices are
chosen by the schema author, and they needn't be consecutive: unused indices
(or ones listed as `reserved`) are `NULL` entries. That's what makes schema
evolution work. You can add members, or retire old ones, without breaking old
readers or writers:

- Readers must accept tables longer than they expect, ignoring extra entries.
- Readers must also accept shorter ones, treating missing entries as `NULL`.
- Writers truncate trailing `NULL`s.

(Gaps aren't free, though. Every skipped index still takes up 2 bytes. Indices
are not for code organization.)

On the wire, every member can be `NULL`; the schema decides what that means.
Members are **required** by default. An `optional` member may be absent, and
integer, float, enum, bool and string members can carry a `default=`, which the
reader uses when the member is absent. A variable-size list can default to
`empty`. Writers in canonical mode omit any member equal to its default.

A struct has to fit in a single block; structs are never split into link trees.
But that doesn't limit total size, because members can be outlinked.

### Struct fitting: deciding what gets outlinked

Members are encoded first, then the struct table is assembled. If it's too big,
the writer has to decide which members to turn into links. The schema defines a
deterministic procedure:

1. Any embedded table already at maximum nesting depth gets outlinked
   (otherwise the parent would be too deep).
2. Anything of 36 bytes or less stays put (outlinking would save nothing), and
   so does anything marked `inline` in the schema.
3. If the table fits in 8188 bytes, you're done.
4. Otherwise outlink the *largest* outlinkable member (ties broken by alignment
   and then index) and go back to step 3.
5. If nothing remains to outlink and it's still too big, encoding fails.

Readers must accept *any* set of outlinks as long as the non-outlinkable
members stay embedded. This leaves writers free to outlink more aggressively
(say, so a reader can skip a big field without fetching it), while the
canonical rules give a single deterministic output, useful anywhere the same
data must always hash to the same digest.

### Struct IDs

A struct or union can declare a `struct_id` (`struct Foo @123 { ... }`), which
is written into the table's block header. It's a hint for a reader receiving a
root block, which can use it to find out which message type the writer sent.
Readers should check that it matches the schema if they already know what they
expect.

## Canonical encoding

Since the writer has a few choices (which members to outlink, how to chunk, how
to encode a scalar), the schema also defines a *canonical encoding*, so two
conforming writers produce the same bytes (and therefore the same root hash).
Readers must accept any valid encoding, not just canonical ones. Canonical
form means shortest compact integers, omitted defaults, truncated tables,
all-zero padding, the prescribed fitting, and the prescribed chunking
algorithms. Maps are not yet covered.

## Putting it all together

Walking through a single read: the device holds a 32-byte root digest and a
schema. It asks the host for the block with that digest. It checks the hash,
the header, and the table structure. It reads the struct members it cares about
directly out of the buffer, ignoring the rest. If one of those members is a
link tree (say, a long list of transaction outputs), it binary-searches the
`LINKS` block's cumulative limits to find output number 4217, fetches that
leaf, verifies that the hash and element counts match what the parent promised,
and reads the output. Then it throws everything away, apart from the root digest
and a small path of indices, and moves on.

At no point did it trust the host. At no point did it need more than one
block, about 8 KiB, of working space. And the only cost on the wire, beyond the
data, is a 4-byte header per block, 36 bytes per link, and 2 bytes per table
entry.

## Limits at a glance

| Constant | Value | What it bounds |
|---|---|---|
| `SIZE_MAX` | 8188 bytes | Payload of a single block |
| `ELEMENTS_MAX` | 2³² − 1 | Elements in one logical array |
| Link size | 36 bytes | 32-byte digest + 4-byte limit |
| Links per block | 227 | `LINKS` payload of 8172 bytes |
| `NESTING_DEPTH_MAX` | 16 | `TABLE`s nested in a `TABLE` |
| `DESCENT_DEPTH_MAX` | 5 | Levels of a link tree |
