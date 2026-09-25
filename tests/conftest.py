import pytest

from hashbuffers.codec import BlockStore


@pytest.fixture
def store() -> BlockStore:
    return BlockStore()
