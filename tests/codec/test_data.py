"""Tests for DataBlock, DATA validation, and DATA metadata."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.codec import SIZE_MAX, Block, Data


def test_data_block_exactly_at_size_max():
    """A Data block whose content is exactly SIZE_MAX is valid."""
    payload = b"A" * SIZE_MAX
    array = Data(data=memoryview(payload), stride=1)
    block = Block.from_array(array)
    assert block.header.data_size == SIZE_MAX
    decoded = Block.decode(block.encode())
    assert bytes(decoded.body.data) == payload


def test_data_block_exceeds_max_size():
    data = b"A" * (SIZE_MAX + 1)
    array = Data(data=memoryview(data), stride=1)
    with pytest.raises(ValueError, match="too large"):
        Block.from_array(array).encode()


def test_zero_length_array_as_empty_data_block():
    """Spec: zero-length arrays can use an empty DATA block."""
    empty = Data.empty()
    block = Block.from_array(empty)
    assert block.header.data_size == 0
    assert len(block.encode()) == 4  # header only
    roundtrip = Block.decode(block.encode())
    assert roundtrip.element_count() == 0
    assert list(roundtrip.body) == []


def test_validate_rejects_zero_stride():
    """validate() rejects stride <= 0."""
    array = Data(stride=0, data=memoryview(b"\x00" * 3))
    with pytest.raises(ValueError, match="out of bounds"):
        array.validate()


def test_validate_rejects_bad_data_length():
    """validate() rejects data not divisible by stride."""
    # 5 bytes of data with stride=4: 5 % 4 != 0
    array = Data(stride=4, data=memoryview(b"\x00" * 5))
    with pytest.raises(ValueError, match="not a multiple"):
        array.validate()


def test_getitem_slice():
    """__getitem__ with slice returns a list of elements."""
    elems = [b"aa", b"bb", b"cc", b"dd"]
    data = b"".join(elems)
    array = Data(data=memoryview(data), stride=2)
    assert [bytes(x) for x in array[1:3]] == [b"bb", b"cc"]
    assert [bytes(x) for x in array[:2]] == [b"aa", b"bb"]
    assert [bytes(x) for x in array[2:]] == [b"cc", b"dd"]


class TestDataMetadata:
    def test_stride_roundtrip(self):
        """Any stride is legal; the header carries it. Payload is stored as-is."""
        payload = b"ABCDEFGHI"
        array = ec.Data(stride=3, data=memoryview(payload))
        block = ec.Block.from_array(array)
        assert block.header.metadata == 3
        encoded = block.encode()
        assert encoded[4:] == payload
        decoded = ec.Block.decode(encoded)
        assert isinstance(decoded.body, ec.Data)
        assert decoded.body.stride == 3
        assert decoded.element_count() == 3
        assert bytes(decoded.body.data) == payload

    def test_stride_reserved_bits_rejected(self):
        payload = b"A" * 4
        header = ec.Entry(ec.EntryType.DATA, 4).encode() + (1 << 13).to_bytes(
            2, "little"
        )
        with pytest.raises(ValueError, match="DATA reserved"):
            ec.Block.decode(header + payload)

    def test_stride_over_size_max_rejected(self):
        array = ec.Data(stride=ec.SIZE_MAX + 1, data=memoryview(b"\x00" * 9))
        with pytest.raises(ValueError, match="out of bounds"):
            array.validate()
