"""Schema-level JSON test vectors.

Three corpora, one difference: whether a conformant encoder produces the bytes.

* `positive-schema.json` — codec-valid blocks that decode under the vector's
  schema to the recorded `message`, and that a canonical encoder reproduces
  byte for byte for `"source": "encoder"` vectors.
* `noncanonical-schema.json` — valid encodings that a conformant encoder would
  *not* produce (explicit `NULL` entries, members the schema does not declare).
  Readers must accept them and decode to the recorded `message`; the canonical
  form differs by construction, so re-encoding is not compared.
* `negative-schema.json` — codec-valid blocks that the schema-aware reader must
  reject.
"""

import pytest

from hashbuffers import codec as ec
from hashbuffers.schema_json import load_schema
from tests.vector_helpers import access_all, load, normalize, root_bytes, store

POSITIVE = load("positive-schema.json")
NONCANONICAL = load("noncanonical-schema.json")
NEGATIVE = load("negative-schema.json")

# Vectors a reader must accept: the canonical corpus and the non-canonical one.
DECODABLE = POSITIVE + NONCANONICAL


def _vector(vectors, name):
    return {vector["name"]: vector for vector in vectors}[name]


@pytest.mark.parametrize("name", [v["name"] for v in DECODABLE])
def test_schema_loads(name: str) -> None:
    vector = _vector(DECODABLE, name)
    load_schema(vector["schema"])


@pytest.mark.parametrize("name", [v["name"] for v in DECODABLE])
def test_decodes_to_message(name: str) -> None:
    vector = _vector(DECODABLE, name)
    schema = load_schema(vector["schema"])
    decoded = schema.decode_root(root_bytes(vector), store(vector))
    assert normalize(decoded) == vector["message"]


@pytest.mark.parametrize("name", [v["name"] for v in DECODABLE])
def test_root_block_is_valid(name: str) -> None:
    vector = _vector(DECODABLE, name)
    original = root_bytes(vector)
    block = ec.Block.decode(original)
    once = block.encode()
    assert ec.Block.decode(once).encode() == once
    # Only the canonical corpus is reproducible: a conformant encoder never emits
    # the non-canonical fixtures, so their bytes are not compared.
    if vector["source"] == "encoder":
        assert once == original


@pytest.mark.parametrize("name", [v["name"] for v in NEGATIVE])
def test_negative_schema_rejected(name: str) -> None:
    vector = _vector(NEGATIVE, name)
    schema = load_schema(vector["schema"])
    with pytest.raises(ValueError, match=vector["error"]):
        decoded = schema.decode_root(root_bytes(vector), store(vector))
        access_all(decoded)
