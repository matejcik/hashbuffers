"""Unit tests for hashbuffers.store — BlockStore."""

import pytest

from hashbuffers.codec import DataBlock
from hashbuffers.store import BlockNotFound, MemoryBlockStore


class TestMemoryBlockStore:
    def test_store_and_fetch_roundtrip(self):
        store = MemoryBlockStore()
        block = DataBlock.build(b"hello", elem_size=1, elem_align=1)
        digest = store.store(block)
        fetched = store.fetch(digest)
        assert isinstance(fetched, DataBlock)
        assert bytes(fetched.get_data()) == b"hello"

    def test_fetch_nonexistent_raises(self):
        store = MemoryBlockStore()
        with pytest.raises(BlockNotFound):
            store.fetch(b"\x00" * 32)

    def test_contains_true_after_store(self):
        store = MemoryBlockStore()
        block = DataBlock.build(b"data", elem_size=1, elem_align=1)
        digest = store.store(block)
        assert digest in store

    def test_contains_false_before_store(self):
        store = MemoryBlockStore()
        assert b"\x00" * 32 not in store

    def test_len_empty(self):
        store = MemoryBlockStore()
        assert len(store) == 0

    def test_len_after_stores(self):
        store = MemoryBlockStore()
        block1 = DataBlock.build(b"one", elem_size=1, elem_align=1)
        block2 = DataBlock.build(b"two", elem_size=1, elem_align=1)
        store.store(block1)
        store.store(block2)
        assert len(store) == 2

    def test_fetch_corrupted_raises(self):
        store = MemoryBlockStore()
        block = DataBlock.build(b"data", elem_size=1, elem_align=1)
        digest = store.store(block)
        # Tamper with stored data
        store.blocks[digest] = b"\xff" * len(store.blocks[digest])
        with pytest.raises(ValueError, match="Digest verification failed"):
            store.fetch(digest)
