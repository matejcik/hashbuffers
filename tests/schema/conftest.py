"""Shared fixtures and schema classes for schema tests."""

import typing as t

from hashbuffers import codec as ec
from hashbuffers.schema import (
    I16,
    U8,
    U16,
    U32,
    Array,
    Bytes,
    Field,
    HashBuffer,
)

T = t.TypeVar("T", bound=HashBuffer)

# --- Reusable schema classes ---


class SimpleStruct(HashBuffer):
    x: int | None = Field(0, U32, required=False)
    y: int | None = Field(1, I16, required=False)


class Inner(HashBuffer):
    value: int | None = Field(0, U8, required=False)


class Outer(HashBuffer):
    name: bytes | None = Field(0, Bytes, required=False)
    inner: Inner | None = Field(1, Inner, required=False)


class Item(HashBuffer):
    id: int | None = Field(0, U16, required=False)
    data: bytes | None = Field(1, Bytes, required=False)


class Container(HashBuffer):
    items: t.Sequence[Item] | None = Field(0, Array(Item), required=False)


class RequiredStruct(HashBuffer):
    name: bytes = Field(0, Bytes, required=True)
    value: int = Field(1, U32, required=True)


class ArrayStruct(HashBuffer):
    values: t.Sequence[int] | None = Field(0, Array(U32), required=False)


class BlobStruct(HashBuffer):
    data: bytes | None = Field(0, Bytes, required=False)


class StringsStruct(HashBuffer):
    strings: t.Sequence[bytes] | None = Field(0, Array(Bytes), required=False)


class AllOptional(HashBuffer):
    a: int | None = Field(0, U32, required=False)
    b: bytes | None = Field(1, Bytes, required=False)
    c: t.Sequence[int] | None = Field(2, Array(U8), required=False)
    d: t.Sequence[bytes] | None = Field(3, Array(Bytes), required=False)


Vec3 = Array(U32, count=3)


def decode(
    struct: type[T], array: ec.Array | ec.BlockTree, store: ec.BlockStore | None = None
) -> T:
    if isinstance(array, ec.BlockTree):
        store = store or array.outlinks
        array = array.root
    if store is None:
        store = ec.BlockStore()
    try:
        block = ec.Block.from_array(array)
        block_bytes = block.encode()
    except Exception as e:
        raise AssertionError(f"Failed to decode: {e}") from e
    return struct.decode(block_bytes, store)


def member_array(block_bytes: bytes, slot: int = 0) -> ec.Array | None:
    """Decode an encoded struct root block and return member `slot`."""
    block = ec.Block.decode(block_bytes)
    assert isinstance(block.body, ec.Table)
    return block.body.slots[slot].decode()


def assert_link_tree(block_bytes: bytes, slot: int = 0) -> ec.Links:
    """Assert that member `slot` was encoded as a link tree root."""
    array = member_array(block_bytes, slot)
    assert isinstance(array, ec.Links), (
        f"expected a LINKS root, got {type(array).__name__}; "
        "this test no longer exercises the link-tree path"
    )
    return array
