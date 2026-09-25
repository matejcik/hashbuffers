# isort: skip_file
"""SPAN entries replace SLOTS: a TABLE of SPANs is the old slotted array."""

import pytest

pytest.skip(
    "stale: written against the removed codec, fitting, and store APIs",
    allow_module_level=True,
)

from hashbuffers.codec import TableBlock
from hashbuffers.codec.table import SpanEntry, TableEntryType
from hashbuffers.fitting import Table
from hashbuffers.store import MemoryBlockStore as BlockStore


def _span_table(items: list[bytes]) -> TableBlock:
    return Table([SpanEntry(x) for x in items]).build(BlockStore())


def test_encode_decode_span_table():
    items = [b"hello", b"world", b"!"]
    block = _span_table(items)
    decoded = TableBlock.decode(block.encode())
    assert [e.data for e in decoded] == items  # type: ignore[attr-defined]


def test_empty_span_table():
    block = _span_table([])
    decoded = TableBlock.decode(block.encode())
    assert list(decoded) == []
    assert decoded.size == 4  # header + count, no sentinel


def test_empty_span_entry():
    block = _span_table([b"", b"x"])
    decoded = TableBlock.decode(block.encode())
    assert decoded[0].data == b""  # type: ignore[attr-defined]
    assert decoded[1].data == b"x"  # type: ignore[attr-defined]


def test_span_then_unaligned_next_is_ok():
    """Offsets are previous-end; a 1-byte SPAN does not have to be 4-aligned."""
    block = _span_table([b"a", b"bb", b"ccc"])
    block.validate()
    assert block.vtable[0].type == TableEntryType.SPAN1
    assert block.vtable[0].offset == TableBlock.heap_start(3, sentinel=True)


def test_getitem_slice():
    block = _span_table([b"a", b"bb", b"ccc"])
    entries = block[0:2]
    assert [e.data for e in entries] == [b"a", b"bb"]  # type: ignore[attr-defined]


def test_span_mixed_with_link():
    """A LINK can sit between SPANs; reader align-ups the LINK offset."""
    from hashbuffers.codec.table import LinkEntry, SpanEntry
    from hashbuffers.fitting import Table

    store = BlockStore()
    inner = Table([]).build(store)
    digest = store.store(inner)
    from hashbuffers.codec import Link

    table = Table(
        [
            SpanEntry(b"ab"),
            LinkEntry(Link(digest, 1)),
            SpanEntry(b"xyz"),
        ]
    )
    block = table.build(store)
    block.validate()
    assert block.vtable[0].type == TableEntryType.SPAN1
    assert block.vtable[1].type == TableEntryType.LINK
    assert block.vtable[2].type == TableEntryType.SPAN1
    # LINK offset is previous-end (2-byte SPAN), not pre-aligned
    assert block.vtable[1].offset == block.vtable[0].offset + 2
    assert block[0].data == b"ab"  # type: ignore[attr-defined]


def test_span2_and_span4_alignment():
    """SPAN2/SPAN4 reader-align the stored previous-end offset."""
    store = BlockStore()
    table = Table(
        [
            SpanEntry(b"x", align=1),
            SpanEntry(b"\x01\x00", align=2),
            SpanEntry(b"\x02\x00\x00\x00", align=4),
        ]
    )
    block = table.build(store)
    block.validate()
    assert block.vtable[0].type == TableEntryType.SPAN1
    assert block.vtable[1].type == TableEntryType.SPAN2
    assert block.vtable[2].type == TableEntryType.SPAN4
    # SPAN1 at heap_start=12, 1 byte -> cursor 13
    # SPAN2 offset 13, start align-up 14
    assert block.vtable[1].offset == 13
    assert block[1].data == b"\x01\x00"  # type: ignore[attr-defined]
    assert block[2].data == b"\x02\x00\x00\x00"  # type: ignore[attr-defined]
