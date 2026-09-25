"""Tests for fixed-size arrays and Field count= validation."""

import typing as t

import pytest

from hashbuffers.schema import (
    U16,
    Array,
    Field,
    HashBuffer,
)

from .conftest import Inner, Vec3, assert_link_tree

# --- Fixed 2D array ---


class Matrix(HashBuffer):
    """A fixed-size 2D array stored as DIRECT on the heap."""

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


# --- Fixed 3D array ---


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


# --- Variable array of fixed-size arrays ---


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


# --- Field count= parameter (decode-time validation) ---


class FixedCountArray(HashBuffer):
    """Schema prescribes exactly 5 elements, but wire format is variable."""

    values: t.Sequence[int] | None = Field(0, Array(U16, count=5))


class TestFixedCountArray:
    def test_roundtrip_correct_count(self):
        obj = FixedCountArray(values=[10, 20, 30, 40, 50])
        decoded = FixedCountArray.decode(*obj.encode())
        assert decoded.values == [10, 20, 30, 40, 50]

    def test_count_mismatch_on_decode(self):
        """Encode with wrong count, then decode with schema that expects 5."""

        class Unconstrained(HashBuffer):
            values: t.Sequence[int] | None = Field(0, Array(U16))

        obj = Unconstrained(values=[1, 2, 3])
        sb = obj.encode()
        with pytest.raises(ValueError, match="expects 5 elements, got 3"):
            FixedCountArray.decode(*sb)

    def test_empty_vs_count(self):
        """Empty array decoded with count=5 should fail."""

        class Unconstrained(HashBuffer):
            values: t.Sequence[int] | None = Field(0, Array(U16))

        obj = Unconstrained(values=[])
        sb = obj.encode()
        with pytest.raises(ValueError, match="expects 5 elements, got 0"):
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


class FixedCountFixedElemArray(HashBuffer):
    """Fixed-count array of fixed-size vectors. Doubly constrained."""

    rows: t.Sequence[t.Sequence[int]] | None = Field(0, Array(Vec3, count=4))


class TestFixedCountFixedElemArray:
    def test_correct(self):
        rows = [[1, 2, 3], [4, 5, 6], [7, 8, 9], [10, 11, 12]]
        obj = FixedCountFixedElemArray(rows=rows)
        decoded = FixedCountFixedElemArray.decode(*obj.encode())
        assert decoded.rows == rows

    def test_count_mismatch(self):
        class Unconstrained(HashBuffer):
            rows: t.Sequence[t.Sequence[int]] | None = Field(0, Array(Vec3))

        obj = Unconstrained(rows=[[1, 2, 3], [4, 5, 6]])
        sb = obj.encode()
        with pytest.raises(ValueError, match="expects 4 elements, got 2"):
            FixedCountFixedElemArray.decode(*sb)
