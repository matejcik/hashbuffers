"""Shared helpers for the JSON vector tests."""

import hashlib
import json
import typing as t
from pathlib import Path

from hashbuffers import codec as ec

VECTORS_DIR = Path(__file__).parent.parent / "vectors_json"


def load(name: str) -> list[dict[str, t.Any]]:
    return json.loads((VECTORS_DIR / name).read_text())


def store(vector: dict[str, t.Any]) -> ec.BlockStore:
    """Build a BlockStore, checking that every block hashes to its key.

    The codec's `BlockStore.fetch` does not verify digests (see
    KNOWN_ISSUES.md § 2), so the corpus checks that itself.
    """
    outlinks = []
    for digest_hex, block_hex in vector["store"].items():
        digest = bytes.fromhex(digest_hex)
        block_bytes = bytes.fromhex(block_hex)
        assert hashlib.sha256(block_bytes).digest() == digest, (
            f"{vector['name']}: block {digest_hex[:8]} does not hash to its key"
        )
        outlinks.append(ec.OutlinkedBlock(ec.Link(digest, 1), block_bytes))
    return ec.BlockStore(outlinks)


def root_bytes(vector: dict[str, t.Any]) -> bytes:
    return bytes.fromhex(vector["store"][vector["root_digest"]])


def normalize(value: t.Any) -> t.Any:
    """Convert a decoded value into the JSON shape used by the vectors."""
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, t.Mapping):
        return {k: normalize(v) for k, v in value.items() if v is not None}
    if isinstance(value, t.Sequence) and not isinstance(value, str):
        return [normalize(v) for v in value]
    return value


def access_all(value: t.Any) -> None:
    """Force every lazy field and table-array element."""
    if isinstance(value, t.Mapping):
        for key in list(value):
            access_all(value[key])
    elif isinstance(value, t.Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    ):
        for item in value:
            access_all(item)
