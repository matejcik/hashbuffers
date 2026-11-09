"""Tests for inline struct members."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.data_model.array import DataArrayType
from hashbuffers.data_model.primitive import U8
from hashbuffers.data_model.struct import StructField, StructType
from hashbuffers.schema import Bytes, Field, HashBuffer

from .conftest import decode


class InlineBig(HashBuffer):
    data: bytes | None = Field(0, Bytes, required=False, inline=True)


def test_inline_field_rejects_outlink():
    class InlineName(HashBuffer):
        name: bytes | None = Field(0, Bytes, required=False, inline=True)

    fake_link = ec.Link(b"\xaa" * 32, 1)
    links = ec.Links(links=[fake_link], descent_depth=0)
    table = ec.fit_struct([links])
    with pytest.raises(ValueError, match="cannot be linked"):
        decode(InlineName, table)


@pytest.mark.xfail(
    reason=(
        "inline=True is only enforced on decode. encode() outlinks an oversized "
        "inline member instead of failing, emitting bytes its own decoder rejects."
    ),
    strict=True,
)
def test_inline_member_must_not_be_outlinked_on_encode():
    """wire-format-schema.md § Inlining, § Fitting step 2.

    An `inline` member MUST stay embedded. If its value is too large to fit,
    encoding MUST fail -- the encoder must not outlink it.
    """
    obj = InlineBig(data=b"x" * ec.SIZE_MAX)
    with pytest.raises(ValueError):
        obj.encode()


def _counted_fetch(store: ec.BlockStore):
    calls = 0
    real_fetch = store.fetch

    def counted(digest: bytes) -> ec.Block:
        nonlocal calls
        calls += 1
        return real_fetch(digest)

    return counted, lambda: calls


def test_inline_rejects_link_tree():
    array_type = DataArrayType(U8.as_fixed())
    left = ec.Data(data=memoryview(bytes([1, 2])), align=1, stride=1)
    right = ec.Data(data=memoryview(bytes([3])), align=1, stride=1)
    left_link = ec.OutlinkedBlock.outlink(left)
    right_link = ec.OutlinkedBlock.outlink(right)
    links = ec.Links(
        descent_depth=0,
        links=[
            left_link.link,
            ec.Link(
                right_link.link.digest,
                left_link.link.limit + right_link.link.limit,
            ),
        ],
    )
    store = ec.BlockStore([left_link, right_link])
    table = ec.Table(depth=0, slots=[ec.Slot.new(links)])
    counted, fetches = _counted_fetch(store)

    eager = StructType([StructField(0, "nums", array_type, inline=True)])
    with pytest.raises(ValueError, match="cannot be linked"):
        eager.decode(table, counted)
    assert fetches() == 0

    lazy = StructType([StructField(0, "nums", array_type)])
    decoded = lazy.decode(table, counted)
    assert fetches() == 0
    assert list(decoded["nums"]) == [1, 2, 3]
    assert fetches() == 2
