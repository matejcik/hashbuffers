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
    ArrayStruct,
    Inner,
    Item,
    Outer,
    RequiredStruct,
    SimpleStruct,
    decode,
)


class TestSimpleStruct:
    def test_roundtrip(self):
        obj = SimpleStruct(x=42, y=-7)
        decoded = SimpleStruct.decode(*obj.encode())
        assert decoded.x == 42
        assert decoded.y == -7

    def test_small_values(self):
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

    def test_required_field_null_in_table(self):
        """Required field explicitly NULL should raise."""
        value = ec.Data(data=memoryview(b"\x00" * 4), stride=4)
        table = ec.fit_struct([None, value])
        with pytest.raises(ValueError, match="Required field"):
            decode(RequiredStruct, table)

    def test_required_field_missing_from_short_table(self):
        """Required field missing from a short TABLE should raise."""
        table = ec.Table.empty()
        with pytest.raises(ValueError, match="Required field"):
            decode(RequiredStruct, table)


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


class TestEquality:
    def test_equal(self):
        a = SimpleStruct(x=1, y=2)
        b = SimpleStruct(x=1, y=2)
        assert a == b

    def test_not_equal(self):
        a = SimpleStruct(x=1, y=2)
        b = SimpleStruct(x=1, y=3)
        assert a != b


class TestAllNull:
    def test_all_none(self):
        obj = AllOptional()
        decoded = AllOptional.decode(*obj.encode())
        assert decoded.a is None
        assert decoded.b is None
        assert decoded.c is None
        assert decoded.d is None


def test_duplicate_index(store):
    """Two fields mapping to the same index."""
    with pytest.raises(ValueError, match="Duplicate field index"):

        class Dupe(HashBuffer):
            a: int | None = Field(0, U8)
            b: int | None = Field(0, U16)  # same index!


class TestDecodeForwardCompat:
    def test_extra_fields_ignored(self):
        """TABLE with more entries than schema expects should still decode."""
        data_x = ec.Data(data=memoryview(b"\x42\x00\x00\x00"), stride=4)
        data_y = ec.Data(data=memoryview(b"\x07\x00"), stride=2)
        table = ec.fit_struct([data_x, data_y, None, None, None])
        decoded = decode(SimpleStruct, table)
        assert decoded.x == 0x42
        assert decoded.y == 7

    def test_shorter_table_than_schema(self):
        """TABLE shorter than schema: missing fields become None."""
        data_x = ec.Data(data=memoryview(b"\x42\x00\x00\x00"), stride=4)
        table = ec.fit_struct([data_x])
        decoded = decode(SimpleStruct, table)
        assert decoded.x == 0x42
        assert decoded.y is None


class TestDecodeErrors:
    def test_wrong_block_type(self):
        """Feed a DATA block where a TABLE is expected."""
        data = ec.Data(data=memoryview(b"not a table"), stride=1)
        with pytest.raises(ValueError, match="Expected .* block, got"):
            decode(SimpleStruct, data)

    def test_truncated_block(self):
        """Truncated block data should fail."""
        obj = SimpleStruct(x=42, y=1)
        root, store = obj.encode()
        with pytest.raises((ValueError, IOError, EOFError)):
            SimpleStruct.decode(root[:4], store)

    def test_data_size_not_multiple_of_stride_rejected(self):
        """A 5-byte DATA span where `Array(U32)` (stride 4) is expected should fail.

        wire-format-codec.md § Data arrays: a schema-aware reader MUST verify
        that the byte size is a multiple of the stride.
        """
        data = ec.Data(data=memoryview(b"wrong"), stride=1)
        table_tree = ec.fit_struct([data])
        with pytest.raises(ValueError, match="not a multiple of stride"):
            decode(ArrayStruct, table_tree)

    def test_table_where_data_expected(self):
        """A TABLE where a DATA array is expected should fail."""
        inner = ec.Table.empty()
        table_tree = ec.fit_struct([inner])
        with pytest.raises(ValueError, match="Array type mismatch"):
            decode(ArrayStruct, table_tree)


class TestHashBufferInit:
    def test_unknown_field_rejected(self):
        class Simple(HashBuffer):
            x: int | None = Field(0, U8)

        with pytest.raises(ValueError, match="Unknown field"):
            Simple(x=1, bogus=2)  # type: ignore[call-arg]

    def test_not_equal_different_type(self):
        class A(HashBuffer):
            x: int | None = Field(0, U8)

        a = A(x=1)
        assert a.__eq__("not a hashbuffer") is NotImplemented


class TestArrayTypeDispatch:
    def test_unsupported_type_raises(self):
        from hashbuffers.schema import Array

        with pytest.raises(TypeError, match="Unsupported field type"):
            Array(42)  # type: ignore[arg-type]
