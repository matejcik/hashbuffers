"""Tests for hashbuffers.inspector."""

from __future__ import annotations

import json
import typing as t
from pathlib import Path

from hashbuffers import codec as ec
from hashbuffers.inspector import (
    InspectionResult,
    inspect_and_format,
    inspect_block,
)

VECTORS_DIR = Path(__file__).parent.parent.parent / "vectors_json"


def _data(payload: bytes, align: int, stride: int | None = None) -> ec.Data:
    return ec.Data(
        align=align,
        stride=align if stride is None else stride,
        data=memoryview(payload),
    )


def _table(
    *arrays: ec.Array | None,
    depth: int = 1,
    struct_id: int = ec.STRUCT_ID_UNSPECIFIED,
) -> ec.Table:
    return ec.Table(
        depth=depth,
        slots=[ec.Slot.new(a) for a in arrays],
        struct_id=struct_id,
    )


def _links(
    *links: ec.Link,
    depth: int = 0,
    leaf_type: ec.EntryType | None = ec.EntryType.DATA1,
) -> ec.Links:
    return ec.Links(descent_depth=depth, links=list(links), leaf_type=leaf_type)


def _encode(array: ec.Array) -> bytes:
    return ec.Block.from_array(array).encode()


def _load_vectors(name: str) -> list[dict[str, t.Any]]:
    return json.loads((VECTORS_DIR / name).read_text())


# ---- Result formatting ----


def test_inspection_result_to_dict_empty() -> None:
    result = InspectionResult(block_type="TABLE", size=8)
    assert result.to_dict() == {"block_type": "TABLE", "size": 8}


def test_inspection_result_to_dict_with_details_and_error() -> None:
    result = InspectionResult(
        block_type="TABLE",
        size=8,
        details={"struct_id": 0xFFFF},
        error="Validation: bad",
    )
    assert result.to_dict() == {
        "block_type": "TABLE",
        "size": 8,
        "struct_id": 0xFFFF,
        "error": "Validation: bad",
    }


def test_inspection_result_to_text() -> None:
    result = InspectionResult(
        block_type="TABLE",
        size=8,
        details={"struct_id": 0xFFFF},
        error="Validation: bad",
    )
    text = result.to_text()
    assert "TABLE block (content 8 bytes)" in text
    assert "struct_id: 65535" in text
    assert "ERROR: Validation: bad" in text


def test_inspection_result_to_text_indent() -> None:
    result = InspectionResult(block_type="DATA1", size=1)
    assert result.to_text(indent=2).startswith("    DATA1 block")


def test_inspection_result_unknown_block_type() -> None:
    assert InspectionResult().to_text().startswith("??? block")


def test_format_details_unknown_key() -> None:
    result = InspectionResult(details={"foo": "bar"})
    assert "foo: bar" in result.to_text()


# ---- DATA blocks ----


def test_inspect_data_block() -> None:
    block = ec.DataBlock.from_array(_data(b"\x01\x00\x00\x00\x02\x00\x00\x00", 4))
    result = inspect_block(block.encode())

    assert result.block_type == "DATA4"
    assert result.size == 8
    assert result.error is None
    assert result.details == {
        "align": 4,
        "stride": 4,
        "elem_count": 2,
        "data": "0100000002000000",
    }


def test_inspect_data_block_truncates_long_data() -> None:
    block = ec.DataBlock.from_array(_data(b"x" * 100, 1))
    result = inspect_block(block.encode())

    assert result.details is not None
    assert result.details["data"].endswith("... (100 bytes total)")


def test_inspect_data_block_with_zero_stride() -> None:
    """A zero stride is invalid but must not crash the inspector."""
    content = b"\x00\x00"
    header = ec.Entry(ec.EntryType.DATA1, len(content)).encode() + (0).to_bytes(
        2, "little"
    )
    result = inspect_block(header + content)

    assert result.details is not None
    assert result.details["stride"] == 0
    assert result.details["elem_count"] is None
    assert result.error == "Stride 0 is out of bounds (0-8188)"


def test_inspect_data_block_with_reserved_metadata_bits() -> None:
    """Reserved metadata bits are reported, with the raw payload preserved."""
    content = b"\x00\x00\x00\x00"
    header = ec.Entry(ec.EntryType.DATA1, len(content)).encode() + (1 << 13).to_bytes(
        2, "little"
    )
    result = inspect_block(header + content)

    assert result.block_type == "DATA1"
    assert result.error == "DATA reserved metadata bits set"
    assert result.details == {"aux": 1 << 13, "raw": content.hex()}


# ---- TABLE blocks ----


def test_inspect_table_block() -> None:
    inner = ec.Table.empty()
    links = _links(ec.Link(b"\x01" * 32, 7), leaf_type=None)
    table = _table(_data(b"c", 1), inner, links, depth=1)
    result = inspect_block(_encode(table))

    assert result.block_type == "TABLE"
    assert result.error is None
    details = result.details
    assert details is not None
    assert details["struct_id"] == ec.STRUCT_ID_UNSPECIFIED
    assert details["depth"] == ec.NESTING_DEPTH_MAX

    first, second, third = details["slots"]
    assert first["type"] == "DATA1"
    assert first["align"] == 1
    assert first["stride"] == 1
    assert first["data"] == "63"
    assert second["nested"]["type"] == "TABLE"
    assert second["nested"]["slots"] == []
    assert third["nested"]["type"] == "LINKS"
    assert third["nested"]["elem_count"] == 7
    assert third["nested"]["links"] == [f"digest={'01' * 32} limit=7"]


def test_inspect_table_block_with_null_slot() -> None:
    result = inspect_block(_encode(_table(None, _data(b"x", 1))))
    assert result.details is not None
    assert result.to_text().count("NULL") == 1


def test_inspect_table_block_struct_id() -> None:
    table = _table(_data(b"x", 1), struct_id=0x1234)
    result = inspect_block(_encode(table))
    assert result.details is not None
    assert result.details["struct_id"] == 0x1234


def test_inspect_slot_decode_error_is_reported() -> None:
    """A malformed nested TABLE is shown as a slot error, not a block error."""
    bad_slot = ec.Slot(
        entry=ec.Entry(ec.EntryType.TABLE, 2),
        body_bytes=memoryview(b"\x00\x00"),
        depth=0,
    )
    table = ec.Table(depth=1, slots=[bad_slot])
    result = inspect_block(_encode(table))

    assert result.error is not None
    assert "out of bounds" in result.error
    assert result.details is not None
    slot = result.details["slots"][0]
    assert slot["type"] == "TABLE"
    assert "error" in slot


def test_inspect_table_block_validation_failure_shows_structure() -> None:
    """Unsorted embedded LINKS limits fail validation but are still displayed."""
    links = _links(
        ec.Link(b"\x01" * 32, 5),
        ec.Link(b"\x02" * 32, 5),
        leaf_type=None,
    )
    result = inspect_block(_encode(_table(links)))

    assert result.error is not None
    assert "not ascending" in result.error
    assert result.details is not None
    assert result.details["slots"][0]["nested"]["type"] == "LINKS"


# ---- LINKS blocks ----


def test_inspect_links_block() -> None:
    links = _links(
        ec.Link(b"\x01" * 32, 3),
        ec.Link(b"\x02" * 32, 5),
        depth=1,
        leaf_type=ec.EntryType.DATA1,
    )
    result = inspect_block(_encode(links))

    assert result.block_type == "LINKS"
    assert result.error is None
    assert result.details == {
        "descent_depth": 1,
        "leaf_type": "DATA1",
        "elem_count": 5,
        "links": [
            f"digest={'01' * 32} limit=3",
            f"digest={'02' * 32} limit=5",
        ],
    }


def test_inspect_links_block_with_reserved_metadata_bits() -> None:
    links = _links(ec.Link(b"\x01" * 32, 3), ec.Link(b"\x02" * 32, 5))
    content = links.encode()
    header = ec.Entry(ec.EntryType.LINKS, len(content)).encode() + (1).to_bytes(
        2, "little"
    )
    result = inspect_block(header + content)

    assert result.block_type == "LINKS"
    assert result.error == "LINKS reserved metadata bits set"
    assert result.details is not None
    assert result.details["aux"] == 1
    assert result.details["raw"].startswith(content[:64].hex())
    assert result.details["raw"].endswith("(72 bytes total)")


# ---- Fault tolerance ----


def test_inspect_too_short() -> None:
    for data in (b"", b"\x00", b"\x00\x00\x00"):
        result = inspect_block(data)
        assert result.error is not None
        assert "Too short" in result.error
        assert result.block_type is None


def test_inspect_truncated() -> None:
    header = ec.Entry(ec.EntryType.TABLE, 8).encode() + (0).to_bytes(2, "little")
    result = inspect_block(header + b"\x00")

    assert result.block_type == "TABLE"
    assert result.size == 8
    assert result.error == "Truncated: declared content size 8, got 1 bytes"
    assert result.details == {"aux": 0, "raw": "00"}


def test_inspect_not_a_block_type() -> None:
    header = ec.Entry(ec.EntryType.NULL, 0).encode() + (0).to_bytes(2, "little")
    result = inspect_block(header)

    assert result.block_type == "NULL"
    assert result.error == "Not a block type: NULL"
    assert result.details == {"aux": 0, "raw": ""}


def test_inspect_block_too_large() -> None:
    content = b"\x00" * 8189
    header = ec.Entry(ec.EntryType.DATA1, len(content)).encode() + (0).to_bytes(
        2, "little"
    )
    result = inspect_block(header + content)

    assert result.error == "Block size 8193 exceeds 8192"
    assert result.details is not None
    assert result.details["raw"].endswith("... (8189 bytes total)")


def test_inspect_trailing_data() -> None:
    block = _encode(ec.Table.empty())
    result = inspect_block(block + b"x")

    assert result.error is None
    assert result.details is not None
    assert result.details["trailing"] == 1


def test_inspect_max_depth_limits_descent() -> None:
    inner = _table(_data(b"x", 1), depth=0)
    middle = _table(inner, depth=1)
    outer = _table(middle, depth=2)
    result = inspect_block(_encode(outer), max_depth=1)

    assert result.error is None
    assert "max depth 1 reached" in result.to_text()


def test_inspect_deep_nest_is_bounded() -> None:
    table: ec.Array = ec.Table.empty()
    for level in range(1, 100):
        table = _table(table, depth=level)
    result = inspect_block(_encode(table))

    assert result.block_type == "TABLE"
    assert "max depth" in result.to_text()


def test_inspect_and_format_text() -> None:
    block = _encode(_data(b"*", 1))
    text = inspect_and_format(block, as_json=False)

    assert "DATA1 block (content 1 bytes)" in text
    assert "data: 2a" in text


def test_inspect_and_format_json() -> None:
    block = _encode(_data(b"*", 1))
    parsed = json.loads(inspect_and_format(block, as_json=True))

    assert parsed == {
        "block_type": "DATA1",
        "size": 1,
        "align": 1,
        "stride": 1,
        "elem_count": 1,
        "data": "2a",
    }


def test_inspect_and_format_honours_max_depth() -> None:
    inner = _table(_data(b"x", 1), depth=0)
    middle = _table(inner, depth=1)
    outer = _table(middle, depth=2)
    assert "max depth 1 reached" in inspect_and_format(_encode(outer), max_depth=1)


# ---- Vector corpus ----


def test_inspect_every_vector_block_does_not_raise() -> None:
    """Smoke-check the inspector on every block in every vector file."""
    for name, expect_valid in (
        ("positive-codec.json", True),
        ("positive-schema.json", True),
        ("bombs.json", True),
        ("negative-schema.json", True),
        ("negative-codec.json", False),
    ):
        for vector in _load_vectors(name):
            for block_hex in vector["store"].values():
                result = inspect_block(bytes.fromhex(block_hex))
                assert result.to_text()
                assert result.to_dict() is not None
                if expect_valid:
                    assert result.error is None, (
                        f"{name}/{vector['name']}: {result.error}"
                    )
                else:
                    assert result.block_type is not None or "Too short" in (
                        result.error or ""
                    ), f"{name}/{vector['name']}: {result.error}"
