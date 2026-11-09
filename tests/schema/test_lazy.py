"""Tests for lazy LINK resolution on descriptor-backed fields."""

import pytest

from hashbuffers import codec as ec

from .conftest import Inner, Outer, decode


def _make_outer_with_inner_link() -> tuple[bytes, ec.BlockStore]:
    inner = Inner(value=7)
    block_bytes, _ = inner.encode()
    block = ec.Block.decode(block_bytes)
    outlink = ec.OutlinkedBlock.outlink(block)
    links = ec.Links(links=[outlink.link], descent_depth=0)
    tree = ec.fit_struct([None, links])
    tree.outlinks.add(outlink)
    return ec.Block.from_array(tree.root).encode(), tree.outlinks


def test_link_field_not_fetched_until_access():
    encoded, store = _make_outer_with_inner_link()
    fetch_calls = 0

    def counted_fetch(digest: bytes):
        nonlocal fetch_calls
        fetch_calls += 1
        return store.fetch(digest)

    decoded = Outer.decode(encoded, counted_fetch)
    assert fetch_calls == 0
    assert decoded.inner is not None
    assert decoded.inner.value == 7
    assert fetch_calls == 1


def test_link_field_cached_after_first_access():
    encoded, store = _make_outer_with_inner_link()
    fetch_calls = 0

    def counted_fetch(digest: bytes):
        nonlocal fetch_calls
        fetch_calls += 1
        return store.fetch(digest)

    decoded = Outer.decode(encoded, counted_fetch)
    first = decoded.inner
    second = decoded.inner
    assert first is not None
    assert second is not None
    assert first.value == 7
    assert second.value == 7
    assert fetch_calls == 1


def test_missing_block_for_bytes_is_fetched_on_access():
    """An outlinked bytes field is fetched when the field is read."""
    fake_link = ec.Link(b"\xaa" * 32, 1)
    links = ec.Links(links=[fake_link], descent_depth=0)
    table = ec.fit_struct([links])
    decoded = decode(Outer, table)
    with pytest.raises(KeyError):
        _ = decoded.name


def test_missing_block_for_struct_is_fetched_on_access():
    """A missing block for an outlinked struct is fetched on access."""
    fake_link = ec.Link(b"\xaa" * 32, 1)
    links = ec.Links(links=[fake_link], descent_depth=0)
    table = ec.fit_struct([None, links])
    decoded = decode(Outer, table)
    with pytest.raises(KeyError):
        _ = decoded.inner
