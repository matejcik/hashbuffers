"""Tests for outlink validation: stride, element count, outlinkability."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.arrays import linktree_reduce
from hashbuffers.schema import U8, Field, HashBuffer

from .conftest import ArrayStruct, decode


class SmallField(HashBuffer):
    x: int | None = Field(0, U8, required=False)


def test_outlinked_data_stride_must_match_schema():
    """An outlinked DATA array MUST have the stride the schema prescribes.

    wire-format-schema.md, struct validation step 4: the member's array MUST be
    DATA of the appropriate alignment, stride, and element count. Unlike an
    embedded span, an outlinked DATA block carries its stride in the block
    header, so the reader can and MUST check it.
    """
    wrong = ec.Data(
        align=4,
        stride=8,
        data=memoryview(b"\x01\x00\x00\x00\x02\x00\x00\x00"),
    )
    outlink = ec.OutlinkedBlock.outlink(wrong)
    links = ec.Links(
        descent_depth=ec.DESCENT_DEPTH_MAX,
        leaf_type=ec.EntryType.DATA4,
        links=[outlink.link],
    )
    table = ec.Table(depth=0, slots=[ec.Slot.new(links)])
    decoded = decode(ArrayStruct, table, ec.BlockStore([outlink]))
    # Following links is not part of validation, so the stride is only checked
    # once the field is actually read.
    with pytest.raises(ValueError, match="Expected stride 4, got 8"):
        _ = decoded.values


def test_outlinked_data_stride_matching_schema_is_accepted():
    """The positive case for the check above: stride 4 for `Array(U32)`."""
    right = ec.Data(
        align=4,
        stride=4,
        data=memoryview(b"\x01\x00\x00\x00\x02\x00\x00\x00"),
    )
    outlink = ec.OutlinkedBlock.outlink(right)
    links = ec.Links(
        descent_depth=ec.DESCENT_DEPTH_MAX,
        leaf_type=ec.EntryType.DATA4,
        links=[outlink.link],
    )
    table = ec.Table(depth=0, slots=[ec.Slot.new(links)])
    decoded = decode(ArrayStruct, table, ec.BlockStore([outlink]))
    assert decoded.values is not None
    assert list(decoded.values) == [1, 2]


def _multi_block_data_tree(stride: int) -> ec.BlockTree:
    """A two-block DATA link tree whose DATA blocks declare `stride`."""
    per_block = ec.SIZE_MAX // stride
    leaves = [
        ec.Data(align=4, stride=stride, data=memoryview(b"\x00" * (n * stride)))
        for n in (per_block, 1)
    ]
    return linktree_reduce(leaves)


class TestMultiBlockDataStride:
    """Every DATA block of a link tree MUST have the schema's stride.

    This is the multi-block case: `TreeArray` fetches the leaves lazily while
    elements are read, so the check cannot live in the field type's `decode`.
    """

    def test_correct_stride_is_accepted(self):
        tree = _multi_block_data_tree(4)
        table = ec.Table(depth=0, slots=[ec.Slot.new(tree.root)])
        decoded = decode(ArrayStruct, ec.BlockTree(table, tree.outlinks))
        assert decoded.values is not None
        assert len(decoded.values) == ec.SIZE_MAX // 4 + 1

    def test_wrong_stride_is_rejected(self):
        tree = _multi_block_data_tree(8)
        table = ec.Table(depth=0, slots=[ec.Slot.new(tree.root)])
        decoded = decode(ArrayStruct, ec.BlockTree(table, tree.outlinks))
        assert decoded.values is not None
        with pytest.raises(ValueError, match="Expected 4 bytes, got 8 bytes"):
            list(decoded.values)


def test_outlinked_non_outlinkable_member_is_rejected():
    """wire-format-schema.md § Structs / Validation step 3.

    An outlinked member MUST be outlinkable, that is, its data *can* be larger
    than 36 bytes. A `u8` cannot be, so a one-link `LINKS` entry standing in
    for it MUST be rejected by the reader.
    """
    data = ec.Data(align=1, stride=1, data=memoryview(b"\x2a"))
    outlink = ec.OutlinkedBlock.outlink(data)
    links = ec.Links(
        descent_depth=ec.DESCENT_DEPTH_MAX,
        leaf_type=ec.EntryType.DATA1,
        links=[outlink.link],
    )
    table = ec.Table(depth=0, slots=[ec.Slot.new(links)])
    with pytest.raises(ValueError, match="outlinkable"):
        decode(SmallField, table, ec.BlockStore([outlink]))
