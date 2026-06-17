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


def outlink(entry: TableEntry, store: BlockStore) -> TableEntry:
    if not isinstance(entry, BlockEntry):
        raise ValueError(f"Cannot outlink entry: {entry}")
    block = entry.block
    digest = store.store(block)
    link = Link(digest, block.element_count())
    return LinkEntry(link)


class Table:
    entries: list[TableEntry]

    def __init__(self, entries: list[TableEntry]) -> None:
        self.entries = entries

    def block_size(self) -> int:
        size = TableBlock.heap_start(len(self.entries))
        for entry in self.entries:
            if entry.size() == 0:
                continue
            size = align_up(size, 4)
            size += entry.size()
        return size

    def fit(self, store: BlockStore) -> None:
        """Resolve which fields stay on the heap and which become links.

        First, mandatorily externalize any BLOCK entry embedding a depth-7 TABLE:
        embedding it would push this block to depth 8, past the nesting-depth
        limit. Such a sub-table is always larger than a link, so this never
        conflicts with the small-value rule. Then outlink the largest outlinkable
        BlockEntry whenever the block is still over the size limit, until either
        everything fits or no further outlinks are possible.
        """
        # mandatory: externalize embedded TABLEs already at the maximum depth
        for i, entry in enumerate(self.entries):
            if (
                isinstance(entry, BlockEntry)
                and isinstance(entry.block, TableBlock)
                and entry.block.depth >= TableBlock.DEPTH_MAX
            ):
                self.entries[i] = outlink(entry, store)

        # identify entries that can be outlinked
        outlinkable = [
            (i, e) for i, e in enumerate(self.entries) if e.size() > Link.SIZE
        ]
        # sort by size, smallest to largest (we will pop off the end)
        outlinkable.sort(key=lambda x: x[1].size())

        while self.block_size() > SIZE_MAX:
            if not outlinkable:
                # no more entries to outlink
                raise ValueError("Cannot fit table entries in block")
            idx, entry = outlinkable.pop()
            self.entries[idx] = outlink(entry, store)

    def build(self, store: BlockStore) -> TableBlock:
        """Build a TABLE block from a list of TableEntry objects.

        Input is a heap entry list with ordering already resolved -- that is,
        all NULL entries must be part of the `entries` list.

        Generates the heap bytes and the vtable, and returns the TABLE block.
        """
        self.fit(store)

        cursor = TableBlock.heap_start(len(self.entries))
        vtable = []
        heap = bytearray()
        depth = 0
        for entry in self.entries:
            if isinstance(entry, BlockEntry) and isinstance(entry.block, TableBlock):
                depth = max(depth, entry.block.depth + 1)
            next_entry = align_up(cursor, 4)
            vtable.append(entry.to_entry_raw(next_entry))
            if entry.size() == 0:
                continue
            padding = next_entry - cursor
            heap.extend(b"\x00" * padding)
            heap.extend(entry.encode())
            cursor += padding + entry.size()

        return TableBlock.build(depth, vtable, bytes(heap))

    def build_entry(self, store: BlockStore) -> BlockEntry:
        block = self.build(store)
        return BlockEntry(block)
