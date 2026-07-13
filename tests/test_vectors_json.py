"""Test vectors from vectors_json/ directory.

Positive vectors: verify round-trip (encode → blockstore, blockstore → decode).
Negative vectors: verify that decoding raises an error.
"""

from __future__ import annotations

import json
import typing as t
from pathlib import Path

import pytest

from hashbuffers.codec import Block, LinksBlock, TableBlock, decode_block
from hashbuffers.codec.table import TableEntryType
from hashbuffers.data_model.array import (
    BlockArrayType,
    BytestringArrayType,
    BytestringType,
    DataArrayType,
    FixedArrayType,
)
from hashbuffers.data_model.common import FieldType
from hashbuffers.data_model.struct import StructField, StructType
from hashbuffers.schema_json import LoadedSchema, load_schema
from hashbuffers.store import MemoryBlockStore

VECTORS_DIR = Path(__file__).parent.parent / "vectors_json"


def _load_vectors(name: str) -> list[dict[str, t.Any]]:
    return json.loads((VECTORS_DIR / name).read_text())


def _build_store(vector: dict[str, t.Any]) -> MemoryBlockStore:
    store = MemoryBlockStore()
    for digest_hex, block_hex in vector["store"].items():
        digest = bytes.fromhex(digest_hex)
        block_data = bytes.fromhex(block_hex)
        store.blocks[digest] = block_data
    return store


def _is_bytes_field(ft: FieldType) -> bool:
    """Check if a field type decodes to raw bytes (not str)."""
    if isinstance(ft, BytestringType):
        return True
    return False


def _find_element_type(ft: FieldType) -> FieldType | None:
    """Get the element type for array field types."""
    if isinstance(ft, (FixedArrayType, DataArrayType)):
        return ft.element_type
    if isinstance(ft, BytestringArrayType):
        return None  # handled specially
    if isinstance(ft, BlockArrayType):
        return ft.block_decoder_type
    return None


def _is_string_array(ft: FieldType) -> bool:
    if not isinstance(ft, BytestringArrayType):
        return False
    try:
        return isinstance(ft.adapter.decode(b""), str)
    except Exception:
        return False


def _is_bytes_array(ft: FieldType) -> bool:
    if not isinstance(ft, BytestringArrayType):
        return False
    return not _is_string_array(ft)


def _field_by_name(
    struct_fields: t.Collection[StructField],
    name: str,
) -> StructField | None:
    for f in struct_fields:
        if f.name == name:
            return f
    return None


def _decoded_to_json(
    mapping: t.Mapping[str, t.Any],
    struct_fields: t.Collection[StructField],
    schema: LoadedSchema,
) -> dict[str, t.Any]:
    """Convert a decoded mapping to the JSON message format."""
    result: dict[str, t.Any] = {}
    for key in mapping:
        value = mapping[key]
        if value is None:
            continue
        field = _field_by_name(struct_fields, key)
        assert field is not None
        result[key] = _value_to_json(value, field.type, schema)
    return result


def _value_to_json(
    value: t.Any,
    ft: FieldType,
    schema: LoadedSchema,
) -> t.Any:
    if _is_bytes_field(ft):
        assert isinstance(value, bytes)
        return value.hex()

    if isinstance(ft, StructType):
        return _decoded_to_json(value, ft.fields, schema)

    # Arrays
    elem_type = _find_element_type(ft)
    if elem_type is not None:
        return [_value_to_json(v, elem_type, schema) for v in value]
    if _is_bytes_array(ft):
        return [v.hex() for v in value]
    if _is_string_array(ft):
        return list(value)

    return value


def _json_to_encodable(
    message: dict[str, t.Any],
    struct_fields: t.Collection[StructField],
    schema: LoadedSchema,
) -> dict[str, t.Any]:
    """Convert a JSON message dict to types suitable for StructType.encode()."""
    result: dict[str, t.Any] = {}
    for key, value in message.items():
        field = _field_by_name(struct_fields, key)
        assert field is not None, f"Unknown field: {key}"
        result[key] = _json_value_to_encodable(value, field.type, schema)
    return result


def _json_value_to_encodable(
    value: t.Any,
    ft: FieldType,
    schema: LoadedSchema,
) -> t.Any:
    if _is_bytes_field(ft):
        assert isinstance(value, str)
        return bytes.fromhex(value)

    if isinstance(ft, StructType):
        assert isinstance(value, dict)
        return _json_to_encodable(value, ft.fields, schema)

    # Arrays
    elem_type = _find_element_type(ft)
    if elem_type is not None:
        return [_json_value_to_encodable(v, elem_type, schema) for v in value]
    if _is_bytes_array(ft):
        return [bytes.fromhex(v) for v in value]
    if _is_string_array(ft):
        return list(value)

    return value


# ---- Positive vectors ----

POSITIVE_VECTORS = _load_vectors("positive.json")


@pytest.mark.parametrize(
    "vector",
    POSITIVE_VECTORS,
    ids=[v["name"] for v in POSITIVE_VECTORS],
)
class TestPositiveVectors:
    def test_decode(self, vector: dict[str, t.Any]) -> None:
        schema = load_schema(vector["schema"])
        store = _build_store(vector)
        root_digest = bytes.fromhex(vector["root_digest"])
        root_bytes = store.fetch_bytes(root_digest)

        decoded = schema.decode_root(root_bytes, store)
        result = _decoded_to_json(decoded, schema.root.type.fields, schema)
        assert result == vector["message"]

    def test_encode_roundtrip(self, vector: dict[str, t.Any]) -> None:
        schema = load_schema(vector["schema"])
        encodable = _json_to_encodable(
            vector["message"], schema.root.type.fields, schema
        )

        encode_store = MemoryBlockStore()
        entry = schema.root.type.encode(encodable, encode_store)
        root_bytes = entry.encode()
        encode_store.store_bytes(root_bytes)

        # decode our own encoding and verify it matches the expected message
        decoded = schema.decode_root(root_bytes, encode_store)
        result = _decoded_to_json(decoded, schema.root.type.fields, schema)
        assert result == vector["message"]

    def test_encode_exact(self, vector: dict[str, t.Any]) -> None:
        """Verify encoding produces byte-exact match with the test vector."""
        schema = load_schema(vector["schema"])
        encodable = _json_to_encodable(
            vector["message"], schema.root.type.fields, schema
        )

        encode_store = MemoryBlockStore()
        entry = schema.root.type.encode(encodable, encode_store)
        root_bytes = entry.encode()
        encode_store.store_bytes(root_bytes)
        root_digest = encode_store.digest(root_bytes)

        assert root_digest.hex() == vector["root_digest"]
        expected_store = {
            bytes.fromhex(k): bytes.fromhex(v) for k, v in vector["store"].items()
        }
        assert encode_store.blocks == expected_store


# ---- Negative vectors ----

NEGATIVE_VECTORS = _load_vectors("negative.json")


@pytest.mark.parametrize(
    "vector",
    NEGATIVE_VECTORS,
    ids=[v["name"] for v in NEGATIVE_VECTORS],
)
class TestNegativeVectors:
    def test_decode_fails(self, vector: dict[str, t.Any]) -> None:
        schema = load_schema(vector["schema"])
        store = _build_store(vector)
        root_digest = bytes.fromhex(vector["root_digest"])
        root_bytes = store.fetch_bytes(root_digest)

        with pytest.raises((ValueError, Exception)):
            decoded = schema.decode_root(root_bytes, store)
            # force lazy evaluation of all fields
            _decoded_to_json(decoded, schema.root.type.fields, schema)


# ---- Link-DAG bombs ----
#
# Every block here is well-formed (decodes + validates standalone, digests
# match), but the link graph is a resource-exhaustion trap: each block links to
# a single shared child with high fan-out, so there are `fanout ** levels`
# root->leaf paths over only `levels + 1` distinct blocks. A reader that
# validates or traverses the reachable structure MUST memoize by digest; a naive
# per-path reader does exponential work (the LINKS variant additionally ignores
# the depth limit, so a naive recursive traverser also overflows). We verify the
# root validates and that a memoizing whole-graph walk touches each block once.

LINK_DAG_BOMB_VECTORS = _load_vectors("link-dag-bomb.json")


def _child_digests(block: Block) -> list[bytes]:
    """Digests of the store blocks directly referenced by LINK entries."""
    digests: list[bytes] = []
    if isinstance(block, TableBlock):
        for i, raw in enumerate(block.vtable):
            if raw.type == TableEntryType.LINK:
                digests.append(block.get_entry(i).link.digest)  # type: ignore[attr-defined]
    elif isinstance(block, LinksBlock):
        digests.extend(link.digest for link in block.links)
    return digests


@pytest.mark.parametrize(
    "vector",
    LINK_DAG_BOMB_VECTORS,
    ids=[v["name"] for v in LINK_DAG_BOMB_VECTORS],
)
class TestLinkDagBombs:
    def test_root_validates(self, vector: dict[str, t.Any]) -> None:
        """The root block is well-formed: validating it must succeed."""
        store = _build_store(vector)
        root_bytes = store.fetch_bytes(bytes.fromhex(vector["root_digest"]))
        decode_block(root_bytes)  # decodes + validates

    def test_memoized_traversal_is_linear(self, vector: dict[str, t.Any]) -> None:
        """A whole-graph validator that memoizes by digest visits each unique
        block exactly once, regardless of how many redundant paths reach it."""
        store = _build_store(vector)
        root_digest = bytes.fromhex(vector["root_digest"])

        seen: set[bytes] = set()
        queue: list[bytes] = [root_digest]
        while queue:
            digest = queue.pop()
            if digest in seen:
                continue
            seen.add(digest)
            block = store.fetch(digest)  # validates + verifies digest
            queue.extend(_child_digests(block))

        assert len(seen) == len(store)
        if "unique_blocks" in vector:
            assert len(seen) == vector["unique_blocks"]
