"""Unit tests for VarArrayType subclasses — DataArrayType, BytestringArrayType, BlockArrayType."""

from hashbuffers.data_model.adapter import AdapterCodec, AdapterFieldType
from hashbuffers.data_model.array import BytestringType, DataArrayType, TableArrayType
from hashbuffers.data_model.primitive import U32
from hashbuffers.data_model.struct import StructField, StructType


def test_bytestring_encode_decode_roundtrip(store):
    bat = TableArrayType(BytestringType())
    array = bat.encode([b"foo", b"bar"]).root
    result = bat.decode(array, store)
    assert list(result) == [b"foo", b"bar"]


def test_with_adapter(store):
    adapter = AdapterCodec(
        encode=lambda s: s.encode("utf-8"),
        decode=lambda b: b.decode("utf-8"),
    )
    adapter_field = AdapterFieldType(BytestringType(), adapter)
    bat = TableArrayType(adapter_field)
    array = bat.encode(["hello", "world"]).root
    result = bat.decode(array, store)
    assert list(result) == ["hello", "world"]


def test_struct_encode_decode_roundtrip(store):
    inner_st = StructType([StructField(0, "x", U32)])
    bat = TableArrayType(inner_st)
    # Encode as mappings
    array = bat.encode([{"x": 1}, {"x": 2}]).root
    result = bat.decode(array, store)
    assert len(result) == 2
    assert result[0]["x"] == 1
    assert result[1]["x"] == 2


def test_table_array_follows_struct_pointer():
    """An outlinked struct element is fetched when the array element is read."""
    from hashbuffers import codec as ec

    inner_st = StructType([StructField(0, "x", U32)])
    element = inner_st.encode({"x": 7})
    assert isinstance(element.root, ec.Table)
    outlink = ec.OutlinkedBlock.outlink(element.root)
    links = ec.Links(descent_depth=0, links=[outlink.link])
    tree = ec.fit_table([links])
    tree.outlinks.add(outlink)
    bat = TableArrayType(inner_st)
    result = bat.decode(tree.root, tree.outlinks.fetch)
    assert result[0]["x"] == 7
