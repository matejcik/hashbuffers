"""Tests for STRUCT_ID support in the DSL and on the wire."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.schema import U8, Bytes, Field, HashBuffer


class WithStructId(HashBuffer):
    STRUCT_ID = 0x1234
    value: int = Field(0, U8, required=True)


class BigInner(HashBuffer):
    STRUCT_ID = 0x1234
    data: bytes = Field(0, Bytes, required=True)


class Nested(HashBuffer):
    STRUCT_ID = 0x10
    inner: BigInner = Field(0, BigInner, required=True)


class WithoutStructId(HashBuffer):
    value: int = Field(0, U8, required=True)


class TestStructId:
    def test_root_struct_id_on_the_wire(self):
        data, _ = WithStructId(value=1).encode()
        block = ec.Block.decode(data)
        assert isinstance(block.body, ec.Table)
        assert block.body.struct_id == 0x1234

    def test_unspecified_struct_id_on_the_wire(self):
        data, _ = WithoutStructId(value=1).encode()
        block = ec.Block.decode(data)
        assert isinstance(block.body, ec.Table)
        assert block.body.struct_id == ec.STRUCT_ID_UNSPECIFIED

    def test_nested_struct_id_is_propagated(self):
        # The nested struct (2 + 8185 bytes) fits a block by itself, but not
        # inside the outer table (2 + 2 + 8185 > SIZE_MAX), so it is outlinked.
        data, store = Nested(inner=BigInner(data=b"x" * 8185)).encode()
        block = ec.Block.decode(data)
        assert isinstance(block.body, ec.Table)
        assert block.body.struct_id == 0x10
        links = block.body.slots[0].decode()
        assert isinstance(links, ec.Links)
        inner_block = store.fetch(links[0].digest)
        assert isinstance(inner_block.body, ec.Table)
        assert inner_block.body.struct_id == 0x1234

    def test_decode_verifies_struct_id(self):
        class Other(HashBuffer):
            STRUCT_ID = 0x99
            value: int = Field(0, U8, required=True)

        data, store = WithStructId(value=1).encode()
        with pytest.raises(ValueError, match="Struct ID mismatch"):
            Other.decode(data, store)

    def test_decode_accepts_unspecified(self):
        data, store = WithoutStructId(value=5).encode()
        decoded = WithStructId.decode(data, store)
        assert decoded.value == 5

    def test_roundtrip(self):
        data, store = Nested(inner=BigInner(data=b"x" * 8184)).encode()
        decoded = Nested.decode(data, store)
        assert decoded.inner.data == b"x" * 8184
