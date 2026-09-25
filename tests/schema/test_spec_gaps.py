"""Known spec gaps: tests that currently FAIL against the implementation.

Nothing in this file should be deleted or weakened to make it pass. Each test
documents a requirement from `wire-format-schema.md` that the implementation does
not yet meet. When the implementation is fixed, drop the `xfail` marker (or remove
the test if it was a duplicate).
"""

import typing as t

import pytest

from hashbuffers import codec as ec
from hashbuffers.schema import U8, Bytes, Field, HashBuffer

from .conftest import decode


class InlineBig(HashBuffer):
    data: bytes | None = Field(0, Bytes, required=False, inline=True)


class SmallField(HashBuffer):
    x: int | None = Field(0, U8, required=False)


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


def test_outlinked_non_outlinkable_member_is_rejected():
    """wire-format-schema.md § Structs / Validation step 3.

    An outlinked member MUST be outlinkable, that is, its data *can* be larger
    than 36 bytes. A `u8` cannot be, so a one-link `LINKS` entry standing in
    for it MUST be rejected by the reader.

    Proposed fix (not implemented): `StructType._decode_field` should reject an
    outlink whose field type has a fixed size of 36 bytes or less -- i.e. when
    `field.type.as_fixed() is not None and field.type.as_fixed().get_size() <= 36`,
    or, for non-fixed types, when the member's encoding cannot exceed 36 bytes.
    """
    data = ec.Data(align=1, stride=1, data=memoryview(b"\x2a"))
    outlink = ec.OutlinkedBlock.outlink(data)
    links = ec.Links(
        descent_depth=ec.DESCENT_DEPTH_MAX,
        leaf_type=ec.EntryType.DATA1,
        links=[outlink.link],
    )
    table = ec.Table(depth=0, slots=[ec.Slot.new(links)])
    with pytest.raises(ValueError, match="outlinkable"):
        decode(SmallField, table, ec.BlockStore([outlink]))
