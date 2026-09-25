"""Unit tests for the codec's primitive helpers.

`Entry` (the tagged 16-bit integer), `BlockHeader`, `Link`, and the
`Reader`/`Writer` cursors. Everything here is exercised directly, without
going through a block.
"""

import pytest

from hashbuffers import codec as ec


class TestEntry:
    def test_roundtrip(self):
        for entry in (
            ec.Entry(ec.EntryType.DATA1, 1234),
            ec.Entry(ec.EntryType.TABLE, ec.SIZE_MAX),
            ec.Entry(ec.EntryType.NULL, 0),
        ):
            assert ec.Entry.decode(entry.encode()) == entry

    def test_encode_layout(self):
        """`type` is the top 3 bits, `value` the low 13 bits."""
        encoded = ec.Entry(ec.EntryType.DATA4, 6).encode()
        assert encoded == (0b110 << 13 | 6).to_bytes(2, "little")

    def test_read_consumes_two_bytes(self):
        reader = ec.Reader(b"\x06\x80rest")
        assert ec.Entry.read(reader) == ec.Entry(ec.EntryType.DATA1, 6)
        assert reader.tell() == 2

    def test_from_int(self):
        assert ec.Entry.from_int(0x2002) == ec.Entry(ec.EntryType.TABLE, 2)

    def test_with_value_preserves_type(self):
        entry = ec.Entry(ec.EntryType.DATA2, 1).with_value(7)
        assert entry == ec.Entry(ec.EntryType.DATA2, 7)

    def test_value_out_of_bounds(self):
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Entry(ec.EntryType.DATA1, ec.VALUE_MAX + 1)
        with pytest.raises(ValueError, match="out of bounds"):
            ec.Entry(ec.EntryType.DATA1, -1)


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


class TestCheckBounds:
    def test_in_bounds(self):
        ec.check_bounds(5, 1, 10)

    def test_out_of_bounds(self):
        with pytest.raises(ValueError, match="out of bounds"):
            ec.check_bounds(0, 1, 10)
