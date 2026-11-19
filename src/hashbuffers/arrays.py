"""Array representation over the block codec.

Link trees and flat DATA/TABLE arrays. Every block is a 4-byte header
(`[t16 entry][t16 field]`) prepended to a headerless `Array` content:

- `entry.value` is the content size (block size minus the 4-byte header)
- `field` is the type-specific value: `stride` (DATA), `struct_id` (TABLE),
  `descent_depth` (LINKS)

Because a block header carries no element count, `element_count` is derived from
the content: `links[-1].limit` for a `LINKS` array, `len(content)` otherwise.
Because a table's nesting depth is not on the wire, `TableArray` depth is the
*height* of the embedded-table nesting when building and a *countdown budget*
when decoding; both satisfy `member.depth < table.depth`.

Outlinking an array replaces the member with a single-link `LINKS` array (a
pointer). That array is a valid link tree: traversal follows the one child.
`linktree_reduce` itself never builds a one-link node; a single leaf is
returned directly.
"""

from __future__ import annotations

import bisect
import itertools
import typing as t
from abc import ABC
from dataclasses import dataclass

import typing_extensions as tx

from . import codec as ec
from .codec import SIZE_MAX, Block, Link
from .util import chunk_even_sized

T = t.TypeVar("T")
ElemType = t.TypeVar("ElemType")


def limits_to_cumulative(links: t.Iterable[Link]) -> list[Link]:
    # Materialize first, so that we don't run the same generator twice.
    digests, limits = zip(*((link.digest, link.limit) for link in links))
    limits = itertools.accumulate(limits)
    return [Link(digest, limit) for digest, limit in zip(digests, limits)]


def limits_to_individual(links: t.Sequence[Link]) -> list[Link]:
    limits = [links[0].limit] + [
        b.limit - a.limit for a, b in itertools.pairwise(links)
    ]
    return [Link(l.digest, limit) for l, limit in zip(links, limits)]


@dataclass
class LinkTree(t.Generic[ElemType]):
    root: ec.Array
    fetch: t.Callable[[bytes], Block]
    elem_type: ec.EntryType

    def __post_init__(self) -> None:
        if (
            not isinstance(self.root, ec.Links)
            and self.root.entry_type() != self.elem_type
        ):
            raise ValueError(
                f"Array type mismatch: expected LINKS or {self.elem_type.name}, "
                f"got {self.root.entry_type().name}"
            )
        if (
            isinstance(self.root, ec.Links)
            and self.root.leaf_type is not None
            and self.root.leaf_type != self.elem_type
        ):
            raise ValueError(
                f"Leaf type mismatch: expected {self.elem_type.name}, "
                f"got {self.root.leaf_type.name}"
            )

    def __len__(self) -> int:
        return self.root.element_count()

    def find_leaf(self, relative_index: int) -> tuple[int, ec.Array[ElemType]]:
        node = self.root
        if not isinstance(node, ec.Links):
            # short circuit
            return relative_index, node

        expected_size = node.element_count()
        max_depth = ec.DESCENT_DEPTH_MAX

        # use a loop instead of recursion
        is_root = True
        while isinstance(node, ec.Links):
            # verify depth against expected from previous round. The root has no
            # parent, so only its descendants are checked.
            if not is_root and node.descent_depth >= max_depth:
                raise ValueError(
                    f"Child LINKS depth {node.descent_depth} is not less than "
                    f"parent depth {max_depth}"
                )
            is_root = False
            max_depth = node.descent_depth
            if node.leaf_type is not None and node.leaf_type != self.elem_type:
                raise ValueError(
                    f"Leaf type mismatch: expected {self.elem_type.name}, "
                    f"got {node.leaf_type.name}"
                )
            # verify actual size against expected from previous round
            actual_size = node.element_count()
            if expected_size != actual_size:
                raise ValueError(
                    f"Expected {expected_size} elements, got {actual_size}"
                )

            # binary-search the index of the link that contains the element
            i = bisect.bisect_right(node, relative_index, key=lambda l: l.limit)
            link = node[i]
            # find the previous link's limit
            prev_limit = node[i - 1].limit if i > 0 else 0
            # calculate expected size for next round
            expected_size = link.limit - prev_limit
            # adjust relative index
            relative_index -= prev_limit
            # descend
            node = self.fetch(link.digest).body

        if node.entry_type() != self.elem_type:
            raise ValueError(
                f"Expected {self.elem_type.name} leaf, got {node.entry_type().name}"
            )

        # now `node` is a leaf block
        if node.element_count() != expected_size:
            raise ValueError(
                f"Expected {expected_size} elements, got {node.element_count()}"
            )
        return relative_index, node

    def collect_leaves(
        self, index: slice = slice(None)
    ) -> t.Iterable[tuple[int, ec.Array]]:
        total_size = len(self)
        range_start, range_stop, _step = index.indices(total_size)
        if _step != 1:
            raise NotImplementedError("Step not supported")

        if range_start >= range_stop:
            return

        if not isinstance(self.root, ec.Links):
            yield 0, self.root
            return

        leaves: list[ec.Array] = []

        def overlaps_query(block_start: int, block_size: int) -> bool:
            block_stop = block_start + block_size
            return block_start < range_stop and range_start < block_stop

        # Stack contains (block, global_start, expected_size, max_depth) in DFS order.
        # Children are pushed in reverse so stack top = first child to visit.
        stack: list[tuple[ec.Array, int, int, int]] = [
            (self.root, 0, total_size, ec.DESCENT_DEPTH_MAX)
        ]
        returned_start = 0

        while stack:
            block, block_start, expected_size, max_depth = stack.pop()
            actual_size = block.element_count()
            if actual_size != expected_size:
                raise ValueError(
                    f"Expected {expected_size} elements, got {actual_size}"
                )

            if not isinstance(block, ec.Links):
                if block.entry_type() != self.elem_type:
                    raise ValueError(
                        f"Expected {self.elem_type.name} leaf, got {block.entry_type().name}"
                    )
                if overlaps_query(block_start, expected_size):
                    yield block_start, block
                continue

            if block is not self.root and block.descent_depth >= max_depth:
                raise ValueError(
                    f"Child LINKS depth {block.descent_depth} is not less than "
                    f"parent depth {max_depth}"
                )
            if block.leaf_type is not None and block.leaf_type != self.elem_type:
                raise ValueError(
                    f"Leaf type mismatch: expected {self.elem_type.name}, "
                    f"got {block.leaf_type.name}"
                )

            prev_limit = 0
            children: list[tuple[ec.Array, int, int, int]] = []
            for link in block.links:
                child_size = link.limit - prev_limit
                child_start = block_start + prev_limit
                prev_limit = link.limit
                if not overlaps_query(child_start, child_size):
                    continue
                child = self.fetch(link.digest).body
                children.append((child, child_start, child_size, block.descent_depth))

            stack.extend(reversed(children))

        return returned_start, leaves


class TreeArray(ABC, t.Sequence[T], t.Generic[T, ElemType]):
    """A link-tree backed array.

    Each kind of array has the following types:
    * `ElemType`: The logical type of the tree elements:
       - for data arrays, fixed-size `bytes` chunks
       - for table arrays, `entry.Slot` objects
    * `T`: The Python type that this tree represents. Converted by the
      `decode_element` callback.
      (e.g., for arrays of primitives, `T` would be `int` or `float` decoded
      from the bytes chunk)
    """

    def __init__(
        self,
        root: ec.Array,
        fetch: t.Callable[[bytes], Block],
        leaf_type: ec.EntryType,
        decode_element: t.Callable[[ElemType], T],
    ) -> None:
        self.tree = LinkTree(root, fetch, leaf_type)
        self.decode_element = decode_element

    def __len__(self) -> int:
        return len(self.tree)

    @t.overload
    def __getitem__(self, index: int) -> T: ...
    @t.overload
    def __getitem__(self, index: slice) -> t.Sequence[T]: ...

    def __getitem__(self, index: int | slice) -> T | t.Sequence[T]:
        if isinstance(index, int):
            # easy case: just find the leaf and return the element
            relative_index, leaf = self.tree.find_leaf(index)
            return self.decode_element(leaf[relative_index])

        leaves = self.tree.collect_leaves(index)
        range_start, range_stop, _step = index.indices(len(self))
        if _step != 1:
            raise NotImplementedError("Step not supported")

        result = []
        for block_start, leaf in leaves:
            for i, entry in enumerate(leaf):
                global_idx = block_start + i
                if not range_start <= global_idx < range_stop:
                    continue
                result.append(self.decode_element(entry))
        return result

    def __iter__(self) -> t.Iterator[T]:
        leaves = self.tree.collect_leaves()
        for _, leaf in leaves:
            for entry in leaf:
                yield self.decode_element(entry)

    def __eq__(self, other: t.Any) -> bool:
        if not isinstance(other, t.Sequence):
            return NotImplemented
        if len(self) != len(other):
            return False
        return all(a == b for a, b in zip(self, other))


# ============================================================
# Encode side: building arrays into blocks
# ============================================================


def build_data_array(elements: list[bytes], stride: int | None = None) -> ec.BlockTree:
    """Build a DATA array, possibly spanning multiple blocks as a link tree.

    All elements must be the same size, which becomes the array's stride.
    """
    if not elements:
        if stride is None:
            raise ValueError("Stride is required for empty arrays")
        return ec.BlockTree(ec.Data.empty(stride))

    if stride is None:
        stride = len(elements[0])

    if not 0 < stride <= SIZE_MAX:
        raise ValueError(f"Stride {stride} is out of bounds (0-{SIZE_MAX})")
    if not all(len(e) == stride for e in elements):
        raise ValueError(f"Elements must all be the same length")

    max_elems_per_block = SIZE_MAX // stride
    if max_elems_per_block == 0:
        raise ValueError(f"Stride {stride} too large for block")

    # Chunk into multiple blocks, using fair chunking for a balanced tree.
    data_chunks: list[ec.Data] = []
    for chunk in chunk_even_sized(elements, max_elems_per_block):
        packed = b"".join(chunk)
        data_chunks.append(ec.Data(stride=stride, data=memoryview(packed)))

    return linktree_reduce(data_chunks)


def build_data_array_from_buffer(buffer: tx.Buffer, stride: int) -> ec.BlockTree:
    """Build a DATA array from a buffer.

    The buffer is expected to be a flat array of elements, each of size
    `stride`. This function will pick a chunk size based on the maximum number
    of elements that fit in a block, construct DATA blocks from the chunks, and
    link them together to form a link tree.
    """
    buffer = memoryview(buffer)
    if not buffer:
        return ec.BlockTree(ec.Data.empty(stride))

    max_elems_per_block = SIZE_MAX // stride
    if max_elems_per_block == 0:
        raise ValueError(f"Stride {stride} too large for block")

    indices = list(range(len(buffer) // stride))
    data_chunks: list[ec.Data] = []
    offset = 0
    for chunk in chunk_even_sized(indices, max_elems_per_block):
        size = len(chunk)
        data_chunks.append(
            ec.Data(stride=stride, data=buffer[offset : offset + size * stride])
        )
        offset += size * stride
    return linktree_reduce(data_chunks)


UTF8_PAYLOAD_MAX = SIZE_MAX - 3


def build_utf8_data_array(input_string: str) -> ec.BlockTree:
    """Build a UTF-8 string DATA array, splitting only at codepoint boundaries.

    Unlike `build_data_array_from_buffer`, the split points are restricted so
    that every leaf is a valid UTF-8 string. Since the input is a `str`, its
    UTF-8 encoding is well-formed by construction.
    """
    data = input_string.encode("utf-8")
    total = len(data)
    if total <= SIZE_MAX:
        return ec.BlockTree(ec.Data(data=memoryview(data), stride=1))

    chunk_count = -(-total // UTF8_PAYLOAD_MAX)  # ceil

    chunks: list[bytes] = []
    prev_cut = 0
    for chunk_no in range(1, chunk_count + 1):
        cut = total * chunk_no // chunk_count
        while cut < total and data[cut] & 0xC0 == 0x80:
            cut += 1
        chunks.append(data[prev_cut:cut])
        prev_cut = cut

    assert len(chunks) > 1
    data_chunks = [ec.Data(stride=1, data=memoryview(chunk)) for chunk in chunks]
    return linktree_reduce(data_chunks)


def build_table_array(elements: t.Iterable[ec.Array]) -> ec.BlockTree:
    """Build a TABLE array of complex elements.

    Uses the "always inline" algorithm: embed each element as a BLOCK entry
    when possible, fall back to LINK for elements too large to ever embed.
    """
    outlinks = ec.BlockStore()
    elements = list(elements)
    if not elements:
        return ec.BlockTree(ec.Table.empty())

    result_bodies: list[ec.Array] = []

    while elements:
        table = ec.fit_table(elements)
        outlinks.update(table.outlinks)
        result_bodies.append(table.root)

    return linktree_reduce(result_bodies).extended_with(outlinks)


def linktree_reduce(leaves: t.Sequence[ec.Array], depth: int = 0) -> ec.BlockTree:
    """Reduces a non-empty list to a single root block.

    Returns a single Block. If the list has just one element, it is returned.
    Otherwise, builds a link tree from the list and returns its root. `leaf_type`
    is the logical type of every leaf of the tree.

    `depth` is the current depth of the link tree. This value is used directly,
    the function does not verify depths of passed-in child blocks.
    """
    if depth >= ec.DESCENT_DEPTH_MAX:
        raise ValueError(f"Depth {depth} exceeds maximum {ec.DESCENT_DEPTH_MAX - 1}")

    if not leaves:
        raise ValueError("Cannot build links tree from empty list")

    if len(leaves) == 1:
        return ec.BlockTree(leaves[0])

    leaf_type = ec.leaf_type_of(leaves[0])

    # How many links fit in one LINKS block?
    # LINKS content: 36 * n links; block header is 4 bytes.
    max_links_per_block = SIZE_MAX // Link.SIZE

    outlinks = [ec.OutlinkedBlock.outlink(entry) for entry in leaves]
    store = ec.BlockStore(outlinks)
    inner_blocks: list[ec.Array] = []

    for chunk in chunk_even_sized(outlinks, max_links_per_block):
        links = limits_to_cumulative(ol.link for ol in chunk)
        inner_blocks.append(
            ec.Links(descent_depth=depth, leaf_type=leaf_type, links=links)
        )

    if len(inner_blocks) == 1:
        return ec.BlockTree(inner_blocks[0], store)

    return linktree_reduce(inner_blocks, depth + 1).extended_with(store)
