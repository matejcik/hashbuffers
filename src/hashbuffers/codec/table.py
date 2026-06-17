from __future__ import annotations

import abc
import typing as t
from dataclasses import dataclass
from enum import IntEnum

from ..util import align_up, bit_length
from .base import SIZE_MAX, Block, BlockType, Tagged16
from .links import Link


class TableEntryType(IntEnum):
    NULL = 0b000
    INLINE = 0b001
    DIRECT4 = 0b010
    DIRECT8 = 0b011
    BLOCK = 0b100
    LINK = 0b101

    def is_pointer(self) -> bool:
        return self in (
            TableEntryType.DIRECT4,
            TableEntryType.DIRECT8,
            TableEntryType.BLOCK,
            TableEntryType.LINK,
        )


@dataclass
class TableEntryRaw:
    type: TableEntryType
    offset: int

    @classmethod
    def decode(cls, data: bytes) -> t.Self:
        tagged = Tagged16.decode(data)
        return cls(TableEntryType(tagged.parameters), tagged.number)

    def encode(self) -> bytes:
        return Tagged16(self.type.value, self.offset).encode()


class TableEntry(abc.ABC):
    TYPES: t.ClassVar[tuple[TableEntryType, ...]]
    TYPE_MAP: t.ClassVar[dict[TableEntryType, type[TableEntry]]] = {}

    def __init_subclass__(cls, **kwargs: t.Any) -> None:
        super().__init_subclass__(**kwargs)
        if hasattr(cls, "TYPES"):
            for type in cls.TYPES:
                cls.TYPE_MAP[type] = cls

    @abc.abstractmethod
    def size(self) -> int:
        raise NotImplementedError

    @abc.abstractmethod
    def to_entry_raw(self, offset: int) -> TableEntryRaw:
        raise NotImplementedError

    @abc.abstractmethod
    def encode(self) -> bytes:
        raise NotImplementedError

    @classmethod
    @abc.abstractmethod
    def from_table(cls, table: TableBlock, entry_raw: TableEntryRaw) -> t.Self:
        raise NotImplementedError

    @classmethod
    @abc.abstractmethod
    def validate(cls, table: TableBlock, entry_raw: TableEntryRaw) -> None:
        raise NotImplementedError

    @classmethod
    @abc.abstractmethod
    def size_of(cls, table: TableBlock, entry_raw: TableEntryRaw) -> int:
        raise NotImplementedError


class IntValue(abc.ABC):
    @abc.abstractmethod
    def to_int(self, size: int, signed: bool) -> int:
        raise NotImplementedError

    @classmethod
    @abc.abstractmethod
    def from_int(cls, value: int, signed: bool) -> t.Self:
        raise NotImplementedError


class InlineEntryBase(TableEntry):
    def size(self) -> int:
        return 0

    @classmethod
    def size_of(cls, table: TableBlock, entry_raw: TableEntryRaw) -> int:
        return 0

    @classmethod
    def validate(cls, table: TableBlock, entry_raw: TableEntryRaw) -> None:
        # nothing to validate
        return

    def encode(self) -> bytes:
        return b""


@dataclass
class InlineIntEntry(InlineEntryBase, IntValue):
    value: int

    TYPES = (TableEntryType.INLINE,)

    @staticmethod
    def fits(value: int, signed: bool) -> bool:
        if not signed and value < 0:
            return False
        return bit_length(value, signed) <= 13

    @classmethod
    def from_int(cls, value: int, signed: bool) -> t.Self:
        if not cls.fits(value, signed):
            raise ValueError(f"Value {value} is too large for inline int")
        return cls(value & SIZE_MAX)

    def to_int(self, size: int, signed: bool) -> int:
        if signed:
            BIT13 = 1 << 12
            return self.value - (BIT13 << 1) if self.value & BIT13 else self.value
        return self.value

    def to_entry_raw(self, offset: int) -> TableEntryRaw:
        return TableEntryRaw(TableEntryType.INLINE, self.value & SIZE_MAX)

    @classmethod
    def from_table(cls, table: TableBlock, entry_raw: TableEntryRaw) -> t.Self:
        assert entry_raw.type == TableEntryType.INLINE
        return cls(entry_raw.offset)


class NullEntry(InlineEntryBase):
    TYPES = (TableEntryType.NULL,)

    def to_entry_raw(self, offset: int) -> TableEntryRaw:
        return TableEntryRaw(TableEntryType.NULL, 0)

    @classmethod
    def from_table(cls, table: TableBlock, entry_raw: TableEntryRaw) -> NullEntry:
        assert entry_raw.type == TableEntryType.NULL
        return NULL_ENTRY


NULL_ENTRY = NullEntry()


@dataclass
class DirectFixedEntry(TableEntry, IntValue):
    data: bytes

    TYPES = TableEntryType.DIRECT4, TableEntryType.DIRECT8

    DIRECT_SIZES: t.ClassVar[dict[TableEntryType, int]] = {
        TableEntryType.DIRECT4: 4,
        TableEntryType.DIRECT8: 8,
    }

    def __post_init__(self) -> None:
        if len(self.data) not in self.DIRECT_SIZES.values():
            raise ValueError(f"Invalid data size: {len(self.data)} (must be 4 or 8)")

    def size(self) -> int:
        return len(self.data)

    def to_entry_raw(self, offset: int) -> TableEntryRaw:
        for typ, length in self.DIRECT_SIZES.items():
            if len(self.data) == length:
                return TableEntryRaw(typ, offset)
        # should not have been possible to construct this entry
        raise RuntimeError("Unsupported direct size")

    @classmethod
    def size_of(cls, table: TableBlock, entry_raw: TableEntryRaw) -> int:
        try:
            return cls.DIRECT_SIZES[entry_raw.type]
        except KeyError:
            raise ValueError(f"Unsupported direct type: {entry_raw.type}") from None

    @classmethod
    def validate(cls, table: TableBlock, entry_raw: TableEntryRaw) -> None:
        # nothing to validate
        return

    @classmethod
    def from_table(cls, table: TableBlock, entry_raw: TableEntryRaw) -> t.Self:
        size = cls.size_of(table, entry_raw)
        data = table.get_heap_data(entry_raw.offset, size)
        return cls(bytes(data))

    @classmethod
    def from_int(cls, value: int, signed: bool) -> t.Self:
        if not signed and value < 0:
            raise OverflowError(f"Value {value} is negative for signed type")
        if bit_length(value, signed) > 32:
            return cls(value.to_bytes(8, "little", signed=signed))
        return cls(value.to_bytes(4, "little", signed=signed))

    def to_int(self, size: int, signed: bool) -> int:
        if size == 1 or (size < 8 and len(self.data) == 8):
            raise ValueError(
                f"Encoding too big (using {len(self.data)} bytes for {size} bytes type)"
            )
        return int.from_bytes(self.data, "little", signed=signed)

    def encode(self) -> bytes:
        return self.data


@dataclass
class LinkEntry(TableEntry):
    link: Link

    TYPES = (TableEntryType.LINK,)

    def size(self) -> int:
        return Link.SIZE

    def to_entry_raw(self, offset: int) -> TableEntryRaw:
        return TableEntryRaw(TableEntryType.LINK, offset)

    @classmethod
    def from_table(cls, table: TableBlock, entry_raw: TableEntryRaw) -> t.Self:
        assert entry_raw.type == TableEntryType.LINK
        data = table.get_heap_data(entry_raw.offset, Link.SIZE)
        return cls(Link.decode(bytes(data)))

    @classmethod
    def size_of(cls, table: TableBlock, entry_raw: TableEntryRaw) -> int:
        return Link.SIZE

    @classmethod
    def validate(cls, table: TableBlock, entry_raw: TableEntryRaw) -> None:
        cls.from_table(table, entry_raw).link.validate()

    def encode(self) -> bytes:
        return self.link.encode()


@dataclass
class BlockEntry(TableEntry):
    block: Block

    TYPES = (TableEntryType.BLOCK,)

    def size(self) -> int:
        return self.block.size

    def to_entry_raw(self, offset: int) -> TableEntryRaw:
        return TableEntryRaw(TableEntryType.BLOCK, offset)

    @classmethod
    def from_table(cls, table: TableBlock, entry_raw: TableEntryRaw) -> t.Self:
        from . import decode_block

        assert entry_raw.type == TableEntryType.BLOCK
        data = table.get_heap_data(entry_raw.offset)
        return cls(decode_block(bytes(data), exact=False))

    @classmethod
    def size_of(cls, table: TableBlock, entry_raw: TableEntryRaw) -> int:
        table._check_bounds(entry_raw.offset, 2)
        header_bytes = table.get_heap_data(entry_raw.offset, 2)
        _, size = BlockType.decode(header_bytes)
        return size

    @classmethod
    def validate(cls, table: TableBlock, entry_raw: TableEntryRaw) -> None:
        from . import get_decoder_class

        assert entry_raw.type == TableEntryType.BLOCK
        data = table.get_heap_data(entry_raw.offset)
        block_type, size = BlockType.decode(data[:2])
        decoder = get_decoder_class(block_type)
        block = decoder._decode_without_validation(data[:size])
        if isinstance(block, TableBlock) and block.depth >= table.depth:
            raise ValueError(
                f"Embedded TABLE depth {block.depth} is not less than "
                f"enclosing TABLE depth {table.depth}"
            )
        cls.from_table(table, entry_raw).block.validate()

    def encode(self) -> bytes:
        return self.block.encode()


@dataclass
class TableBlock(Block):
    size: int
    depth: int
    vtable: list[TableEntryRaw]
    heap: bytes

    BLOCK_TYPE = BlockType.TABLE

    # maximum nesting depth of embedded TABLE sub-blocks (3-bit countdown field)
    DEPTH_MAX: t.ClassVar[int] = 7
    # block header + vtable header + one entry = 6 bytes overhead
    HEAP_MAX_SIZE: t.ClassVar[int] = SIZE_MAX - 6
    ENTRY_ALIGNMENT: t.ClassVar[int] = 4

    def compute_size(self) -> int:
        return self.heap_start(len(self.vtable)) + len(self.heap)

    def element_count(self) -> int:
        return len(self.vtable)

    @classmethod
    def build(cls, depth: int, vtable: list[TableEntryRaw], heap: bytes) -> t.Self:
        new = cls(BlockType.TABLE, 0, depth, vtable, heap)
        new.size = new.compute_size()
        return new

    @staticmethod
    def heap_start(vtable_count: int) -> int:
        return 4 + 2 * vtable_count

    def get_heap_data(self, offset: int, length: int | None = None) -> bytes:
        heap_start = self.heap_start(len(self.vtable))
        if length is None:
            length = self.size - offset
        if offset < heap_start or length < 0 or offset + length > self.size:
            raise ValueError("Heap read out of bounds")
        offset -= heap_start
        return self.heap[offset : offset + length]

    def _encode_without_validation(self) -> bytes:
        w = self._start_encode()
        vtable_header = Tagged16(self.depth, len(self.vtable))
        w.write(vtable_header.encode())
        for entry in self.vtable:
            w.write(entry.encode())
        w.write(self.heap)
        return w.getvalue()

    def _check_bounds(self, offset: int, length: int) -> None:
        heap_start = self.heap_start(len(self.vtable))
        start_offset = offset
        end_offset = start_offset + length
        if not heap_start <= start_offset <= end_offset <= self.size:
            raise ValueError("Heap read out of bounds")
        if start_offset % self.ENTRY_ALIGNMENT != 0:
            raise ValueError(
                f"Offset {start_offset} is not {self.ENTRY_ALIGNMENT}-aligned"
            )

    def get_entry(self, index: int) -> TableEntry:
        if index < 0:
            raise IndexError("Negative index")
        if index >= len(self.vtable):
            return NULL_ENTRY
        entry_raw = self.vtable[index]
        cls = TableEntry.TYPE_MAP[entry_raw.type]
        return cls.from_table(self, entry_raw)

    def _validate_layout(self, entry: TableEntryRaw, cursor: int) -> int:
        if not entry.type.is_pointer():
            return cursor
        next_offset = align_up(cursor, 4)
        if entry.offset != next_offset:
            raise ValueError(
                f"Heap entry at offset {entry.offset} violates layout "
                f"(expected offset {next_offset})"
            )
        entry_size = TableEntry.TYPE_MAP[entry.type].size_of(self, entry)
        self._check_bounds(entry.offset, entry_size)
        return next_offset + entry_size

    def validate(self) -> None:
        super().validate()
        heap_start = self.heap_start(len(self.vtable))
        if self.size < 4:
            raise ValueError("TABLE block must be at least 4 bytes")
        if self.depth > self.DEPTH_MAX:
            raise ValueError(
                f"TABLE depth {self.depth} exceeds maximum {self.DEPTH_MAX}"
            )
        if heap_start > self.size:
            raise ValueError(
                f"Entry count overflows block: heap_start {heap_start} > size {self.size}"
            )

        cursor = heap_start
        for entry in self.vtable:
            cursor = self._validate_layout(entry, cursor)
            TableEntry.TYPE_MAP[entry.type].validate(self, entry)

        if cursor != self.size:
            raise ValueError(
                f"Heap has trailing padding: cursor {cursor} != size {self.size}"
            )

    @classmethod
    def _decode_without_validation(cls, data: bytes) -> t.Self:
        r, size = cls._start_decode(data)
        vtable_header = Tagged16.decode(r.read_exact(2))
        depth = vtable_header.parameters
        vtable_r = r.child(vtable_header.number * 2)
        vtable = [
            TableEntryRaw.decode(vtable_r.read_exact(2))
            for _ in range(vtable_header.number)
        ]
        vtable_r.done()
        heap = r.read_until(size)
        r.done()
        return cls(cls.BLOCK_TYPE, size, depth, vtable, heap)

    def __len__(self) -> int:
        return self.element_count()

    @t.overload
    def __getitem__(self, index: int) -> TableEntry: ...
    @t.overload
    def __getitem__(self, index: slice) -> t.Sequence[TableEntry]: ...

    def __getitem__(self, index: int | slice) -> TableEntry | t.Sequence[TableEntry]:
        if isinstance(index, int):
            return self.get_entry(index)
        else:
            start, stop, step = index.indices(self.element_count())
            return [self.get_entry(i) for i in range(start, stop, step)]

    def __iter__(self) -> t.Iterator[TableEntry]:
        for entry_raw in self.vtable:
            cls = TableEntry.TYPE_MAP[entry_raw.type]
            yield cls.from_table(self, entry_raw)
