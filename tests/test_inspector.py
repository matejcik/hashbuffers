"""Tests for hashbuffers.inspector."""

from __future__ import annotations

import json
import typing as t
from pathlib import Path

import pytest

from hashbuffers.inspector import InspectionResult, inspect_and_format, inspect_block

if t.TYPE_CHECKING:
    from _pytest.mark import ParameterSet

VECTORS_DIR = Path(__file__).parent.parent / "vectors_json"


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
    data = bytes.fromhex("080001002a200000")
    text = inspect_and_format(data, as_json=False)
    assert "TABLE block" in text
    assert "INLINE value=42" in text


def test_inspect_and_format_json() -> None:
    data = bytes.fromhex("080001002a200000")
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
