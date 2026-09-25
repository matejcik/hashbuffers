"""Unit tests for data_model.array.FixedArrayType — init, encode, decode paths."""

import pytest

from hashbuffers.data_model.array import FixedArrayType
from hashbuffers.data_model.primitive import U32

U32_FIXED = U32.as_fixed()


class TestFixedArrayTypeInit:
    def test_valid(self):
        fa = FixedArrayType(U32_FIXED, 3)
        assert fa.count == 3

    def test_too_large_raises(self):
        with pytest.raises(ValueError, match="too large"):
            FixedArrayType(U32_FIXED, 100000)

    def test_get_size(self):
        fa = FixedArrayType(U32_FIXED, 3)
        assert fa.get_size() == 12  # 3 * 4

    def test_get_alignment(self):
        fa = FixedArrayType(U32_FIXED, 3)
        assert fa.get_alignment() == 4


class TestFixedArrayTypeEncodeBytes:
    def test_roundtrip(self):
        fa = FixedArrayType(U32_FIXED, 3)
        encoded = fa.encode_bytes([1, 2, 3])
        decoded = fa.decode_bytes(encoded)
        assert list(decoded) == [1, 2, 3]

    def test_wrong_count_raises(self):
        fa = FixedArrayType(U32_FIXED, 3)
        with pytest.raises(ValueError, match="expects 3 elements"):
            fa.encode_bytes([1, 2])

    def test_wrong_size_raises(self):
        fa = FixedArrayType(U32_FIXED, 3)
        with pytest.raises(ValueError, match="Expected 12 bytes"):
            fa.decode_bytes(b"\x00" * 8)
