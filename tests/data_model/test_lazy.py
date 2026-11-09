"""Tests for lazy outlink resolution in StructType."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.data_model.adapter import AdapterCodec, AdapterFieldType
from hashbuffers.data_model.array import BytestringType
from hashbuffers.data_model.primitive import U32
from hashbuffers.data_model.struct import (
    LazyLink,
    LazyStructMapping,
    StructField,
    StructType,
)


def make_struct_type(*fields):
    return StructType(fields)


def _counted_fetch(store: ec.BlockStore):
    calls = 0
    real_fetch = store.fetch

    def counted(digest: bytes) -> ec.Block:
        nonlocal calls
        calls += 1
        return real_fetch(digest)

    return counted, lambda: calls


def _inner_link(
    inner_st: StructType, value: int
) -> tuple[ec.Table, ec.BlockStore, ec.OutlinkedBlock]:
    inner_entry = inner_st.encode({"x": value})
    assert isinstance(inner_entry.root, ec.Table)
    outlink = ec.OutlinkedBlock.outlink(inner_entry.root)
    links = ec.Links(descent_depth=0, links=[outlink.link])
    parent = ec.fit_struct([links])
    parent.outlinks.add(outlink)
    assert isinstance(parent.root, ec.Table)
    return parent.root, parent.outlinks, outlink


def test_linked_struct_field_is_lazy():
    """A parent struct follows a one-link pointer only when the field is read."""
    inner_st = make_struct_type(StructField(0, "x", U32))
    outer_st = make_struct_type(StructField(0, "inner", inner_st))
    root, store, _ = _inner_link(inner_st, 99)

    counted, fetches = _counted_fetch(store)
    decoded = outer_st.decode(root, counted)
    assert fetches() == 0
    assert isinstance(decoded, LazyStructMapping)
    assert isinstance(decoded._values["inner"], LazyLink)
    assert decoded._values["inner"].get()["x"] == 99
    assert fetches() == 1
    assert decoded["inner"]["x"] == 99
    assert fetches() == 1


def test_adapter_preserves_lazy_struct_link():
    inner_st = make_struct_type(StructField(0, "x", U32))
    adapted = AdapterFieldType(
        inner_st,
        AdapterCodec(encode=lambda value: value, decode=lambda value: value),
    )
    outer_st = StructType([StructField(0, "inner", adapted)])
    root, store, _ = _inner_link(inner_st, 5)

    counted, fetches = _counted_fetch(store)
    decoded = outer_st.decode(root, counted)
    assert fetches() == 0
    assert decoded["inner"]["x"] == 5
    assert fetches() == 1


def test_outlinked_bytes_field_is_lazy():
    """A one-link bytes field is fetched when the field is read."""
    st = make_struct_type(StructField(0, "blob", BytestringType()))
    data = ec.Data(data=memoryview(b"xyz"), align=1, stride=1)
    outlink = ec.OutlinkedBlock.outlink(data)
    links = ec.Links(descent_depth=0, links=[outlink.link])
    parent = ec.fit_struct([links])
    parent.outlinks.add(outlink)
    assert isinstance(parent.root, ec.Table)

    counted, fetches = _counted_fetch(parent.outlinks)
    decoded = st.decode(parent.root, counted)
    assert fetches() == 0
    assert decoded["blob"] == b"xyz"
    assert fetches() == 1


def test_linked_struct_target_must_be_table():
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


def test_struct_field_rejects_data():
    inner_st = make_struct_type(StructField(0, "x", U32))
    outer_st = make_struct_type(StructField(0, "inner", inner_st))
    data = ec.Data(data=memoryview(b"nope"), align=1, stride=1)
    parent = ec.fit_struct([data])
    assert isinstance(parent.root, ec.Table)
    with pytest.raises(ValueError, match="Expected TABLE"):
        outer_st.decode(parent.root, parent.outlinks.fetch)


def test_struct_decode_rejects_links():
    """A LINKS array is not a struct, even when it is a single pointer."""
    inner_st = make_struct_type(StructField(0, "x", U32))
    inner_entry = inner_st.encode({"x": 99})
    assert isinstance(inner_entry.root, ec.Table)
    outlink = ec.OutlinkedBlock.outlink(inner_entry.root)
    links = ec.Links(descent_depth=0, links=[outlink.link])
    with pytest.raises(ValueError, match="Expected TABLE"):
        inner_st.decode(links, inner_entry.outlinks.fetch)


def test_multi_link_struct_field_rejected():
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
