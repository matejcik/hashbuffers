"""Tests for `Block` / `BlockHeader` decode and validation.

Header metadata (stride, struct_id, leaf_type/descent_depth) is in
`test_metadata.py`; the header primitives themselves are in `test_primitives.py`.
This file covers the block envelope: size bounds, header/payload agreement, and
rejection of invalid block types.
"""

import pytest

from hashbuffers import codec as ec


def encode_header(entry_type: ec.EntryType, value: int, metadata: int = 0) -> bytes:
    return ec.Entry(entry_type, value).encode() + metadata.to_bytes(2, "little")


class TestBlockDecode:
    def test_roundtrip_data(self):
        block = ec.Block.from_array(
            ec.Data(align=1, stride=1, data=memoryview(b"payload"))
        )
        decoded = ec.Block.decode(block.encode())
        assert isinstance(decoded, ec.DataBlock)
        assert bytes(decoded.body.data) == b"payload"

    def test_roundtrip_table(self):
        block = ec.Block.from_array(ec.Table(depth=0, slots=[], struct_id=6))
        decoded = ec.Block.decode(block.encode())
        assert isinstance(decoded, ec.TableBlock)
        assert decoded.body.struct_id == 6

    def test_roundtrip_links(self):
        block = ec.Block.from_array(
            ec.Links(
                descent_depth=0,
                leaf_type=ec.EntryType.DATA1,
                links=[ec.Link(b"a" * 32, 1), ec.Link(b"b" * 32, 2)],
            )
        )
        decoded = ec.Block.decode(block.encode())
        assert isinstance(decoded, ec.LinksBlock)
        assert len(decoded.body) == 2


class TestBlockSize:
    def test_empty_block_too_short(self):
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Block.decode(b"")

    def test_header_only_is_too_short(self):
        """The minimum valid block is a 4-byte header plus an empty array."""
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Block.decode(encode_header(ec.EntryType.TABLE, 0)[:2])

    def test_empty_table_block_is_minimum(self):
        decoded = ec.Block.decode(encode_header(ec.EntryType.TABLE, 0))
        assert isinstance(decoded, ec.TableBlock)
        assert decoded.body.byte_size() == 0

    def test_block_too_long_rejected(self):
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Block.decode(b"\x00" * (ec.BLOCK_MAX + 1))

    def test_declared_content_longer_than_received(self):
        with pytest.raises(EOFError, match="Expected to read to offset"):
            ec.Block.decode(encode_header(ec.EntryType.DATA1, 5) + b"ab")

    def test_declared_content_shorter_than_received(self):
        with pytest.raises(IOError, match="Unparsed trailing data"):
            ec.Block.decode(encode_header(ec.EntryType.DATA1, 1) + b"ab")

    def test_declared_content_above_size_max_rejected(self):
        """`entry.value` is 13 bits, but values above SIZE_MAX are invalid."""
        with pytest.raises(ValueError, match="exceeds SIZE_MAX"):
            ec.Block.decode(encode_header(ec.EntryType.DATA1, ec.SIZE_MAX + 1))

    def test_declared_content_above_size_max_with_full_body(self):
        """With a body that long, the block-size check fires first."""
        data = encode_header(ec.EntryType.DATA1, ec.VALUE_MAX) + b"\x00" * ec.VALUE_MAX
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Block.decode(data)


class TestBlockTypeValidation:
    @pytest.mark.parametrize("type_bits", [0b000, 0b011, 0b111])
    def test_reserved_block_types_rejected(self, type_bits):
        header = (type_bits << 13).to_bytes(2, "little") + (0).to_bytes(2, "little")
        with pytest.raises(ValueError, match="Invalid block type"):
            ec.Block.decode(header)

    def test_null_block_type_rejected(self):
        with pytest.raises(ValueError, match="Invalid block type"):
            ec.Block.decode(encode_header(ec.EntryType.NULL, 0))
