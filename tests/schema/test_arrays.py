"""Tests for variable-length arrays of all element types."""

import typing as t

from hashbuffers import codec as ec
from hashbuffers.schema import (
    U16,
    U32,
    Array,
    Bytes,
    Field,
    HashBuffer,
)

from .conftest import (
    ArrayStruct,
    BlobStruct,
    Container,
    Item,
    StringsStruct,
    assert_link_tree,
)

# --- Primitive arrays ---


class TestPrimitiveArray:
    def test_small_array(self):
        obj = ArrayStruct(values=[1, 2, 3, 4, 5])
        decoded = ArrayStruct.decode(*obj.encode())
        assert decoded.values == [1, 2, 3, 4, 5]

    def test_empty_array(self):
        obj = ArrayStruct(values=[])
        decoded = ArrayStruct.decode(*obj.encode())
        assert decoded.values == []

    def test_null_array(self):
        obj = ArrayStruct()
        decoded = ArrayStruct.decode(*obj.encode())
        assert decoded.values is None


# --- Struct arrays ---


class TestStructArray:
    def test_small_array(self):
        items = [Item(id=i, data=b"x" * 5) for i in range(3)]
        obj = Container(items=items)
        decoded = Container.decode(*obj.encode())
        assert decoded.items is not None
        assert len(decoded.items) == 3
        for i, item in enumerate(decoded.items):
            assert item.id == i
            assert item.data == b"x" * 5

    def test_empty_array(self):
        obj = Container(items=[])
        decoded = Container.decode(*obj.encode())
        assert decoded.items == []


# --- Bytes field ---


class TestBytesField:
    def test_small_bytes(self):
        obj = BlobStruct(data=b"hello world")
        decoded = BlobStruct.decode(*obj.encode())
        assert decoded.data == b"hello world"

    def test_empty_bytes(self):
        obj = BlobStruct(data=b"")
        decoded = BlobStruct.decode(*obj.encode())
        assert decoded.data == b""

    def test_null_bytes(self):
        obj = BlobStruct()
        decoded = BlobStruct.decode(*obj.encode())
        assert decoded.data is None


# --- Bytes array ---


class TestBytesArray:
    def test_roundtrip(self):
        obj = StringsStruct(strings=[b"foo", b"bar", b"baz"])
        decoded = StringsStruct.decode(*obj.encode())
        assert decoded.strings == [b"foo", b"bar", b"baz"]

    def test_empty_strings(self):
        obj = StringsStruct(strings=[b"", b"x", b""])
        decoded = StringsStruct.decode(*obj.encode())
        assert decoded.strings == [b"", b"x", b""]

    def test_null(self):
        obj = StringsStruct()
        decoded = StringsStruct.decode(*obj.encode())
        assert decoded.strings is None


# --- Array of structs containing arrays ---


class Row(HashBuffer):
    cells: t.Sequence[int] | None = Field(0, Array(U16))


class Grid(HashBuffer):
    rows: t.Sequence[Row] | None = Field(0, Array(Row))


class TestArrayOfStructArrays:
    def test_grid_roundtrip(self):
        rows = [Row(cells=[i * 10 + j for j in range(5)]) for i in range(4)]
        obj = Grid(rows=rows)
        decoded = Grid.decode(*obj.encode())
        assert decoded.rows is not None
        assert len(decoded.rows) == 4
        for i, row in enumerate(decoded.rows):
            assert row.cells == [i * 10 + j for j in range(5)]

    def test_grid_with_empty_rows(self):
        rows = [Row(cells=[]), Row(cells=[1, 2]), Row(cells=[])]
        obj = Grid(rows=rows)
        decoded = Grid.decode(*obj.encode())
        assert decoded.rows is not None
        assert decoded.rows[0].cells == []
        assert decoded.rows[1].cells == [1, 2]
        assert decoded.rows[2].cells == []


# --- Array of arrays (no wrapper structs) ---


class TestArrayOfArrays:
    """Array(Array(U32)) — variable array of variable arrays, native support."""

    def test_roundtrip(self):
        class VarOfVar(HashBuffer):
            arrays: t.Sequence[t.Sequence[int]] | None = Field(0, Array(Array(U32)))

        obj = VarOfVar(arrays=[[1, 2, 3], [], [100, 200]])
        decoded = VarOfVar.decode(*obj.encode())
        assert decoded.arrays == [[1, 2, 3], [], [100, 200]]

    def test_empty_outer(self):
        class VarOfVar(HashBuffer):
            arrays: t.Sequence[t.Sequence[int]] | None = Field(0, Array(Array(U32)))

        obj = VarOfVar(arrays=[])
        decoded = VarOfVar.decode(*obj.encode())
        assert decoded.arrays == []

    def test_all_empty_inner(self):
        class VarOfVar(HashBuffer):
            arrays: t.Sequence[t.Sequence[int]] | None = Field(0, Array(Array(U32)))

        obj = VarOfVar(arrays=[[] for _ in range(5)])
        decoded = VarOfVar.decode(*obj.encode())
        assert decoded.arrays is not None
        assert len(decoded.arrays) == 5
        assert all(a == [] for a in decoded.arrays)

    def test_nested_bytes_arrays(self):
        """Array(Array(Bytes)) — array of arrays of byte strings."""

        class NestedBytes(HashBuffer):
            groups: t.Sequence[t.Sequence[bytes]] | None = Field(0, Array(Array(Bytes)))

        obj = NestedBytes(groups=[[b"a", b"bb"], [], [b"ccc"]])
        decoded = NestedBytes.decode(*obj.encode())
        assert decoded.groups == [[b"a", b"bb"], [], [b"ccc"]]


# --- Large arrays forcing link trees ---


class TestLargeArrays:
    """Element counts above one block's capacity, so each member is a link tree.

    Thresholds measured against `SIZE_MAX = 8188`: 2048 u32s for a DATA array,
    and ~614 small structs / ~640 short byte strings for a TABLE array.
    """

    def test_large_primitive_array(self):
        """2048 u32s is one element past a single DATA block's capacity."""
        values = list(range(2100))
        obj = ArrayStruct(values=values)
        block_bytes, store = obj.encode()
        root = assert_link_tree(block_bytes)
        assert root.element_count() == 2100
        assert ArrayStruct.decode(block_bytes, store) == obj

    def test_large_bytes_array(self):
        """700 byte strings force a multi-block TABLE array + link tree."""
        strings = [f"string-{i:04d}".encode() for i in range(700)]
        obj = StringsStruct(strings=strings)
        block_bytes, store = obj.encode()
        root = assert_link_tree(block_bytes)
        assert root.element_count() == 700
        assert StringsStruct.decode(block_bytes, store).strings == strings

    def test_large_struct_array(self):
        """700 small structs force a multi-block TABLE array + link tree."""
        items = [Item(id=i, data=f"d{i}".encode()) for i in range(700)]
        obj = Container(items=items)
        block_bytes, store = obj.encode()
        root = assert_link_tree(block_bytes)
        assert root.element_count() == 700
        decoded = Container.decode(block_bytes, store)
        assert decoded.items is not None
        assert len(decoded.items) == 700
        for i, item in enumerate(decoded.items):
            assert item.id == i
            assert item.data == f"d{i}".encode()
