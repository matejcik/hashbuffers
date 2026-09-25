"""Tests for DataBlock."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.arrays import build_data_array
from hashbuffers.codec import (
    SIZE_MAX,
    Block,
    BlockStore,
    Data,
    DataBlock,
    OutlinkedBlock,
    Slot,
    Table,
)
from hashbuffers.util import pack_flat_array, unpack_flat_array


def test_encode_decode_data_block():
    data = b"hello world 123"
    array = Data(data=memoryview(data), align=1, stride=1)
    encoded = Block.from_array(array).encode()
    assert len(encoded) == 4 + array.byte_size()
    decoded = Block.decode(encoded).body
    assert len(decoded) == len(data)
    assert decoded.data == data


def test_encode_data_block_padding_alignment():
    raw_payload = b"ABCD"
    array = Data(data=memoryview(raw_payload), align=4, stride=4)
    encoded = Block.from_array(array).encode()
    # header(4) + payload(4) = 8
    assert len(encoded) == 4 + len(raw_payload)
    assert encoded[4:] == raw_payload

    decoded = Block.decode(encoded)
    assert bytes(decoded.body.data) == raw_payload


def test_decode_block_size_mismatch():
    data = b"hello world 123"
    array = Data(data=memoryview(data), align=1, stride=1)
    encoded = Block.from_array(array).encode()
    with pytest.raises(EOFError, match="Expected to read to offset"):
        Block.decode(encoded[:5])


def test_datablock_build_array_and_get_array_alignment():
    elems = [b"abc", b"def"]
    array = build_data_array(elems, align=4).root
    assert isinstance(array, Data)
    assert len(array) == len(elems)
    assert all(bytes(array[i]).startswith(elem) for i, elem in enumerate(elems))
    elems_unpacked = unpack_flat_array(array.data, elem_size=3, stride=4)
    assert list(elems_unpacked) == elems


def test_get_array_rejects_indivisible_element_count():
    """When data length is not divisible by stride, validation must reject."""
    # 6 bytes of data with stride=4: 6 % 4 != 0
    array = Data(data=memoryview(b"abcdef"), align=1, stride=4)
    with pytest.raises(ValueError, match="not a multiple"):
        array.validate()


def test_data_block_exactly_at_size_max():
    """A Data block whose content is exactly SIZE_MAX is valid."""
    payload = b"A" * SIZE_MAX
    array = Data(data=memoryview(payload), align=1, stride=1)
    block = Block.from_array(array)
    assert block.header.data_size == SIZE_MAX
    decoded = Block.decode(block.encode())
    assert bytes(decoded.body.data) == payload


def test_data_block_exceeds_max_size():
    data = b"A" * (SIZE_MAX + 1)
    array = Data(data=memoryview(data), align=1, stride=1)
    with pytest.raises(ValueError, match="too large"):
        Block.from_array(array).encode()


def test_data_block_8byte_elem_with_stride8():
    """8-byte elements use stride 8 (alignment 4)."""
    payload = b"ABCDEFGH"
    array = Data(data=memoryview(payload), align=4, stride=8)
    block = Block.from_array(array)
    # header(4) + payload(8) = 12
    assert block.header.data_size == 8
    assert len(block.encode()) == 12
    decoded = Block.decode(block.encode()).body
    assert isinstance(decoded, Data)
    assert bytes(decoded.data) == payload
    assert decoded.stride == 8


def test_data_block_array_length():
    """element_count returns the correct element count."""
    elems = [b"aa", b"bb", b"cc"]
    array = build_data_array(elems, align=2).root
    assert array.element_count() == 3


def test_decode_rejects_trailing_data():
    """decode() must reject input with unparsed trailing bytes (exact block)."""
    array = Data(data=memoryview(b"x"), align=1, stride=1)
    encoded = Block.from_array(array).encode()
    with pytest.raises(IOError, match="Unparsed trailing data"):
        Block.decode(encoded + b"trailing")


def test_zero_length_array_as_empty_data_block():
    """Spec: zero-length arrays can use an empty DATA block."""
    empty = Data.empty(align=4)
    block = Block.from_array(empty)
    assert block.header.data_size == 0
    assert len(block.encode()) == 4  # header only
    roundtrip = Block.decode(block.encode())
    assert roundtrip.element_count() == 0
    assert list(roundtrip.body) == []


def test_stride_roundtrip():
    """stride survives encode/decode."""
    array = Data(data=memoryview(b"\x00" * 12), align=1, stride=4)
    decoded = Block.decode(Block.from_array(array).encode()).body
    assert isinstance(decoded, Data)
    assert decoded.stride == 4
    assert decoded.element_count() == 3


def test_validate_rejects_zero_stride():
    """validate() rejects stride <= 0."""
    array = Data(align=1, stride=0, data=memoryview(b"\x00" * 3))
    with pytest.raises(ValueError, match="out of bounds"):
        array.validate()


def test_validate_rejects_bad_data_length():
    """validate() rejects data not divisible by stride."""
    # 5 bytes of data with stride=4: 5 % 4 != 0
    array = Data(align=1, stride=4, data=memoryview(b"\x00" * 5))
    with pytest.raises(ValueError, match="not a multiple"):
        array.validate()


def test_getitem_slice():
    """__getitem__ with slice returns a list of elements."""
    elems = [b"aa", b"bb", b"cc", b"dd"]
    array = Data(data=memoryview(pack_flat_array(elems, stride=2)), align=1, stride=2)
    assert [bytes(x) for x in array[1:3]] == [b"bb", b"cc"]
    assert [bytes(x) for x in array[:2]] == [b"aa", b"bb"]
    assert [bytes(x) for x in array[2:]] == [b"cc", b"dd"]


def test_validate_rejects_bad_align():
    array = Data(align=3, stride=3, data=memoryview(b""))
    with pytest.raises(ValueError, match="Invalid align"):
        array.validate()


def test_validate_rejects_stride_not_multiple_of_align():
    array = Data(align=4, stride=2, data=memoryview(b""))
    with pytest.raises(ValueError, match="not a multiple of align"):
        array.validate()
