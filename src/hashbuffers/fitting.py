"""Struct member fitting: packing fields into a single TABLE block.

Maps to spec section "Fitting → Struct Member Fitting".
"""

from __future__ import annotations

from .codec import (
    SIZE_MAX,
    Link,
    TableBlock,
)
from .codec.table import (
    BlockEntry,
    DirectFixedEntry,
    InlineIntEntry,
    LinkEntry,
    TableEntry,
)
from .store import BlockStore
from .util import align_up


def place(entry: TableEntry, heap: bytearray, heap_offset: int) -> None:
    start = heap_offset
    end = start + entry.size()
    assert len(heap) >= end, "Heap is too small"
    heap[start:end] = entry.encode()


def can_outlink(entry: TableEntry) -> bool:
    return entry.size() > Link.SIZE


def outlink(entry: TableEntry, store: BlockStore) -> TableEntry:
    if not isinstance(entry, BlockEntry):
        raise ValueError(f"Cannot outlink entry: {entry}")
    block = entry.block
    digest = store.store(block)
    link = Link(digest, block.element_count())
    return LinkEntry(link)


def int_inline_or_direct(value: int, signed: bool) -> TableEntry:
    if InlineIntEntry.fits(value, signed):
        return InlineIntEntry.from_int(value, signed)
    return DirectFixedEntry.from_int(value, signed)


class Table:
    entries: list[TableEntry]
    alignment: int

    placement: dict[int, int] | None = None
    heap_size: int

    def __init__(self, entries: list[TableEntry]) -> None:
        self.entries = entries
        self.alignment = 4
        self.placement = None
        self.heap_size = 0

    def alignment_pack(self) -> None:
        """Pack fields onto the heap by placing each entry at the next 4-aligned offset.

        Raises if the heap doesn't have enough space to pack all fields.
        """
        heap_start = TableBlock.heap_start(len(self.entries))
        heap_max = SIZE_MAX - heap_start
        current_offset = 0
        placement: dict[int, int] = {}

        for idx, entry in enumerate(self.entries):
            if entry.size() == 0:
                continue
            # Pad to 4-byte boundary relative to block start.
            current_offset = align_up(current_offset + heap_start, 4) - heap_start
            if current_offset + entry.size() > heap_max:
                raise ValueError(
                    f"Field {idx} doesn't fit in block at offset {current_offset}"
                )
            placement[idx] = current_offset
            current_offset += entry.size()

        self.placement = placement
        self.heap_size = current_offset

    def fit(self, store: BlockStore) -> None:
        """Pack fields into a single TABLE block.

        Outlinks the largest outlinkable BlockEntry whenever placement fails,
        until either everything fits or no further outlinks are possible.
        """
        optionals = [(i, e) for i, e in enumerate(self.entries) if can_outlink(e)]
        # Sort optional by size ascending (smallest first for packing heuristic)
        optionals.sort(key=lambda x: x[1].size())

        while True:
            try:
                self.alignment_pack()
                return
            except ValueError:
                if not optionals:
                    raise
                idx, last_block = optionals.pop()
                link = outlink(last_block, store)
                self.entries[idx] = link

    def build(self, store: BlockStore) -> TableBlock:
        """Build a TABLE block from a list of TableEntry objects.

        Input is a HeapEntry list with placement and ordering already resolved -- that is,
        all NULL entries must be part of the `entries` list.

        Generates the heap bytes and the vtable, and returns the TABLE block.
        """
        if self.placement is None:
            self.fit(store)
            assert self.placement is not None
        heap_start = TableBlock.heap_start(len(self.entries))
        vtable = []
        heap = bytearray(self.heap_size)
        for i, entry in enumerate(self.entries):
            heap_offset = self.placement.get(i, 0)
            place(entry, heap, heap_offset)
            vtable.append(entry.to_entry_raw(heap_start + heap_offset))
        return TableBlock.build(vtable, bytes(heap))

    def build_entry(self, store: BlockStore) -> BlockEntry:
        block = self.build(store)
        return BlockEntry(block)
