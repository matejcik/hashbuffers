import struct
import typing as t
from dataclasses import dataclass

import typing_extensions as tx

from .. import codec as ec
from ..util import bit_length
from .common import FetchFn, FieldType, FixedFieldType


@dataclass(frozen=True)
class FixedPrimitiveInt(FixedFieldType[int]):
    size: int
    signed: bool

    def get_size(self) -> int:
        return self.size

    def get_alignment(self) -> int:
        return min(self.size, 4)

    def encode_bytes(self, value: int) -> bytes:
        return value.to_bytes(self.size, "little", signed=self.signed)

    def decode_bytes(self, data: tx.Buffer) -> int:
        data = memoryview(data)
        if len(data) != self.size:
            raise ValueError(f"Expected {self.size} bytes, got {len(data)} bytes")
        return int.from_bytes(data, "little", signed=self.signed)


@dataclass(frozen=True)
class PrimitiveInt(FieldType[int]):
    fixed_field: FixedPrimitiveInt

    @classmethod
    def new(cls, size: int, signed: bool) -> t.Self:
        return cls(FixedPrimitiveInt(size, signed))

    @property
    def size(self) -> int:
        return self.fixed_field.size

    @property
    def signed(self) -> bool:
        return self.fixed_field.signed

    def as_fixed(self) -> FixedPrimitiveInt:
        return self.fixed_field

    def encode(self, value: int) -> ec.BlockTree:
        encoded_size = (bit_length(value, self.signed) + 7) // 8
        if encoded_size > self.fixed_field.size:
            raise OverflowError(
                f"Value {value} is too large to fit in a {self.fixed_field.size} byte field"
            )
        value_bytes = value.to_bytes(encoded_size, "little", signed=self.signed)
        return ec.BlockTree(ec.Data(data=memoryview(value_bytes), align=1, stride=1))

    def decode(self, entry: ec.Array, fetch: FetchFn) -> int:
        if not isinstance(entry, ec.Data):
            raise ValueError(f"Expected Data, got {type(entry)}")
        if entry.align != 1 or entry.stride != 1:
            raise ValueError(f"Expected Data with align=1 and stride=1, got {entry}")
        if len(entry.data) > self.fixed_field.size:
            raise ValueError(
                f"Compact encoding of {len(entry.data)} bytes is longer than "
                f"the {self.fixed_field.size}-byte type"
            )
        return int.from_bytes(entry.data, "little", signed=self.signed)

    def is_outlinkable(self) -> bool:
        return False


@dataclass(frozen=True)
class FixedPrimitiveFloat(FixedFieldType[float]):
    size: int

    def get_size(self) -> int:
        return self.size

    def get_alignment(self) -> int:
        return 4

    @property
    def format(self) -> str:
        return "<f" if self.size == 4 else "<d"

    def encode_bytes(self, value: float) -> bytes:
        return struct.pack(self.format, value)

    def decode_bytes(self, data: tx.Buffer) -> float:
        data = memoryview(data)
        if len(data) != self.size:
            raise ValueError(f"Expected {self.size} bytes, got {len(data)} bytes")
        return struct.unpack(self.format, data)[0]


@dataclass(frozen=True)
class PrimitiveFloat(FieldType[float]):
    fixed_field: FixedPrimitiveFloat

    @classmethod
    def new(cls, size: int) -> t.Self:
        return cls(FixedPrimitiveFloat(size))

    @property
    def size(self) -> int:
        return self.fixed_field.size

    def as_fixed(self) -> FixedPrimitiveFloat:
        return self.fixed_field

    def encode(self, value: float) -> ec.BlockTree:
        value_bytes = self.fixed_field.encode_bytes(value)
        return ec.BlockTree(
            ec.Data(data=memoryview(value_bytes), align=4, stride=self.size)
        )

    def configure(self, entry: ec.Array) -> None:
        if not isinstance(entry, ec.Data):
            raise ValueError(f"Expected Data, got {type(entry)}")
        entry.stride = self.size

    def decode(self, entry: ec.Array, fetch: FetchFn) -> float:
        if not isinstance(entry, ec.Data):
            raise ValueError(f"Expected Data, got {type(entry)}")
        if entry.align != 4 or entry.stride != self.size or len(entry) != 1:
            raise ValueError(
                f"Expected DATA4 of one element of {self.size} bytes, "
                f"got align={entry.align}, stride={entry.stride}, and {entry.byte_size()} bytes"
            )
        return self.fixed_field.decode_bytes(entry.data)

    def is_outlinkable(self) -> bool:
        return False


U8 = PrimitiveInt.new(1, False)
U16 = PrimitiveInt.new(2, False)
U32 = PrimitiveInt.new(4, False)
U64 = PrimitiveInt.new(8, False)
I8 = PrimitiveInt.new(1, True)
I16 = PrimitiveInt.new(2, True)
I32 = PrimitiveInt.new(4, True)
I64 = PrimitiveInt.new(8, True)
F32 = PrimitiveFloat.new(4)
F64 = PrimitiveFloat.new(8)
