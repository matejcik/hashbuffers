Hashbuffers Wire Format
=======================

## Overview

Hashbuffers wire format is a binary encoding that splits an arbitrary data
structure into blocks of at most 8 KiB. The format uses little-endian encoding,
and individual fields and values can be efficiently accessed directly from the
encoded buffer.

## Alignment and formats

To facilitate zero-copy reading, the format keeps track of alignment
requirements: every data type specifies an alignment of 1, 2, or 4 bytes.

Alignment 8 or higher is not supported, and 64-bit or larger data types are not
primitives in the wire format. When encoding (arrays of) data types whose
natural alignment is higher than 4, the format is no longer strictly zero-copy,
and readers may need to explicitly split and combine loads or use `memcpy` for
those values.

_(In practice, all modern platforms handle 4-aligned 8-byte access correctly:
x86_64 and aarch64 perform unaligned 8-byte loads natively, and 32-bit
architectures load 64-bit values as two 32-bit halves which only require 4-byte
alignment.)_

When working with integer and floating-point values, they are stored
little-endian. Signed integers are twos-complement encoded.

## Constants

`SIZE_MAX = 8188` is the maximum size of an [array](#arrays) in bytes. It is
8192 minus a 4-byte block header. That way, a block with a header and an array
of `SIZE_MAX` bytes fits into a 8192-byte buffer.

The maximum length of a logical array is `ELEMENTS_MAX = UINT32_MAX = 2**32 - 1`
elements.

`NESTING_DEPTH_MAX = 16` is the maximum nesting depth of a `TABLE` array, that
is, how many levels deep is the deepest `TABLE` nested inside other `TABLE`s.

`DESCENT_DEPTH_MAX = 5` is the maximum depth for a `LINKS` tree, that is, after
following `DESCENT_DEPTH_MAX` links, the next link MUST point to a non-`LINKS`
block.

## Protocol roles

Hashbuffers imply a protocol between three roles, some of which can be combined
in a single party:

* The **writer** has knowledge of a data structure that it wishes to encode.
* The **reader** wants to be able to traverse this data structure.
* The **block store** holds a repository of all blocks belonging to the data
  structure. When encoding, the writer places blocks into the block store. When
  decoding, the reader can request blocks from the block store by their digest.

In the target scenario, a constrained device is mostly a reader of large data,
and a writer of typically much smaller data. Its host device or a server is both
the block store and the primary writer.

## Data model

### Blocks

The unit of transmission is a **block**. A block consists of a 4-byte header,
and a payload representing an _array_ of up to `SIZE_MAX` bytes.

A "block type" is the type of the array that is represented by the block. In the
rest of the document, we will be using "block type" and "array type"
interchangeably.

The block header specifies the type and size of the array, and can include two
bytes of auxilliary data or metadata specific to the block type.

### Arrays

The unit of encoding is an **array**, representing a variable-length sequence of
elements. The wire format recognizes three kinds of arrays:

1. `TABLE` arrays are sequences of arrays,
2. `DATA` arrays are sequences of primitives or composite types.
3. `LINKS` arrays are sequences of [links](#links) to blocks.

Every array can be encoded to a flat sequence of bytes. Its _byte size_ is the
length of this encoding.

The type of an array implies an alignment. A logical array can have up to
`ELEMENTS_MAX` elements, but in order to place it in a block, its byte size must
be at most `SIZE_MAX`.

When decoding, the byte size of an array is always known:

* in a block, the byte size is the size read from the block header,
* in a `TABLE`, an array is delimited by the offsets of entries N and N+1.

`LINKS` arrays **exist outside the data model**, in that they are not carriers
of _data_. For the users of the format, it never makes sense to encode anything
"into" a `LINKS` array. Instead, a `LINKS` array is a _stand-in_, a
representation of some other array type, either `DATA` or `TABLE`. (More on that
in [Links](#links) section.)

This is the reason why **element count** of an array is defined thus:

* In a `DATA` array, it is its byte size divided by stride,
* In a `TABLE` array, it is the number of entries,
* In a `LINKS` array, it is the _element count of the represented array_.
  Encoding wise, it is the `limit` of its last link. (This is always defined
  because empty `LINKS` arrays are illegal.)

#### Auxilliary data

Each array type has associated auxilliary data that is not encoded as part of
the array. This data is either provided by the schema, computed during encoding
/ decoding, or stored in the block header. Auxilliary data is specified in each
array type's section.

### Primitives and composite types

Hashbuffers recognize 1-, 2-, and 4-byte words as primitive values, with
alignment 1, 2, and 4 bytes respectively.

Users may define custom fixed-size composite types that consist of a predefined
sequence of (appropriately aligned) primitives or other composite types. A
typical example would be a fixed-length C array(*) of elements, or a tuple or a
custom struct of mixed type elements.

_(*) "array" in the general programming sense, NOT hashbuffers' array._

The alignment of a composite type is the maximum alignment of its components.
Its size is the total size of its components, including necessary
alignment-padding between primitives, aligned up to the composite's alignment.
(analogous to C `sizeof` operator).

Maximum size of a composite type is `SIZE_MAX`. Larger types MUST be represented
 as arrays.

## Links

Hashbuffers' data model represent a data structure that is built out of
primitives (or composite types), collected into `DATA` arrays, which in turn can
be collected into `TABLE` arrays, forming a tree.

The concept of a "block" fundamentally limits this structure, because the
largest encodable array is only `SIZE_MAX` bytes. In order to overcome this limit,
the concept of a **link** is introduced.

A **link** is a pointer to a block. It consists of:

* 32-byte SHA256 digest of the block's byte representation, including the block
  header,
* 4-byte unsigned integer `limit`,

encoded in the specified order.

Links are not a data type in the data model, and only exist in the context of a
`LINKS` array. Within the array, each individual link refers to a logical
sub-array. The link's `limit` is the cumulative number of elements in sub-arrays
up to and including this link.

Example: a link array representing a logical array of 25 items in 10-item
sub-arrays has 3 links with the following limits:

1. `10` -- items 0-9
2. `20` -- items 10-19
3. `25` -- items 20-24

The limits enable binary searching: an item with index `N` will be found under
the link whose `limit` is the smallest such that `limit > N` (`limit` is
exclusive so for `limit == N`, the item `N` will be under the next link).

The difference between `limit`s of `link[n]` and `link[n-1]` (or zero for the
first link) is link N's _stated element count_: the number of elements in the
sub-array represented by this link.

`limit`s in a `LINKS` array MUST be strictly increasing, and MUST NOT be zero:

* if a link's `limit` is the same as the previous link's, the stated element
  count is zero, so that sub-array should have been omitted,
* a smaller `limit` indicates negative element count, which is invalid.

By implication, it is impossible to link to a zero-length array. Such array MUST
be embedded instead, because the byte size of an empty array is 0, but the byte
size of a link is 36.

A `LINKS` array always represents a logical array of some other type, `DATA` or
`TABLE`. At most 227 links fit in a single block, so to represent more than 227
sub-arrays, `LINKS` arrays can be organized into a [link tree](#link-trees).

## Encoding

### Entries and array types

A tagged 16-bit integer is shared between the block header and `TABLE`'s entry
table (top to bottom bits):

* `type` -- 3-bit identifier of the block / array type,
* `value` -- 13-bit number.

In a block header, `value` is the byte size of the array, excluding the header.

As an entry in a `TABLE`, `value` is the byte offset of the _end of the previous
entry_. When aligned up to the element type's alignment, it becomes the start
offset of the current entry. See [Tables](#tables) for more details.

The following types are defined:

| Name  | Bit value | Alignment requirement |
| ----- | --------- | --------------------- |
| NULL  | 0b000     | 1                     |
| TABLE | 0b001     | 4                     |
| LINKS | 0b010     | 4                     |
| DATA1 | 0b100     | 1                     |
| DATA2 | 0b101     | 2                     |
| DATA4 | 0b110     | 4                     |

`NULL` is a null entry in a `TABLE` and is not valid as a block type.

`DATA1`, `DATA2`, and `DATA4` are subtypes of `DATA` arrays, with the respective
alignments. The bit value of `DATA` variants is intentionally set to "high bit
set + log2(alignment)".

Values `0b011` and `0b111` (hypothetical `DATA8`) are reserved for future use.

### Blocks and block headers

A _block_ consists of a 4-byte header prefix, and an array as a payload.

The block header consists of two 16-bit integers:

* `entry` -- 16-bit [entry](#entries-and-array-types)
* `metadata` -- 16-bit integer value specific to the block type.

`entry.value` is the byte size of the _array_, excluding the header bytes.

Block's size can be between 4 (header only) and 8192 (full block) bytes. By
implication, `entry.value` MUST be at most `SIZE_MAX`.

The block is defined as (a) the 4-byte header + (b) `entry.value` bytes of the
array. Those are the bytes over which a link's digest is computed. By
definition, a block cannot have "trailing data".

Blocks MUST be placed at a 4-aligned byte offset in memory. Ideally,
implementations SHOULD align blocks to `max_align_t` (the platform's maximum
alignment), to enable possible future extensions of the format.

Upon receiving bytes belonging to a block, the reader MUST check that the
following invariants hold. If any is broken, the block MUST be rejected.

* The received data is at least as big as a header, and at most 8192 bytes:
  `4 <= len(bytes_received) <= 8192`
* The first 4 bytes are decodable as a block header.
* `header.entry.type` MUST NOT be `NULL` or reserved.
* `header.entry.value` MUST be at most `SIZE_MAX`.
* There are exactly `header.entry.value` bytes of the array payload:
  * if the sender provides size-delimited data, exactly `4 + header.entry.value`
    bytes MUST have been received;
  * if the reader uses the block header for delimiting a data stream, at least
    `header.entry.value` bytes MUST be available after the header, and the
    reader MUST delimit the block at exactly the `4 + header.entry.value` byte
    offset.

### Tables

A `TABLE` array is a sequence of arrays, described by
[entries](#entries-and-array-types). Each element is encoded within the span
between offsets of entry N and N+1.

Each element can either be an array or `NULL`, meaning "element not present".
The "encoding" of a `NULL` element is a 0-byte, 1-aligned span. Readers MUST
reject non-empty NULL spans.

(Element count of a `TABLE` _does_ include `NULL` elements.)

Each element MUST be at most `SIZE_MAX` bytes. When building an array of logical
arrays whose sizes exceed `SIZE_MAX`, refer to [outlinking](#outlinking) and
[link trees](#link-trees) sections.

The space in a `TABLE` array is logically divided into an entry table, followed
by a data heap. Each entry carries an offset and an element type.

The offset of an entry is relative to the **start of the `TABLE`**, and
indicates **the end of the previous element's span**. To get the element's start
offset, reader must align the entry offset up to the entry type's alignment.

Writers MUST insert appropriate padding between the end of the previous
element's span and the start of the next element's span. Readers MAY ignore
contents of the padding bytes.

The offset of the first entry, if any, points to the end of the entry table and
start of the data heap.

The end of the span of the last element is not encoded in an entry, but is the
end of the enclosing `TABLE`.

#### Table block header

The metadata field of the `TABLE` block header is an integer `struct_id`.

Values with all 8 high bits set (i.e., `0xff00-0xffff`) are reserved for the
codec:

* Value `0xffff` indicates "not specified".
* Values `0xff00-0xfffe` are reserved for future use and MUST NOT be used.

All other values are available for use by the schema or customized by the
implementation.

#### Nesting depth

A table has an auxiliary variable `nesting_depth`, the upper bound of the number
of levels of `TABLE`s nested inside this one. The maximum allowed
`nesting_depth` is `NESTING_DEPTH_MAX`. Readers MUST keep track of nesting depth
and reject tables too deep, in order to prevent unbounded recursion.

`nesting_depth` works as a countdown. When constructing a `TABLE`:

* with no sub-`TABLE`s, `nesting_depth` is set to 0.
* if there are nested `TABLE`s, `nesting_depth` is set 1 higher than the maximum
  of sub-`TABLE` nesting depths.

If there is a `TABLE` element whose `nesting_depth == NESTING_DEPTH_MAX`, this
element MUST be [outlinked](#outlinking).

When decoding, the `nesting_depth` is tracked as an upper bound:

* for a `TABLE` block, `nesting_depth` is set to `NESTING_DEPTH_MAX`.
* for a `TABLE` embedded in another `TABLE`, `nesting_depth` is set to
  `parent.nesting_depth - 1` (see [Validation](#validation)). If this comes out
  negative, i.e., if `parent.nesting_depth == 0`, the structure is nested too
  deep and MUST be rejected.

#### Decoding and validation

An empty byte sequence is a valid `TABLE` with zero entries. There is no
decoding and validation step in this case.

When non-empty, the data first needs to be decoded into an `entries` array and the heap:

1. Ensure that `2 <= byte_size <= SIZE_MAX`
2. Interpret the first 2 bytes as an entry. Let `heap_start` be the entry's raw
   `value`.
3. Ensure that `2 <= heap_start <= byte_size` and `heap_start % 2 == 0`.
4. Let `entries` be an array of 2-byte entries spanning from 0 to `heap_start`.
   Let `element_count` be a length of this array.

Value of auxilliary variables `struct_id` and `nesting_depth` is determined as
follows:

* When receiving a `TABLE` block, `struct_id` is taken from the block header and
  MUST NOT be in the [reserved range](#table-block-header). `nesting_depth` is
  set to `NESTING_DEPTH_MAX`.
* When the table is embedded, `struct_id` is either set by the schema or not
  present. `nesting_depth` is set to `parent.nesting_depth - 1`. If the parent's
  `nesting_depth` is 0, the structure is nested too deep and MUST be rejected.

On the decoded `TABLE`, the following invariants MUST hold, otherwise the table
is invalid:

* Every entry's `type` MUST be non-reserved.
* All spans must be valid, that is, the following sequence MUST be non-decreasing:
  `{align_up(value[0]), value[1], align_up(value[1]), ..., align_up(value[N]), byte_size}`.
  (Where `align_up(x)` is the value aligned to the entry's type.)
* All `NULL` entries' spans MUST be empty.
* If `nesting_depth` is 0, there MUST NOT be any `TABLE` elements.
* Each element MUST be valid according to its type's rules.

Given these invariants, it is safe to access any entry by taking its span and
operating on those bytes directly.

#### Outlinking

Any element of a `TABLE` can be **outlinked**, that is, replaced by a link to a
stand-alone block. To do so:

1. Upgrade the element to a block by prepending an appropriately constructed
   block header.
2. Publish the block to the block store.
3. Construct a link to the new block, by taking the block's digest and element count,
4. Construct a `LINKS` array with the new link as the only element.
5. In the parent `TABLE`, replace the original element with this new `LINKS`
   array.

The size of a single-link `LINKS` array is 36 bytes, and the size consumed in
the parent `TABLE` is 36 + at most 3 bytes of padding.

Therefore, writers SHOULD NOT outlink arrays whose byte size is 36 or less.

Note in particular: single-element `LINKS` arrays MUST NOT be outlinked, because
the result would be a single-element `LINKS` block, which is illegal.

### Data arrays

A `DATA` array is a sequence of either primitives or composite types. It is
encoded as a flat sequence of bytes.

`DATA`'s auxilliary variable is `stride`, required to compute the element count.
Stride is statically known by the schema. Additionally, it is stored in the
block header, to facilitate link traversal validation: when descending a link,
the reader verifies that the link's element count (as implied by the respective
`limit`s) matches the fetched block's element count.

`stride` MUST be:

* non-zero,
* multiple of `DATA`'s alignment (that is, 1, 2, or 4 bytes),
* at most `SIZE_MAX`.

#### Data block header

The metadata field of the `DATA` block header is structured similarly to an entry:

* the upper 3 bits are reserved and MUST be zero
* the lower 13 bits encode `stride` (this is sufficient because the maximum
  stride is `SIZE_MAX`).

#### Validation

When decoding a `DATA` array, schema-aware reader MUST verify that:

* `stride` is valid per the rules [above](#data-arrays),
* `byte_size` is a multiple of `stride`.

Schema-less reader MUST apply this validation to `DATA` blocks only; for arrays
embedded in a `TABLE`, `stride` is only available through schema, so a
schema-less reader cannot fully validate.

### Link arrays

A `LINKS` array is a sequence of [link](#links) structures. The size of a link
is 36 bytes and its alignment is 4, so individual links are packed with no
padding between them.

Link arrays represent logical arrays of some other type, either `DATA` or
`TABLE`. Linking to a zero-length array is prohibited, because it would be
pointless: the size of a single link is 36 bytes, but the size of an empty array
is 0.

This means that every `LINKS` array MUST have at least one link.

(Writers SHOULD NOT outlink arrays whose byte size is less than 36, but the
codec does not forbid this except when the outlinked block would be invalid.)

#### Link traversal

_Following_ or _fetching_ a link means querying the block store for a digest
indicated by the link, and then processing the received block.

The result of a fetch is always a _block_. The reader MUST consider the block
store untrusted, and perform all the requisite verifications on the fetched
block:

* The received data's size is between 4 and 8192 bytes (inclusive).
* The received data's digest matches the requested link's digest.
* The received data's block header decodes to a valid block type, and the
  declared size matches the received data's size (minus the 4-byte header).
* The received block is of the expected type (either `LINKS` or `leaf_type` if
  known, see below).
* Both the block header and the array are valid per the respective array type's
  rules.
* Link's stated element count (`link[n].limit - link[n-1].limit`, or `limit` if
  the first link) matches the fetched block's element count (calculated per the
  array type's rules).
* If the fetched block is `LINKS`:
  * Its `leaf_type` is [valid](#leaf-type) and matches parent's `leaf_type`
  * Its [`descent_depth`](#descent-depth) is strictly smaller than the parent's
    (see below)


#### Auxilliary variables

There are two auxilliary variables, both related to [link trees](#link-trees).

##### Leaf type

`leaf_type` is an array type of the logical array which this `LINKS` array
represents. It MUST be either `TABLE` or one of the `DATA` subtypes. When
following a link, the fetched block MUST be either `leaf_type`, or a `LINKS`
block with the same `leaf_type`.

For a `LINKS` array embedded in a `TABLE`, `leaf_type` is statically known by
the schema. All `LINKS` blocks linked from this array MUST have the same
`leaf_type`. To simplify validation, `leaf_type` is also repeated in the block
header.

##### Descent depth

`descent_depth` is the upper bound of the number of levels of the link tree
under this node. It works as a countdown: all blocks linked from a node with
`descent_depth == 0` MUST be leaves. A `LINKS` block linked from a node with
`descent_depth == N` MUST store a `descent_depth` strictly less than N.

When a `LINKS` array is embedded in a `TABLE`, its `descent_depth` starts at
`DESCENT_DEPTH_MAX`. Each `LINKS` block fetched from this array indicates its
`descent_depth` in the block header, which MUST be strictly smaller than the
parent's. If it is the same or greater, the block MUST be rejected.

By implication, the largest stored `descent_depth` is `DESCENT_DEPTH_MAX - 1`
(4). Values 5 and higher MUST be rejected. `DESCENT_DEPTH_MAX` is only valid
(and in fact always used) for `LINKS` arrays embedded in a `TABLE`.

#### Links block and block header

The 16-bit metadata field has the following structure (top to bottom bits):

* `leaf_type` (3 bits)
* `descent_depth` (3 bits), max `DESCENT_DEPTH_MAX - 1`
* `reserved` (10 bits), MUST be all zero.

As an additional restriction over a general `LINKS` array, a `LINKS` block MUST
contain **at least 2 links**: when there is just one link, it is a pointless
redirect. The same link could have been placed into the parent instead of a link
to a single-link block.

#### Validation

When decoding a `LINKS` array, the reader MUST verify that:

* Its `byte_size` is a multiple of link size (36 bytes).
* There is at least one link (empty `LINKS` array is invalid).
* If this is a `LINKS` block (i.e., not embedded in a `TABLE`), it MUST contain
  at least 2 links.
* `limit`s of all links MUST be strictly increasing.
* No `limit` is zero.
* If this is a `LINKS` block, its stored `descent_depth` is at most
  `DESCENT_DEPTH_MAX - 1`.
* `descent_depth` is strictly smaller than the parent's, if any (per block fetch
  rules).

## Link trees

A **link tree** is a tree representation of a `TABLE` or `DATA` array,
constructed out of linked blocks. The **type** of a link tree is the type of the
logical array it represents, and all leaves MUST be blocks of this type.

Formally: a link tree of type `leaf_type` is either:

* a single `leaf_type` array of at most `SIZE_MAX` bytes,
* a `LINKS` array with the appropriate `leaf_type` and at most `SIZE_MAX` bytes,
  whose links all point to link trees of `leaf_type`.

However, when using the term "link tree", we typically mean a non-trivial tree
with at least one `LINKS` node.

The root of such non-trivial link tree is a `LINKS` array, whose links each
point to either an inner node (a `LINKS` block), or a leaf block of the
appropriate type. Each inner node alone can be considered a root of a link
(sub-)tree.

### Indexing

Each sub-tree is indexed independently, starting at zero. As an example,
consider a tree with two leaves `A`, `B`, 100 elements each, and one inner node
`I`.

The inner node's `limit`s are:

* `A` -- 100
* `B` -- 200

An element at global index 10 is in leaf `A` at index 10. However, an element at
global index 101 is in leaf `B` at (local) index 1.

If `A` and `B` were instead inner nodes, the lookup for index `i = 150` would:

1. locate the link in `I` containing index `i` (this is the link to `B`, whose
   limit 200 is the smallest greater than 150)
2. calculate link `B`'s `index_offset` as 100 (the `limit` of preceding link `A`)
3. descend into the link to `B`
4. calculate `local_index = i - index_offset = 150 - 100 = 50`
5. recurse at (1) with `i = local_index`

### Depth limit

The constant `DESCENT_DEPTH_MAX = 5` limits the depth of the link tree.

The root's `descent_depth` is at most `DESCENT_DEPTH_MAX`, if it is a link array
embedded in a `TABLE`, or at most `DESCENT_DEPTH_MAX - 1` (maximum allowed value
of `descent_depth` metadata header) if it is a stand-alone `LINKS` block.

After descending into a link, the `descent_depth` MUST decrease until zero,
which gives us a longest path of 6 (`DESCENT_DEPTH_MAX + 1`) inner nodes in case
of an embedded root, or one less in case of a block root.

At 227 links per block and 5 levels of a tree, that is 227^5 leaf links, which
is the smallest depth that exceeds `ELEMENTS_MAX = 2^32` indexable elements.
Therefore, a balanced tree of depth 5 can encode _any_ valid logical array.

### Tree construction

The input to the tree construction algorithm is a logical array of up to
`ELEMENTS_MAX` elements, each element at most `SIZE_MAX` bytes.

If the input array already fits into `SIZE_MAX` bytes, it is the output.

Otherwise, these steps are performed:

1. Split the array into sub-arrays of at most `SIZE_MAX` bytes.
2. Upgrade each sub-array to a block, by prepending the appropriate block
   header, and submit it to the block store.
3. Construct an array of links to the newly created blocks, counting links'
   `limit`s cumulatively, so that the last link's `limit` is equal to element
   count of the input array.
4. Set the new link array's `descent_depth` and `leaf_type` appropriately.
5. If the resulting link array's byte size is larger than `SIZE_MAX`,
   recursively apply the tree-building algorithm to it.
6. A final link array of at most `SIZE_MAX` bytes is the output.

Step (1) of the tree construction algorithm is an _array_ splitting operation,
NOT byte-splitting. Each sub-array by itself MUST be a valid array -- note in
particular when splitting `DATA` arrays, the split needs to be at element
boundary.

Schema may impose additional constraints on the split points.

`TABLE` elements can have different sizes, so there is no concept of "fair"
chunking. The following trivial greedy-packing algorithm SHOULD be used: add
elements to a new `TABLE` one by one, until the table's byte size would exceed
`SIZE_MAX`, then start a new table.

Take note of the fact that "adding an element to a `TABLE`" extends the entry
table, which shifts all element spans, and may require different alignment
padding. The greedy packing algorithm MUST account for this and correctly
recalculate the byte size.

#### Note on chunking `LINKS`

Splitting a sequence of links into block-sized chunks does not by itself change
the `limit`s. In order to turn the chunks into valid `LINKS` blocks, the limits
must be recalculated, so that they count the elements in the current sub-array
only.

Implementing that is straightforward: take the `limit` of the last link in the
previous chunk. This value is `global_offset` for the current block; subtract it
from every `limit` in the chunk.

(Take care to keep a runnning `global_offset`; if you first subtract from all
the limits, and _then_ pick the last limit's value for the next chunk's
`global_offset`, the resulting value will be too low.)

#### Fair chunking

For `DATA` and `LINKS` arrays, whose elements are all the same size, fair
chunking is possible. It has the following properties:

a. number of chunks is minimal, and
b. element count of any two chunks differs by at most 1.

The following pseudo-code implements a fair chunking algorithm, which is
applicable when any element boundary is a valid split point. Writers SHOULD use
this algorithm or a similar one with analogous properties.

In particular, using this algorithm for `LINKS` layers of a link tree guarantees
that:

* the tree will be balanced,
* its depth will fit within `DESCENT_DEPTH_MAX`,
* no illegal `LINKS` block with just one link is produced.

```python
def chunk_even_sized(elements: list[T]) -> list[list[T]]:
    # assuming the list of elements is not empty, determine element size
    element_size = len(elements[0])
    element_count = len(elements)
    elements_per_chunk = math.floor(SIZE_MAX / element_size)
    chunk_count = math.ceil(element_count / elements_per_chunk)

    # there are two chunk sizes, "big" and "small", differing by at most 1:
    n_big = math.ceil(element_count / chunk_count)
    n_small = math.floor(element_count / chunk_count)
    assert n_big in (n_small, n_small + 1)

    # Exactly as many chunks are "big" as there would be leftover elements
    # if we divided element_count by chunk_count.
    # Conceptually: take each leftover element and append it to a chunk,
    # increasing its size by 1 from n_small to n_big.
    # (if n_small == n_big, then big_chunk_count is 0)
    big_chunk_count = element_count % chunk_count

    chunks = []

    # construct the "big" chunks
    while big_chunk_count > 0:
        chunks.append(elements[:n_big])
        elements = elements[n_big:]
        big_chunk_count -= 1

    # construct the "small" chunks
    while elements:
        chunks.append(elements[:n_small])
        elements = elements[n_small:]

    assert len(chunks) == chunk_count
    return chunks
```

## Note on deep nesting

Recursion depth for `TABLE`s nested inside other `TABLE`s is bounded by
`NESTING_DEPTH_MAX`.

Descent depth when traversing a link tree is bounded by `DESCENT_DEPTH_MAX`.

However, there is **no bound** for logical schema depth. Nesting depth limit can
be overcome by placing an outlink to another deeply nested table, and link
trees' elements can be other link trees (or nested tables containing link
trees), for an effectively unlimited total depth.

It is the implementation's responsibility to reject schemas that are too deep
for the intended reader to safely traverse (e.g., recursive schemas); and up to
the reader to not blindly recurse across links into a possibly unbounded
structure.

We note that even constrained readers can traverse an arbitrarily deep structure
safely, provided there is (1) reserved space for one block and (2) enough memory
to store a _traversal path_ into the required depth. This is possible by
following links and evicting blocks from memory as they are read: the reader can
retain just the (digest of the) root block of the entire structure, plus the
traversal path, and always descend back into the same location by following the
path.
