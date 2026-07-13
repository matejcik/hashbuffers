Hashbuffers: an efficient, content-addressed wire format
========================================================

## Overview and motivation

The purpose of Hashbuffers is to enable resource-constrained devices, such as
hardware cryptographic signers, to reliably and efficiently access data
structures much larger than their memory.

The format splits the data structure into blocks with a maximum size of ~8 KiB,
replacing large sub-structures with hash-based links to other blocks. A host
device (usually in a writer role) serves as a block repository, which the
constrained device (typically in a reader role) can query by hash.

The maximum total size of the data structure is effectively unlimited. The
maximum size of any single array is 2^32 elements; in particular, the maximum
size of a single byte array is 4 GiB.

Understanding the encoded data structure requires schema separate from the data.
Schema definition is outside the scope of this document. A schema-less reader
can only understand the structure enough to reliably follow links and fetch all
the data.

The format is designed for zero-copy reading on little-endian platforms.

### Goals

A malicious writer or block repository should not be able to cause security
issues for the reader.

The format is designed so that after an up-front validation of received data, it
is possible to blindly access fields and indices in a zero-copy manner without
risk of buffer overflows or other memory corruptions.

By providing the root of a data structure, the writer commits to its entire
content. This specifically prevents a certain class of TOCTOU attacks, where a
malicious block repository would present one version of data in an initial phase
of reader's processing, and a different version in a later phase.

### Non-goals

The format itself does not provide confidentiality. In particular, a block
repository **can record access patterns**, which in some scenarios could leak
cryptographically sensitive information.

Canonicalization is a non-goal, there are multiple equally valid representations
of the same data. The format **commits to a particular representation** of a
given data structure.

## Data types

### Primitives

The format supports primitive values of 1, 2, 4, or 8 bytes.

Depending on context, these may be interpreted as:

- unsigned integers `u8` `u16` `u32` `u64`
- twos-complement signed integers `i8` `i16` `i32` `i64`
- IEEE754 floats `f32` `f64`

All values are stored in **little-endian** byte order.

### Tagged u16

A **tagged u16,** denoted `t16`, is a u16 value with the following structure:

- `parameters` 3 bits
- `number` 13 bits

`parameters` are context-dependent and each usage specifies their meaning separately.

`number` denotes a size or an offset into a block (or, in struct context, can be
overloaded to specify an inline numeric value). This means that the maximum size
/ offset within a block is 8191 bytes.

Negative offsets are not supported.

### Link

A link is a 36-byte structure:

- `u8 digest[32]` — 32-byte SHA256 digest of the pointed-to child block
- `u32 limit` — the exclusive upper bound index for the pointed-to content

The `limit` denotes an upper bound (exclusive) of an index into the linked
content. For a `LINK` entry of a `TABLE`, this is identical to the element count
of the content. In a `LINKS` block, this is the cumulative element count from
the start of the `LINKS` block up to and including this link.

Because it never makes sense to outlink blocks with no elements, `limit == 0`
is a reserved value and MUST be rejected.

The `digest` is calculated as SHA256 of the exact byte representation of the
child block, that is, exactly `size` bytes of block content, starting with the
block header.

When following a link, the reader MUST verify that the digest of the child block
matches the `digest` in the link, and reject the received block otherwise.

## Blocks

Data in the format is organized in individual **blocks**, each of which contains
a certain kind of array.

### Alignment

The wire format is designed for zero-copy reading on little-endian platforms,
so readers can interpret memory content directly.

To make this work, writers MUST ensure that all data in a block is properly
aligned, that is: every value in a block MUST be stored on an offset that is a
multiple of its alignment requirement, relative to the block start.

Where required, writers have to insert padding bytes to achieve the required alignment.

The format supports primitive values with alignments 1, 2, and 4.

Every block, when placed in memory or when used as a sub-block, MUST have
alignment 4. It is additionally recommended that readers align top-level blocks
to the platform's `max_align_t`, to account for possible future expansions.

#### A note on 8-byte primitives

8-byte primitives (`u64`, `i64`, `f64`) in this format are aligned to 4 rather
than their natural 8. This means that on a strict-alignment platform, readers
may need to explicitly split and combine loads or use `memcpy` for those
primitives.

In practice, all modern platforms handle 4-aligned 8-byte access correctly:
x86_64 and aarch64 perform unaligned 8-byte loads natively, and 32-bit
architectures load 64-bit values as two 32-bit halves which only require 4-byte
alignment.

### Block header

Every block is prefixed by a tagged u16 header specifying the block type and
size:

- `type` 2 bits
- `reserved` 1 bit
- `size` 13 bits

The `reserved` bit MUST be set to zero. Readers MUST reject blocks with non-zero
value.

The `size` includes the 2-byte block header itself. I.e., the maximum size of a
block with header is 8191 bytes.

The minimum valid size of a block is 2, smaller sizes MUST be rejected.

(Note that all four currently-specified block types require at least one
additional field, so in practice the minimum size is 4.)

### Offsets and bounds

All relative offsets (in structs, slotted arrays, etc.), are always relative to
**the start of the block**.

Zero offsets are invalid and MUST be rejected. (Such offset would point to the
block itself, creating a cycle.)

Within a given block, the maximum allowed offset is equal to the block size.

When performing a read in a context of a particular block, the read MUST NOT
exceed the bounds of the block.

## Block types

### `0b00 TABLE`

A table of heterogeneous elements.

`[t16 block_header] [t16 entry_count] [t16 entry_offset 0, 1, 2,...] [heap]`

A minimum valid size of a `TABLE` block is 4, to fit the `entry_count` field.

`entry_count` is a tagged u16 with the following structure:

- `depth` 3 bits: the nesting depth of `TABLE` sub-blocks embedded in this
  block. See [Nesting depth](#nesting-depth).
- `count` 13 bits: count of table entries.

`entry` is a tagged u16 with the following structure:

- `type` 3 bits
- `offset` 13 bits

#### Entry types

The following values are recognized for type tags of a table entry:

- `0b000 NULL` - empty/absent entry
- `0b001 INLINE` - integer value stored inline in the entry itself
- `0b010 DIRECT4` - raw 4-byte primitive value (int or float) on the heap
- `0b011 DIRECT8` - raw 8-byte primitive value (int or float) on the heap
- `0b100 BLOCK` - sub-block on the heap
- `0b101 LINK` - raw link on the heap

Values `0b110` and `0b111` are reserved for future use.

All pointer-type entries (`DIRECT4`, `DIRECT8`, `BLOCK`, `LINK`) share the
following requirements on `offset`:

1. It MUST be a multiple of 4
2. It MUST lie strictly between the end of the entries list and the end of the block.
3. Pointed-to data MUST fit on the heap, that is, `offset + size <= heap_end`.

Additionally, all pointer-type entries MUST be laid out in order, with no gaps
except for alignment-padding, and the block MUST end exactly at the end of the
last heap item.

##### `0b000 NULL`

Empty entry. In struct context, represents a field whose value was not set.

The `offset` of a `NULL` entry SHOULD be 0, but implementations are free to
ignore non-zero values.

##### `0b001 INLINE`

`offset` is directly interpreted as a 13-bit integer. No heap space is used.

Schema specifies signedness; readers are responsible for sign-extending the value
to the target type.

##### `0b010 DIRECT4` and `0b011 DIRECT8`

`offset` points to bare primitive values (no header or delimiter) of size 4 or 8
bytes on the heap.

##### `0b100 BLOCK`

`offset` points to a sub-block that has its own block header and is interpreted
as a complete block.

##### `0b101 LINK`

`offset` points to a bare link (no header or delimiter).

The `limit` field is the count of elements in the linked array; however, "count
of elements" can be schema-dependent. See [Links in TABLEs](#links-in-tables)
for details.

A schema-less reader does not need to interpret `limit`. It MUST still verify
`limit != 0` (per the [Link](#link) section), but otherwise treats the value as
opaque.

#### Validation

Upon receiving a `TABLE` block, the reader MUST perform these validation steps:

1. Check that the block size is at least 4.
2. Calculate `heap_start = 4 + 2 * entry_count`, and check that `heap_start` is
   no greater than block size.

Set `cursor` to `heap_start`. Then, for each entry in order:

1. The entry is not a reserved type (`0b110` or `0b111`).
2. For pointer-type entries (`DIRECT4`, `DIRECT8`, `BLOCK`, `LINK`):
   a. `offset % 4 == 0`
   b. set `next_entry` to `cursor` aligned up to the nearest multiple of 4
   c. `offset == next_entry`
   d. `offset + entry_size <= size`
   e. update `cursor` to `offset + entry_size`.
3. For `LINK`: the link's `limit` is not zero.
4. For `BLOCK`:
   a. If the sub-block is a `TABLE`, check that its `depth` is strictly less
      than this block's `depth`. Depth check MUST be performed **before**
      recursing and validating the sub-block.
   b. Validate the sub-block at `offset` as a complete block.

When all entries are processed, `cursor` MUST be equal to the block size.

A block that fails any of these checks MUST be rejected.

The sizes of each pointer-type entry on the heap are:

| Entry type | Size on the heap |
| ---------- | ---------------- |
| `DIRECT4`  | 4                |
| `DIRECT8`  | 8                |
| `BLOCK`    | block size (*)   |
| `LINK`     | `LINK_SIZE` (36) |

(*) Block size must be read out from the sub-block's block header.

#### Nesting depth

A `BLOCK` entry may embed a sub-block that is itself a `TABLE`, which may in turn
embed further `TABLE`s. The `depth` field of `entry_count` bounds this nesting,
so that a reader can validate and traverse an embedded structure with bounded
recursion.

`depth` is a countdown analogous to the `LINKS` [depth field](#depth-limit). Its
value is the maximum remaining nesting of embedded sub-tables:

- **depth 0**: the block has no `BLOCK` entry that is itself a `TABLE`. (It can
  still embed `DATA`, `SLOTS`, or `LINKS` sub-blocks via `BLOCK` entries, and
  can `LINK` to any block, including other `TABLE`s.)
- **depth N** (N > 0): `BLOCK` entries MAY embed `TABLE` sub-blocks, but every
  embedded `TABLE` MUST have `depth` strictly less than N.

The maximum allowed depth is **7**, giving 8 levels of nested `TABLE` blocks
within a single block. Because `depth` is a 3-bit field and every embedded
`TABLE` strictly decreases it, any chain of embedded `TABLE`s is at most 8 long
regardless of the writer's choices; a reader can rely on this bound even for
adversarial input.

Only embedded `TABLE`s count toward `depth`. `DATA`, `SLOTS`, and `LINKS`
sub-blocks embed no further sub-blocks, so they are leaves with respect to this
nesting and neither carry nor affect a `depth`. A `LINK` to a `TABLE` points to
a separate block that is fetched and validated independently, with its own
`depth` budget, and so does not constrain the linking block's `depth`. This
independence is what lets structures nest deeper than 8 levels — see [the note
on deep nesting](#note-on-deep-nesting).

Upon validating a `BLOCK` entry carrying a `TABLE`, the embedded `TABLE`'s
`depth` MUST be strictly less than the current block's `depth`. N.b., if the
current block's `depth` is zero, an embedded `TABLE` is implicitly invalid.

### `0b01 DATA`

Non-delimited array spanning the `size` of the block.

`[t16 block_header] [t16 elem_info] [data...]`

The block header is followed by a `t16` element info field with the following
structure:

- `stride` 13 bits: per-element stride in bytes. This is the distance between
  the starts of two consecutive elements in the array. MUST NOT be zero.

  `stride` includes any inter-element alignment padding, so that
  `count * stride` gives the exact size of the element data region. This mirrors
  the semantics of `sizeof` in C, where the reported size of a type already
  includes trailing padding to a multiple of its alignment, ensuring that
  arrays of the type are correctly laid out.

- `reserved` 3 bits: all MUST be zero. Reserved for future use.

`DATA` blocks represent arrays of fixed-size elements. Element data is packed
directly after `elem_info`, starting at offset 4. Element `i` lives at offset
`4 + i * stride`, and the element count is `count = (size - 4) / stride`.

The writer MUST choose a `stride` that is a multiple of the element's alignment
requirement, so that every element sits at its required alignment (1, 2, or 4)
relative to the block start. Trailing padding after the last element is always
included, so the block size is always exactly `4 + count * stride`.

An empty array is a block of size 4: just the two `t16` headers.

Upon receiving a `DATA` block, a reader MUST perform these validation steps:

1. Block size is at least 4.
2. The `reserved` bits of `elem_info` are zero.
3. `stride != 0`.
4. `size - 4` is a multiple of `stride`.

A schema-aware reader SHOULD additionally verify that `stride` matches the
expected value derived from the schema, that is, the schema element size rounded
up to a multiple of the element's alignment.

A block that fails any of these checks MUST be rejected.

### `0b10 SLOTS`

Slotted array.

`[t16 block_header] [u16 offset 0, 1, 2, ...] [heap]`

`SLOTS` blocks represent arrays of variable-size byte strings (whose alignment
is 1). Each `offset[n]` points to the start of an entry `n`, which ends at
`offset[n+1]`.

Offsets MUST be non-decreasing. The first offset (`offset[0]`) points to the
start of the heap, which is also the start of the first element. The last offset
is the **sentinel**, which MUST be equal to the block size. (The sentinel is the
last entry in the offset array, immediately preceding the heap in memory.) Given
the sentinel, readers can safely access any item `n` as
`offset[n] .. offset[n+1]` (inclusive start, exclusive end).

A `SLOTS` block MUST have at least the sentinel offset; the minimum allowed size
of a `SLOTS` block is 4. Such minimum block MUST have `4` as its only
offset, and represents an empty array.

Upon receiving a `SLOTS` block, the reader MUST perform these validation steps:

1. check that the block size is at least 4
2. check that the value of offset 0 is:
   a. at least 4
   b. divisible by 2 (it must point to the start of the data after a 2-aligned offset array)
   c. no larger than the block size
3. calculate `offset_count = (offset[0] - 2) / 2` (subtracting the size of the
   block header). This is the number of offsets in the array.
4. check that all offsets are non-decreasing
5. check that `offset[offset_count - 1]` (sentinel offset) is equal to the block size

After the validation passes, it is safe to:

* directly access `offset[0]` in order to calculate `offset_count`
* calculate `element_count = offset_count - 1`
* access any element `n` as `offset[n] .. offset[n+1]`

### `0b11 LINKS`

An array of links / an inner node of a link tree.

`[t16 block_header] [t16 depth_field] [link 0, 1, 2 ...]`

The block header is followed by a `t16` depth field, which also aligns the rest
of the block to 4. After it follows a non-delimited array of 36-byte links (see
[Link](#link).)

The `depth_field` has the following structure:

- `depth` 3 bits: the depth of the sub-tree rooted at this `LINKS` block. See
  [Depth limit](#depth-limit).
- `reserved` 13 bits: all zero. Other values are reserved for future use.

In a `LINKS` block, the meaning of the link’s `limit` field is a cumulative
element count of the content up to and including the current link. This is to
facilitate efficient binary search: an item with index `N` will be found under
the link whose `limit` is the smallest such that `limit > N` (`limit` is
exclusive so for `limit == N`, the item `N` will be under the next link).

Example: For an inner block of 321 items divided into max 100-item sub-blocks,
this would be the structure:

- `[t16 block_header]`
- `[t16 depth_field]` (depth = 0, all children are leaves)
- `[hash 0] [100]` — items 0 to 99
- `[hash 1] [200]` — items 100 to 199
- `[hash 2] [300]` — items 200 to 299
- `[hash 3] [321]` — items 300 to 320

A `LINKS` block MUST contain at least 2 links. A 0-link block is meaningless (no
content length can be stated), and a 1-link block is a no-op indirection. The
minimum valid size of a `LINKS` block is therefore 76 bytes (`4 + 2 * 36`).

Upon receiving a `LINKS` block, the reader MUST check the following invariants:

1. block size is at least 76
2. `depth` is at most 4
3. if the block is a child of another `LINKS` block, `depth` is strictly less
   than the parent's `depth`
4. `reserved` bits of `depth_field` are zero
5. `size - 4` is a multiple of link size (36 bytes)
6. `limit` values are strictly increasing
7. no `limit` is zero

Blocks that fail any of these invariants MUST be rejected.

## Arbitrary size arrays

The format can represent arrays of up to 2^32 elements.

An arbitrary-size array is defined as either:

- a single `DATA`, `SLOTS`, or `TABLE` block, or
- a `LINKS` block that is the root of a link tree.

Each `LINKS` block is at most block-sized array of links. Each link points to:

1. inner node: a `LINKS` block that is the root of a sub-tree
2. leaf node: a block that carries individual elements of the array.

Each leaf of a link tree is a block of type `DATA`, `SLOTS`, or `TABLE`. Mixed
trees are permitted. (Constrained readers only see one leaf of a tree at a time,
so rejecting inconsistent trees would be needlessly complicated.)

Link trees MUST NOT use `LINKS` blocks as leaf nodes. Implementations are free
to assume that any `LINKS` block is an inner node.

### Depth limit

The `depth` field of a `LINKS` block serves as a countdown that bounds
traversal depth. Its value indicates the maximum remaining nesting: a reader
that enters a `LINKS` block with depth N knows it will reach a leaf within at
most N+1 descents.

- **depth 0**: all children of this `LINKS` block are leaf nodes.
- **depth N** (N > 0): children may be leaf nodes or `LINKS` blocks. All
  `LINKS` children MUST have depth strictly less than N.

The maximum allowed depth is **4**, giving 5 levels of `LINKS` blocks. This is
sufficient to represent the maximum array size of 2^32 elements: a single
`LINKS` block holds at most 227 links (`(8191 - 4) / 36`), and 227^5 > 2^32.

Upon descending into a child `LINKS` block, the reader MUST verify that the
child’s `depth` is strictly less than the parent’s `depth`.

### Tree construction

The following greedy-packing algorithm is recommended for writers:

1. Collect all leaf nodes into a list.
2. Split the list into exactly block-sized chunks of links (227 per block), and
   a (possibly empty) tail of length less than block size.
3. Encode all chunks as `LINKS` blocks, and collect those blocks into a list.
4. Append the tail to the new list.
5. Recursively apply this algorithm to the new list, until the result is just
   one block.

This algorithm is guaranteed to produce a tree with minimal depth.

_Note on constrained writers:_ A constrained writer producing elements one by
one can also produce a greedy-packed tree, given an external block repository
with read and write capability. In this scenario, the writer just needs to keep
in memory a single leaf block, plus at most 5 links to inner nodes at each
depth. Whenever a leaf block is full, it would be sent to the repository, then
the writer can recursively fetch and replace the parent nodes.

### Traversal

To access an element at global index `N` in a link tree, one must typically
descend down into inner nodes in order to locate the leaf containing that element.

Each `LINKS` block defines its own *local* index space starting at 0. A link’s
`limit` is a cumulative count in that enclosing `LINKS` block (not a global
index). Readers need to adjust for this when descending down the tree.

When descending into a link, implementations MUST check that the child node's
content length matches what the parent states.

The following algorithm can be used for tree traversal:

1. Set `index` to queried element index. Set `max_depth` to root’s `depth`.
2. Find the link `i` whose limit is the smallest such that `limit[i] > index`.
3. Set `position` to `limit[i-1]`, or `0` if `i` is 0. This is the starting
   global index of link `i`'s content.
4. Set `stated_content_length` to `limit[i] - position`.
5. Update `index -= position` to convert to a local index within the child.
6. Descend into child `i`.
7. Calculate `actual_content_length` of the current node, verify that
   `stated_content_length == actual_content_length`.
8. If the node is a leaf (i.e., not a `LINKS` block), return the element at
   `index` and terminate
9. Check that the child’s `depth` is strictly less than `max_depth`. Set
   `max_depth` to the child’s `depth`.
10. Repeat from step 2.

Content length of a `LINKS` inner node is the maximum `limit` of its links.
Content length of a leaf block is its element count, per the block type
specification.

## Data model

### Structs

Every data structure stored in this format must be rooted in a single block.
Most typically, this will be a `TABLE` block representing a struct.

`TABLE` allows for representing heterogeneous elements. The schema MUST specify
an _index_ for each member of the struct, which will be its position in the table.

Indices have to be unique but do not have to be consecutive. Any gaps in the
indices will be filled with `NULL` entries.

Readers MUST allow `TABLE`s that are longer than the expected number of struct
members, to allow future extensions. Readers MUST also allow `TABLE`s that are
shorter; in that case, all missing members are assumed to be `NULL`.

Encoding-wise, every field is optional and can be `NULL`. Schema MAY impose a
"required" constraint on some members; if such members are missing or `NULL`,
the block MUST be rejected.

In order to simplify reader implementation, a struct MUST fit into a single
`TABLE` block, and cannot be split into a link tree.

The following sections describe which other data types are recognized, and how
to store them in a `TABLE`.

### Links in TABLEs

On the encoding level, every type of block is an array. On the data model level,
this is no longer true:

* a `TABLE` block may represent a struct
* a `DATA` block may represent a single custom fixed-size type (see below).

When using a `LINK` entry in a schema-aware `TABLE`, the `limit` field is as follows:

* If the pointed-to item is an array, the `limit` MUST be the count of elements
  in the array.
* If the pointed-to item is a struct, the `limit` MUST be 1.
* Implementations MAY define custom rules for custom fixed size types. In the
  absence of such rule, we recommend using `limit` of 1.

Note that a zero-length array represented as `BLOCK` is always shorter than the
size of a link: for either of `DATA`, `SLOTS`, or `TABLE`, the size of an empty
block is exactly 4 bytes. As such, zero-length arrays MUST NOT be linked.

Schema MAY allow representing an empty array with a `NULL` entry.

### Fixed-size types

#### Integer-like types

The following types of integers are allowed:

`u8` `u16` `u32` `u64` `i8` `i16` `i32` `i64`

Enums are represented as an integer of a size appropriate to the number of
values. (most commonly `u8`).

Booleans are represented as an `u8` enum with two allowed values `TRUE = 1` and
`FALSE = 0`.

When an integer is a direct member of a `TABLE` (i.e., a struct field), it is
stored not by its declared type size, but by its actual value size.

The maximum allowed representation is determined by the declared type:

- `u8`, `i8`: `INLINE` only (all values fit in 13 bits).
- `u16`, `i16`, `u32`, `i32`: up to `DIRECT4`.
- `u64`, `i64`: up to `DIRECT8`.

Writers MUST NOT exceed the maximum representation for the declared type.
Writers SHOULD use the smallest representation that fits the actual value:
`INLINE` if the value fits in 13 bits (counting sign bit for signed integers),
`DIRECT4` if it fits in 32 bits, otherwise `DIRECT8`.

Readers MUST accept any representation up to the maximum for the declared type,
and sign-extend or zero-extend the value to the full width of the type. Readers
MUST reject representations that exceed the maximum (e.g., `DIRECT8` for a
`u32` field, or `DIRECT4` for a `u8` field).

Integer values that are elements of an array (stored in a `DATA` block) are
stored at their declared type size, as per the `DATA` block format.

#### Floats

The following types of floats are allowed: `f32` `f64`

`f32` is stored as `DIRECT4`. `f64` is stored as `DIRECT8`.

#### Custom composite types

Implementations MAY define custom fixed-size composite types, such as
heterogeneous n-tuples or fixed-size arrays. Custom types MUST have a fixed size
and be built out of other fixed-size types.

The size of a composite type MUST NOT be larger than the largest available size
in a `DATA` block (excluding the block header and one entry offset),
that is, 8191 - 4 = 8187 bytes.

The alignment requirement of a composite type is equal to the largest alignment
of any of its components, that is, the largest inner primitive type. In a
heterogeneous type, implementations MUST ensure that all individual sub-fields
are correctly aligned.

The size of a composite type is its stride: it MUST be a multiple of the type's
alignment, including any trailing padding needed to reach that multiple. This
matches C `sizeof` semantics and ensures that the type can be used as an element
of a `DATA` array without additional padding. When such a type is stored in a
`DATA` block, its `stride` field is exactly this size.

When a custom fixed-size type is a direct member of a `TABLE`, it MUST be stored
as, whichever applies first:

* `DIRECT4` if its size is at most 4
* `DIRECT8` if its size is at most 8
* `BLOCK` embedding a `DATA` sub-block otherwise.

When storing a fixed-size array as `DATA`, the `stride` field is the element's
stride (its size including alignment padding, as described above), and element
count (for link `limit`s) is the number of elements in the array.

For a heterogeneous type stored as a single-element array, `stride` is the total
size of the composite type, and element count is 1.

#### Fixed-size arrays

This section describes arrays whose element count is explicitly specified in the
schema. For variable-size arrays, see [Arrays](#arrays).

On the wire, fixed-size arrays are encoded identically to variable-size arrays
(see [Arrays](#arrays)). The schema-defined element count is not stored in the
format; a schema-aware reader MUST verify that the actual element count matches
the expected count.

**Multi-dimensional arrays of primitives:** If the schema defines an array of
fixed-size arrays of primitives (i.e., a multi-dimensional array), the writer
SHOULD store it as a flat array of the innermost primitive type, with the total
element count being the product of all dimensions. The application layer is
responsible for reshaping the flat data into the appropriate dimensions.

For example, a `u32[3][4]` is stored as a flat `DATA` array of 12 `u32`
elements. A reader expecting this shape MUST verify that the element count is 12.

**Fixed-size arrays as elements:** A fixed-size array of fixed-size elements is
itself considered a fixed-size type with size equal to `count * stride` and
alignment equal to the element's alignment. As such, it may appear as an element
of another (variable-size) array.

When the innermost element is a primitive, the multi-dimensional flattening rule
above applies: the outer array stores flat primitive data, and the application
layer reshapes.

### String types

#### Text strings

Text strings are stored as UTF-8 byte strings, that is, arrays of `u8` (see
below). Strings are **not** null-terminated, any null bytes are considered part
of the string.

#### Byte strings

Variable-size byte strings are stored as arrays of `u8` (see below).

When a byte string is a direct member of a struct, it is stored as an
arbitrary-size `DATA` array.

### Arrays

Arrays are stored as variable-size on the wire. If a schema prescribes a fixed
element count, the reader MUST verify that the actual count matches the schema.

There are three possible representations of an array:

#### 1. Flat data (`DATA` array)

If the elements are all primitives or custom composite types, then the array
will be represented as an arbitrary-size `DATA` array, which the reader can map
into its elements in memory directly.

#### 2. Bytestring array

Arrays of alignment-1 byte strings are represented as a link tree whose leaves
can be a mix of `SLOTS` and `TABLE` blocks:

- **`SLOTS` blocks** hold byte strings that fit directly in a slot.
- **`TABLE` blocks** hold elements that are too large for a single `SLOTS`
  block. Each entry in such a `TABLE` is an arbitrary-size flat data array
  representing the oversized bytestring.

Writers can pack elements into `SLOTS` blocks sequentially, and when an element
does not fit in a `SLOTS` block, they emit a single-entry `TABLE` block carrying
the root of the oversized element's link tree.

#### 3. Table array

For complex element types (structs, nested arrays), the array is represented as
an arbitrary-size link tree of `TABLE` blocks.

Each entry of the table MUST be either an inlined `BLOCK` with the value, or a
`LINK` to such block. The rules for `limit` in `TABLE`s apply, see [Links in
TABLEs](#links-in-tables).

#### Multi-dimensional arrays

**Arrays of fixed-size elements**, including fixed-size arrays, SHOULD be
flattened into a single flat `DATA` array, with the reader responsible for
reshaping the data. The element count of such array is the element count of the
outermost dimension.

**Arrays of variable-size arrays** are represented as an arbitrary-size `TABLE`
array whose each element is a sub-array.

### Future extensions

#### Dictionaries

The following is a draft of a "keyed array" concept:

Values in a keyed array are sorted by their key, which is either stand-alone or
calculated from the value. The array is then stored as a tree.

A _keyed array node_ is a `TABLE` with:

* the first member being a special indicator value,
* the remaining members are a sequence of key-link pairs, that is, member N is a
  key belonging to link member N+1.

When looking up a value by key, the reader performs a binary search on the keys
of the current node, then descends and repeats until it locates the leaf with
the value.

#### Tagged unions

A tagged union type is just a struct whose all members are optional. The writer
is responsible for encoding exactly one member, and the reader needs to check
that this is the case.

## Fitting

When serializing a data structure, the writer must map the logical structure to
physical blocks. Because the maximum block size is ~8 KiB, large structures must
be split across multiple blocks joined by links. The process of deciding what
fits in the current block and what gets externalized is called _fitting_.

Fitting proceeds bottom-up: a field's encoded size is only known after it has
been serialized, so writers MUST serialize children (sub-structs, arrays) before
the parent struct that contains them.

The _encoded size_ of a field is the number of bytes it occupies on the block
heap: for a `DIRECT4`, 4 bytes; for a `DIRECT8`, 8 bytes; for a sub-block, the
block size; for a link, 36 bytes. For `NULL` and `INLINE` entry types, the
encoded size is zero.

The _consumed size_ of a field is the encoded size aligned up to the nearest
multiple of 4. _Note: this definition intentionally ignores that the last field
does not have padding at end. The fitting algorithm below corrects for this._

### Struct Member Fitting

When building a single-block `TABLE` for a struct, the writer must determine
which members are stored inline, which are placed on the block's heap (`DIRECT4`,
`DIRECT8`, or `BLOCK`), and which are externalized as `LINK`s to other blocks.

The following rules apply:

1. **Inline values:** Primitive integers that fit within 13 bits MUST be stored
   as `INLINE`.

2. **Small values:** Any field (primitive, array, string, or sub-struct) whose
   encoded size is no larger than the size of a link (36 bytes) MUST NOT be
   externalized as a `LINK`. It MUST be stored on the heap as `DIRECT4`,
   `DIRECT8`, or `BLOCK` (depending on the type), because the link would be at
   least as large as the data it points to, while adding child block overhead.

3. **Depth limit:** A `BLOCK` field that embeds a `TABLE` of depth 7 (the
   maximum) MUST be externalized as a `LINK`, because embedding it would push the
   enclosing block to depth 8 and violate the [nesting depth](#nesting-depth)
   limit. A depth-7 `TABLE` is always at least 60 bytes — larger than a link — so
   this never conflicts with the small-value rule above. This externalization is
   mandatory and independent of block size.

Writers MUST set the `depth` field of the current block to `1 + max(depth of
embedded sub-tables)`, or 0 if it embeds none. Because fitting proceeds
bottom-up, the depth of all sub-blocks is known at this step.

`BLOCK` fields that are larger than a link can be externalized further. After
applying the mandatory depth externalization above, if the total block size is
still larger than maximum block size, the writer SHOULD use the following
algorithm:

1. Sort externalizable `BLOCK` fields by consumed size ascending, then by field
   index descending.
2. Replace blocks with `LINK`s one by one, starting with the largest, until the
   total block size drops below maximum block size.
3. If no more blocks can be externalized, and the size is still over maximum,
   the struct cannot be encoded with the chosen schema.

Sorting by consumed size groups the fields into buckets of multiples-of-4 sizes.
Sorting by field index then ensures stable ordering within each bucket, and
places the last field (whose "consumed size" can technically be smaller) before
all other fields. This makes the final ordering identical to calculating
"consumed size" precisely.

### Array Representation

As described in [Arrays](#arrays), there are three representations of an array:
flat `DATA`, bytestring (`SLOTS` with `TABLE` fallback), and `TABLE`. The
following algorithms describe how to build each representation. In all cases, if
more than one block is produced, the blocks are combined into a link tree.

#### 1. Fixed-Size Primitives (`DATA`)

If the array elements are of a fixed-size type that is smaller than a block, the
array MUST be represented as a flat `DATA` array:

1. Start a new `DATA` block.
2. Add elements one by one.
3. If adding the next element would exceed the block size, seal the current
   block and add the element into a fresh `DATA` block.
4. If more than one block is produced, build a `LINKS` tree over them.


#### 2. Complex elements (`TABLE`)

If the array elements are structs or arrays, the array MUST be represented as a
`TABLE` of blocks.

For the most typical case, where the reader is expected to read the array in order,
and the writer is trying to minimize the total number of blocks, the following
straightforward algorithm SHOULD be used:

1. Start a new `TABLE` block.
2. Follow these steps for each element:
   1. Serialize the element into a block, set `elem` to that block.
   2. Special case: if the encoded element is too big to embed into a table at
      all, set `elem` to a `LINK` to the block instead.
   3. Add `elem` into the current block.
   4. If it does not fit, seal the current block, start a new one and retry.
3. If more than one `TABLE` block is produced, build a `LINKS` tree over them.

This algorithm places all blocks inline that can be inlined, minimizing the
overall number of blocks.

In special cases, implementations MAY choose a different representation:

* If random access is required, or if the reader is not expected to read every
  element, a more practical approach is to `LINK` out every block larger than a
  link. For every single access, only the link index plus the requested block is
  transferred, without wasting reader's memory by blocks that are not currently
  needed.
* In certain usecases, it might be practical to choose an application-specific
  inline size bound, and only inline blocks smaller than that bound.

#### 3. Byte strings (`SLOTS` + `TABLE`)

If the array elements are variable-size byte strings (e.g., strings or raw byte
arrays), the writer packs them sequentially into `SLOTS` blocks, falling back to
`TABLE` for elements that do not fit in a single slot:

1. Start a new `SLOTS` block.
2. For each element:
   1. If the element fits in the current block, append it.
   2. If it does not fit but *could* fit in an empty `SLOTS` block, seal the
      current block, start a new one, and append there.
   3. If the element is too large to ever fit in a `SLOTS` block:
      1. Serialize the element as an arbitrary-size byte array.
      2. If the current block is a `TABLE`, and can fit a `LINK` entry, append
         to it a link to the newly created array.
      3. Otherwise, seal the current block, start a new `TABLE` block, and
         append the link there.
3. Combine all produced blocks (both `SLOTS` and `TABLE`) into a link tree.

## Canonical encoding

Canonicalization of the format as a whole is a non-goal: readers MUST accept any
valid encoding regardless of representation choices the writer has made. The
[Non-goals](#non-goals) section still applies — the format commits to a
particular representation, not to a canonical one.

This section defines, for writers that need byte-stable output (e.g., when
feeding the digest into a signature or commitment scheme that two independent
writers must agree on), a deterministic encoding that removes the representation
choices left open elsewhere in the spec.

A canonical encoding is defined relative to a schema. Writers that wish to
produce canonical output MUST apply all rules in this section. Readers MUST NOT
reject otherwise-valid blocks for failing to be canonical; a reader that wants
to verify canonicality can do so by re-encoding the received structure and
comparing against the original bytes.

### Integer width in TABLE entries

A writer MUST use the smallest representation that fits the integer's actual
value:

- `INLINE` if the value fits in 13 bits (counting the sign bit for signed integers)
- `DIRECT4` if it fits in 32 bits
- `DIRECT8` otherwise

(This turns the SHOULD in [Integer-like types](#integer-like-types) into a MUST.)

### NULL entry offsets

The `offset` field of a `NULL` entry MUST be 0.

### TABLE length

A `TABLE` representing a struct MUST have `entry_count` equal to the highest
schema index with a non-`NULL` value, plus one. Trailing `NULL` entries MUST be
stripped. (`NULL` entries needed to align indices to schema positions remain.)

An empty struct (all members `NULL`) encodes with `entry_count == 0`.

### Padding bytes

All padding bytes inserted to satisfy alignment requirements MUST be zero. This
covers:

- Alignment padding between heap items in a `TABLE` block.
- Trailing-stride padding after the last element in a `DATA` block.
- The two reserved bytes after the block header in a `LINKS` block are already
  covered by the existing zero-`reserved` rule.

### Linked-content `limit`

For `LINK` entries in a `TABLE`, the rules in [Links in TABLEs](#links-in-tables)
already mandate `limit` for arrays (= element count) and structs (= 1). The
SHOULD-recommendation for custom fixed-size types becomes part of canonical
encoding only when the implementation/schema specifies a concrete rule; absent
such a rule, the writer MUST use `limit = 1`.

### Struct member fitting

A writer MUST apply the externalization algorithm described in
[Struct Member Fitting](#struct-member-fitting): first externalize every `BLOCK`
field that embeds a depth-7 `TABLE` (mandatory, to respect the
[nesting depth](#nesting-depth) limit), then inline every remaining field whose
encoded size does not exceed a link, and finally externalize the smallest set of
remaining `BLOCK` fields — in size-ascending, then index-descending order —
needed to bring the block at or below the maximum block size.

### TABLE nesting depth

The `depth` of a `TABLE` MUST equal `1 + max(depth of embedded sub-tables)`, or 0
if the block embeds no sub-tables.

### Array representation

A writer MUST choose the array representation deterministically:

- Flat-data arrays follow [Fixed-Size Primitives](#1-fixed-size-primitives-data).
- Complex-element arrays follow the minimize-blocks variant in
  [Complex elements](#2-complex-elements-table).
- Byte-string arrays follow the greedy `SLOTS` + `TABLE` algorithm in
  [Byte strings](#3-byte-strings-slots--table).

### Link trees

Whenever more than one block is produced for an array, the writer MUST combine
the blocks into a link tree using the greedy-packing algorithm in
[Tree construction](#tree-construction).

## Note on deep nesting

`TABLE` blocks have a nesting limit: at most 7 levels of nested sub-`TABLE`s can
be embedded in a top-level `TABLE` block. (See [Nesting depth](#nesting-depth).)
No other block type can embed sub-blocks, so this means that for readers processing
blocks recursively, the recursion is bounded by the format.

Similarly, link trees have a maximum depth of 4 (see [Depth
limit](#depth-limit)), which bounds tree traversal.

Logical schema nesting (structs containing structs) is **not** bounded by these
limits. When embedded nesting would exceed depth 7, the writer breaks the chain
with a `LINK` to a separate block, which starts a fresh depth budget. A structure
can therefore be nested arbitrarily deep, spending roughly one link per 8 levels.

Crossing such a `LINK` is a separate block fetch, which a reader can perform
iteratively rather than by recursing on its program stack. It is up to the
reader not to recurse blindly across links into a structure deeper than it can
safely handle.

We note that it is always possible to traverse an arbitrarily deep structure
safely by following links and evicting blocks from memory as they are read: the
reader can retain just the root block of the entire structure plus an index path
into a particular deep location, which lets it always reach the same place by
re-starting from the root.
