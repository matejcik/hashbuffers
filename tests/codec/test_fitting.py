"""Tests for `fit_struct` and `fit_table`.

The fitting algorithms from wire-format-schema.md § Fitting: mandatory outlinks
first (nesting depth and oversized members), then outlink the largest member until
the `TABLE` fits in one block.
"""

import pytest

from hashbuffers import codec as ec
from hashbuffers.data_model.primitive import U8


def data(size: int, fill: int = 0) -> ec.Data:
    return ec.Data(stride=1, data=memoryview(bytes([fill]) * size))


def slot_types(array: ec.Array) -> list[ec.EntryType]:
    assert isinstance(array, ec.Table)
    return [slot.entry.type for slot in array.slots]


def table_of(array: ec.Array) -> ec.Table:
    assert isinstance(array, ec.Table)
    return array


def deep_table(levels: int) -> ec.Table:
    """A chain of `levels` nested TABLEs; the result's depth is `levels`."""
    table = ec.Table.empty()
    for _ in range(levels):
        table = table_of(ec.fit_struct([table]).root)
    return table


class TestFitStruct:
    def test_empty(self):
        tree = ec.fit_struct([])
        root = table_of(tree.root)
        assert root.slots == []
        assert root.depth == 0
        assert tree.outlinks.blocks == {}

    def test_small_members_stay_embedded(self):
        tree = ec.fit_struct([data(10), None, data(20)])
        assert slot_types(tree.root) == [
            ec.EntryType.DATA,
            ec.EntryType.NULL,
            ec.EntryType.DATA,
        ]
        assert tree.outlinks.blocks == {}

    def test_oversized_member_is_outlinked(self):
        """A member that cannot fit even alone is outlinked (mandatory step)."""
        tree = ec.fit_struct([data(ec.SIZE_MAX)])
        assert slot_types(tree.root) == [ec.EntryType.LINKS]
        assert len(tree.outlinks.blocks) == 1
        block = ec.Block.decode(next(iter(tree.outlinks.blocks.values())).block_bytes)
        assert isinstance(block, ec.DataBlock)
        assert block.header.data_size == ec.SIZE_MAX

    def test_outlinks_the_largest_member_first(self):
        """Members that fit alone but not together are outlinked largest-first."""
        tree = ec.fit_struct([data(100), data(4000), data(5000)])
        assert slot_types(tree.root) == [
            ec.EntryType.DATA,
            ec.EntryType.DATA,
            ec.EntryType.LINKS,
        ]
        assert table_of(tree.root).byte_size() <= ec.SIZE_MAX

    def test_outlinks_until_the_table_fits(self):
        """The outlink loop runs repeatedly until the TABLE fits."""
        tree = ec.fit_struct([data(4000, fill=i) for i in range(10)])
        root = table_of(tree.root)
        assert root.byte_size() <= ec.SIZE_MAX
        embedded = [t for t in slot_types(root) if t == ec.EntryType.DATA]
        outlinked = [t for t in slot_types(root) if t == ec.EntryType.LINKS]
        # as many members as fit stay embedded; the rest are outlinked
        assert len(embedded) + len(outlinked) == 10
        assert embedded and outlinked
        assert len(tree.outlinks.blocks) == len(outlinked)

    def test_too_many_small_members_cannot_fit(self):
        """With no outlinkable member left, fitting MUST fail rather than split."""
        with pytest.raises(ValueError, match="Cannot fit table entries"):
            ec.fit_struct([data(2) for _ in range(4100)])

    def test_table_at_nesting_depth_max_is_outlinked(self):
        """wire-format-codec.md § Nesting depth: a TABLE whose depth is
        NESTING_DEPTH_MAX MUST be outlinked.

        wire-format-schema.md § Construction and fitting: this applies even when
        the TABLE is 36 bytes or less, which a chain of minimal tables is."""
        inner = deep_table(ec.NESTING_DEPTH_MAX)
        assert inner.depth == ec.NESTING_DEPTH_MAX
        assert inner.byte_size() <= ec.Link.SIZE
        tree = ec.fit_struct([inner])
        assert slot_types(tree.root) == [ec.EntryType.LINKS]
        assert len(tree.outlinks.blocks) == 1

    def test_links_at_descent_depth_max_cannot_be_outlinked(self):
        """A LINKS array already at DESCENT_DEPTH_MAX cannot be outlinked."""
        links = ec.Links(
            descent_depth=ec.DESCENT_DEPTH_MAX,
            leaf_type=ec.EntryType.DATA,
            links=[
                ec.Link(bytes([i]) * 32, i + 1)
                for i in range(ec.SIZE_MAX // ec.Link.SIZE)
            ],
        )
        with pytest.raises(ValueError, match="cannot be outlinked"):
            ec.fit_struct([links, data(ec.SIZE_MAX)])

    def test_depth_is_recomputed_from_members(self):
        """depth is the height of the embedded-TABLE nesting, not the countdown."""
        leaf = ec.Table.empty()
        # a TABLE with no sub-TABLEs has depth 0
        assert table_of(ec.fit_struct([data(1)]).root).depth == 0
        # a TABLE containing a depth-0 TABLE has depth 1
        assert table_of(ec.fit_struct([leaf]).root).depth == 1
        # ... and so on, one level per nesting
        nested = table_of(ec.fit_struct([leaf]).root)
        assert table_of(ec.fit_struct([nested]).root).depth == 2


class TestFitTable:
    def test_empty(self):
        tree = ec.fit_table([])
        root = table_of(tree.root)
        assert root.slots == []

    def test_all_elements_fit(self):
        elems: list[ec.Array] = [data(10), data(20)]
        tree = ec.fit_table(elems)
        assert slot_types(tree.root) == [ec.EntryType.DATA, ec.EntryType.DATA]
        assert elems == []

    def test_greedy_packing_leaves_remainder(self):
        """The greedy algorithm fills one TABLE and leaves the rest for the next."""
        elems: list[ec.Array] = [data(1) for _ in range(4000)]
        tree = ec.fit_table(elems)
        root = table_of(tree.root)
        # each element costs its 1-byte span plus a 2-byte entry
        assert len(root.slots) == ec.SIZE_MAX // 3
        assert root.byte_size() <= ec.SIZE_MAX
        # unconsumed elements stay for the caller to pack into the next TABLE
        assert len(elems) == 4000 - len(root.slots)

    def test_oversized_element_is_outlinked(self):
        """An element too big for a TABLE at all is outlinked instead."""
        elems: list[ec.Array] = [data(ec.SIZE_MAX)]
        tree = ec.fit_table(elems)
        assert slot_types(tree.root) == [ec.EntryType.LINKS]
        assert len(tree.outlinks.blocks) == 1
        assert elems == []

    def test_table_at_nesting_depth_max_is_outlinked(self):
        inner = deep_table(ec.NESTING_DEPTH_MAX)
        elems: list[ec.Array] = [inner]
        tree = ec.fit_table(elems)
        assert slot_types(tree.root) == [ec.EntryType.LINKS]
        assert len(tree.outlinks.blocks) == 1


class TestOutlinkedBlock:
    def test_outlink_from_array(self):
        outlink = ec.OutlinkedBlock.outlink(data(10))
        assert outlink.link.limit == 10
        assert ec.block_digest(outlink.block_bytes) == outlink.link.digest

    def test_outlink_from_block(self):
        """An already-built Block is published as-is."""
        block = ec.Block.from_array(data(10))
        outlink = ec.OutlinkedBlock.outlink(block)
        assert outlink.block_bytes == block.encode()


class TestDepthComputation:
    def test_all_data_struct_depth_is_zero(self):
        tree = ec.fit_struct([U8.encode(1).root])
        assert isinstance(tree.root, ec.Table)
        assert tree.root.depth == 0

    def test_nested_table_depth(self):
        inner = ec.Table(depth=0, slots=[ec.Slot.new(U8.encode(1).root)])
        tree = ec.fit_struct([inner, U8.encode(2).root])
        assert isinstance(tree.root, ec.Table)
        assert tree.root.depth == 1


class TestFitTableSize:
    def test_fit_table_accounts_for_vtable(self):
        elems: list[ec.Array] = [data(1) for _ in range(4000)]
        tree = ec.fit_table(elems)
        assert tree.root.byte_size() <= ec.SIZE_MAX
        # the rest of the elements are left for the next table
        assert elems
