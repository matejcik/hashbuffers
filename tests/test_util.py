"""Unit tests for hashbuffers.util — align_up, pack/unpack_flat_array."""

import pytest

from hashbuffers.util import (
    align_up,
    bit_length,
    chunk_even_sized,
    pack_flat_array,
    unpack_flat_array,
)


class TestAlignUp:
    def test_no_padding_needed(self):
        assert align_up(4, 4) == 4

    def test_padding_applied(self):
        assert align_up(3, 4) == 4

    def test_align_1(self):
        assert align_up(7, 1) == 7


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


class TestPackFlatArray:
    def test_empty_list(self):
        assert pack_flat_array([], 1) == b""

    def test_single_element(self):
        assert pack_flat_array([b"\x01\x02\x03\x04"], 4) == b"\x01\x02\x03\x04"

    def test_elements_with_padding(self):
        result = pack_flat_array([b"\x01\x02\x03", b"\x04\x05\x06"], 4)
        # 3-byte elements padded to 4 bytes each
        assert result == b"\x01\x02\x03\x00\x04\x05\x06\x00"

    def test_mismatched_lengths_raises(self):
        with pytest.raises(ValueError, match="same length"):
            pack_flat_array([b"\x01", b"\x02\x03"], 1)

    def test_elem_larger_than_stride_raises(self):
        with pytest.raises(ValueError, match="exceeds stride"):
            pack_flat_array([b"\x01\x02\x03"], 2)


class TestUnpackFlatArray:
    def test_roundtrip_with_pack(self):
        elements = [b"\x01\x02\x03", b"\x04\x05\x06"]
        packed = pack_flat_array(elements, 4)
        result = unpack_flat_array(packed, 3, 4)
        assert [bytes(r) for r in result] == elements

    def test_non_divisible_length_raises(self):
        with pytest.raises(ValueError, match="not divisible"):
            list(unpack_flat_array(b"\x01\x02\x03\x04\x05", 4, 4))

    def test_strips_padding(self):
        # 2-byte elements with stride=4 → padded to 4 bytes each
        packed = pack_flat_array([b"\x01\x02", b"\x03\x04"], 4)
        result = list(unpack_flat_array(packed, 2, 4))
        assert len(result) == 2
        assert bytes(result[0]) == b"\x01\x02"
        assert bytes(result[1]) == b"\x03\x04"

    def test_no_padding_when_elem_size_equals_stride(self):
        # When elem_size == stride, no padding is stripped
        packed = pack_flat_array([b"\x01\x02\x03\x04"], 4)
        result = list(unpack_flat_array(packed, 4, 4))
        assert bytes(result[0]) == b"\x01\x02\x03\x04"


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
