import struct
from dataclasses import dataclass

from ..codec.table import DirectFixedEntry, InlineIntEntry, IntValue, TableEntry
from ..store import BlockStore
from ..util import bit_length
from .common import FixedFieldType


@dataclass(frozen=True)
class PrimitiveInt(FixedFieldType[int]):
    size: int
    signed: bool

    def get_size(self) -> int:
        return self.size

    def get_alignment(self) -> int:
        return min(self.size, 4)

    def encode_bytes(self, value: int) -> bytes:
        return value.to_bytes(self.size, "little", signed=self.signed)

    def decode_bytes(self, data: bytes) -> int:
        return int.from_bytes(data, "little", signed=self.signed)

    def encode(self, value: int, store: BlockStore) -> TableEntry:
        if bit_length(value, self.signed) > self.size * 8:
            ltr = "I" if self.signed else "U"
            n = self.size * 8
            type_name = f"{ltr}{n}"
            raise OverflowError(f"Value {value} is too large for {type_name}")

        if InlineIntEntry.fits(value, self.signed):
            return InlineIntEntry.from_int(value, self.signed)
        return DirectFixedEntry.from_int(value, self.signed)

    def decode(self, entry: TableEntry, store: BlockStore) -> int:
        if not isinstance(entry, IntValue):
            raise ValueError(f"Expected IntValue, got {type(entry)}")
        return entry.to_int(self.size, self.signed)


@dataclass(frozen=True)
class PrimitiveFloat(FixedFieldType[float]):
    size: int

    def get_size(self) -> int:
        return self.size

    def get_alignment(self) -> int:
        return min(self.size, 4)

    @property
    def format(self) -> str:
        return "<f" if self.size == 4 else "<d"

    def encode_bytes(self, value: float) -> bytes:
        return struct.pack(self.format, value)

    def decode_bytes(self, data: bytes) -> float:
        return struct.unpack(self.format, data)[0]

    def encode(self, value: float, store: BlockStore) -> TableEntry:
        return DirectFixedEntry(self.encode_bytes(value))

    def decode(self, entry: TableEntry, store: BlockStore) -> float:
        if not isinstance(entry, DirectFixedEntry):
            raise ValueError(f"Expected DirectFixedEntry, got {type(entry)}")
        return self.decode_bytes(entry.data)


U8 = PrimitiveInt(1, False)
U16 = PrimitiveInt(2, False)
U32 = PrimitiveInt(4, False)
U64 = PrimitiveInt(8, False)
I8 = PrimitiveInt(1, True)
I16 = PrimitiveInt(2, True)
I32 = PrimitiveInt(4, True)
I64 = PrimitiveInt(8, True)
F32 = PrimitiveFloat(4)
F64 = PrimitiveFloat(8)
