import pytest

from hashbuffers.store import BlockStore, MemoryBlockStore


@pytest.fixture
def store() -> BlockStore:
    return MemoryBlockStore()
