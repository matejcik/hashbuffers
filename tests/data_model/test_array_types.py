"""Tests for data_model.array field types."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.data_model.array import (
    BytestringType,
    DataArrayType,
    TableArrayType,
    Utf8Type,
)
from hashbuffers.data_model.primitive import U32, U64
from hashbuffers.data_model.struct import StructField, StructType


class TestBytestringType:
    def test_encode_decode_roundtrip(self):
        bt = BytestringType()
        tree = bt.encode(b"hello")
        assert isinstance(tree.root, ec.Data)
        assert bt.decode(tree.root, tree.outlinks.fetch) == b"hello"

    def test_encode_empty(self):
        bt = BytestringType()
        tree = bt.encode(b"")
        assert bt.decode(tree.root, tree.outlinks.fetch) == b""

    def test_decode_link(self):
        """A one-link outlink to a DATA block is fetched and decoded."""
        from hashbuffers.arrays import build_data_array_from_buffer

        bt = BytestringType()
        array = build_data_array_from_buffer(b"linked data", stride=1).root
        outlink = ec.OutlinkedBlock.outlink(array)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        store = ec.BlockStore([outlink])
        assert bt.decode(links, store.fetch) == b"linked data"

    def test_oversized_bytestring_is_split_across_blocks(self):
        """A byte string bigger than one block is a DATA link tree.

        A single Data of this size cannot be a table slot: Entry.value is 13
        bits, and a block's content cannot exceed SIZE_MAX, so the struct
        fitter cannot outlink it whole.
        """
        bt = BytestringType()
        payload = b"x" * (ec.SIZE_MAX + 100)
        tree = bt.encode(payload)

        assert tree.root.byte_size() <= ec.SIZE_MAX
        for outlink in tree.outlinks.blocks.values():
            block = ec.Block.decode(outlink.block_bytes)
            assert block.header.data_size <= ec.SIZE_MAX

        assert bt.decode(tree.root, tree.outlinks.fetch) == payload


class TestUtf8Type:
    def test_encode_decode_roundtrip(self):
        ut = Utf8Type()
        tree = ut.encode("hello \u2603")
        assert ut.decode(tree.root, tree.outlinks.fetch) == "hello \u2603"

    def test_long_string_roundtrip(self):
        ut = Utf8Type()
        value = "a" * 4098 + "€" + "b" * 4098
        tree = ut.encode(value)

        # the value is chosen so that the leaf split lands inside the euro sign
        assert isinstance(tree.root, ec.Links)
        assert ut.decode(tree.root, tree.outlinks.fetch) == value

    def test_invalid_utf8_decode_rejected(self):
        ut = Utf8Type()
        bt = BytestringType()
        tree = bt.encode(b"\xff")
        with pytest.raises(UnicodeDecodeError):
            ut.decode(tree.root, tree.outlinks.fetch)

    def test_codepoint_split_across_leaves_rejected(self):
        ut = Utf8Type()
        bt = BytestringType()
        data = b"a" * 4098 + "€".encode() + b"b" * 4098
        tree = bt.encode(data)
        with pytest.raises(UnicodeDecodeError):
            ut.decode(tree.root, tree.outlinks.fetch)

    def test_is_outlinkable(self):
        assert Utf8Type().is_outlinkable()


class TestDataArrayType:
    def test_embedded_span_gets_stride_from_schema(self):
        """An embedded DATA span has no stride on the wire; configure sets it."""
        dat = DataArrayType(U32.as_fixed())
        span = ec.Data(stride=1, data=memoryview(b"\x01\x00\x00\x00\x02\x00\x00\x00"))
        dat.configure(span)
        assert span.stride == 4
        assert list(dat.decode(span, ec.BlockStore().fetch)) == [1, 2]

    def test_embedded_span_not_multiple_of_stride_rejected(self):
        """wire-format-codec.md § Data arrays: a schema-aware reader MUST check
        that the byte size is a multiple of the stride."""
        dat = DataArrayType(U32.as_fixed())
        span = ec.Data(stride=1, data=memoryview(b"\x00" * 7))
        dat.configure(span)
        with pytest.raises(ValueError, match="not a multiple of stride"):
            dat.decode(span, ec.BlockStore().fetch)

    def test_block_stride_mismatch_rejected(self):
        """A DATA block carries its own stride, which must match the schema."""
        dat = DataArrayType(U32.as_fixed())
        block_data = ec.Data(stride=8, data=memoryview(b"\x00" * 8))
        with pytest.raises(ValueError, match="Expected stride 4, got 8"):
            dat.decode(block_data, ec.BlockStore().fetch)


class TestTableArrayType:
    def _struct_type(self) -> StructType:
        return StructType([StructField(0, "x", U32)])

    def test_empty(self):
        bat = TableArrayType(self._struct_type())
        tree = bat.encode([])
        assert list(bat.decode(tree.root, tree.outlinks.fetch)) == []

    def test_struct_encode_decode_roundtrip(self):
        bat = TableArrayType(self._struct_type())
        tree = bat.encode([{"x": 1}, {"x": 2}])
        result = bat.decode(tree.root, tree.outlinks.fetch)
        assert len(result) == 2
        assert result[0]["x"] == 1
        assert result[1]["x"] == 2

    def test_table_array_follows_struct_pointer(self):
        """An outlinked struct element is fetched when the array element is read."""
        struct_type = self._struct_type()
        element = struct_type.encode({"x": 7})
        assert isinstance(element.root, ec.Table)
        outlink = ec.OutlinkedBlock.outlink(element.root)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        tree = ec.fit_table([links])
        tree.outlinks.add(outlink)
        bat = TableArrayType(struct_type)
        result = bat.decode(tree.root, tree.outlinks.fetch)
        assert result[0]["x"] == 7

    def test_embedded_data_elements_are_configured(self):
        """Embedded DATA elements of a TABLE array get their stride from the
        schema. u64 lists have stride 8, which no entry type implies."""
        bat = TableArrayType(DataArrayType(U64.as_fixed()))
        value = [[1, 2], [3]]
        tree = bat.encode(value)
        assert isinstance(tree.root, ec.Table)
        decoded = bat.decode(tree.root, tree.outlinks.fetch)
        assert [list(inner) for inner in decoded] == value

    def test_outlinked_data_element_keeps_block_stride(self):
        """An outlinked DATA element is checked against its header stride, not
        overwritten by the schema's."""
        wrong = ec.Data(stride=4, data=memoryview(b"\x00" * 8))
        outlink = ec.OutlinkedBlock.outlink(wrong)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        tree = ec.fit_table([links])
        tree.outlinks.add(outlink)
        bat = TableArrayType(DataArrayType(U64.as_fixed()))
        result = bat.decode(tree.root, tree.outlinks.fetch)
        with pytest.raises(ValueError, match="Expected stride 8, got 4"):
            result[0]
