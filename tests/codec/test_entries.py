"""Unit tests for the codec's primitive helpers and block envelope.

`Entry` (the tagged 16-bit integer), `BlockHeader`, `Link`, the `Reader` cursor,
and `Block` decode/validation. Everything here is exercised directly, without
going through the schema layer.
"""

import pytest

from hashbuffers import codec as ec


def encode_header(entry_type: ec.EntryType, value: int, metadata: int = 0) -> bytes:
    return ec.Entry(entry_type, value).encode() + metadata.to_bytes(2, "little")


class TestEntry:
    def test_roundtrip(self):
        for entry in (
            ec.Entry(ec.EntryType.DATA, 1234),
            ec.Entry(ec.EntryType.TABLE, ec.SIZE_MAX),
            ec.Entry(ec.EntryType.NULL, 0),
        ):
            assert ec.Entry.decode(entry.encode()) == entry

    def test_encode_layout(self):
        """`type` is the top 3 bits, `value` the low 13 bits."""
        encoded = ec.Entry(ec.EntryType.DATA, 6).encode()
        assert encoded == (0b011 << 13 | 6).to_bytes(2, "little")

    def test_read_consumes_two_bytes(self):
        reader = ec.Reader(b"\x06\x60rest")
        assert ec.Entry.read(reader) == ec.Entry(ec.EntryType.DATA, 6)
        assert reader.tell() == 2

    def test_from_int(self):
        assert ec.Entry.from_int(0x2002) == ec.Entry(ec.EntryType.TABLE, 2)

    def test_with_value_preserves_type(self):
        entry = ec.Entry(ec.EntryType.DATA, 1).with_value(7)
        assert entry == ec.Entry(ec.EntryType.DATA, 7)

    def test_value_out_of_bounds(self):
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Entry(ec.EntryType.DATA, ec.VALUE_MAX + 1)
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Entry(ec.EntryType.DATA, -1)


class TestBlockHeader:
    def test_roundtrip(self):
        header = ec.BlockHeader(ec.Entry(ec.EntryType.TABLE, 8000), 0x1234)
        assert ec.BlockHeader.decode(header.encode()) == header


BAD_LINKS = (
    pytest.param(b"a" * 31, 1, id="digest-too-short"),
    pytest.param(b"a" * 33, 1, id="digest-too-long"),
    pytest.param(b"a" * 32, 0, id="limit-zero"),
    pytest.param(b"a" * 32, -1, id="limit-negative"),
    pytest.param(b"a" * 32, 0xFFFF_FFFF + 1, id="limit-too-large"),
)


class TestLink:
    def test_roundtrip(self):
        link = ec.Link(b"a" * 32, 100)
        assert ec.Link.decode(link.encode()) == link

    def test_encode_layout(self):
        """Digest first, then a 4-byte little-endian limit."""
        link = ec.Link(b"\xab" * 32, 0x01020304)
        assert link.encode() == b"\xab" * 32 + b"\x04\x03\x02\x01"

    def test_size(self):
        assert ec.Link.SIZE == 36

    @pytest.mark.parametrize("data, limit", BAD_LINKS)
    def test_bad(self, data, limit):
        with pytest.raises(ValueError):
            ec.Link(data, limit)

    def test_decode_rejects_trailing_data(self):
        with pytest.raises(IOError, match="Unparsed trailing data"):
            ec.Link.decode(ec.Link(b"a" * 32, 1).encode() + b"x")


class TestReader:
    def test_read_exact_short_read(self):
        reader = ec.Reader(b"ab")
        with pytest.raises(EOFError, match="Expected 3 bytes, got 2"):
            reader.read_exact(3)

    def test_read_until_backwards(self):
        reader = ec.Reader(b"abcd")
        reader.read(4)
        with pytest.raises(IOError, match="before current position"):
            reader.read_until(2)

    def test_read_until_past_end(self):
        reader = ec.Reader(b"ab")
        with pytest.raises(EOFError, match="Expected to read to offset 5"):
            reader.read_until(5)

    def test_done_rejects_trailing_data(self):
        reader = ec.Reader(b"abcd")
        reader.read(3)
        with pytest.raises(IOError, match="Unparsed trailing data"):
            reader.done()


class TestBlockDecode:
    def test_roundtrip_data(self):
        block = ec.Block.from_array(ec.Data(stride=1, data=memoryview(b"payload")))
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
                leaf_type=ec.EntryType.DATA,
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
            ec.Block.decode(encode_header(ec.EntryType.DATA, 5) + b"ab")

    def test_declared_content_shorter_than_received(self):
        with pytest.raises(IOError, match="Unparsed trailing data"):
            ec.Block.decode(encode_header(ec.EntryType.DATA, 1) + b"ab")

    def test_declared_content_above_size_max_rejected(self):
        """`entry.value` is 13 bits, but values above SIZE_MAX are invalid."""
        with pytest.raises(ValueError, match="exceeds SIZE_MAX"):
            ec.Block.decode(encode_header(ec.EntryType.DATA, ec.SIZE_MAX + 1))

    def test_declared_content_above_size_max_with_full_body(self):
        """With a body that long, the block-size check fires first."""
        data = encode_header(ec.EntryType.DATA, ec.VALUE_MAX) + b"\x00" * ec.VALUE_MAX
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Block.decode(data)


class TestBlockTypeValidation:
    @pytest.mark.parametrize("type_bits", [0b000, 0b100, 0b101, 0b110, 0b111])
    def test_reserved_block_types_rejected(self, type_bits):
        """NULL is not a block type, and every high-bit-set type is reserved."""
        header = (type_bits << 13).to_bytes(2, "little") + (0).to_bytes(2, "little")
        with pytest.raises(ValueError, match="Invalid block type"):
            ec.Block.decode(header)
