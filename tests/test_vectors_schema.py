"""Schema-level JSON test vectors.

`positive-schema.json` contains codec-valid blocks that decode under the vector's
schema to the recorded `message`. `negative-schema.json` contains codec-valid blocks
that the schema-aware reader must reject.
"""

import pytest

from hashbuffers import codec as ec
from hashbuffers.schema_json import load_schema
from tests.vector_helpers import access_all, load, normalize, root_bytes, store

POSITIVE = load("positive-schema.json")
NEGATIVE = load("negative-schema.json")


def _vector(vectors, name):
    return {vector["name"]: vector for vector in vectors}[name]


@pytest.mark.parametrize("name", [v["name"] for v in POSITIVE])
def test_schema_loads(name: str) -> None:
    vector = _vector(POSITIVE, name)
    load_schema(vector["schema"])


@pytest.mark.parametrize("name", [v["name"] for v in POSITIVE])
def test_positive_decodes_to_message(name: str) -> None:
    vector = _vector(POSITIVE, name)
    schema = load_schema(vector["schema"])
    decoded = schema.decode_root(root_bytes(vector), store(vector))
    assert normalize(decoded) == vector["message"]


@pytest.mark.parametrize("name", [v["name"] for v in POSITIVE])
def test_positive_root_block_is_valid(name: str) -> None:
    vector = _vector(POSITIVE, name)
    original = root_bytes(vector)
    block = ec.Block.decode(original)
    once = block.encode()
    assert ec.Block.decode(once).encode() == once
    if vector["source"] == "encoder":
        assert once == original


@pytest.mark.parametrize("name", [v["name"] for v in NEGATIVE])
def test_negative_schema_rejected(name: str) -> None:
    vector = _vector(NEGATIVE, name)
    schema = load_schema(vector["schema"])
    with pytest.raises(ValueError, match=vector["error"]):
        decoded = schema.decode_root(root_bytes(vector), store(vector))
        access_all(decoded)
