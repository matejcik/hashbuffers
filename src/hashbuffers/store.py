"""Content-addressed block storage with SHA256."""

import hashlib
import typing as t
from abc import ABC, abstractmethod

from .codec import Block, decode_block


class BlockNotFound(Exception):
    """Block not found in store."""


class BlockStore(ABC):
    @abstractmethod
    def store_bytes(self, block_data: bytes) -> None:
        """Store raw block bytes, return digest."""
        raise NotImplementedError

    def digest(self, block_data: bytes) -> bytes:
        """Compute digest of raw block bytes."""
        return hashlib.sha256(block_data).digest()

    def store(self, block: Block) -> bytes:
        """Store a block, return digest."""
        block_bytes = block.encode()
        self.store_bytes(block_bytes)
        return self.digest(block_bytes)

    @abstractmethod
    def fetch_bytes(self, digest: bytes) -> bytes:
        """Fetch block bytes by digest."""
        raise NotImplementedError

    def fetch(self, digest: bytes) -> Block:
        """Fetch block by digest."""
        block_bytes = self.fetch_bytes(digest)
        expected = self.digest(block_bytes)
        if digest != expected:
            raise ValueError("Digest verification failed")
        return decode_block(block_bytes)


class MemoryBlockStore(BlockStore):
    """Content-addressed block store using SHA256.

    Stores blocks and retrieves them by digest, verifying integrity on read.
    """

    def __init__(self) -> None:
        self.blocks: dict[bytes, bytes] = {}

    def store_bytes(self, block_data: bytes) -> None:
        """Store raw block bytes, return digest."""
        self.blocks[self.digest(block_data)] = block_data

    def fetch_bytes(self, digest: bytes) -> bytes:
        try:
            return self.blocks[digest]
        except KeyError as e:
            raise BlockNotFound(digest) from e

    def __contains__(self, digest: bytes) -> bool:
        return digest in self.blocks

    def __len__(self) -> int:
        return len(self.blocks)
