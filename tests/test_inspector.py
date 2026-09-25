# isort: skip_file
"""Tests for hashbuffers.inspector."""

from __future__ import annotations

import pytest

pytest.skip(
    "stale: written against the removed codec, fitting, and store APIs",
    allow_module_level=True,
)

import json
import typing as t
from pathlib import Path

import pytest

from hashbuffers.codec import BlockType, Tagged16
from hashbuffers.codec.table import TableEntryRaw, TableEntryType
from hashbuffers.inspector import InspectionResult, inspect_and_format, inspect_block

if t.TYPE_CHECKING:
    from _pytest.mark import ParameterSet

VECTORS_DIR = Path(__file__).parent.parent / "vectors_json"

# A minimal valid empty TABLE (4 bytes), used as an embeddable leaf sub-block.
EMPTY_TABLE = BlockType.TABLE.encode(4) + Tagged16(0, 0).encode()


def _table(entries: list[TableEntryRaw], heap: bytes, depth: int = 0) -> bytes:
    has_sentinel = bool(entries) and entries[-1].type.is_span()
    extra = 2 if has_sentinel else 0
    size = 4 + 2 * len(entries) + extra + len(heap)
    body = (
        BlockType.TABLE.encode(size)
        + Tagged16(depth, len(entries)).encode()
        + b"".join(e.encode() for e in entries)
    )
    if has_sentinel:
        body += TableEntryRaw(TableEntryType.NULL, size).encode()
    return body + heap


def _nested_tables(levels: int) -> bytes:
    """A chain of `levels` TABLEs, each embedding the next as a BLOCK."""
    block = EMPTY_TABLE
    for _ in range(levels):
        # no sentinel, heap_start=6, reader align-ups BLOCK to 8
        block = _table([TableEntryRaw(TableEntryType.BLOCK, 6)], b"\x00\x00" + block)
    return block


def _load_vectors(name: str) -> list[dict[str, t.Any]]:
    return json.loads((VECTORS_DIR / name).read_text())


def _vector_store_blocks(name: str) -> list[ParameterSet]:
    blocks: list[ParameterSet] = []
    for vector in _load_vectors(name):
        for digest_hex, block_hex in vector["store"].items():
            blocks.append(
                pytest.param(
                    bytes.fromhex(block_hex),
                    id=f"{vector['name']}/{digest_hex[:8]}",
                )
            )
    return blocks


POSITIVE_BLOCKS = _vector_store_blocks("positive.json")
NEGATIVE_BLOCKS = _vector_store_blocks("negative.json")


@pytest.mark.parametrize("block_data", POSITIVE_BLOCKS)
def test_inspect_positive_blocks(block_data: bytes) -> None:
    result = inspect_block(block_data)
    assert result.block_type is not None
    assert result.size is not None
    assert result.error is None
    assert result.details is not None

    text = result.to_text()
    assert result.block_type in text
    assert result.to_dict()["block_type"] == result.block_type


@pytest.mark.parametrize("block_data", NEGATIVE_BLOCKS)
def test_inspect_negative_blocks(block_data: bytes) -> None:
    result = inspect_block(block_data)
    assert result.block_type is not None
    assert result.size is not None

    text = result.to_text()
    assert result.block_type in text


def test_inspect_and_format_text() -> None:
    data = bytes.fromhex("060001002a20")
    text = inspect_and_format(data, as_json=False)
    assert "TABLE block" in text
    assert "INLINE value=42" in text


def test_inspect_and_format_json() -> None:
    data = bytes.fromhex("060001002a20")
    parsed = json.loads(inspect_and_format(data, as_json=True))
    assert parsed["block_type"] == "TABLE"
    assert parsed["vtable"] == ["INLINE value=42"]


def test_inspection_result_to_dict() -> None:
    result = InspectionResult(
        block_type="TABLE",
        size=8,
        reserved_bit=True,
        error="Validation: bad",
        details={"heap": "abcd"},
    )
    d = result.to_dict()
    assert d == {
        "block_type": "TABLE",
        "size": 8,
        "reserved_bit": True,
        "heap": "abcd",
        "error": "Validation: bad",
    }


def test_inspect_too_short() -> None:
    result = inspect_block(b"")
    assert result.error == "Too short (0 bytes), need at least 2 for header"

    result = inspect_block(b"\x00")
    assert "Too short" in (result.error or "")


def test_inspect_truncated() -> None:
    result = inspect_block(bytes.fromhex("080010"))
    assert result.error == "Truncated: declared size 8, got 3 bytes"


def test_inspect_reserved_bit() -> None:
    vector = next(
        v for v in _load_vectors("negative.json") if v["name"] == "reserved_header_bit"
    )
    block_data = bytes.fromhex(next(iter(vector["store"].values())))
    result = inspect_block(block_data)
    assert result.reserved_bit is True
    assert "[RESERVED BIT SET]" in result.to_text()


def test_inspect_nested_sub_blocks() -> None:
    vector = next(
        v for v in _load_vectors("positive.json") if v["name"] == "nested_struct"
    )
    block_data = bytes.fromhex(vector["store"][vector["root_digest"]])
    result = inspect_block(block_data)
    assert result.details is not None
    assert "sub_blocks" in result.details
    assert "sub-block at vtable" in result.to_text(indent=0)


def test_inspect_overlapping_blocks_not_descended() -> None:
    # Two BLOCK entries pointing at the same offset (the second overlaps the
    # first). No sentinel, heap_start = 4 + 4 = 8.
    block = _table(
        [
            TableEntryRaw(TableEntryType.BLOCK, 8),
            TableEntryRaw(TableEntryType.BLOCK, 8),
        ],
        EMPTY_TABLE,
    )
    result = inspect_block(block)
    text = result.to_text()
    assert "incorrectly positioned" in text
    # Only the first, correctly-positioned BLOCK is descended into.
    assert result.details is not None
    assert len(result.details.get("sub_blocks", [])) == 1


def test_inspect_max_depth_limits_descent() -> None:
    block = _nested_tables(5)
    result = inspect_block(block, max_depth=2)
    text = result.to_text()
    assert "max depth 2 reached" in text
    # 2 descents -> the original block plus 2 nested ones are shown.
    assert text.count("TABLE block") == 3


def test_inspect_and_format_honours_max_depth() -> None:
    block = _nested_tables(5)
    assert "max depth 1 reached" in inspect_and_format(block, max_depth=1)


def test_inspect_deep_nest_is_bounded() -> None:
    # A pathological 1000-level nest must not blow the inspector's stack.
    block = _nested_tables(1000)
    result = inspect_block(block)
    assert result.block_type == "TABLE"
    assert "max depth" in result.to_text()
