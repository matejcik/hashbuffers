"""Tests for TableBlock."""

import pytest

from hashbuffers.codec import (
    SIZE_MAX,
    BlockType,
    DataBlock,
    Link,
    TableBlock,
)
from hashbuffers.codec.table import (
    NULL_ENTRY,
    BlockEntry,
    DirectFixedEntry,
    InlineIntEntry,
    LinkEntry,
    NullEntry,
    TableEntryRaw,
    TableEntryType,
)


def test_encode_decode_table_block():
    # vtable: [INLINE, NULL, DIRECT8]; heap_start = 4 + 2*3 = 10, padded to 12.
    vtable = [
        TableEntryRaw(TableEntryType.INLINE, 42),
        TableEntryRaw(TableEntryType.NULL, 0),
        TableEntryRaw(TableEntryType.DIRECT8, 12),
    ]
    heap = b"\x00\x00" + b"datadata"
    encoded = TableBlock.build(0, vtable, heap).encode()
    block = TableBlock.decode(encoded)
    assert len(block.vtable) == len(vtable)
    assert block.vtable[0].type == TableEntryType.INLINE
    assert block.vtable[0].offset == 42
    assert block.heap == heap


def test_table_block_exceeds_max_size():
    vtable = []
    heap = b"A" * (SIZE_MAX - 2)
    with pytest.raises(ValueError, match="out of bounds"):
        TableBlock.build(0, vtable, heap).validate()


def test_sign_extend_13bit():
    assert InlineIntEntry.from_int(0, True).to_int(2, True) == 0
    assert InlineIntEntry.from_int(1, True).to_int(2, True) == 1
    assert InlineIntEntry.from_int(0xFFF, True).to_int(2, True) == 0xFFF
    assert InlineIntEntry.from_int(-4096, True).to_int(2, True) == -4096
    assert InlineIntEntry.from_int(-1, True).to_int(2, True) == -1


def test_decode_rejects_reserved_vtable_types():
    """Table decode must reject vtable entries with reserved type tags 0b110, 0b111."""
    valid = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.NULL, 0)],
        b"",
    )
    encoded = valid.encode()
    # Layout: header 0-1, vtable_header 2-3, first vtable_entry 4-5
    for reserved_type in (0b110, 0b111):
        encoded_mut = bytearray(encoded)
        entry_val = int.from_bytes(encoded_mut[4:6], "little")
        entry_val = (entry_val & 0x1FFF) | (reserved_type << 13)
        encoded_mut[4:6] = entry_val.to_bytes(2, "little")
        with pytest.raises(ValueError):
            TableBlock.decode(bytes(encoded_mut))


def test_empty_table_vtable():
    """Table with empty vtable is valid."""
    block = TableBlock.build(0, [], b"")
    decoded = TableBlock.decode(block.encode())
    assert decoded.vtable == []
    assert decoded.heap == b""


def test_decode_rejects_trailing_data():
    """decode() must reject input with unparsed trailing bytes."""
    encoded = TableBlock.build(0, [TableEntryRaw(TableEntryType.NULL, 0)], b"").encode()
    with pytest.raises(IOError, match="Unparsed trailing data"):
        TableBlock.decode(encoded + b"x")


def test_rejects_overlapping_entries():
    """Two pointer entries pointing to overlapping heap regions are invalid."""
    # heap_start for 2 entries = 8. Both DIRECT4 at offset 8 -> overlap.
    block = TableBlock(
        BlockType.TABLE,
        16,
        0,
        [
            TableEntryRaw(TableEntryType.DIRECT4, 8),
            TableEntryRaw(TableEntryType.DIRECT4, 8),
        ],
        b"\x01\x02\x03\x04\x05\x06\x07\x08",
    )
    block.size = block.compute_size()
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_rejects_decreasing_offsets():
    """Pointer entries must have strictly increasing offsets in entry order."""
    block = TableBlock(
        BlockType.TABLE,
        16,
        0,
        [
            TableEntryRaw(TableEntryType.DIRECT4, 12),
            TableEntryRaw(TableEntryType.DIRECT4, 8),
        ],
        b"\x01\x02\x03\x04\x05\x06\x07\x08",
    )
    block.size = block.compute_size()
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_rejects_gap_between_entries():
    """Free space beyond mandatory 4-alignment padding is invalid."""
    # heap_start=8, DIRECT4 at offset 8 (size 4), next expected offset 12,
    # but second entry at 16 leaves a 4-byte gap.
    block = TableBlock(
        BlockType.TABLE,
        20,
        0,
        [
            TableEntryRaw(TableEntryType.DIRECT4, 8),
            TableEntryRaw(TableEntryType.DIRECT4, 16),
        ],
        b"\x01\x02\x03\x04\x00\x00\x00\x00\x05\x06\x07\x08",
    )
    block.size = block.compute_size()
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_rejects_trailing_padding():
    """Block size must not extend beyond the last pointer entry."""
    block = TableBlock(
        BlockType.TABLE,
        16,
        0,
        [TableEntryRaw(TableEntryType.DIRECT4, 8)],
        b"\x00\x00\x01\x02\x03\x04\x00\x00\x00\x00",
    )
    block.size = block.compute_size()
    with pytest.raises(ValueError, match="trailing padding"):
        block.validate()


def test_rejects_wrong_first_offset():
    """First pointer entry must start at align_up(heap_start, 4)."""
    # heap_start=6 (1 entry), expected first offset = 8.
    # Set offset to 12 -> 4-byte unexpected gap.
    block = TableBlock(
        BlockType.TABLE,
        16,
        0,
        [TableEntryRaw(TableEntryType.DIRECT4, 12)],
        b"\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04",
    )
    block.size = block.compute_size()
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_get_int_direct4_u32():
    """DIRECT4 entry pointing to a u32 on the heap is read back correctly."""
    value = 0xDEAD_BEEF
    heap = b"\x00\x00" + value.to_bytes(4, "little")  # 2 bytes padding for 4-alignment
    # heap_start for 1 entry = 6, so offset 8 is 4-aligned
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT4, 8)],
        heap,
    )
    assert block[0].to_int(4, False) == value  # type: ignore


def test_get_int_direct8_u64():
    """DIRECT8 entry pointing to a u64 on the heap is read back correctly."""
    value = 0xDEAD_BEEF_CAFE_BABE
    # heap_start for 1 entry = 6, need 8-aligned offset = 8
    heap = b"\x00\x00" + value.to_bytes(8, "little")
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT8, 8)],
        heap,
    )
    assert block[0].to_int(8, False) == value  # type: ignore


def test_get_int_rejects_oversized_direct8_for_u32():
    """DIRECT8 must be rejected for a u32 field."""
    value = 0xDEAD_BEEF
    heap = b"\x00\x00" + value.to_bytes(8, "little")
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT8, 8)],
        heap,
    )
    with pytest.raises(ValueError, match="Encoding too big"):
        block[0].to_int(4, False)  # type: ignore


def test_get_int_rejects_oversized_direct4_for_u8():
    """DIRECT4 must be rejected for a u8 field."""
    heap = b"\x00\x00" + b"\x05\x00\x00\x00"
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT4, 8)],
        heap,
    )
    with pytest.raises(ValueError, match="Encoding too big"):
        block[0].to_int(1, False)  # type: ignore


def test_get_int_signed_inline():
    """Signed INLINE integer is sign-extended correctly."""
    # -1 in 13 bits is 0x1FFF
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.INLINE, 0x1FFF)],
        b"",
    )
    assert block[0].to_int(2, True) == -1  # type: ignore
    # 0x1000 = -4096 in 13-bit signed
    block2 = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.INLINE, 0x1000)],
        b"",
    )
    assert block2[0].to_int(2, True) == -4096  # type: ignore
    # Positive value stays positive
    assert block2[0].to_int(2, False) == 0x1000  # type: ignore


def test_get_block_with_nested_block():
    """BLOCK entry containing a real sub-block is read back correctly."""
    inner = DataBlock.build(b"nested payload", elem_size=1, elem_align=1)
    inner_bytes = inner.encode()
    heap_start = TableBlock.heap_start(1)
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.BLOCK, heap_start)],
        inner_bytes,
    )
    result = block[0]
    assert isinstance(result, BlockEntry)
    assert isinstance(result.block, DataBlock)
    assert bytes(result.block.get_data()) == b"nested payload"


def test_get_block_with_real_link():
    """LINK entry containing a properly encoded Link is read back correctly."""
    link = Link(b"x" * 32, 42)
    link_bytes = link.encode()
    heap_start = TableBlock.heap_start(1)
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.LINK, heap_start)],
        link_bytes,
    )
    result = block[0]
    assert isinstance(result, LinkEntry)
    assert result.link.digest == b"x" * 32
    assert result.link.limit == 42


def test_get_float_direct4():
    """DIRECT4 entry for f32 is read back correctly."""
    import struct

    raw = struct.pack("<f", 2.5)
    heap = b"\x00\x00" + raw  # pad to 4-alignment at offset 8
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT4, 8)],
        heap,
    )
    data = block[0]
    assert isinstance(data, DirectFixedEntry)
    assert struct.unpack("<f", data.data)[0] == pytest.approx(2.5)


def test_get_float_direct8():
    """DIRECT8 entry for f64 is read back correctly."""
    import struct

    raw = struct.pack("<d", 3.14)
    heap = b"\x00\x00" + raw  # pad to 8-alignment at offset 8
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT8, 8)],
        heap,
    )
    data = block[0]
    assert isinstance(data, DirectFixedEntry)
    assert data is not None
    assert struct.unpack("<d", data.data)[0] == pytest.approx(3.14)


def test_get_int_null_returns_none():
    """NULL entry returns None from get_int."""
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.NULL, 0)],
        b"",
    )
    assert block[0] is NULL_ENTRY


def test_get_int_out_of_range_index_returns_null():
    """Out-of-range vtable index returns NULL_ENTRY."""
    block = TableBlock.build(0, [], b"")
    assert block[0] is NULL_ENTRY


def test_depth_roundtrips_and_validates():
    """A strictly-decreasing nest of embedded TABLEs validates and round-trips."""
    child = TableBlock.build(0, [], b"")
    assert child.depth == 0
    heap = b"\x00\x00" + child.encode()  # 2 padding bytes -> child at offset 8
    parent = TableBlock.build(1, [TableEntryRaw(TableEntryType.BLOCK, 8)], heap)
    decoded = TableBlock.decode(parent.encode())
    assert decoded.depth == 1
    decoded.validate()


def test_decode_rejects_embedded_table_depth_not_decreasing():
    """An embedded TABLE whose depth is not less than the enclosing depth fails."""
    child = TableBlock.build(0, [], b"")
    heap = b"\x00\x00" + child.encode()
    # parent claims depth 0 while embedding a depth-0 child -> 0 is not < 0
    parent = TableBlock.build(0, [TableEntryRaw(TableEntryType.BLOCK, 8)], heap)
    encoded = parent._encode_without_validation()
    with pytest.raises(ValueError, match="not less than"):
        TableBlock.decode(encoded)


def test_overstated_depth_accepted_on_leaf():
    """A leaf TABLE may carry a higher depth than necessary; readers accept it."""
    block = TableBlock.build(3, [TableEntryRaw(TableEntryType.INLINE, 5)], b"")
    decoded = TableBlock.decode(block.encode())
    assert decoded.depth == 3
    decoded.validate()


def test_validate_rejects_depth_over_max():
    """depth above DEPTH_MAX (7) is rejected."""
    block = TableBlock.build(8, [], b"")
    with pytest.raises(ValueError, match="exceeds maximum"):
        block.validate()


def test_direct4_offset_out_of_bounds():
    """DIRECT4 entry with offset past heap boundary is caught during validation."""
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT4, 200)],
        b"small",
    )
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_direct4_offset_zero_rejected():
    """Spec bounds: offset 0 is the block header, not a heap pointer."""
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT4, 0)],
        b"heap",
    )
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_direct4_not_4_aligned():
    """DIRECT4 entry must be 4-aligned."""
    heap = b"\x00" * 10
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT4, 7)],
        heap,
    )
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_direct8_not_4_aligned():
    """DIRECT8 entry must be 4-aligned (max alignment in the format is 4)."""
    # heap_start = 4 + 2*1 = 6, which is not 4-aligned
    heap = b"\x00" * 16
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT8, 6)],
        heap,
    )
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_table_block_link_payload_truncated():
    """LINK entry must have a full 36-byte encoding inside the parent."""
    heap_start = TableBlock.heap_start(1)
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.LINK, heap_start)],
        b"\x00" * 10,
    )
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_table_block_link_alignment():
    """LINK entry offset must be 4-aligned."""
    # heap_start = 4 + 2*1 = 6, which is not 4-aligned
    heap_start = TableBlock.heap_start(1)
    link_bytes = Link(b"x" * 32, 42).encode()
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.LINK, heap_start)],
        link_bytes,
    )
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_table_block_link_limit_zero_rejected():
    """LINK entry with limit=0 is rejected during TABLE validation."""
    # Need to bypass Link.encode()'s own limit check by building raw bytes
    # Use 2 entries so heap_start = 4 + 2*2 = 8 (4-aligned)
    link_data = b"x" * 32 + (0).to_bytes(4, "little")  # limit=0
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.LINK, 8), TableEntryRaw(TableEntryType.NULL, 0)],
        link_data,
    )
    with pytest.raises(ValueError, match="out of bounds"):
        block.validate()


def test_table_block_block_alignment():
    """BLOCK entry offset must be 4-aligned."""
    # heap_start = 4 + 2*1 = 6, which is not 4-aligned
    heap_start = TableBlock.heap_start(1)
    inner = DataBlock.build(b"x", elem_size=1, elem_align=1)
    inner_bytes = inner.encode()
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.BLOCK, heap_start)],
        inner_bytes,
    )
    with pytest.raises(ValueError, match="violates layout"):
        block.validate()


def test_table_block_nested_table_alignment():
    """Nested TABLE with DIRECT4 entry requires 4-alignment in parent."""
    # Inner TABLE: 1 field (DIRECT4 at offset 8), heap = 2 pad + 4 data
    inner_heap = b"\x00\x00" + b"\x01\x00\x00\x00"
    inner = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.DIRECT4, 8)],
        inner_heap,
    )
    inner_bytes = inner.encode()
    # Outer TABLE with 1 entry: heap_start = 6.
    # Inner block at offset 6: 6 % 2 == 0 (passes basic check), but 6 % 4 != 0.
    outer = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.BLOCK, 6)],
        inner_bytes,
    )
    with pytest.raises(ValueError, match="violates layout"):
        outer.validate()


def test_table_block_block_exceeds_parent():
    """Sub-block declared size exceeding remaining space is caught during decode."""
    heap_start = TableBlock.heap_start(1)  # = 6
    inner = DataBlock.build(b"x", elem_size=1, elem_align=1)
    inner_bytes = bytearray(inner.encode())
    # Inflate the inner block's declared size beyond what the parent provides
    inner_bytes[0:2] = BlockType.DATA.encode(5000)
    block = TableBlock.build(
        0,
        [TableEntryRaw(TableEntryType.BLOCK, heap_start)],
        bytes(inner_bytes),
    )
    # The reader fails when trying to decode the sub-block (IOError from read_until)
    with pytest.raises((ValueError, IOError)):
        block.validate()


def test_table_block_heap_start_exceeds_size():
    """entry_count that would place heap_start past block size is rejected."""
    # Build a table with many entries but tiny heap
    # 100 entries: heap_start = 4 + 200 = 204, but block size might be < 204
    entries = [TableEntryRaw(TableEntryType.NULL, 0)] * 100
    block = TableBlock.build(0, entries, b"")
    # This should be fine as-is (size = 204). But if we set size too small...
    block.size = 10
    with pytest.raises(ValueError):
        block.validate()


# ---- Entry type unit tests ----


class TestNullEntry:
    def test_from_table(self):
        block = TableBlock.build(0, [TableEntryRaw(TableEntryType.NULL, 0)], b"")
        entry = block[0]
        assert entry is NULL_ENTRY

    def test_to_entry_raw(self):
        raw = NULL_ENTRY.to_entry_raw(0)
        assert raw.type == TableEntryType.NULL
        assert raw.offset == 0

    def test_size(self):
        assert NULL_ENTRY.size() == 0

    def test_encode(self):
        assert NULL_ENTRY.encode() == b""


class TestInlineIntEntry:
    def test_from_int_unsigned(self):
        entry = InlineIntEntry.from_int(100, signed=False)
        assert entry.to_int(2, signed=False) == 100

    def test_from_int_signed_negative(self):
        entry = InlineIntEntry.from_int(-1, signed=True)
        assert entry.to_int(2, signed=True) == -1

    def test_from_int_too_large_raises(self):
        with pytest.raises(ValueError, match="too large"):
            InlineIntEntry.from_int(0x2000, signed=False)

    def test_fits(self):
        assert InlineIntEntry.fits(0, False)
        assert InlineIntEntry.fits(0x1FFF, False)
        assert not InlineIntEntry.fits(0x2000, False)
        assert InlineIntEntry.fits(-4096, True)
        assert not InlineIntEntry.fits(-4097, True)
        assert not InlineIntEntry.fits(-1, False)

    def test_to_entry_raw(self):
        entry = InlineIntEntry.from_int(42, signed=False)
        raw = entry.to_entry_raw(0)
        assert raw.type == TableEntryType.INLINE
        assert raw.offset == 42

    def test_size(self):
        entry = InlineIntEntry.from_int(0, signed=False)
        assert entry.size() == 0


class TestDirectFixedEntry:
    def test_from_int_u32(self):
        entry = DirectFixedEntry.from_int(0xDEADBEEF, signed=False)
        assert len(entry.data) == 4
        assert entry.to_int(4, signed=False) == 0xDEADBEEF

    def test_from_int_u64(self):
        entry = DirectFixedEntry.from_int(0xDEAD_BEEF_CAFE_BABE, signed=False)
        assert len(entry.data) == 8
        assert entry.to_int(8, signed=False) == 0xDEAD_BEEF_CAFE_BABE

    def test_from_int_negative_unsigned_raises(self):
        with pytest.raises(OverflowError):
            DirectFixedEntry.from_int(-1, signed=False)

    def test_invalid_data_size_raises(self):
        with pytest.raises(ValueError, match="must be 4 or 8"):
            DirectFixedEntry(b"\x00\x00\x00")

    def test_to_entry_raw_direct4(self):
        entry = DirectFixedEntry(b"\x00" * 4)
        raw = entry.to_entry_raw(8)
        assert raw.type == TableEntryType.DIRECT4

    def test_to_entry_raw_direct8(self):
        entry = DirectFixedEntry(b"\x00" * 8)
        raw = entry.to_entry_raw(8)
        assert raw.type == TableEntryType.DIRECT8

    def test_encode(self):
        entry = DirectFixedEntry(b"\x01\x02\x03\x04")
        assert entry.encode() == b"\x01\x02\x03\x04"

    def test_validate_out_of_bounds(self):
        block = TableBlock.build(
            0, [TableEntryRaw(TableEntryType.DIRECT4, 200)], b"small"
        )
        with pytest.raises(ValueError, match="violates layout"):
            block.validate()

    def test_validate_at_block_end(self):
        block = TableBlock.build(0, [TableEntryRaw(TableEntryType.DIRECT4, 8)], b"")
        with pytest.raises(ValueError, match="out of bounds"):
            block.validate()


class TestLinkEntry:
    def test_roundtrip(self):
        link = Link(b"\xaa" * 32, 42)
        # Need 4-aligned offset. 2 entries: heap_start = 8
        block = TableBlock.build(
            0,
            [
                TableEntryRaw(TableEntryType.LINK, 8),
                TableEntryRaw(TableEntryType.NULL, 0),
            ],
            link.encode(),
        )
        entry = block[0]
        assert isinstance(entry, LinkEntry)
        assert entry.link.digest == b"\xaa" * 32
        assert entry.link.limit == 42

    def test_size(self):
        entry = LinkEntry(Link(b"\x00" * 32, 1))
        assert entry.size() == Link.SIZE

    def test_to_entry_raw(self):
        entry = LinkEntry(Link(b"\x00" * 32, 1))
        raw = entry.to_entry_raw(8)
        assert raw.type == TableEntryType.LINK
        assert raw.offset == 8

    def test_encode(self):
        link = Link(b"\xbb" * 32, 5)
        entry = LinkEntry(link)
        assert entry.encode() == link.encode()


class TestBlockEntry:
    def test_roundtrip(self):
        inner = DataBlock.build(b"payload", elem_size=1, elem_align=1)
        block = TableBlock.build(
            0,
            [TableEntryRaw(TableEntryType.BLOCK, TableBlock.heap_start(1))],
            inner.encode(),
        )
        entry = block[0]
        assert isinstance(entry, BlockEntry)
        assert isinstance(entry.block, DataBlock)

    def test_size(self):
        inner = DataBlock.build(b"x", elem_size=1, elem_align=1)
        entry = BlockEntry(inner)
        assert entry.size() == inner.size

    def test_to_entry_raw(self):
        inner = DataBlock.build(b"x", elem_size=1, elem_align=1)
        entry = BlockEntry(inner)
        raw = entry.to_entry_raw(6)
        assert raw.type == TableEntryType.BLOCK
        assert raw.offset == 6

    def test_encode(self):
        inner = DataBlock.build(b"x", elem_size=1, elem_align=1)
        entry = BlockEntry(inner)
        assert entry.encode() == inner.encode()


class TestTableBlockSequenceProtocol:
    def test_len(self):
        block = TableBlock.build(
            0,
            [
                TableEntryRaw(TableEntryType.INLINE, 1),
                TableEntryRaw(TableEntryType.INLINE, 2),
            ],
            b"",
        )
        assert len(block) == 2

    def test_iter(self):
        block = TableBlock.build(
            0,
            [
                TableEntryRaw(TableEntryType.INLINE, 10),
                TableEntryRaw(TableEntryType.NULL, 0),
            ],
            b"",
        )
        entries = list(block)
        assert len(entries) == 2
        assert isinstance(entries[0], InlineIntEntry)
        assert isinstance(entries[1], NullEntry)

    def test_getitem_slice(self):
        block = TableBlock.build(
            0,
            [
                TableEntryRaw(TableEntryType.INLINE, 1),
                TableEntryRaw(TableEntryType.INLINE, 2),
                TableEntryRaw(TableEntryType.INLINE, 3),
            ],
            b"",
        )
        entries = block[0:2]
        assert len(entries) == 2

    def test_getitem_negative_raises(self):
        block = TableBlock.build(0, [TableEntryRaw(TableEntryType.INLINE, 1)], b"")
        with pytest.raises(IndexError, match="Negative"):
            block[-1]

    def test_heap_data_out_of_bounds(self):
        block = TableBlock.build(0, [TableEntryRaw(TableEntryType.NULL, 0)], b"")
        with pytest.raises(ValueError, match="out of bounds"):
            block.get_heap_data(100, 10)
