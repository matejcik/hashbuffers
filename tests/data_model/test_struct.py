"""Tests for data_model.struct — StructType and LazyStructMapping directly."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.data_model.primitive import U8, U16, U32
from hashbuffers.data_model.struct import StructField, StructType


def make_struct_type(*fields):
    return StructType(fields)


class TestStructTypeInit:
    def test_empty_struct(self):
        st = StructType([])
        assert len(st.fields) == 0
        st.encode({})

    def test_valid_struct(self):
        st = StructType(
            [
                StructField(0, "x", U32),
                StructField(1, "y", U16),
            ]
        )
        assert len(st.fields) == 2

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
    def test_embedded_struct_ignores_missing_struct_id(self):
        """An embedded TABLE has no header, so struct_id stays unspecified."""
        inner_st = StructType([StructField(0, "x", U32)], struct_id=0x10)
        outer_st = StructType([StructField(0, "inner", inner_st)], struct_id=0x20)
        entry = outer_st.encode({"inner": {"x": 1}})
        decoded = outer_st.decode(entry.root, entry.outlinks.fetch)
        assert decoded["inner"]["x"] == 1

    def test_required_field_missing(self):
        st = make_struct_type(StructField(0, "x", U32, required=True))
        other = make_struct_type(StructField(0, "x", U32))
        entry = other.encode({})
        with pytest.raises(ValueError, match="Required field"):
            st.decode(entry.root, entry.outlinks.fetch)

    def test_block_decoder_rejects_non_table(self):
        st = make_struct_type(StructField(0, "x", U32))
        store = ec.BlockStore()
        data_block = ec.Data(data=memoryview(b"hello"), align=1, stride=1)
        with pytest.raises(ValueError, match="Expected TABLE"):
            st.decode(data_block, store.fetch)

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

    def test_iter_and_len(self):
        m = self._make_mapping({"a": 1, "b": 2})
        assert set(m) == {"a", "b"}
        assert len(m) == 2
