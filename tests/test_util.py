"""Unit tests for hashbuffers.util — chunking, pack/unpack_flat_array."""

import pytest

from hashbuffers.util import (
    bit_length,
    chunk_even_sized,
    unpack_flat_array,
)


class TestChunkEvenSized:
    def test_empty(self):
        assert chunk_even_sized([], 3) == []

    def test_two_chunks_big_first(self):
        # two chunks, the bigger one first (per the spec's algorithm)
        assert chunk_even_sized([0, 1, 2, 3, 4], 3) == [[0, 1, 2], [3, 4]]

    def test_exact_multiple(self):
        assert chunk_even_sized(list(range(6)), 4) == [[0, 1, 2], [3, 4, 5]]

    def test_non_positive_max_rejected(self):
        with pytest.raises(ValueError, match="not positive"):
            chunk_even_sized([1], 0)

    def test_balanced(self):
        for count in range(1, 60):
            for max_per_chunk in (1, 2, 3, 7, 13):
                chunks = chunk_even_sized(list(range(count)), max_per_chunk)
                sizes = {len(chunk) for chunk in chunks}
                assert sum(len(chunk) for chunk in chunks) == count
                assert max(sizes) - min(sizes) <= 1
                assert all(len(chunk) <= max_per_chunk for chunk in chunks)


class TestUnpackFlatArray:
    def test_roundtrip_with_pack(self):
        elements = [b"\x01\x02\x03", b"\x04\x05\x06"]
        packed = b"".join(elements)
        result = unpack_flat_array(packed, 3)
        assert [bytes(r) for r in result] == elements

    def test_non_divisible_length_raises(self):
        with pytest.raises(ValueError, match="not divisible"):
            list(unpack_flat_array(b"\x01\x02\x03\x04\x05", 4))


class TestBitLength:
    @pytest.mark.parametrize(
        "value, expected",
        [
            (0, 0),
            (1, 1),
            (2, 2),
            (255, 8),
            (256, 9),
            (2**32 - 1, 32),
            (2**32, 33),
            (2**64 - 1, 64),
            (2**64, 65),
        ],
    )
    def test_unsigned(self, value, expected):
        assert bit_length(value, False) == expected

    @pytest.mark.parametrize(
        "value, expected",
        [
            (0, 0),
            (-1, 1),
            (1, 2),
            (-2, 2),
            (2, 3),
            (127, 8),
            (-128, 8),
            (128, 9),
            (-129, 9),
            (2**31 - 1, 32),
            (-(2**31), 32),
            (2**31, 33),
            (-(2**31) - 1, 33),
            (2**63 - 1, 64),
            (-(2**63), 64),
            (2**63, 65),
            (-(2**63) - 1, 65),
        ],
    )
    def test_signed(self, value, expected):
        assert bit_length(value, True) == expected
