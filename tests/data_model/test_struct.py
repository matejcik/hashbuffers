"""Tests for data_model.struct — StructType and LazyStructMapping directly."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.data_model.primitive import U8, U16, U32
from hashbuffers.data_model.struct import (
    LazyLink,
    LazyStructMapping,
    StructField,
    StructType,
)


# helper to collect args to a tuple to pass them to StructType
def make_struct_type(*fields):
    return StructType(fields)


class TestStructTypeInit:
    def test_empty_struct(self):
        st = StructType([])
        assert len(st.fields) == 0
        st.encode({})

    def test_duplicate_indices_rejected(self):
        with pytest.raises(ValueError, match="Duplicate"):
            StructType(
                [
                    StructField(0, "a", U8),
                    StructField(0, "b", U16),
                ]
            )

    def test_duplicate_names_rejected(self):
        with pytest.raises(ValueError, match="Duplicate"):
            StructType(
                [
                    StructField(0, "a", U8),
                    StructField(1, "a", U16),
                ]
            )

    def test_valid_struct(self):
        st = StructType(
            [
                StructField(0, "x", U32),
                StructField(1, "y", U16),
            ]
        )
        assert len(st.fields) == 2


class TestStructTypeEncode:
    def test_unknown_field_rejected(self):
        st = make_struct_type(StructField(0, "x", U32))
        with pytest.raises(ValueError, match="Unknown field name"):
            st.encode({"x": 1, "bogus": 2})

    def test_missing_required_rejected(self):
        st = make_struct_type(StructField(0, "x", U32, required=True))
        with pytest.raises(ValueError, match="Required field"):
            st.encode({})

    def test_optional_none_ok(self):
        st = make_struct_type(StructField(0, "x", U32))
        entry = st.encode({})
        assert entry is not None

    def test_roundtrip(self):
        st = make_struct_type(
            StructField(0, "x", U32),
            StructField(1, "y", U16),
        )
        entry = st.encode({"x": 42, "y": 7})
        result = st.decode(entry.root, entry.outlinks.fetch)
        assert result["x"] == 42
        assert result["y"] == 7


class TestStructTypeDecode:
    # def test_decode_returns_none_for_null(self):
    #     # Build a table with a NULL at index 0
    #     st = make_struct_type(StructField(0, "x", U32))
    #     outer = make_struct_type(StructField(0, "inner", st))
    #     entry = outer.encode({})
    #     # The outer table has no entries (empty struct), so __getitem__
    #     # returns NULL_ENTRY for the missing index (forward compat)
    #     assert isinstance(entry.root, ec.Table)
    #     assert entry.root[0].is_null()

    def test_decode_embedded_struct(self):
        """StructType.decode should decode a struct embedded as a BLOCK entry."""
        inner_st = make_struct_type(StructField(0, "x", U32))
        outer_st = make_struct_type(StructField(0, "inner", inner_st))
        entry = outer_st.encode({"inner": {"x": 42}})
        assert isinstance(entry.root, ec.Table)
        inner_decoded = entry.root[0].decode()
        assert inner_decoded is not None
        result = inner_st.decode(inner_decoded, entry.outlinks.fetch)
        assert result is not None
        assert result["x"] == 42

    def test_decode_rejects_links(self):
        """A LINKS array is not a struct, even when it is a single pointer."""
        inner_st = make_struct_type(StructField(0, "x", U32))
        inner_entry = inner_st.encode({"x": 99})
        assert isinstance(inner_entry.root, ec.Table)
        outlink = ec.OutlinkedBlock.outlink(inner_entry.root)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        with pytest.raises(ValueError, match="Expected TABLE"):
            inner_st.decode(links, inner_entry.outlinks.fetch)

    def test_linked_struct_field_is_lazy(self):
        """A parent struct follows a one-link pointer only when the field is read."""
        inner_st = make_struct_type(StructField(0, "x", U32))
        outer_st = make_struct_type(StructField(0, "inner", inner_st))
        inner_entry = inner_st.encode({"x": 99})
        assert isinstance(inner_entry.root, ec.Table)
        outlink = ec.OutlinkedBlock.outlink(inner_entry.root)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        parent = ec.fit_struct([links])
        parent.outlinks.add(outlink)

        fetches = 0
        real_fetch = parent.outlinks.fetch

        def counted(digest: bytes) -> ec.Block:
            nonlocal fetches
            fetches += 1
            return real_fetch(digest)

        assert isinstance(parent.root, ec.Table)
        decoded = outer_st.decode(parent.root, counted)
        assert fetches == 0
        assert isinstance(decoded, LazyStructMapping)
        assert isinstance(decoded._values["inner"], LazyLink)
        assert decoded._values["inner"].get()["x"] == 99
        assert fetches == 1
        assert decoded["inner"]["x"] == 99
        assert fetches == 1

    def test_multi_link_struct_field_rejected(self):
        inner_st = make_struct_type(StructField(0, "x", U32))
        outer_st = make_struct_type(StructField(0, "inner", inner_st))
        links = ec.Links(
            descent_depth=0,
            links=[ec.Link(b"\x11" * 32, 1), ec.Link(b"\x22" * 32, 2)],
        )
        parent = ec.fit_struct([links])
        assert isinstance(parent.root, ec.Table)
        with pytest.raises(ValueError, match="Expected TABLE"):
            outer_st.decode(parent.root, parent.outlinks.fetch)

    def test_embedded_struct_ignores_missing_struct_id(self):
        """An embedded TABLE has no header, so struct_id stays unspecified."""
        inner_st = StructType([StructField(0, "x", U32)], struct_id=0x10)
        outer_st = StructType([StructField(0, "inner", inner_st)], struct_id=0x20)
        entry = outer_st.encode({"inner": {"x": 1}})
        decoded = outer_st.decode(entry.root, entry.outlinks.fetch)
        assert decoded["inner"]["x"] == 1

    def test_linked_struct_target_must_be_table(self):
        inner_st = make_struct_type(StructField(0, "x", U32))
        outer_st = make_struct_type(StructField(0, "inner", inner_st))
        data = ec.Data(data=memoryview(b"nope"), align=1, stride=1)
        outlink = ec.OutlinkedBlock.outlink(data)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        parent = ec.fit_struct([links])
        parent.outlinks.add(outlink)
        assert isinstance(parent.root, ec.Table)
        decoded = outer_st.decode(parent.root, parent.outlinks.fetch)
        with pytest.raises(ValueError, match="Expected TABLE"):
            decoded["inner"]

    def test_struct_field_rejects_data(self):
        inner_st = make_struct_type(StructField(0, "x", U32))
        outer_st = make_struct_type(StructField(0, "inner", inner_st))
        data = ec.Data(data=memoryview(b"nope"), align=1, stride=1)
        parent = ec.fit_struct([data])
        assert isinstance(parent.root, ec.Table)
        with pytest.raises(ValueError, match="Expected TABLE"):
            outer_st.decode(parent.root, parent.outlinks.fetch)

    def test_adapter_preserves_lazy_struct_link(self):
        from hashbuffers.data_model.adapter import AdapterCodec, AdapterFieldType

        inner_st = make_struct_type(StructField(0, "x", U32))
        adapted = AdapterFieldType(
            inner_st,
            AdapterCodec(encode=lambda value: value, decode=lambda value: value),
        )
        outer_st = StructType([StructField(0, "inner", adapted)])
        inner_entry = inner_st.encode({"x": 5})
        assert isinstance(inner_entry.root, ec.Table)
        outlink = ec.OutlinkedBlock.outlink(inner_entry.root)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        parent = ec.fit_struct([links])
        parent.outlinks.add(outlink)
        fetches = 0
        real_fetch = parent.outlinks.fetch

        def counted(digest: bytes) -> ec.Block:
            nonlocal fetches
            fetches += 1
            return real_fetch(digest)

        assert isinstance(parent.root, ec.Table)
        decoded = outer_st.decode(parent.root, counted)
        assert fetches == 0
        assert decoded["inner"]["x"] == 5
        assert fetches == 1

    def test_outlinked_bytes_field_is_lazy(self):
        """A one-link bytes field is fetched when the field is read."""
        from hashbuffers.data_model.array import BytestringType

        st = make_struct_type(StructField(0, "blob", BytestringType()))
        data = ec.Data(data=memoryview(b"xyz"), align=1, stride=1)
        outlink = ec.OutlinkedBlock.outlink(data)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        parent = ec.fit_struct([links])
        parent.outlinks.add(outlink)
        fetches = 0
        real_fetch = parent.outlinks.fetch

        def counted(digest: bytes) -> ec.Block:
            nonlocal fetches
            fetches += 1
            return real_fetch(digest)

        assert isinstance(parent.root, ec.Table)
        decoded = st.decode(parent.root, counted)
        assert fetches == 0
        assert decoded["blob"] == b"xyz"
        assert fetches == 1

    def test_inline_field_rejects_outlink(self):
        from hashbuffers.data_model.array import BytestringType

        st = make_struct_type(StructField(0, "blob", BytestringType(), inline=True))
        data = ec.Data(data=memoryview(b"xyz"), align=1, stride=1)
        outlink = ec.OutlinkedBlock.outlink(data)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        parent = ec.fit_struct([links])
        parent.outlinks.add(outlink)
        assert isinstance(parent.root, ec.Table)
        with pytest.raises(ValueError, match="cannot be linked"):
            st.decode(parent.root, parent.outlinks.fetch)

    def test_inline_rejects_link_tree(self):
        from hashbuffers.data_model.array import DataArrayType

        array_type = DataArrayType(U8.as_fixed())
        left = ec.Data(data=memoryview(bytes([1, 2])), align=1, stride=1)
        right = ec.Data(data=memoryview(bytes([3])), align=1, stride=1)
        left_link = ec.OutlinkedBlock.outlink(left)
        right_link = ec.OutlinkedBlock.outlink(right)
        links = ec.Links(
            descent_depth=0,
            links=[
                left_link.link,
                ec.Link(
                    right_link.link.digest, left_link.link.limit + right_link.link.limit
                ),
            ],
        )
        store = ec.BlockStore([left_link, right_link])
        table = ec.Table(depth=0, slots=[ec.Slot.new(links)])
        fetches = 0
        real_fetch = store.fetch

        def counted(digest: bytes) -> ec.Block:
            nonlocal fetches
            fetches += 1
            return real_fetch(digest)

        eager = StructType([StructField(0, "nums", array_type, inline=True)])
        with pytest.raises(ValueError, match="cannot be linked"):
            eager.decode(table, counted)
        assert fetches == 0

        fetches = 0
        lazy = StructType([StructField(0, "nums", array_type)])
        decoded = lazy.decode(table, counted)
        assert fetches == 0
        assert list(decoded["nums"]) == [1, 2, 3]
        assert fetches == 2

    def test_struct_id_mismatch(self):
        st = StructType([StructField(0, "x", U32)], struct_id=1)
        table = ec.Table(depth=0, slots=[], struct_id=2)
        with pytest.raises(ValueError, match="Struct ID mismatch"):
            st.decode(table, ec.BlockStore().fetch)

    def test_block_decoder_rejects_non_table(self):
        st = make_struct_type(StructField(0, "x", U32))
        store = ec.BlockStore()
        data_block = ec.Data(data=memoryview(b"hello"), align=1, stride=1)
        with pytest.raises(ValueError, match="Expected TABLE"):
            st.decode(data_block, store.fetch)


class TestLazyStructMapping:
    def _make_mapping(self, values):
        """Encode values and return the decoded mapping."""
        fields = [StructField(i, name, U32) for i, name in enumerate(values.keys())]
        st = StructType(fields)
        entry = st.encode(values)
        return st.decode(entry.root, entry.outlinks.fetch)

    def test_getitem(self):
        m = self._make_mapping({"a": 1, "b": 2})
        assert m["a"] == 1
        assert m["b"] == 2

    def test_getitem_missing_key(self):
        m = self._make_mapping({"a": 1})
        with pytest.raises(KeyError):
            m["missing"]

    def test_iter(self):
        m = self._make_mapping({"a": 1, "b": 2})
        assert set(m) == {"a", "b"}

    def test_len(self):
        m = self._make_mapping({"a": 1, "b": 2})
        assert len(m) == 2

    def test_required_field_missing(self):
        """A required field that is NULL fails while decoding the table."""
        st = StructType([StructField(0, "x", U32, required=True)])
        other = StructType([StructField(0, "x", U32)])
        entry = other.encode({})
        with pytest.raises(ValueError, match="Required field"):
            st.decode(entry.root, entry.outlinks.fetch)
