"""Unit tests for data_model.primitive — PrimitiveInt, PrimitiveFloat."""

from re import I

import pytest

from hashbuffers import codec as ec
from hashbuffers.data_model.primitive import F32, F64, I32, I64, U8, U32


def _no_fetch(digest: bytes) -> ec.Block:
    raise AssertionError("should not fetch")


def _data(array: ec.Array) -> ec.Data:
    assert isinstance(array, ec.Data)
    return array


class TestCompactInt:
    def test_signed_zero_is_empty(self):
        assert bytes(_data(I32.encode(0).root).data) == b""
        assert bytes(_data(I64.encode(0).root).data) == b""

    def test_unsigned_zero_is_empty(self):
        assert bytes(_data(U8.encode(0).root).data) == b""
        assert bytes(_data(U32.encode(0).root).data) == b""

    def test_shortest_encoding(self):
        assert len(_data(I32.encode(127).root).data) == 1
        assert len(_data(I32.encode(128).root).data) == 2
        assert len(_data(I32.encode(-128).root).data) == 1
        assert len(_data(I32.encode(-129).root).data) == 2
        assert len(_data(U32.encode(255).root).data) == 1
        assert len(_data(U32.encode(256).root).data) == 2

    def test_zero_roundtrip(self):
        assert I32.decode(I32.encode(0).root, _no_fetch) == 0

    def test_overlong_encoding_rejected(self):
        array = ec.Data(align=1, stride=1, data=memoryview(b"\x01\x02\x03"))
        with pytest.raises(ValueError, match="longer"):
            U8.decode(array, _no_fetch)


class TestPrimitiveInt:
    def test_encode_decode_bytes_u8(self):
        encoded = U8.as_fixed().encode_bytes(255)
        assert encoded == b"\xff"
        assert U8.as_fixed().decode_bytes(encoded) == 255

    def test_encode_decode_bytes_i32_negative(self):
        encoded = I32.as_fixed().encode_bytes(-1)
        assert I32.as_fixed().decode_bytes(encoded) == -1

    def test_get_size(self):
        assert U8.as_fixed().get_size() == 1
        assert U32.as_fixed().get_size() == 4

    def test_get_alignment(self):
        assert U8.as_fixed().get_alignment() == 1
        assert I32.as_fixed().get_alignment() == 4

    def test_encode(self, store):
        array = U8.encode(5).root
        assert isinstance(array, ec.Data)
        assert U8.decode(array, store) == 5

        array = I32.encode(-0x7DEADBEE).root
        assert isinstance(array, ec.Data)
        assert I32.decode(array, store) == -0x7DEADBEE


class TestPrimitiveFloat:
    def test_f32_encode_decode_bytes(self):
        encoded = F32.as_fixed().encode_bytes(2.5)
        assert F32.as_fixed().decode_bytes(encoded) == pytest.approx(2.5)

    def test_f64_encode_decode_bytes(self):
        encoded = F64.as_fixed().encode_bytes(3.14)
        assert F64.as_fixed().decode_bytes(encoded) == pytest.approx(3.14)

    def test_f32_get_size(self):
        assert F32.as_fixed().get_size() == 4

    def test_f32_get_alignment(self):
        assert F32.as_fixed().get_alignment() == 4

    def test_f64_get_size(self):
        assert F64.as_fixed().get_size() == 8

    def test_format_property(self):
        assert F32.as_fixed().format == "<f"
        assert F64.as_fixed().format == "<d"

    def test_decode_roundtrip(self, store):
        float_value = 2.5
        array = F32.encode(float_value).root
        assert isinstance(array, ec.Data)
        assert F32.decode(array, store) == float_value

    def test_f64_decode_roundtrip(self, store):
        array = F64.encode(2.5).root
        assert isinstance(array, ec.Data)
        assert F64.decode(array, store) == 2.5

    @pytest.mark.parametrize("field_type, size", [(F32, 4), (F64, 8)])
    def test_scalar_is_single_element_data4(self, field_type, size):
        """wire-format-schema.md § Floating-point types.

        A float member is encoded as a *single-element* `DATA4` array of the
        corresponding primitive, so the stride is the type's size.
        """
        array = field_type.encode(1.5).root
        assert isinstance(array, ec.Data)
        assert array.align == 4
        assert array.stride == size
        assert array.element_count() == 1
