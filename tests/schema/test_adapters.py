"""Tests for adapter types: Bool, String, EnumType."""

import typing as t
from enum import IntEnum

import pytest

from hashbuffers.schema import (
    U8,
    U16,
    Array,
    Bool,
    EnumType,
    Field,
    HashBuffer,
    String,
)

# --- IntEnum support ---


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


# --- String type ---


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


# --- Bool adapter ---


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
