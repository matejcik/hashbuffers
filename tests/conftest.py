import pytest

from hashbuffers.store import BlockStore


@pytest.fixture
def store():
    return BlockStore()
