"""Tests for fitting algorithms."""

import pytest

from hashbuffers.codec import (
    SIZE_MAX,
    DataBlock,
    Link,
    TableBlock,
    TableEntry,
)
from hashbuffers.codec.table import (
    NULL_ENTRY,
    BlockEntry,
    DirectFixedEntry,
    InlineIntEntry,
    LinkEntry,
    TableEntryType,
)
from hashbuffers.fitting import Table

# --- fit_table ---


class TestFitTable:
    def test_empty_table(self, store):
        table = Table([])
        block = table.build(store)
        assert block.vtable == []

    def test_null_fields(self, store):
        table = Table([NULL_ENTRY, NULL_ENTRY, NULL_ENTRY])
        block = table.build(store)
        assert len(block) == 3
        assert all(e is NULL_ENTRY for e in block)

    def test_int_field_inline(self, store):
        """IntField that fits in 13-bit range becomes INLINE."""
        table = Table(
            [
                InlineIntEntry.from_int(0, False),
                InlineIntEntry.from_int(100, False),
                InlineIntEntry.from_int(-5, True),
                InlineIntEntry.from_int(100, True),
            ]
        )
        block = table.build(store)
        assert block[0] == InlineIntEntry.from_int(0, False)
        assert block[1] == InlineIntEntry.from_int(100, False)
        assert block[2] == InlineIntEntry.from_int(-5, True)
        assert block[3] == InlineIntEntry.from_int(100, True)

    def test_int_field_direct4(self, store):
        """IntField too large for inline becomes DIRECT4."""
        table = Table([DirectFixedEntry.from_int(0xDEADBEEF, False)])
        block = table.build(store)
        assert block.vtable[0].type == TableEntryType.DIRECT4
        assert block[0].to_int(4, False) == 0xDEADBEEF  # type: ignore

    def test_int_field_direct8(self, store):
        """IntField too large for DIRECT4 becomes DIRECT8."""
        table = Table([DirectFixedEntry.from_int(0xDEAD_BEEF_CAFE_BABE, False)])
        block = table.build(store)
        assert block.vtable[0].type == TableEntryType.DIRECT8
        assert block[0].to_int(8, False) == 0xDEAD_BEEF_CAFE_BABE  # type: ignore

    def test_stored_block_field(self, store):
        inner = DataBlock.build(b"nested payload", elem_size=1, elem_align=1)
        table = Table([BlockEntry(inner)])
        block = table.build(store)
        result = block[0]
        assert isinstance(result, BlockEntry)
        assert isinstance(result.block, DataBlock)
        assert bytes(result.block.get_data()) == b"nested payload"

    def test_link_field(self, store):
        """Pre-externalized link is placed on heap."""
        link = Link(b"x" * 32, 100)
        table = Table([LinkEntry(link)])
        block = table.build(store)
        result = block[0]
        assert isinstance(result, LinkEntry)
        assert result.link.digest == link.digest
        assert result.link.limit == link.limit

    def test_mixed_fields(self, store):
        """Table with a mix of INLINE, DIRECT4, BLOCK, LINK, and NULL."""
        inner = DataBlock.build(b"sub", elem_size=1, elem_align=1)
        fields = [
            InlineIntEntry.from_int(0, False),  # 0: INLINE
            NULL_ENTRY,  # 1: NULL
            DirectFixedEntry.from_int(0x0102, False),  # 2: DIRECT4
            BlockEntry(inner),  # 3: BLOCK
            LinkEntry(Link(b"a" * 32, 50)),  # 4: LINK
        ]
        table = Table(fields)
        block = table.build(store)
        assert block[0] == InlineIntEntry.from_int(0, False)
        assert block[1] is NULL_ENTRY
        assert block[2] == DirectFixedEntry.from_int(0x0102, False)
        block_entry = block[3]
        assert isinstance(block_entry, BlockEntry)
        assert block_entry.block == inner
        assert block[4] == LinkEntry(Link(b"a" * 32, 50))

    def test_small_stored_block_auto_embedded(self, store):
        """StoredBlocks ≤ 36 bytes must NOT become LINK even if block is tight."""
        small_data = b"\x00" * 32  # 36 bytes encoded (with 4-byte headers)
        must_embed = DataBlock.build(small_data, elem_size=1, elem_align=1)
        # space consumed: header + entry_count + two entries + data block headers + small_data
        space_consumed = 2 + 2 + 2 * 2 + 4 + len(small_data)
        # space available for block data: SIZE_MAX - space_consumed - 4 (for data block headers)
        space_available = SIZE_MAX - space_consumed - 4
        # ...but the block is 1 byte too large
        can_outlink = DataBlock.build(
            b"x" * (space_available + 1), elem_size=1, elem_align=1
        )
        assert len(must_embed.encode()) <= Link.SIZE
        assert len(can_outlink.encode()) > Link.SIZE
        # put `can_outlink` first; both cannot fit in one SIZE_MAX table
        table = Table([BlockEntry(can_outlink), BlockEntry(must_embed)])
        block = table.build(store)
        assert block.vtable[0].type == TableEntryType.LINK
        assert block.vtable[1].type == TableEntryType.BLOCK

    def test_overflow_to_link(self, store):
        """StoredBlock too large for block overflows to LINK."""
        large_inner = DataBlock.build(b"x" * 8187, elem_size=1, elem_align=1)
        large_block = BlockEntry(large_inner)

        # Table overhead makes this impossible to embed under SIZE_MAX.
        table = Table([large_block])
        block = table.build(store)
        assert block.vtable[0].type == TableEntryType.LINK

    def test_block_entry_with_odd_sized_inner_padded_to_4(self, store):
        """An odd-sized inner block must be followed by 4-byte padding."""
        # Use a 3-byte DataBlock (7 bytes with headers): odd total size
        odd_block = BlockEntry(
            DataBlock.build(b"\x01\x02\x03", elem_size=1, elem_align=1)
        )
        inner = DataBlock.build(b"\xaa", elem_size=1, elem_align=1)
        block_entry = BlockEntry(inner)
        table = Table([NULL_ENTRY, odd_block, block_entry])
        block = table.build(store)
        block.validate()

    def test_build_entry(self, store):
        """build_entry() returns a BlockEntry wrapping the built table."""
        table = Table([InlineIntEntry.from_int(1, False)])
        entry = table.build_entry(store)
        assert isinstance(entry, BlockEntry)

    def test_outlink_block(self, store):
        """outlink() converts BlockEntry to LinkEntry."""
        from hashbuffers.fitting import outlink

        inner = DataBlock.build(b"payload", elem_size=1, elem_align=1)
        result = outlink(BlockEntry(inner), store)
        assert isinstance(result, LinkEntry)

    def test_outlink_unsupported_raises(self, store):
        """outlink() rejects entry types that can't be outlinked."""
        from hashbuffers.fitting import outlink

        with pytest.raises(ValueError, match="Cannot outlink"):
            outlink(InlineIntEntry.from_int(1, False), store)

    def test_fit_non_greedy(self, store):
        """A table can be fittable only if an earlier embedded block is later outlinked."""
        entries: list[TableEntry] = [
            # First large block fits inline, a greedy algorithm puts it in
            BlockEntry(
                DataBlock.build(b"x" * (SIZE_MAX - 30), elem_size=1, elem_align=1)
            ),
            # Second large block then overflows and a greedy algorithm can't fit it
            BlockEntry(
                DataBlock.build(b"x" * (SIZE_MAX - 29), elem_size=1, elem_align=1)
            ),
        ]
        table = Table(entries)

        # A correct fitter would outlink both large blocks and succeed.
        block = table.build(store)
        assert block.vtable[0].type == TableEntryType.LINK
        assert block.vtable[1].type == TableEntryType.LINK


class TestNestingDepth:
    def test_embedding_increments_depth(self, store):
        """Each embedded TABLE bumps the enclosing block's depth by one."""
        block = TableBlock.build(0, [], b"")
        assert block.depth == 0
        for expected in range(1, 8):
            block = Table([BlockEntry(block)]).build(store)
            assert block.depth == expected
        # 8 levels embedded (depth 0..7); this is the maximum
        assert block.depth == TableBlock.DEPTH_MAX

    def test_outlinks_at_depth_limit(self, store):
        """Embedding a depth-7 TABLE is forced to a LINK, resetting depth to 0."""
        block = TableBlock.build(0, [], b"")
        for _ in range(7):
            block = Table([BlockEntry(block)]).build(store)
        assert block.depth == 7

        # embedding this would make depth 8, so fit() must externalize it instead
        outer = Table([BlockEntry(block)]).build(store)
        assert outer.depth == 0
        assert outer.vtable[0].type == TableEntryType.LINK
        outer.validate()
        # the depth-7 subtree (> 36 bytes) was stored as a separate block
        entry = outer[0]
        assert isinstance(entry, LinkEntry)
        assert store.fetch(entry.link.digest).depth == 7
