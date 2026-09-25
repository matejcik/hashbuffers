"""Tests for `BlockStore` and `BlockTree.extended_with`."""

import pytest

from hashbuffers import codec as ec


def outlink(size: int = 4, fill: int = 0) -> ec.OutlinkedBlock:
    array = ec.Data(align=1, stride=1, data=memoryview(bytes([fill]) * size))
    return ec.OutlinkedBlock.outlink(array)


class TestBlockStore:
    def test_empty(self):
        assert ec.BlockStore().blocks == {}

    def test_init_from_iterable(self):
        outlinks = [outlink(fill=i) for i in range(3)]
        store = ec.BlockStore(outlinks)
        assert set(store.blocks) == {o.link.digest for o in outlinks}

    def test_add_and_fetch_roundtrip(self):
        out = outlink(size=4)
        store = ec.BlockStore()
        store.add(out)
        block = store.fetch(out.link.digest)
        assert isinstance(block, ec.DataBlock)
        assert block.encode() == out.block_bytes

    def test_fetch_unknown_digest_raises(self):
        with pytest.raises(KeyError):
            ec.BlockStore().fetch(b"\x00" * 32)

    def test_update_with_iterable(self):
        outlinks = [outlink(fill=i) for i in range(3)]
        store = ec.BlockStore()
        store.update(outlinks)
        assert len(store.blocks) == 3

    def test_update_with_blockstore(self):
        source = ec.BlockStore([outlink(fill=1)])
        target = ec.BlockStore([outlink(fill=2)])
        target.update(source)
        assert set(target.blocks) == {
            outlink(fill=1).link.digest,
            outlink(fill=2).link.digest,
        }

    def test_extended_with_returns_new_store(self):
        first = ec.BlockStore([outlink(fill=1)])
        second = ec.BlockStore([outlink(fill=2)])
        merged = first.extended_with(second)
        assert len(merged.blocks) == 2
        # the receiver and the argument are left untouched
        assert len(first.blocks) == 1
        assert len(second.blocks) == 1

    def test_extended_with_preserves_type(self):
        class SubStore(ec.BlockStore):
            pass

        assert isinstance(SubStore().extended_with(ec.BlockStore()), SubStore)


class TestBlockTree:
    def test_extended_with_merges_stores(self):
        root = ec.Table.empty()
        first = ec.BlockStore([outlink(fill=1)])
        second = ec.BlockStore([outlink(fill=2)])
        tree = ec.BlockTree(root, first)
        merged = tree.extended_with(second)
        assert merged.root is root
        assert len(merged.outlinks.blocks) == 2
        # the original tree is unchanged
        assert len(tree.outlinks.blocks) == 1
