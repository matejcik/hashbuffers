"""Tests for HashBuffer struct fundamentals."""

import typing as t

import pytest

from hashbuffers import codec as ec
from hashbuffers.schema import (
    F64,
    I64,
    U8,
    U16,
    U32,
    Array,
    Bool,
    Bytes,
    Field,
    HashBuffer,
)

from .conftest import (
    AllOptional,
    Inner,
    Item,
    Outer,
    RequiredStruct,
    SimpleStruct,
)


class TestSimpleStruct:
    def test_roundtrip(self):
        obj = SimpleStruct(x=42, y=-7)
        decoded = SimpleStruct.decode(*obj.encode())
        assert decoded.x == 42
        assert decoded.y == -7

    def test_inline_small_value(self):
        """Small integers should be stored inline."""
        obj = SimpleStruct(x=5, y=3)
        decoded = SimpleStruct.decode(*obj.encode())
        assert decoded.x == 5
        assert decoded.y == 3

    def test_large_u32(self):
        obj = SimpleStruct(x=0xDEADBEEF, y=0)
        decoded = SimpleStruct.decode(*obj.encode())
        assert decoded.x == 0xDEADBEEF

    def test_null_fields(self):
        obj = SimpleStruct()
        decoded = SimpleStruct.decode(*obj.encode())
        assert decoded.x is None
        assert decoded.y is None


# --- Nested struct ---


class TestNestedStruct:
    def test_roundtrip(self):
        obj = Outer(name=b"test", inner=Inner(value=42))
        decoded = Outer.decode(*obj.encode())
        assert decoded.name == b"test"
        assert decoded.inner is not None
        assert decoded.inner.value == 42

    def test_null_nested(self):
        obj = Outer(name=b"solo")
        decoded = Outer.decode(*obj.encode())
        assert decoded.name == b"solo"
        assert decoded.inner is None


# --- Deep nesting ---


class Level0(HashBuffer):
    val: int | None = Field(0, U8, required=False)


class Level1(HashBuffer):
    child: Level0 | None = Field(0, Level0, required=False)
    tag: int | None = Field(1, U16, required=False)


class Level2(HashBuffer):
    child: Level1 | None = Field(0, Level1, required=False)


class Level3(HashBuffer):
    child: Level2 | None = Field(0, Level2, required=False)


class TestDeepNesting:
    def test_four_levels(self):
        obj = Level3(child=Level2(child=Level1(child=Level0(val=77), tag=999)))
        decoded = Level3.decode(*obj.encode())
        assert decoded.child is not None
        assert decoded.child.child is not None
        assert decoded.child.child.child is not None
        assert decoded.child.child.child.val == 77
        assert decoded.child.child.tag == 999


# --- Sparse index ---


class SparseStruct(HashBuffer):
    first: int | None = Field(0, U8, required=False)
    # gap at 1..9
    last: int | None = Field(10, U8, required=False)


class TestSparseIndex:
    def test_roundtrip(self):
        obj = SparseStruct(first=1, last=99)
        decoded = SparseStruct.decode(*obj.encode())
        assert decoded.first == 1
        assert decoded.last == 99

    def test_vtable_has_nulls_in_gap(self):
        """The encoded TABLE should have NULL entries for indices 1-9."""
        obj = SparseStruct(first=1, last=99)
        root, _ = obj.encode()
        table = ec.Block.decode(root)
        assert isinstance(table.body, ec.Table)
        assert len(table.body) == 11  # indices 0..10
        for i in range(1, 10):
            assert table.body[i].is_null()


# --- Required fields ---


class TestRequired:
    def test_encode_missing_required(self):
        obj = RequiredStruct()
        with pytest.raises(ValueError, match="Required field"):
            obj.encode()

    def test_roundtrip_with_values(self):
        obj = RequiredStruct(name=b"ok", value=99)
        decoded = RequiredStruct.decode(*obj.encode())
        assert decoded.name == b"ok"
        assert decoded.value == 99

    def test_decode_missing_required(self):
        class OptionalStruct(HashBuffer):
            name: bytes | None = Field(0, Bytes, required=True)
            value: int | None = Field(1, U16, required=False)

        obj = OptionalStruct(name=b"hello")
        encoded = obj.encode()
        with pytest.raises(ValueError, match="Required field"):
            RequiredStruct.decode(*encoded)


# --- Equality and repr ---


class TestEquality:
    def test_equal(self):
        a = SimpleStruct(x=1, y=2)
        b = SimpleStruct(x=1, y=2)
        assert a == b

    def test_not_equal(self):
        a = SimpleStruct(x=1, y=2)
        b = SimpleStruct(x=1, y=3)
        assert a != b

    def test_repr(self):
        obj = SimpleStruct(x=1, y=2)
        r = repr(obj)
        assert "SimpleStruct" in r
        assert "x=1" in r


# --- All-NULL struct ---


class TestAllNull:
    def test_all_none(self):
        obj = AllOptional()
        decoded = AllOptional.decode(*obj.encode())
        assert decoded.a is None
        assert decoded.b is None
        assert decoded.c is None
        assert decoded.d is None


# --- Kitchen sink ---


class KitchenSink(HashBuffer):
    u8_val: int | None = Field(0, U8, required=False)
    i64_val: int | None = Field(1, I64, required=False)
    flag: bool | None = Field(2, Bool, required=False)
    ratio: float | None = Field(3, F64, required=False)
    name: bytes = Field(4, Bytes, required=True)
    inner: Inner | None = Field(5, Inner, required=False)
    numbers: t.Sequence[int] | None = Field(6, Array(U32), required=False)
    children: t.Sequence[Item] | None = Field(7, Array(Item), required=False)
    tags: t.Sequence[bytes] | None = Field(8, Array(Bytes), required=False)


class TestKitchenSink:
    def test_full_roundtrip(self):
        obj = KitchenSink(
            u8_val=255,
            i64_val=-(2**40),
            flag=True,
            ratio=2.718281828,
            name=b"kitchen sink test",
            inner=Inner(value=7),
            numbers=[10, 20, 30, 40],
            children=[Item(id=1, data=b"child1"), Item(id=2, data=b"child2")],
            tags=[b"alpha", b"beta", b"gamma"],
        )
        decoded = KitchenSink.decode(*obj.encode())
        assert decoded.u8_val == 255
        assert decoded.i64_val == -(2**40)
        assert decoded.flag is True
        assert decoded.ratio == pytest.approx(2.718281828)
        assert decoded.name == b"kitchen sink test"
        assert decoded.inner is not None
        assert decoded.inner.value == 7
        assert decoded.numbers == [10, 20, 30, 40]
        assert decoded.children is not None
        assert len(decoded.children) == 2
        assert decoded.children[0].id == 1
        assert decoded.children[0].data == b"child1"
        assert decoded.tags == [b"alpha", b"beta", b"gamma"]

    def test_partial_fields(self):
        """Only required field + a few optionals."""
        obj = KitchenSink(name=b"minimal", flag=False, numbers=[1])
        decoded = KitchenSink.decode(*obj.encode())
        assert decoded.name == b"minimal"
        assert decoded.flag is False
        assert decoded.numbers == [1]
        assert decoded.u8_val is None
        assert decoded.inner is None
        assert decoded.tags is None


# --- Duplicate field index ---


def test_duplicate_index(store):
    """Two fields mapping to the same index."""

    with pytest.raises(ValueError, match="Duplicate field index"):

        class Dupe(HashBuffer):
            a: int | None = Field(0, U8)
            b: int | None = Field(0, U16)  # same index!
