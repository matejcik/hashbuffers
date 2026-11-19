"""Tests for variable and fixed-size lists."""

import typing as t

import pytest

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
    Container,
    Inner,
    Item,
    StringsStruct,
    Vec3,
    assert_link_tree,
)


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


class VarOfVar(HashBuffer):
    arrays: t.Sequence[t.Sequence[int]] | None = Field(0, Array(Array(U32)))


class TestArrayOfArrays:
    """Array(Array(U32)) — variable array of variable arrays, native support."""

    def test_roundtrip(self):
        obj = VarOfVar(arrays=[[1, 2, 3], [], [100, 200]])
        decoded = VarOfVar.decode(*obj.encode())
        assert decoded.arrays == [[1, 2, 3], [], [100, 200]]

    def test_empty_outer(self):
        obj = VarOfVar(arrays=[])
        decoded = VarOfVar.decode(*obj.encode())
        assert decoded.arrays == []

    def test_all_empty_inner(self):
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
        """1000 small structs force a multi-block TABLE array + link tree."""
        items = [Item(id=i, data=f"d{i}".encode()) for i in range(1000)]
        obj = Container(items=items)
        block_bytes, store = obj.encode()
        root = assert_link_tree(block_bytes)
        assert root.element_count() == 1000
        decoded = Container.decode(block_bytes, store)
        assert decoded.items is not None
        assert len(decoded.items) == 1000
        for i, item in enumerate(decoded.items):
            assert item.id == i
            assert item.data == f"d{i}".encode()


class Matrix(HashBuffer):
    """A fixed-size 2D array stored as a flat DATA array."""

    data: t.Sequence[t.Sequence[int]] | None = Field(0, Array(Vec3, count=4))


class TestFixed2DArray:
    def test_roundtrip(self):
        val = [[1, 2, 3], [4, 5, 6], [7, 8, 9], [10, 11, 12]]
        obj = Matrix(data=val)
        decoded = Matrix.decode(*obj.encode())
        assert decoded.data == val

    def test_identity_like(self):
        val = [[1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 0, 0]]
        obj = Matrix(data=val)
        decoded = Matrix.decode(*obj.encode())
        assert decoded.data == val

    def test_wrong_inner_count(self):
        """Inner dimension mismatch should fail at encode time."""
        with pytest.raises(ValueError, match="expects 3 elements"):
            Matrix(data=[[1, 2], [3, 4], [5, 6], [7, 8]]).encode()

    def test_wrong_outer_count(self):
        """Outer dimension mismatch should fail at encode time."""
        with pytest.raises(ValueError, match="expects 4 elements"):
            Matrix(data=[[1, 2, 3], [4, 5, 6]]).encode()


Plane = Array(U16, count=2)
Slab = Array(Plane, count=3)
Cube = Array(Slab, count=2)


class CubeStruct(HashBuffer):
    cube: t.Sequence[t.Sequence[t.Sequence[int]]] | None = Field(0, Cube)


class TestFixed3DArray:
    def test_roundtrip(self):
        val = [
            [[1, 2], [3, 4], [5, 6]],
            [[7, 8], [9, 10], [11, 12]],
        ]
        obj = CubeStruct(cube=val)
        decoded = CubeStruct.decode(*obj.encode())
        assert decoded.cube == val


class VarOfFixed(HashBuffer):
    """Variable number of 3-element vectors."""

    vectors: t.Sequence[t.Sequence[int]] | None = Field(0, Array(Vec3))


class TestVarOfFixedArray:
    def test_roundtrip(self):
        vecs = [[10, 20, 30], [40, 50, 60], [70, 80, 90]]
        obj = VarOfFixed(vectors=vecs)
        decoded = VarOfFixed.decode(*obj.encode())
        assert decoded.vectors == vecs

    def test_empty(self):
        obj = VarOfFixed(vectors=[])
        decoded = VarOfFixed.decode(*obj.encode())
        assert decoded.vectors == []

    def test_single(self):
        obj = VarOfFixed(vectors=[[1, 2, 3]])
        decoded = VarOfFixed.decode(*obj.encode())
        assert decoded.vectors == [[1, 2, 3]]

    def test_large_forces_link_tree(self):
        """690 fixed-size vectors exceed a single DATA block's capacity."""
        vecs = [[i, i + 1, i + 2] for i in range(700)]
        obj = VarOfFixed(vectors=vecs)
        block_bytes, store = obj.encode()
        root = assert_link_tree(block_bytes)
        assert root.element_count() == 700
        assert VarOfFixed.decode(block_bytes, store).vectors == vecs

    def test_inner_count_mismatch_on_encode(self):
        """Inner array with wrong element count fails at encode."""
        with pytest.raises(ValueError, match="expects 3 elements"):
            VarOfFixed(vectors=[[1, 2]]).encode()


class FixedCountArray(HashBuffer):
    """Schema prescribes exactly 5 elements, but wire format is variable."""

    values: t.Sequence[int] | None = Field(0, Array(U16, count=5))


class TestFixedCountArray:
    def test_roundtrip_correct_count(self):
        obj = FixedCountArray(values=[10, 20, 30, 40, 50])
        decoded = FixedCountArray.decode(*obj.encode())
        assert decoded.values == [10, 20, 30, 40, 50]

    @pytest.mark.parametrize(
        "values, expected_count",
        [([1, 2, 3], 3), ([], 0)],
        ids=["short", "empty"],
    )
    def test_count_mismatch_on_decode(self, values, expected_count):
        """Encode with a different count, then decode with the fixed schema."""

        class Unconstrained(HashBuffer):
            values: t.Sequence[int] | None = Field(0, Array(U16))

        obj = Unconstrained(values=values)
        sb = obj.encode()
        with pytest.raises(
            ValueError, match=f"expects 5 elements, got {expected_count}"
        ):
            FixedCountArray.decode(*sb)


class FixedCountStructArray(HashBuffer):
    """Fixed-count array of structs."""

    items: t.Sequence[Inner] | None = Field(0, Array(Inner, count=2))


class TestFixedCountStructArray:
    def test_correct_count(self):
        obj = FixedCountStructArray(items=[Inner(value=1), Inner(value=2)])
        decoded = FixedCountStructArray.decode(*obj.encode())
        assert decoded.items is not None
        assert len(decoded.items) == 2

    def test_wrong_count(self):
        """3 items decoded with count=2 schema."""

        class Unconstrained(HashBuffer):
            items: t.Sequence[Inner] | None = Field(0, Array(Inner))

        obj = Unconstrained(items=[Inner(value=i) for i in range(3)])
        sb = obj.encode()
        with pytest.raises(ValueError, match="Array expects 2 elements, got 3"):
            FixedCountStructArray.decode(*sb)


class TestFixedArrayTooLarge:
    def test_fixed_array_too_large_falls_through(self):
        """A fixed array with too many elements falls through to a DATA tree."""

        class Big(HashBuffer):
            data: t.Sequence[int] | None = Field(0, Array(U32, count=5000))

        obj = Big(data=list(range(5000)))
        decoded = Big.decode(*obj.encode())
        assert decoded.data == list(range(5000))
