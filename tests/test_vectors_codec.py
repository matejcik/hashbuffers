"""Codec-level JSON test vectors.

`positive-codec.json` contains hand-built blocks that the codec must accept.
`negative-codec.json` contains blocks the codec must reject.
`bombs.json` contains codec-valid graphs that trap naive link traversal.
"""

import pytest

from hashbuffers import codec as ec
from hashbuffers.arrays import LinkTree
from tests.vector_helpers import load, root_bytes, store

POSITIVE = load("positive-codec.json")
NEGATIVE = load("negative-codec.json")
BOMBS = load("bombs.json")


def _vector(vectors, name):
    return {vector["name"]: vector for vector in vectors}[name]


@pytest.mark.parametrize("name", [v["name"] for v in POSITIVE])
def test_positive_codec_root_decodes(name: str) -> None:
    vector = _vector(POSITIVE, name)
    block = ec.Block.decode(root_bytes(vector))
    once = block.encode()
    assert ec.Block.decode(once).encode() == once


@pytest.mark.parametrize("name", [v["name"] for v in POSITIVE])
def test_positive_codec_store_blocks_decode(name: str) -> None:
    vector = _vector(POSITIVE, name)
    for block_hex in vector["store"].values():
        ec.Block.decode(bytes.fromhex(block_hex))


IN_BLOCK_NEGATIVE = [v["name"] for v in NEGATIVE if "graph_error" not in v]
GRAPH_NEGATIVE = [v["name"] for v in NEGATIVE if "graph_error" in v]


@pytest.mark.parametrize("name", IN_BLOCK_NEGATIVE)
def test_negative_codec_root_rejected(name: str) -> None:
    vector = _vector(NEGATIVE, name)
    with pytest.raises((ValueError, IOError, EOFError)):
        ec.Block.decode(root_bytes(vector))


@pytest.mark.parametrize("name", GRAPH_NEGATIVE)
def test_negative_codec_graph_rejected(name: str) -> None:
    vector = _vector(NEGATIVE, name)
    body = ec.Block.decode(root_bytes(vector)).body
    assert isinstance(body, ec.Links)
    assert body.leaf_type is not None
    tree = LinkTree(body, store(vector).fetch, body.leaf_type)
    with pytest.raises((ValueError, KeyError)):
        list(tree.collect_leaves())


@pytest.mark.parametrize("name", [v["name"] for v in BOMBS])
def test_bomb_root_block_is_valid(name: str) -> None:
    vector = _vector(BOMBS, name)
    block = ec.Block.decode(root_bytes(vector))
    assert block.encode() == root_bytes(vector)


def _child_digests(block: ec.Block) -> list[bytes]:
    """Digests of the blocks a codec-level graph walk should visit next."""
    body = block.body
    if isinstance(body, ec.Links):
        return [link.digest for link in body.links]
    if isinstance(body, ec.Table):
        digests: list[bytes] = []
        for slot in body.slots:
            array = slot.decode()
            if isinstance(array, ec.Links):
                digests.extend(link.digest for link in array.links)
        return digests
    return []


def _memoized_walk(store: ec.BlockStore, root_digest: bytes) -> set[bytes]:
    """Visit every reachable block once, memoized by digest."""
    seen: set[bytes] = set()
    queue = [root_digest]
    while queue:
        digest = queue.pop()
        if digest in seen:
            continue
        seen.add(digest)
        queue.extend(_child_digests(store.fetch(digest)))
    return seen


def _bomb_root_is_links(vector) -> bool:
    return isinstance(ec.Block.decode(root_bytes(vector)).body, ec.Links)


BOMB_LINK_ROOTS = [v["name"] for v in BOMBS if _bomb_root_is_links(v)]


@pytest.mark.parametrize("name", [v["name"] for v in BOMBS])
def test_bomb_all_reachable_blocks_decode(name: str) -> None:
    """A memoized graph walk visits each unique block once, including the
    TABLE-root bombs that `LinkTree` cannot descend into."""
    vector = _vector(BOMBS, name)
    store_ = store(vector)
    seen = _memoized_walk(store_, bytes.fromhex(vector["root_digest"]))
    assert len(seen) == vector["unique_blocks"]
    assert seen == set(store_.blocks)


@pytest.mark.parametrize("name", BOMB_LINK_ROOTS)
def test_bomb_link_tree_follows_graph_error(name: str) -> None:
    """A descent-depth-checking traversal of a LINKS root either succeeds or
    reports the recorded graph error.

    `TABLE`-root bombs are codec-level graph traps: `LinkTree` does not descend
    into a `TABLE`'s embedded `LINKS` slots, so the inspector smoke check covers
    those blocks instead.
    """
    vector = _vector(BOMBS, name)
    body = ec.Block.decode(root_bytes(vector)).body
    assert isinstance(body, ec.Links)
    assert body.leaf_type is not None

    tree = LinkTree(body, store(vector).fetch, body.leaf_type)
    if vector["graph_error"] is not None:
        with pytest.raises(ValueError):
            list(tree.collect_leaves())
    else:
        assert list(tree.collect_leaves())
