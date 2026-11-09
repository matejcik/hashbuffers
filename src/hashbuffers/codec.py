"""Block codec: entries, arrays, blocks, and struct/table fitting.

A block is a 4-byte header (tagged entry plus a type-specific field) followed
by a headerless array payload. ``entry.value`` is the payload size.
"""

import abc
import hashlib
import typing as t
from dataclasses import dataclass, field
from enum import IntEnum
from io import BytesIO

import typing_extensions as tx

from .util import align_up


class Reader(BytesIO):
    def __init__(self, data: tx.Buffer):
        super().__init__(data)

    def __len__(self) -> int:
        return len(self.getbuffer())

    def read_exact(self, n: int) -> bytes:
        data = self.read(n)
        if len(data) != n:
            assert self.is_done()
            raise EOFError(f"Expected {n} bytes, got {len(data)}")
        return data

    def read_until(self, offset: int) -> bytes:
        if offset < self.tell():
            raise IOError(f"Offset {offset} is before current position {self.tell()}")
        data = self.read(offset - self.tell())
        if self.tell() != offset:
            assert self.is_done()
            raise EOFError(
                f"Expected to read to offset {offset}, stopped at {self.tell()}"
            )
        return data

    def read_uint(self, n: int) -> int:
        return int.from_bytes(self.read_exact(n), "little")

    def is_done(self) -> bool:
        return self.tell() == len(self)

    def done(self) -> None:
        if not self.is_done():
            raise IOError("Unparsed trailing data")


def check_bounds(value: int, min: int, max: int) -> None:
    if not min <= value <= max:
        raise ValueError(f"Value {value} is out of bounds ({min}-{max})")


T = t.TypeVar("T", bound="Array")
E = t.TypeVar("E")

VALUE_BITS = 13
VALUE_MASK = (1 << VALUE_BITS) - 1
VALUE_MAX = VALUE_MASK

NESTING_DEPTH_MAX = 16
DESCENT_DEPTH_MAX = 5

BLOCK_MAX = 1 << VALUE_BITS  # 8192

# TABLE block header metadata is a `struct_id`. Values 0xff00-0xffff are
# reserved for the codec: 0xffff means "not specified", 0xff00-0xfffe MUST NOT
# be used.
STRUCT_ID_UNSPECIFIED = 0xFFFF
STRUCT_ID_RESERVED_MIN = 0xFF00

# LINKS block header metadata (top to bottom bits): `leaf_type` (3 bits),
# `descent_depth` (3 bits), reserved (10 bits, MUST be zero).
LINKS_LEAF_TYPE_BITS = 3
LINKS_DESCENT_DEPTH_BITS = 3
LINKS_RESERVED_BITS = 10
LINKS_RESERVED_MASK = (1 << LINKS_RESERVED_BITS) - 1
LINKS_DESCENT_DEPTH_MASK = (1 << LINKS_DESCENT_DEPTH_BITS) - 1
LINKS_LEAF_TYPE_MASK = (1 << LINKS_LEAF_TYPE_BITS) - 1
LINKS_DESCENT_DEPTH_SHIFT = LINKS_RESERVED_BITS
LINKS_LEAF_TYPE_SHIFT = LINKS_RESERVED_BITS + LINKS_DESCENT_DEPTH_BITS

# max size of a field is 8192 - 4 bytes (block header),
# so that max total size of a block is 8192, allowing
# the user to allocate a fixed 8192 buffer
SIZE_MAX = (1 << VALUE_BITS) - 4
assert SIZE_MAX <= VALUE_MAX


def block_digest(block_bytes: bytes) -> bytes:
    return hashlib.sha256(block_bytes).digest()


class EntryType(IntEnum):
    NULL = 0b000
    TABLE = 0b001
    LINKS = 0b010
    RESERVED = 0b011

    DATA1 = 0b100
    DATA2 = 0b101
    DATA4 = 0b110
    RESERVED_DATA8 = 0b111

    @property
    def align(self) -> int:
        return ENTRY_TYPE_ALIGN_TABLE[self]

    def is_reserved(self) -> bool:
        return self in (EntryType.RESERVED, EntryType.RESERVED_DATA8)


ENTRY_TYPE_ALIGN_TABLE: dict[EntryType, int] = {
    EntryType.NULL: 1,
    EntryType.TABLE: 4,
    EntryType.LINKS: 4,
    EntryType.DATA1: 1,
    EntryType.DATA2: 2,
    EntryType.DATA4: 4,
    EntryType.RESERVED: 1,
    EntryType.RESERVED_DATA8: 1,
}

LEAF_TYPES: frozenset[EntryType] = frozenset(
    {EntryType.TABLE, EntryType.DATA1, EntryType.DATA2, EntryType.DATA4}
)


@dataclass
class Entry:
    type: EntryType
    value: int

    def __post_init__(self) -> None:
        if not 0 <= self.value <= VALUE_MAX:
            raise ValueError(f"Value {self.value} is out of bounds (0-{VALUE_MAX})")

    @property
    def align(self) -> int:
        return self.type.align

    @classmethod
    def from_int(cls, num: int) -> t.Self:
        type = EntryType(num >> VALUE_BITS)
        value = num & VALUE_MASK
        return cls(type, value)

    @classmethod
    def decode(cls, data: tx.Buffer) -> t.Self:
        r = Reader(data)
        return cls.read(r)

    @classmethod
    def read(cls, reader: Reader) -> t.Self:
        return cls.from_int(reader.read_uint(2))

    def encode(self) -> bytes:
        num = self.type.value << VALUE_BITS | self.value
        return num.to_bytes(2, "little")

    def with_value(self, value: int) -> t.Self:
        return self.__class__(self.type, value)


@dataclass
class BlockHeader:
    entry: Entry
    metadata: int

    @property
    def data_size(self) -> int:
        return self.entry.value

    @classmethod
    def read(cls, reader: Reader) -> tx.Self:
        entry = Entry.read(reader)
        metadata = reader.read_uint(2)
        return cls(entry, metadata)

    @classmethod
    def decode(cls, data: tx.Buffer) -> tx.Self:
        r = Reader(data)
        return cls.read(r)

    def encode(self) -> bytes:
        entry_bytes = self.entry.encode()
        metadata_bytes = self.metadata.to_bytes(2, "little")
        return entry_bytes + metadata_bytes


@dataclass(frozen=True)
class Link:
    digest: bytes
    limit: int

    SIZE: t.ClassVar[int] = 36

    def __post_init__(self) -> None:
        if len(self.digest) != 32:
            raise ValueError("Invalid digest length")
        check_bounds(self.limit, 1, 0xFFFF_FFFF)

    @classmethod
    def read(cls, reader: Reader) -> t.Self:
        digest = reader.read_exact(32)
        limit = reader.read_uint(4)
        return cls(digest, limit)

    @classmethod
    def decode(cls, data: bytes) -> t.Self:
        r = Reader(data)
        new = cls.read(r)
        r.done()
        return new

    def encode(self) -> bytes:
        limit_bytes = self.limit.to_bytes(4, "little")
        return self.digest + limit_bytes


class Array(t.Sequence[E]):
    ENTRY_TYPES: t.ClassVar[t.Collection[EntryType]]

    _SUBCLASSES: t.ClassVar[dict[EntryType, type[t.Self]]] = {}

    def __init_subclass__(cls) -> None:
        for entry_type in cls.ENTRY_TYPES:
            cls._SUBCLASSES[entry_type] = cls

    @abc.abstractmethod
    def __len__(self) -> int:
        raise NotImplementedError

    def element_count(self) -> int:
        return len(self)

    def get_align(self) -> int:
        return self.entry_type().align

    def get_nesting_depth(self) -> int:
        return 0

    @abc.abstractmethod
    def validate(self) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def encode_into(self, writer: t.BinaryIO) -> int:
        raise NotImplementedError

    def encode(self) -> bytes:
        w = BytesIO()
        self.encode_into(w)
        return w.getvalue()

    @abc.abstractmethod
    def byte_size(self) -> int:
        raise NotImplementedError

    def entry_type(self) -> EntryType:
        return next(iter(self.ENTRY_TYPES))

    @abc.abstractmethod
    def block_header_field(self) -> int:
        raise NotImplementedError

    def block_header(self) -> BlockHeader:
        entry = Entry(self.entry_type(), self.byte_size())
        return BlockHeader(entry, self.block_header_field())

    @classmethod
    @abc.abstractmethod
    def decode_impl(cls, entry: Entry, data: tx.Buffer, depth: int) -> t.Self:
        raise NotImplementedError

    @classmethod
    def decode(cls, entry: Entry, data: tx.Buffer, depth: int) -> t.Self:
        return cls._SUBCLASSES[entry.type].decode_impl(entry, data, depth)

    @t.overload
    def __getitem__(self, index: int) -> E: ...
    @t.overload
    def __getitem__(self, index: slice) -> t.Sequence[E]: ...

    def __getitem__(self, index: int | slice) -> E | t.Sequence[E]:
        if isinstance(index, int):
            seq = self.getitem_impl(slice(index, index + 1 or None))
            return seq[0]
        else:
            return self.getitem_impl(index)

    @abc.abstractmethod
    def getitem_impl(self, index: slice) -> t.Sequence[E]:
        raise NotImplementedError


@dataclass(kw_only=True)
class Data(Array[memoryview]):
    align: int
    stride: int
    data: memoryview

    ENTRY_TYPES = (EntryType.DATA1, EntryType.DATA2, EntryType.DATA4)

    ALIGN_TO_TYPE: t.ClassVar[dict[int, EntryType]] = {
        1: EntryType.DATA1,
        2: EntryType.DATA2,
        4: EntryType.DATA4,
    }

    def __len__(self) -> int:
        return len(self.data) // self.stride

    def validate(self) -> None:
        if not 0 < self.stride <= SIZE_MAX:
            raise ValueError(f"Stride {self.stride} is out of bounds (0-{SIZE_MAX})")
        if self.align not in self.ALIGN_TO_TYPE:
            raise ValueError(f"Invalid align: {self.align}")
        if self.stride % self.align != 0:
            raise ValueError(
                f"Stride {self.stride} is not a multiple of align {self.align}"
            )
        if len(self.data) % self.stride != 0:
            raise ValueError(
                f"Data length {len(self.data)} is not a multiple of stride {self.stride}"
            )

    def encode_into(self, writer: t.BinaryIO) -> int:
        return writer.write(self.data)

    def byte_size(self) -> int:
        return len(self.data)

    def entry_type(self) -> EntryType:
        return self.ALIGN_TO_TYPE[self.align]

    def block_header_field(self) -> int:
        return self.stride

    @classmethod
    def decode_impl(cls, entry: Entry, data: tx.Buffer, depth: int) -> t.Self:
        # `stride` is not stored on the wire for a headerless span; the schema
        # supplies the real value. `alignment` is implied by the entry type.
        align = entry.align
        return cls(align=align, stride=align, data=memoryview(data))

    def getitem_impl(self, index: slice) -> t.Sequence[memoryview]:
        result = []
        indices = index.indices(len(self))
        for i in range(*indices):
            result.append(self.data[i * self.stride : (i + 1) * self.stride])
        return result

    @classmethod
    def empty(cls, align: int) -> t.Self:
        return cls(align=align, stride=align, data=memoryview(b""))


@dataclass
class InlineArray:
    """Helper wrapper that indicates a non-outlinkable array to the fitting algorithm."""

    array: Array

    def get_nesting_depth(self) -> int:
        return self.array.get_nesting_depth()


@dataclass
class Slot:
    entry: Entry
    body_bytes: memoryview
    depth: int
    _is_outlinkable: bool = True

    def __len__(self) -> int:
        return len(self.body_bytes)

    @property
    def align(self) -> int:
        return self.entry.align

    def is_null(self) -> bool:
        return self.entry.type is EntryType.NULL

    def is_outlinkable(self) -> bool:
        return self._is_outlinkable and len(self) > Link.SIZE

    def decode(self) -> Array | None:
        if self.entry.type is EntryType.NULL:
            if self.body_bytes:
                raise ValueError("Non-empty data for NULL entry")
            return None
        return Array.decode(self.entry, self.body_bytes, self.depth)

    @classmethod
    def null(cls) -> t.Self:
        return cls(entry=Entry(EntryType.NULL, 0), body_bytes=memoryview(b""), depth=0)

    @classmethod
    def new(cls, array: Array | InlineArray | None) -> t.Self:
        if array is None:
            return cls.null()
        if isinstance(array, InlineArray):
            array = array.array
            is_outlinkable = False
        else:
            is_outlinkable = True
        entry = Entry(array.entry_type(), array.byte_size())
        return cls(
            entry=entry,
            body_bytes=memoryview(array.encode()),
            depth=array.get_nesting_depth(),
            _is_outlinkable=is_outlinkable,
        )


@dataclass(kw_only=True)
class Table(Array[Slot]):
    depth: int
    slots: list[Slot]
    struct_id: int = STRUCT_ID_UNSPECIFIED

    ENTRY_TYPES = (EntryType.TABLE,)

    def __len__(self) -> int:
        return len(self.slots)

    def get_nesting_depth(self) -> int:
        return self.depth

    def byte_size(self) -> int:
        vtable_size = len(self.slots) * 2
        cursor = vtable_size
        for slot in self.slots:
            cursor = align_up(cursor, slot.align)
            cursor += len(slot)
        return cursor

    @classmethod
    def decode_impl(cls, entry: Entry, data: tx.Buffer, depth: int) -> t.Self:
        if not data:
            # short-circuit empty table
            return cls(depth=depth, slots=[])

        r = Reader(data)
        if not 2 <= len(r) <= SIZE_MAX:
            raise ValueError(f"Table size {len(r)} is out of bounds (2-{SIZE_MAX})")

        byte_size = len(r)

        first = Entry.read(r)
        heap_start = first.value
        if not 2 <= heap_start <= len(r):
            raise ValueError(
                f"Table heap start {heap_start} is out of bounds (2-{len(r)})"
            )
        if heap_start % 2 != 0:
            raise ValueError("Table heap start is not even")

        entries = [first]
        while r.tell() < heap_start:
            entries.append(Entry.read(r))
        assert r.tell() == heap_start, "pre-check incorrectly checks entries size"

        prev_value = heap_start
        for e in entries:
            if not prev_value <= e.value <= byte_size:
                raise ValueError(
                    f"Table entry offset {e.value} is invalid (bounds {prev_value}-{byte_size})"
                )
            prev_value = align_up(e.value, e.align)

        entries.append(Entry(EntryType.NULL, byte_size))
        slots = []
        cur_entry = entries[0]
        # loops entries+1 times. the last artificial entry is never processed as
        # cur_entry because the loop ends.
        for next_entry in entries[1:]:
            _padding = r.read_until(align_up(cur_entry.value, cur_entry.align))
            entry_data = r.read_until(next_entry.value)
            slots.append(Slot(cur_entry, memoryview(entry_data), depth - 1))
            cur_entry = next_entry

        return cls(depth=depth, slots=slots)

    def validate(self) -> None:
        if not 0 <= self.depth <= NESTING_DEPTH_MAX:
            raise ValueError(
                f"Depth {self.depth} is out of bounds (0-{NESTING_DEPTH_MAX})"
            )
        # Only nested TABLEs count towards nesting depth; a child table's depth
        # must be strictly smaller than its parent's.
        for m in self.slots:
            if m.entry.type.is_reserved():
                raise ValueError("Reserved slot in table")
            if m.entry.type is EntryType.TABLE and m.depth >= self.depth:
                raise ValueError("Nondescending depth")
            array = m.decode()
            if array is not None:
                array.validate()
        if not 0 <= self.struct_id <= 0xFFFF:
            raise ValueError(f"Struct ID {self.struct_id} is out of bounds (0-0xFFFF)")
        if STRUCT_ID_RESERVED_MIN <= self.struct_id < STRUCT_ID_UNSPECIFIED:
            raise ValueError(f"Struct ID {self.struct_id} is in the reserved range")

    def block_header_field(self) -> int:
        return self.struct_id

    def encode_into(self, writer: t.BinaryIO) -> int:
        writer_start = writer.tell()

        # pass 1: build vtable
        cursor = len(self.slots) * 2
        for member in self.slots:
            writer.write(member.entry.with_value(cursor).encode())
            cursor = align_up(cursor, member.align) + len(member.body_bytes)

        assert writer.tell() - writer_start == len(self.slots) * 2
        end_offset = cursor

        # pass 2: write data
        for member in self.slots:
            cursor = writer.tell()
            padding = align_up(cursor, member.align) - cursor
            assert 0 <= padding < 4
            writer.write(b"\0" * padding)
            writer.write(member.body_bytes)

        assert end_offset == writer.tell() - writer_start
        return end_offset

    def getitem_impl(self, index: slice) -> t.Sequence[Slot]:
        return self.slots[index]

    def get(self, index: int) -> Slot:
        if not 0 <= index < len(self):
            return Slot.null()
        return self.slots[index]

    def __iter__(self) -> t.Iterator[Slot]:
        return iter(self.slots)

    @classmethod
    def empty(cls) -> t.Self:
        return cls(depth=0, slots=[], struct_id=STRUCT_ID_UNSPECIFIED)


@dataclass(kw_only=True)
class Links(Array):
    descent_depth: int
    links: t.Sequence[Link]
    leaf_type: EntryType | None = None

    ENTRY_TYPES = (EntryType.LINKS,)

    def __len__(self) -> int:
        return len(self.links)

    def element_count(self) -> int:
        return self.links[-1].limit if self.links else 0

    def validate(self) -> None:
        # An embedded LINKS array starts its descent budget at
        # DESCENT_DEPTH_MAX; a LINKS block stores at most
        # DESCENT_DEPTH_MAX - 1 (checked in LinksBlock.validate).
        if not 0 <= self.descent_depth <= DESCENT_DEPTH_MAX:
            raise ValueError(
                f"Descent depth {self.descent_depth} is out of bounds (0-{DESCENT_DEPTH_MAX})"
            )
        if self.leaf_type is not None and self.leaf_type not in LEAF_TYPES:
            raise ValueError(f"Invalid leaf type: {self.leaf_type}")
        if not self.links:
            raise ValueError("Empty LINKS array")
        prev_limit = 0
        for link in self.links:
            if link.limit <= prev_limit:
                raise ValueError("Link limits are not ascending")
            prev_limit = link.limit

    def encode_into(self, writer: t.BinaryIO) -> int:
        nwritten = 0
        for link in self.links:
            nwritten += writer.write(link.encode())
        assert nwritten == self.byte_size()
        return nwritten

    def byte_size(self) -> int:
        return len(self.links) * Link.SIZE

    def block_header_field(self) -> int:
        if self.leaf_type is None:
            raise ValueError("LINKS block requires a leaf type")
        return (self.leaf_type << LINKS_LEAF_TYPE_SHIFT) | (
            self.descent_depth << LINKS_DESCENT_DEPTH_SHIFT
        )

    @classmethod
    def decode_impl(cls, entry: Entry, data: tx.Buffer, depth: int) -> t.Self:
        r = Reader(data)
        if len(r) % Link.SIZE != 0:
            raise ValueError("LINKS length is not a multiple of link size")
        links = []
        while not r.is_done():
            links.append(Link.read(r))
        # Embedded LINKS arrays do not store leaf type or depth; the descent
        # budget starts at DESCENT_DEPTH_MAX.
        return cls(descent_depth=DESCENT_DEPTH_MAX, links=links)

    def getitem_impl(self, index: slice) -> t.Sequence[Link]:
        return self.links[index]

    def __iter__(self) -> t.Iterator[Link]:
        return iter(self.links)

    @classmethod
    def empty(cls) -> t.Self:
        return cls(descent_depth=0, links=[])


@dataclass(frozen=True)
class OutlinkedBlock:
    link: Link
    block_bytes: bytes

    @classmethod
    def outlink(cls, array: "Array | Block") -> t.Self:
        if isinstance(array, Block):
            block = array
        else:
            block = Block.from_array(array)
        block_bytes = block.encode()
        digest = block_digest(block_bytes)
        link = Link(digest, block.body.element_count())
        return cls(link, block_bytes)


class BlockStore:
    def __init__(self, outlinks: t.Iterable[OutlinkedBlock] = ()):
        self.blocks = {}
        self.update(outlinks)

    def fetch(self, digest: bytes) -> "Block":
        return Block.decode(self.blocks[digest].block_bytes)

    def add(self, outlink: OutlinkedBlock) -> None:
        self.blocks[outlink.link.digest] = outlink

    def update(self, outlinks: t.Iterable[OutlinkedBlock] | "BlockStore") -> None:
        if isinstance(outlinks, BlockStore):
            self.blocks.update(outlinks.blocks)
        else:
            for outlink in outlinks:
                self.add(outlink)

    def extended_with(self, outlinks: "BlockStore") -> t.Self:
        new = self.__class__()
        new.blocks.update(self.blocks)
        new.blocks.update(outlinks.blocks)
        return new


@dataclass
class BlockTree:
    root: Array
    outlinks: BlockStore = field(default_factory=BlockStore)

    def extended_with(self, outlinks: BlockStore) -> t.Self:
        return self.__class__(
            root=self.root,
            outlinks=self.outlinks.extended_with(outlinks),
        )


@dataclass
class Block(t.Generic[T]):
    header: BlockHeader
    body: T

    TYPES: t.ClassVar[t.Collection[EntryType]]

    _SUBCLASSES: t.ClassVar[dict[EntryType, type[t.Self]]] = {}

    def __init_subclass__(cls) -> None:
        for entry_type in cls.TYPES:
            cls._SUBCLASSES[entry_type] = cls

    @staticmethod
    def from_array(array: T) -> "Block[T]":
        cls = Block._SUBCLASSES[array.entry_type()]
        header = array.block_header()
        if header.entry.value > SIZE_MAX:
            raise ValueError(
                f"Content size {header.entry.value} is too large to fit in a 8192 byte block"
            )
        return cls(header, array)

    @classmethod
    def _decode_without_validation(cls, header: BlockHeader, data: tx.Buffer) -> t.Self:
        assert header.entry.type in cls.TYPES
        content = Array.decode(header.entry, data, NESTING_DEPTH_MAX)
        return cls(header, t.cast(T, content))

    def validate(self) -> None:
        self.body.validate()

    def encode_into(self, writer: t.BinaryIO) -> None:
        header_bytes = self.header.encode()
        writer.write(header_bytes)
        self.body.encode_into(writer)

    def encode(self) -> bytes:
        w = BytesIO()
        self.encode_into(w)
        return w.getvalue()

    @classmethod
    def decode(cls, data: tx.Buffer) -> t.Self:
        reader = Reader(data)
        if not 4 <= len(reader) <= BLOCK_MAX:
            raise ValueError(
                f"Block size {len(reader)} is out of bounds (4-{BLOCK_MAX})"
            )
        header = BlockHeader.read(reader)
        if header.entry.type not in cls._SUBCLASSES:
            raise ValueError(f"Invalid block type: {header.entry.type}")
        if header.entry.value > SIZE_MAX:
            raise ValueError(f"Content size {header.entry.value} exceeds SIZE_MAX")
        # `entry.value` is the content size, the block header is 4 bytes
        content = reader.read_until(reader.tell() + header.entry.value)
        reader.done()
        block_cls = cls._SUBCLASSES[header.entry.type]
        block = block_cls._decode_without_validation(header, content)
        block.validate()
        return block

    def element_count(self) -> int:
        return self.body.element_count()


class DataBlock(Block[Data]):
    TYPES = (EntryType.DATA1, EntryType.DATA2, EntryType.DATA4)

    @property
    def stride(self) -> int:
        return self.body.stride

    @classmethod
    def _decode_without_validation(cls, header: BlockHeader, data: tx.Buffer) -> t.Self:
        new = super()._decode_without_validation(header, data)
        if header.metadata >> VALUE_BITS:
            raise ValueError("DATA reserved metadata bits set")
        new.body.stride = header.metadata & VALUE_MASK
        return new


class TableBlock(Block[Table]):
    TYPES = (EntryType.TABLE,)

    @classmethod
    def _decode_without_validation(cls, header: BlockHeader, data: tx.Buffer) -> t.Self:
        new = super()._decode_without_validation(header, data)
        new.body.struct_id = header.metadata
        return new


class LinksBlock(Block[Links]):
    TYPES = (EntryType.LINKS,)

    @classmethod
    def _decode_without_validation(cls, header: BlockHeader, data: tx.Buffer) -> t.Self:
        new = super()._decode_without_validation(header, data)
        metadata = header.metadata
        if metadata & LINKS_RESERVED_MASK:
            raise ValueError("LINKS reserved metadata bits set")
        leaf_type = EntryType(
            (metadata >> LINKS_LEAF_TYPE_SHIFT) & LINKS_LEAF_TYPE_MASK
        )
        new.body.leaf_type = leaf_type
        new.body.descent_depth = (
            metadata >> LINKS_DESCENT_DEPTH_SHIFT
        ) & LINKS_DESCENT_DEPTH_MASK
        return new

    def validate(self) -> None:
        super().validate()
        if len(self.body) < 2:
            raise ValueError("Links block must have at least 2 links")
        if self.body.descent_depth >= DESCENT_DEPTH_MAX:
            raise ValueError("Stored descent depth exceeds maximum")
        if self.body.leaf_type not in LEAF_TYPES:
            raise ValueError("Invalid leaf type")


def leaf_type_of(array: Array) -> EntryType:
    """The logical leaf type that a LINKS array representing `array` points to."""
    if isinstance(array, Links):
        if array.leaf_type is None:
            raise ValueError("LINKS array has no leaf type")
        return array.leaf_type
    return array.entry_type()


def _outlink_mandatory(
    elems: list[Array | InlineArray | None] | list[Array],
    store: BlockStore,
) -> None:
    for i, elem in enumerate(elems):
        if not isinstance(elem, Array):
            continue
        if elem.get_nesting_depth() >= NESTING_DEPTH_MAX:
            # the element is nested too deep: outlink it
            elems[i] = _outlink_pointer(elem, store)
        if align_up(2, elem.get_align()) + elem.byte_size() > SIZE_MAX:
            # the element would not fit as a single-element TABLE: entry size
            # plus mandatory alignment padding push the table over SIZE_MAX
            elems[i] = _outlink_pointer(elem, store)


def _outlink_pointer(array: Array, store: BlockStore) -> Links:
    if isinstance(array, Links) and array.descent_depth >= DESCENT_DEPTH_MAX:
        raise ValueError("Links array at DESCENT_DEPTH_MAX cannot be outlinked")
    outlink = OutlinkedBlock.outlink(array)
    store.add(outlink)
    return Links(
        descent_depth=DESCENT_DEPTH_MAX,
        leaf_type=leaf_type_of(array),
        links=[outlink.link],
    )


def _table_depth(slots: t.Sequence[Slot]) -> int:
    """Nesting depth of a TABLE built from `slots`: 0 with no nested TABLE."""
    return 1 + max(
        (m.depth for m in slots if m.entry.type is EntryType.TABLE), default=-1
    )


def fit_struct(elems: list[Array | InlineArray | None]) -> BlockTree:
    store: BlockStore = BlockStore()

    # step 1: mandatory outlink deeply nested TABLEs
    _outlink_mandatory(elems, store)

    # step 2: byte representations in a Table
    slots = [Slot.new(e) for e in elems]
    table = Table(depth=0, slots=slots)

    # step 3: outlink members starting with the largest, until the table fits in
    # a block. Outlinkable members are sorted in descending order by the triple
    # (byte_size, alignment, index).
    outlinkable = [i for i, m in enumerate(slots) if m.is_outlinkable()]
    outlinkable.sort(key=lambda i: (len(slots[i]), slots[i].align, i))
    while table.byte_size() > SIZE_MAX:
        if not outlinkable:
            raise ValueError("Cannot fit table entries in block")
        idx = outlinkable.pop()
        member = elems[idx]
        assert isinstance(member, Array)
        slots[idx] = Slot.new(_outlink_pointer(member, store))

    # depth is not stored on the wire; on build it is the height of the
    # embedded-table nesting (leaves are 0, a table is 1 + its tallest child).
    table.depth = _table_depth(slots)

    return BlockTree(table, store)


def fit_table(elems: list[Array]) -> BlockTree:
    store: BlockStore = BlockStore()

    # step 1: mandatory outlink deeply nested TABLEs and elements that are
    # individually too large
    _outlink_mandatory(elems, store)

    slots: list[Slot] = []
    # step 2: build table element by element. Adding an entry extends the
    # vtable, which shifts every span and can change alignment padding. Instead
    # of recomputing in full, we take advantage of the fact that there can be
    # only two padding offsets. The vtable length is either even or odd, meaning
    # `vtable_len % MAX_ALIGN` is either 0 or 2. We keep track of two cursors,
    # one for each version of the heap.
    cursor_vt_even = 0
    cursor_vt_odd = 2
    for n_elems, elem in enumerate(elems, start=1):
        # start=1 because we want n_elems == len(slots)

        slot = Slot.new(elem)
        slots.append(slot)

        # at each step, increment both cursors by aligning-up the current value
        # and adding the length of the current slot
        cursor_vt_even = align_up(cursor_vt_even, slot.align) + len(slot)
        cursor_vt_odd = align_up(cursor_vt_odd, slot.align) + len(slot)

        # calculate actual byte size by taking the cursor matching the current
        # element parity (aka heap size), and adding the actual vtable length to
        # it...
        if n_elems % 2 == 0:
            byte_size = cursor_vt_even + 2 * n_elems
        else:
            # ...and correct for the starting +2 by subtracting it here
            byte_size = cursor_vt_odd + 2 * n_elems - 2

        if byte_size > SIZE_MAX:
            slots.pop()
            break

    # step 4: finalize.
    # cut off consumed elements, return the result
    elems[: len(slots)] = []
    table = Table(depth=_table_depth(slots), slots=slots)

    return BlockTree(table, store)
