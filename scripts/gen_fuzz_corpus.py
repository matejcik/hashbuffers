#!/usr/bin/env python3
"""Generate the language-neutral fuzzing corpus from the JSON vectors.

The corpus is shared by the Rust codec (and, later, the C codec). It contains
no Rust- or Python-specific framing:

* ``fuzz-corpus/blocks/<name>.bin`` is exactly one block: a 4-byte header plus
  its payload. Feed the file's bytes to a single-block parser.
* ``fuzz-corpus/graphs/<name>.bin`` is a sequence of length-prefixed blocks::

      repeat {
          u16_le length
          length bytes of block
      }

  The first block is the root. Digests are not stored; a reader resolves links
  by hashing the blocks, as it would for an untrusted block store.

Run from the repository root:

    uv run python scripts/gen_fuzz_corpus.py
"""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VECTORS_DIR = ROOT / "vectors_json"
OUTPUT_DIR = ROOT / "fuzz-corpus"

BLOCKS = OUTPUT_DIR / "blocks"
GRAPHS = OUTPUT_DIR / "graphs"

# All block corpora contribute seeds. The bomb graphs have thousands of
# near-identical blocks (a 1024-block TABLE chain), so only their roots are
# useful as single-block seeds; the complete graphs go into `graphs/`.
VECTOR_FILES = (
    "positive-codec.json",
    "negative-codec.json",
    "bombs.json",
)
BOMB_ROOT_ONLY = {"bombs.json"}


def load(name: str) -> list[dict]:
    return json.loads((VECTORS_DIR / name).read_text())


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def block_bytes(block_hex: str) -> bytes:
    return bytes.fromhex(block_hex)


def write_blocks() -> int:
    written = 0
    seen: set[str] = set()
    for filename in VECTOR_FILES:
        for vector in load(filename):
            store = vector["store"]
            root_digest = vector["root_digest"]
            digests = [root_digest]
            if filename not in BOMB_ROOT_ONLY:
                digests.extend(sorted(set(store) - {root_digest}))
            for digest in digests:
                if digest in seen:
                    continue
                seen.add(digest)
                data = block_bytes(store[digest])
                assert sha256(data) == digest, vector["name"]
                stem = f"{vector['name']}__{digest[:16]}"
                (BLOCKS / f"{stem}.bin").write_bytes(data)
                written += 1
    return written


def write_graphs() -> int:
    written = 0
    for filename in VECTOR_FILES:
        for vector in load(filename):
            store = vector["store"]
            root_digest = vector["root_digest"]
            digests = [root_digest, *sorted(set(store) - {root_digest})]
            out = bytearray()
            for digest in digests:
                data = block_bytes(store[digest])
                assert sha256(data) == digest, vector["name"]
                assert len(data) <= 0xFFFF, vector["name"]
                out += struct.pack("<H", len(data))
                out += data
            (GRAPHS / f"{vector['name']}.bin").write_bytes(out)
            written += 1
    return written


def main() -> None:
    for directory in (BLOCKS, GRAPHS):
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True)

    blocks = write_blocks()
    graphs = write_graphs()
    print(f"wrote {blocks} block seeds to {BLOCKS.relative_to(ROOT)}")
    print(f"wrote {graphs} graph seeds to {GRAPHS.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
