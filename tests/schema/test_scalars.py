"""Tests for scalar schema types: integers, floats, enums, bools, strings."""

import math
import typing as t
from enum import IntEnum

import pytest

from hashbuffers import codec as ec
from hashbuffers.arrays import LinkTree
from hashbuffers.data_model.adapter import AdapterCodec, AdapterFieldType
from hashbuffers.data_model.array import BytestringType, TableArrayType
from hashbuffers.schema import (
    F32,
    F64,
    I8,
    I16,
    I64,
    U8,
    U16,
    U64,
    Array,
    Bool,
    EnumType,
    Field,
    HashBuffer,
    String,
)


class SignedEdges(HashBuffer):
    i8_min: int | None = Field(0, I8, required=False)
    i8_max: int | None = Field(1, I8, required=False)
    i16_min: int | None = Field(2, I16, required=False)
    i64_big: int | None = Field(3, I64, required=False)


class UnsignedEdges(HashBuffer):
    u8_max: int | None = Field(0, U8, required=False)
    u64_max: int | None = Field(1, U64, required=False)


class FloatStruct(HashBuffer):
    f64_val: float | None = Field(0, F64, required=False)
    f32_val: float | None = Field(1, F32, required=False)


class TestIntegerBoundaries:
    def test_i8_extremes(self):
        obj = SignedEdges(i8_min=-128, i8_max=127)
        decoded = SignedEdges.decode(*obj.encode())
        assert decoded.i8_min == -128
        assert decoded.i8_max == 127

    def test_i16_min(self):
        obj = SignedEdges(i16_min=-32768)
        decoded = SignedEdges.decode(*obj.encode())
        assert decoded.i16_min == -32768

    def test_i64_large_negative(self):
        obj = SignedEdges(i64_big=-(2**63))
        decoded = SignedEdges.decode(*obj.encode())
        assert decoded.i64_big == -(2**63)

    def test_u8_255(self):
        obj = UnsignedEdges(u8_max=255)
        decoded = UnsignedEdges.decode(*obj.encode())
        assert decoded.u8_max == 255

    def test_u64_max(self):
        obj = UnsignedEdges(u64_max=2**64 - 1)
        decoded = UnsignedEdges.decode(*obj.encode())
        assert decoded.u64_max == 2**64 - 1


class TestFloatEncoding:
    def test_f64_roundtrip(self):
        f64_val = 3.14159265358979
        obj = FloatStruct(f64_val=f64_val)
        decoded = FloatStruct.decode(*obj.encode())
        assert decoded.f64_val == f64_val

    def test_f32_roundtrip(self):
        f32_val = 2.5
        obj = FloatStruct(f32_val=f32_val)
        decoded = FloatStruct.decode(*obj.encode())
        assert decoded.f32_val == f32_val

    def test_negative_zero(self):
        obj = FloatStruct(f64_val=-0.0)
        decoded = FloatStruct.decode(*obj.encode())
        assert decoded.f64_val is not None
        assert decoded.f64_val == 0.0
        assert math.copysign(1, decoded.f64_val) == -1.0

    def test_infinity(self):
        obj = FloatStruct(f64_val=float("inf"))
        decoded = FloatStruct.decode(*obj.encode())
        assert decoded.f64_val == float("inf")

    def test_negative_infinity(self):
        obj = FloatStruct(f64_val=float("-inf"))
        decoded = FloatStruct.decode(*obj.encode())
        assert decoded.f64_val == float("-inf")

    def test_nan(self):
        obj = FloatStruct(f64_val=float("nan"))
        decoded = FloatStruct.decode(*obj.encode())
        assert decoded.f64_val is not None
        assert math.isnan(decoded.f64_val)


class TestOutOfRange:
    def test_u8_large_value(self):
        class S(HashBuffer):
            v: int | None = Field(0, U8)

        with pytest.raises(OverflowError):
            S(v=0x1_0000).encode()

    def test_u8_negative(self):
        """Negative value for unsigned type overflows."""

        class S(HashBuffer):
            v: int | None = Field(0, U8)

        with pytest.raises(OverflowError):
            S(v=-1).encode()

    def test_i8_large_positive(self):
        class S(HashBuffer):
            v: int | None = Field(0, I8)

        with pytest.raises(OverflowError):
            S(v=0x1_0000).encode()

    def test_i8_large_negative(self):
        class S(HashBuffer):
            v: int | None = Field(0, I8)

        with pytest.raises(OverflowError):
            S(v=-0x1_0000).encode()


class Color(IntEnum):
    RED = 0
    GREEN = 1
    BLUE = 2


class TestEnumType:
    def test_roundtrip(self):
        class WithEnum(HashBuffer):
            color: Color | None = Field(0, EnumType(Color), required=False)

        obj = WithEnum(color=Color.GREEN)
        decoded = WithEnum.decode(*obj.encode())
        assert decoded.color is Color.GREEN

    def test_enum_array(self):
        class WithEnumArray(HashBuffer):
            colors: t.Sequence[Color] | None = Field(0, Array(EnumType(Color)))

        obj = WithEnumArray(colors=[Color.RED, Color.BLUE, Color.GREEN])
        decoded = WithEnumArray.decode(*obj.encode())
        assert decoded.colors == [Color.RED, Color.BLUE, Color.GREEN]

    def test_enum_fixed_array(self):
        class WithEnumFixedArray(HashBuffer):
            colors: t.Sequence[Color] | None = Field(0, Array(EnumType(Color), count=3))

        obj = WithEnumFixedArray(colors=[Color.RED, Color.BLUE, Color.GREEN])
        decoded = WithEnumFixedArray.decode(*obj.encode())
        assert decoded.colors == [Color.RED, Color.BLUE, Color.GREEN]

    def test_enum_with_u16_repr(self):
        class BigEnum(IntEnum):
            A = 1000
            B = 2000

        class WithBigEnum(HashBuffer):
            val: BigEnum | None = Field(0, EnumType(BigEnum, repr=U16), required=False)

        obj = WithBigEnum(val=BigEnum.B)
        decoded = WithBigEnum.decode(*obj.encode())
        assert decoded.val is BigEnum.B

    @pytest.mark.parametrize("repr_type", [I8, I16, I64, F32, Bool])
    def test_rejects_non_unsigned_repr(self, repr_type: t.Any):
        with pytest.raises(TypeError, match="unsigned integer"):
            EnumType(Color, repr=repr_type)

    def test_null_enum(self):
        class WithEnum(HashBuffer):
            color: Color | None = Field(0, EnumType(Color), required=False)

        obj = WithEnum()
        decoded = WithEnum.decode(*obj.encode())
        assert decoded.color is None

    def test_invalid_enum_value_on_decode(self):
        """Decoding an int that isn't a valid enum member should raise ValueError."""
        from hashbuffers.schema import U8

        class WithEnum(HashBuffer):
            color: Color | None = Field(0, EnumType(Color), required=False)

        # Encode a raw U8 value of 99 (not in Color)
        class RawStruct(HashBuffer):
            color: int | None = Field(0, U8, required=False)

        root, store = RawStruct(color=99).encode()
        with pytest.raises(ValueError):
            WithEnum.decode(root, store)


class TestStringType:
    def test_roundtrip(self):
        class WithString(HashBuffer):
            name: str | None = Field(0, String, required=False)

        obj = WithString(name="hello world")
        decoded = WithString.decode(*obj.encode())
        assert decoded.name == "hello world"

    def test_empty_string(self):
        class WithString(HashBuffer):
            name: str | None = Field(0, String, required=False)

        obj = WithString(name="")
        decoded = WithString.decode(*obj.encode())
        assert decoded.name == ""

    def test_string_array(self):
        class WithStringArray(HashBuffer):
            names: t.Sequence[str] | None = Field(0, Array(String), required=False)

        obj = WithStringArray(names=["alice", "bob", "charlie"])
        decoded = WithStringArray.decode(*obj.encode())
        assert decoded.names == ["alice", "bob", "charlie"]

    def test_unicode(self):
        class WithString(HashBuffer):
            text: str | None = Field(0, String, required=False)

        obj = WithString(text="hello \u2603 snowman")
        decoded = WithString.decode(*obj.encode())
        assert decoded.text == obj.text

    def test_null_string(self):
        class WithString(HashBuffer):
            name: str | None = Field(0, String, required=False)

        obj = WithString()
        decoded = WithString.decode(*obj.encode())
        assert decoded.name is None

    def test_zero_bytes(self):
        class WithString(HashBuffer):
            name: str | None = Field(0, String, required=False)

        obj = WithString(name="hello\0world")
        decoded = WithString.decode(*obj.encode())
        assert decoded.name == obj.name

    def test_long_string_splits_at_codepoint_boundaries(self):
        """A schema-level String must use UTF-8-aware chunking.

        The chunking itself is exercised in depth by tests/arrays/test_build.py;
        this only checks that the schema type is wired to that builder.
        """

        class WithString(HashBuffer):
            text: str | None = Field(0, String, required=False)

        value = "😀" * ((ec.SIZE_MAX // 4) + 2)
        root, store = WithString(text=value).encode()

        block = ec.Block.decode(root)
        assert isinstance(block.body, ec.Table)
        member = block.body.slots[0].decode()
        assert isinstance(member, ec.Array)
        tree = LinkTree(member, store.fetch, ec.EntryType.DATA)
        leaves: list[bytes] = []
        for _, leaf in tree.collect_leaves():
            assert isinstance(leaf, ec.Data)
            leaves.append(bytes(leaf.data))

        assert len(leaves) > 1
        assert b"".join(leaves) == value.encode()
        for leaf in leaves:
            leaf.decode("utf-8")
        assert WithString.decode(root, store).text == value


class TestAdapterFieldType:
    def test_with_adapter(self):
        adapter = AdapterCodec(
            encode=lambda s: s.encode("utf-8"),
            decode=lambda b: b.decode("utf-8"),
        )
        adapter_field = AdapterFieldType(BytestringType(), adapter)
        bat = TableArrayType(adapter_field)
        tree = bat.encode(["hello", "world"])
        assert list(bat.decode(tree.root, tree.outlinks.fetch)) == ["hello", "world"]


class TestBoolAdapter:
    def test_true(self):
        class WithBool(HashBuffer):
            flag: bool | None = Field(0, Bool, required=False)

        obj = WithBool(flag=True)
        decoded = WithBool.decode(*obj.encode())
        assert decoded.flag is True

    def test_false(self):
        class WithBool(HashBuffer):
            flag: bool | None = Field(0, Bool, required=False)

        obj = WithBool(flag=False)
        decoded = WithBool.decode(*obj.encode())
        assert decoded.flag is False

    def test_bool_array(self):
        class WithBoolArray(HashBuffer):
            flags: t.Sequence[bool] | None = Field(0, Array(Bool), required=False)

        obj = WithBoolArray(flags=[True, False, True, True])
        decoded = WithBoolArray.decode(*obj.encode())
        assert decoded.flags == [True, False, True, True]

    def test_invalid_bool_rejected(self):
        """bool is a sealed enum: only 0 and 1 are valid."""

        class RawStruct(HashBuffer):
            flag: int | None = Field(0, U8, required=False)

        root, store = RawStruct(flag=2).encode()

        class WithBool(HashBuffer):
            flag: bool | None = Field(0, Bool, required=False)

        with pytest.raises(ValueError, match="boolean"):
            WithBool.decode(root, store)
