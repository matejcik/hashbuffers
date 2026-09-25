"""Tests for decode error paths and edge cases."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.arrays import linktree_reduce
from hashbuffers.schema import U8, Bytes, Field, HashBuffer, String

from .conftest import (
    ArrayStruct,
    Outer,
    RequiredStruct,
    SimpleStruct,
    decode,
)


class TestDecodeErrors:
    def test_wrong_block_type(self):
        """Feed a DATA block where a TABLE is expected."""
        data = ec.Data(data=memoryview(b"not a table"), stride=1, align=1)
        with pytest.raises(ValueError, match="Expected .* block, got"):
            decode(SimpleStruct, data)

    def test_truncated_block(self):
        """Truncated block data should fail."""
        obj = SimpleStruct(x=42, y=1)
        root, store = obj.encode()
        with pytest.raises((ValueError, IOError, EOFError)):
            SimpleStruct.decode(root[:4], store)

    def test_link_with_missing_store_block(self):
        """An outlinked bytes field is fetched when the field is read."""
        fake_link = ec.Link(b"\xaa" * 32, 1)
        links = ec.Links(links=[fake_link], descent_depth=0)
        table = ec.fit_struct([links])
        decoded = decode(Outer, table)
        with pytest.raises(KeyError):
            _ = decoded.name

    def test_linked_struct_with_missing_block_is_lazy(self):
        """A missing block for an outlinked struct is fetched on access."""
        fake_link = ec.Link(b"\xaa" * 32, 1)
        links = ec.Links(links=[fake_link], descent_depth=0)
        table = ec.fit_struct([None, links])
        decoded = decode(Outer, table)
        with pytest.raises(KeyError):
            _ = decoded.inner

    def test_inline_field_rejects_outlink(self):
        class InlineName(HashBuffer):
            name: bytes | None = Field(0, Bytes, required=False, inline=True)

        fake_link = ec.Link(b"\xaa" * 32, 1)
        links = ec.Links(links=[fake_link], descent_depth=0)
        table = ec.fit_struct([links])
        with pytest.raises(ValueError, match="cannot be linked"):
            decode(InlineName, table)

    def test_inline_fields_roundtrip(self):
        class InlineBlob(HashBuffer):
            data: bytes | None = Field(0, Bytes, required=False, inline=True)
            text: str | None = Field(1, String, required=False, inline=True)

        class InlineInner(HashBuffer):
            value: int | None = Field(0, U8, required=False)

        class InlineOuter(HashBuffer):
            inner: InlineInner | None = Field(
                0, InlineInner, required=False, inline=True
            )

        blob = InlineBlob.decode(*InlineBlob(data=b"xyz", text="hi").encode())
        assert blob.data == b"xyz"
        assert blob.text == "hi"
        outer = InlineOuter.decode(*InlineOuter(inner=InlineInner(value=3)).encode())
        assert outer.inner is not None
        assert outer.inner.value == 3

    def test_wrong_data_alignment_rejected(self):
        """A DATA1 array where `Array(U32)` (DATA4) is expected should fail."""
        data = ec.Data(data=memoryview(b"wrong"), stride=1, align=1)
        table_tree = ec.fit_struct([data])
        with pytest.raises(ValueError, match="Array type mismatch"):
            decode(ArrayStruct, table_tree)

    def test_table_where_data_expected(self):
        """A TABLE where a DATA array is expected should fail."""
        inner = ec.Table.empty()
        table_tree = ec.fit_struct([inner])
        with pytest.raises(ValueError, match="Array type mismatch"):
            decode(ArrayStruct, table_tree)

    def test_outlinked_data_stride_must_match_schema(self):
        """An outlinked DATA array MUST have the stride the schema prescribes.

        wire-format-schema.md, struct validation step 4: the member's array MUST
        be DATA of the appropriate alignment, stride, and element count. Unlike an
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
        # Following links is not part of validation, so the stride is only
        # checked once the field is actually read.
        with pytest.raises(ValueError, match="Expected stride 4, got 8"):
            _ = decoded.values

    def test_outlinked_data_stride_matching_schema_is_accepted(self):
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

    def test_required_field_null_in_table(self):
        """Required field explicitly NULL should raise."""
        value = ec.Data(data=memoryview(b"\x00" * 4), stride=4, align=1)
        table = ec.fit_struct([None, value])
        with pytest.raises(ValueError, match="Required field"):
            decode(RequiredStruct, table)

    def test_required_field_missing_from_short_table(self):
        """Required field missing from a short TABLE should raise."""
        table = ec.Table.empty()
        with pytest.raises(ValueError, match="Required field"):
            decode(RequiredStruct, table)


class TestDecodeForwardCompat:
    def test_extra_fields_ignored(self):
        """TABLE with more entries than schema expects should still decode."""
        data_x = ec.Data(data=memoryview(b"\x42\x00\x00\x00"), stride=4, align=1)
        data_y = ec.Data(data=memoryview(b"\x07\x00"), stride=2, align=1)
        table = ec.fit_struct([data_x, data_y, None, None, None])
        decoded = decode(SimpleStruct, table)
        assert decoded.x == 0x42
        assert decoded.y == 7

    def test_shorter_table_than_schema(self):
        """TABLE shorter than schema: missing fields become None."""
        data_x = ec.Data(data=memoryview(b"\x42\x00\x00\x00"), stride=4, align=1)
        table = ec.fit_struct([data_x])
        decoded = decode(SimpleStruct, table)
        assert decoded.x == 0x42
        assert decoded.y is None
