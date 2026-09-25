"""Tests for block-header metadata, spec constants, and validation steps."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.arrays import build_data_array
from hashbuffers.data_model.primitive import U8
from hashbuffers.util import chunk_even_sized


class TestDataMetadata:
    def test_stride_roundtrip(self):
        array = ec.Data(align=4, stride=8, data=memoryview(b"A" * 8))
        block = ec.Block.from_array(array)
        assert block.header.metadata == 8
        decoded = ec.Block.decode(block.encode())
        assert isinstance(decoded.body, ec.Data)
        assert decoded.body.stride == 8

    def test_stride_reserved_bits_rejected(self):
        payload = b"A" * 4
        header = ec.Entry(ec.EntryType.DATA4, 4).encode() + (1 << 13).to_bytes(
            2, "little"
        )
        with pytest.raises(ValueError, match="DATA reserved"):
            ec.Block.decode(header + payload)

    def test_stride_over_size_max_rejected(self):
        array = ec.Data(align=1, stride=ec.SIZE_MAX + 1, data=memoryview(b"\x00" * 9))
        with pytest.raises(ValueError, match="out of bounds"):
            array.validate()


class TestTableMetadata:
    def test_struct_id_default_is_unspecified(self):
        assert ec.Table.empty().struct_id == ec.STRUCT_ID_UNSPECIFIED

    def test_struct_id_roundtrip(self):
        table = ec.Table(depth=0, slots=[], struct_id=0x1234)
        decoded = ec.Block.decode(ec.Block.from_array(table).encode()).body
        assert isinstance(decoded, ec.Table)
        assert decoded.struct_id == 0x1234

    def test_struct_id_unspecified_roundtrip(self):
        table = ec.Table.empty()
        decoded = ec.Block.decode(ec.Block.from_array(table).encode()).body
        assert isinstance(decoded, ec.Table)
        assert decoded.struct_id == ec.STRUCT_ID_UNSPECIFIED

    @pytest.mark.parametrize("struct_id", [0xFF00, 0xFF01, 0xFFFE])
    def test_reserved_struct_id_rejected(self, struct_id):
        table = ec.Table(depth=0, slots=[], struct_id=struct_id)
        with pytest.raises(ValueError, match="reserved range"):
            table.validate()

    def test_unspecified_struct_id_allowed(self):
        ec.Table(depth=0, slots=[], struct_id=ec.STRUCT_ID_UNSPECIFIED).validate()

    def test_max_user_struct_id_allowed(self):
        ec.Table(depth=0, slots=[], struct_id=0xFEFF).validate()


class TestLinksMetadata:
    def _links(self, descent: int, leaf_type: ec.EntryType) -> ec.Links:
        return ec.Links(
            descent_depth=descent,
            leaf_type=leaf_type,
            links=[ec.Link(b"\x01" * 32, 5), ec.Link(b"\x02" * 32, 9)],
        )

    def test_metadata_layout(self):
        links = self._links(3, ec.EntryType.DATA4)
        block = ec.Block.from_array(links)
        metadata = block.header.metadata
        assert metadata >> ec.LINKS_LEAF_TYPE_SHIFT == ec.EntryType.DATA4
        assert (metadata >> ec.LINKS_DESCENT_DEPTH_SHIFT) & 0x7 == 3
        assert metadata & ec.LINKS_RESERVED_MASK == 0

    def test_leaf_type_and_depth_roundtrip(self):
        links = self._links(3, ec.EntryType.DATA4)
        decoded = ec.Block.decode(ec.Block.from_array(links).encode()).body
        assert isinstance(decoded, ec.Links)
        assert decoded.leaf_type == ec.EntryType.DATA4
        assert decoded.descent_depth == 3

    def test_reserved_bits_rejected(self):
        links = self._links(0, ec.EntryType.DATA1)
        encoded = bytearray(ec.Block.from_array(links).encode())
        metadata = int.from_bytes(encoded[2:4], "little") | 0x1
        encoded[2:4] = metadata.to_bytes(2, "little")
        with pytest.raises(ValueError, match="LINKS reserved"):
            ec.Block.decode(bytes(encoded))

    def test_invalid_leaf_type_rejected(self):
        links = ec.Links(
            descent_depth=0,
            leaf_type=ec.EntryType.NULL,
            links=[ec.Link(b"\x01" * 32, 5), ec.Link(b"\x02" * 32, 9)],
        )
        with pytest.raises(ValueError, match="Invalid leaf type"):
            links.validate()

    def test_stored_descent_depth_rejected(self):
        links = self._links(ec.DESCENT_DEPTH_MAX, ec.EntryType.DATA1)
        block = ec.Block.from_array(links)
        with pytest.raises(ValueError, match="descent depth"):
            block.validate()

    def test_stored_descent_depth_max_allowed(self):
        links = self._links(ec.DESCENT_DEPTH_MAX - 1, ec.EntryType.DATA1)
        ec.Block.from_array(links).validate()

    def test_empty_links_rejected(self):
        links = ec.Links(descent_depth=0, leaf_type=ec.EntryType.DATA1, links=[])
        with pytest.raises(ValueError, match="Empty LINKS"):
            links.validate()

    def test_embedded_links_budget(self):
        links = ec.Links(
            descent_depth=ec.DESCENT_DEPTH_MAX,
            leaf_type=ec.EntryType.DATA1,
            links=[ec.Link(b"\x01" * 32, 5)],
        )
        table = ec.Table(depth=1, slots=[ec.Slot.new(links)])
        decoded = table.slots[0].decode()
        assert isinstance(decoded, ec.Links)
        assert decoded.descent_depth == ec.DESCENT_DEPTH_MAX


class TestBlockValidation:
    def test_reserved_block_types_rejected(self):
        for type_bits in (0b000, 0b011, 0b111):
            raw = ((type_bits << 13) | 0).to_bytes(2, "little") + (0).to_bytes(
                2, "little"
            )
            with pytest.raises(ValueError):
                ec.Block.decode(raw)

    def test_block_too_long_rejected(self):
        header = ec.Entry(ec.EntryType.DATA1, ec.SIZE_MAX).encode() + (1).to_bytes(
            2, "little"
        )
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Block.decode(header + b"\x00" * (ec.SIZE_MAX + 1))

    def test_content_size_over_size_max_rejected(self):
        # A 13-bit value above SIZE_MAX always makes the block exceed BLOCK_MAX,
        # so it is caught by the block-size check.
        header = ec.Entry(ec.EntryType.DATA1, ec.VALUE_MAX).encode() + (1).to_bytes(
            2, "little"
        )
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Block.decode(header + b"\x00" * ec.VALUE_MAX)


class TestDepthComputation:
    def test_all_data_struct_depth_is_zero(self):
        tree = ec.fit_struct([U8.encode(1).root])
        assert isinstance(tree.root, ec.Table)
        assert tree.root.depth == 0

    def test_nested_table_depth(self):
        inner = ec.Table(depth=0, slots=[ec.Slot.new(U8.encode(1).root)])
        tree = ec.fit_struct([inner, U8.encode(2).root])
        assert isinstance(tree.root, ec.Table)
        assert tree.root.depth == 1


class TestFairChunking:
    def test_chunk_even_sized(self):
        assert chunk_even_sized([], 3) == []
        # two chunks, the bigger one first (per the spec's algorithm)
        assert chunk_even_sized([0, 1, 2, 3, 4], 3) == [[0, 1, 2], [3, 4]]
        assert chunk_even_sized(list(range(6)), 4) == [[0, 1, 2], [3, 4, 5]]

    def test_chunk_even_sized_balanced(self):
        for count in range(1, 60):
            for max_per_chunk in (1, 2, 3, 7, 13):
                chunks = chunk_even_sized(list(range(count)), max_per_chunk)
                sizes = {len(chunk) for chunk in chunks}
                assert sum(len(chunk) for chunk in chunks) == count
                assert max(sizes) - min(sizes) <= 1
                assert all(len(chunk) <= max_per_chunk for chunk in chunks)

    def test_build_data_array_uses_fair_chunking(self):
        per_block = ec.SIZE_MAX // 4
        count = per_block * 2 + 1
        tree = build_data_array([b"\x00" * 4] * count, 4)
        root = tree.root
        assert isinstance(root, ec.Links)
        limits = [link.limit for link in root.links]
        assert len(limits) == 3
        assert limits[-1] == count
        # the first two chunks hold the same number of elements
        assert limits[1] - limits[0] == limits[0]


class TestFitTableSize:
    def test_fit_table_accounts_for_vtable(self):
        elems: list[ec.Array] = [
            ec.Data(align=1, stride=1, data=memoryview(b"\x01")) for _ in range(4000)
        ]
        tree = ec.fit_table(elems)
        assert tree.root.byte_size() <= ec.SIZE_MAX
        # the rest of the elements are left for the next table
        assert elems
