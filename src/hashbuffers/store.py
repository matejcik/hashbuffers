"""Content-addressed block storage with SHA256."""

import hashlib

from .codec import Block, decode_block


class BlockStore:
    """Content-addressed block store using SHA256.

    Stores blocks and retrieves them by digest, verifying integrity on read.
    """

    def __init__(self) -> None:
        self.blocks: dict[bytes, bytes] = {}

    def store_bytes(self, block_data: bytes) -> bytes:
        """Store raw block bytes, return digest."""
        digest = hashlib.sha256(block_data).digest()
        self.blocks[digest] = block_data
        return digest

    def store(self, block: Block) -> bytes:
        """Store a block, return digest."""
        return self.store_bytes(block.encode())

    def fetch(self, digest: bytes) -> Block:
        block_data = self.blocks.get(digest)
        if block_data is None:
            raise KeyError(f"Block {digest} not found in store")
        expected = hashlib.sha256(block_data).digest()
        if digest != expected:
            raise ValueError("Digest verification failed")
        return decode_block(block_data)

    def __contains__(self, digest: bytes) -> bool:
        return digest in self.blocks

    def __len__(self) -> int:
        return len(self.blocks)
