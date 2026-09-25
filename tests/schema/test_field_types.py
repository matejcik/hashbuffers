"""Tests for primitive type encoding: signed/unsigned edges, floats, inline boundaries."""

import math

import pytest

from hashbuffers import codec as ec
from hashbuffers.schema import (
    F32,
    F64,
    I8,
    I16,
    I64,
    U8,
    U16,
    U64,
    Field,
    HashBuffer,
)

from .conftest import decode

# --- Schema classes ---


class SignedEdges(HashBuffer):
    i8_min: int | None = Field(0, I8, required=False)
    i8_max: int | None = Field(1, I8, required=False)
    i16_min: int | None = Field(2, I16, required=False)
    i64_big: int | None = Field(3, I64, required=False)


class UnsignedEdges(HashBuffer):
    u8_max: int | None = Field(0, U8, required=False)
    u64_max: int | None = Field(1, U64, required=False)
    inline_boundary: int | None = Field(2, U16, required=False)


class FloatStruct(HashBuffer):
    f64_val: float | None = Field(0, F64, required=False)
    f32_val: float | None = Field(1, F32, required=False)


# --- Signed edge cases ---


class TestSignedEdgeCases:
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

    # def test_inline_boundary_signed(self):
    #     """I16 uses INLINE when it fits in 13 bits, otherwise SPAN2."""
    #     obj = SignedEdges(i16_min=-4096)
    #     sb = obj.encode(store)
    #     table = TableBlock.decode(sb)
    #     assert table.vtable[2].type == TableEntryType.INLINE

    #     obj2 = SignedEdges(i16_min=-4097)
    #     sb2 = obj2.encode(store)
    #     table2 = TableBlock.decode(sb2)
    #     assert table2.vtable[2].type == TableEntryType.SPAN2


# --- Unsigned edge cases ---


class TestUnsignedEdgeCases:
    def test_u8_255(self, store):
        obj = UnsignedEdges(u8_max=255)
        decoded = UnsignedEdges.decode(*obj.encode())
        assert decoded.u8_max == 255

    def test_u64_max(self):
        obj = UnsignedEdges(u64_max=2**64 - 1)
        decoded = UnsignedEdges.decode(*obj.encode())
        assert decoded.u64_max == 2**64 - 1

    # def test_inline_boundary_unsigned(self, store):
    #     """U16 uses INLINE when it fits in 13 bits, otherwise SPAN2."""
    #     obj = UnsignedEdges(inline_boundary=8191)
    #     sb = obj.encode(store)
    #     table = TableBlock.decode(sb)
    #     assert table.vtable[2].type == TableEntryType.INLINE

    #     obj2 = UnsignedEdges(inline_boundary=8192)
    #     sb2 = obj2.encode(store)
    #     table2 = TableBlock.decode(sb2)
    #     assert table2.vtable[2].type == TableEntryType.SPAN2


# --- Float edge cases ---


class TestFloatEdges:
    def test_f64_roundtrip(self, store):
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


# --- Out-of-range primitive values ---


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

    def test_wrong_type_for_primitive(self):
        class S(HashBuffer):
            v: int | None = Field(0, U8)

        with pytest.raises(Exception):
            S(v="hello").encode()  # type: ignore[arg-type]
