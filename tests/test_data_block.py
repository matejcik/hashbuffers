"""Tests for DataBlock."""

import pytest

from hashbuffers.codec import SIZE_MAX, DataBlock
from hashbuffers.util import unpack_flat_array


def test_encode_decode_data_block():
    data = b"hello world 123"
    encoded = DataBlock.build(data, stride=1).encode()
    block = DataBlock.decode(encoded)
    assert block.size == len(encoded)
    assert bytes(block.get_data()) == data


def test_encode_data_block_padding_alignment():
    raw_payload = b"ABCD"
    encoded = DataBlock.build(raw_payload, stride=4).encode()
    # block_header(2) + elem_info(2) + payload(4) = 8
    assert len(encoded) == 2 + 2 + len(raw_payload)
    assert encoded[4:] == raw_payload

    block = DataBlock.decode(encoded)
    assert bytes(block.get_data()) == raw_payload


def test_decode_block_size_mismatch():
    data = b"hello world 123"
    encoded = DataBlock.build(data, stride=1).encode()
    with pytest.raises(IOError, match="Expected to read to offset"):
        DataBlock.decode(encoded[:5])


def test_datablock_build_array_and_get_array_alignment():
    elems = [b"abc", b"def"]
    block = DataBlock.build_array(elems, stride=4)
    assert len(block) == len(elems)
    assert all(block[i].startswith(elem) for i, elem in enumerate(elems))
    elems_unpacked = unpack_flat_array(block.get_data(), elem_size=3, stride=4)
    assert list(elems_unpacked) == elems


def test_get_array_rejects_indivisible_element_count():
    """When data length is not divisible by stride, get_array must reject."""
    # 6 bytes of data with stride=4: 6 % 4 != 0
    block = DataBlock.build(b"abcdef", stride=4)
    with pytest.raises(ValueError, match="not divisible"):
        list(block)


def test_data_block_exactly_at_size_max():
    """A DataBlock with total size exactly SIZE_MAX (8191) is valid."""
    payload = b"A" * (SIZE_MAX - 4)  # block_header(2) + elem_info(2) = 4
    block = DataBlock.build(payload, stride=1)
    assert block.size == SIZE_MAX
    decoded = DataBlock.decode(block.encode())
    assert bytes(decoded.get_data()) == payload


def test_data_block_exceeds_max_size():
    data = b"A" * (SIZE_MAX - 3)  # headers are 4 bytes, so max payload is SIZE_MAX - 4
    with pytest.raises(ValueError, match="out of bounds"):
        DataBlock.build(data, stride=1).encode()


def test_data_block_8byte_elem_with_stride4():
    """8-byte elements use stride 8 (alignment 4 in this format)."""
    payload = b"ABCDEFGH"
    block = DataBlock.build(payload, stride=8)
    # block_header(2) + elem_info(2) + payload(8) = 12
    assert block.size == 12
    decoded = DataBlock.decode(block.encode())
    assert bytes(decoded.get_data()) == payload


def test_data_block_array_length():
    """element_count returns the correct element count."""
    elems = [b"aa", b"bb", b"cc"]
    block = DataBlock.build_array(elems, stride=2)
    assert block.element_count() == 3


def test_decode_rejects_trailing_data():
    """decode() must reject input with unparsed trailing bytes (exact block)."""
    encoded = DataBlock.build(b"x", stride=1).encode()
    with pytest.raises(IOError, match="Unparsed trailing data"):
        DataBlock.decode(encoded + b"trailing")


def test_zero_length_array_as_empty_data_block():
    """Spec: zero-length arrays can use an empty DATA block."""
    empty = DataBlock.build(b"", stride=4)
    assert empty.size == 4  # block_header(2) + elem_info(2)
    roundtrip = DataBlock.decode(empty.encode())
    assert roundtrip.element_count() == 0
    assert list(roundtrip) == []


def test_stride_roundtrip():
    """stride survives encode/decode."""
    block = DataBlock.build(b"\x00" * 12, stride=4)
    decoded = DataBlock.decode(block.encode())
    assert decoded.stride == 4
    assert decoded.element_count() == 3


def test_build_rejects_zero_stride():
    """build() rejects stride <= 0."""
    with pytest.raises(ValueError, match="positive"):
        DataBlock.build(b"x", stride=0)


def test_build_array_rejects_mismatched_lengths():
    """build_array() rejects elements with different lengths."""
    with pytest.raises(ValueError, match="same length"):
        DataBlock.build_array([b"ab", b"abc"], stride=1)


def test_build_array_rejects_elem_larger_than_stride():
    """build_array() rejects elements larger than stride."""
    with pytest.raises(ValueError, match="at least element size"):
        DataBlock.build_array([b"abcd"], stride=2)


def test_validate_rejects_zero_stride():
    """validate() rejects stride <= 0."""
    block = DataBlock(DataBlock.BLOCK_TYPE, 0, b"\x00\x00\x00", 0)
    block.size = block.compute_size()
    with pytest.raises(ValueError, match="positive"):
        block.validate()


def test_validate_rejects_bad_data_length():
    """validate() rejects data not divisible by stride."""
    # 5 bytes of data with stride=4: 5 % 4 != 0
    block = DataBlock(DataBlock.BLOCK_TYPE, 0, b"\x00" * 5, 4)
    block.size = block.compute_size()
    with pytest.raises(ValueError, match="not a multiple"):
        block.validate()


def test_getitem_slice():
    """__getitem__ with slice returns a list of elements."""
    elems = [b"aa", b"bb", b"cc", b"dd"]
    block = DataBlock.build_array(elems, stride=2)
    assert block[1:3] == [b"bb", b"cc"]
    assert block[:2] == [b"aa", b"bb"]
    assert block[2:] == [b"cc", b"dd"]
