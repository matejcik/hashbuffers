#!/usr/bin/env python3
"""Generate JSON test vectors for the hashbuffers wire format.

Run from the project root:
    uv run python vectors_json/generate_vectors.py

Constants below follow wire-format-codec.md and are imported from the codec, so
the vectors and the codec cannot drift apart.

Adversarial cases a wrong reader will mishandle:

* Table nesting is a countdown from 16 and is not on the wire. One vector is
  exactly 16 deep, one is 17 (off by one), and one fills the block (~2047
  nested tables) so a recursive reader overflows before it ever checks.
* Entry offsets are the end of the previous span. Aligning the start up to
  the type's alignment can push it past the span end, or reorder it against
  the next entry, while the raw offsets stay non-decreasing.
* Equal offsets are an empty span, not two names for one child. Fan-out is
  repeated links to one digest.
* Link limits are little-endian. A huge limit is legal inside one block and
  only fails when compared to the fetched element count; allocating from the
  limit first will exhaust memory.
* Stored link descent maxes at 4. Descent 5 is illegal in a header. A child
  whose stored descent equals its parent's is illegal only once the link is
  followed. Fetching a TABLE starts the nesting budget over at 16, so a long
  chain of linked tables is a valid stack bomb.
"""

from __future__ import annotations

import hashlib
import json
import struct
import typing as t
from enum import IntEnum
from pathlib import Path

from hashbuffers.codec import (
    BLOCK_MAX,
    DESCENT_DEPTH_MAX,
    ENTRY_TYPE_ALIGN_TABLE,
    LINKS_DESCENT_DEPTH_MASK,
    LINKS_DESCENT_DEPTH_SHIFT,
    LINKS_LEAF_TYPE_SHIFT,
    LINKS_RESERVED_MASK,
    NESTING_DEPTH_MAX,
    SIZE_MAX,
    STRUCT_ID_UNSPECIFIED,
    VALUE_MAX,
    EntryType,
    Link,
)
from hashbuffers.schema import (
    F32,
    F64,
    I8,
    I16,
    I32,
    I64,
    U8,
    U16,
    U32,
    U64,
    Array,
    Bool,
    Bytes,
    EnumType,
    Field,
    HashBuffer,
    String,
)
from hashbuffers.schema_json import dump_schema
from hashbuffers.util import align_up

OUTPUT_DIR = Path(__file__).parent

# Spec constants come from the codec so the vectors and the codec cannot drift.
LINK_SIZE = Link.SIZE

NULL = int(EntryType.NULL)
TABLE = int(EntryType.TABLE)
LINKS = int(EntryType.LINKS)
RESERVED_A = 0b011
DATA1 = int(EntryType.DATA1)
DATA2 = int(EntryType.DATA2)
DATA4 = int(EntryType.DATA4)
RESERVED_B = int(EntryType.RESERVED)

ALIGN = {int(entry_type): align for entry_type, align in ENTRY_TYPE_ALIGN_TABLE.items()}
ALIGN[RESERVED_A] = 1
DATA_TYPES = (DATA1, DATA2, DATA4)
LEAF_TYPES = (TABLE, DATA1, DATA2, DATA4)

# error messages shared with the JSON "error" / "graph_error" fields
ERR_TRUNCATED_HEADER = "truncated header"
ERR_BLOCK_TOO_LONG = "block longer than 8192"
ERR_RESERVED_BLOCK_TYPE = "reserved block type"
ERR_CONTENT_SIZE = "content size exceeds SIZE_MAX"
ERR_BLOCK_LENGTH = "block length does not match header"
ERR_STRUCT_ID = "reserved struct_id"
ERR_TABLE_SHORT = "table shorter than one entry"
ERR_HEAP_ZERO = "heap_start is zero"
ERR_HEAP_ODD = "heap_start is odd"
ERR_HEAP_PAST = "heap_start past end"
ERR_RESERVED_ENTRY = "reserved entry type"
ERR_OFFSET_PAST = "entry offset past end"
ERR_OFFSETS_DECREASE = "entry offsets decrease"
ERR_ALIGN = "aligned start past end"
ERR_NULL_NONEMPTY = "non-empty NULL span"
ERR_NESTING = "nesting depth exceeded"
ERR_LINKS_LENGTH = "links length not multiple of 36"
ERR_LINKS_EMPTY = "empty links array"
ERR_LINKS_BLOCK_SHORT = "links block has fewer than 2 links"
ERR_LIMIT_ZERO = "link limit is zero"
ERR_LIMITS = "link limits not strictly increasing"
ERR_LINKS_RESERVED = "links reserved metadata"
ERR_LEAF_TYPE = "invalid leaf type"
ERR_DESCENT_STORED = "stored descent depth exceeded"
ERR_DATA_RESERVED = "data reserved metadata"
ERR_STRIDE_ZERO = "stride is zero"
ERR_STRIDE_SIZE = "stride exceeds SIZE_MAX"
ERR_STRIDE_ALIGN = "stride is not a multiple of alignment"
ERR_DATA_LENGTH = "data length is not a multiple of stride"
ERR_COUNT = "element count mismatch"
ERR_DESCENT_EDGE = "descent depth not strictly decreasing"
ERR_LEAF_MISMATCH = "leaf type mismatch"
ERR_BLOCK_LEAF = "block type is not the leaf type"
ERR_MISSING = "missing block"


def sha(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def entry(type_bits: int, value: int) -> bytes:
    if not 0 <= type_bits <= 7:
        raise ValueError(f"type {type_bits}")
    if not 0 <= value <= VALUE_MAX:
        raise ValueError(f"value {value}")
    return ((type_bits << 13) | value).to_bytes(2, "little")


def read_entry(data: bytes, offset: int) -> tuple[int, int]:
    raw = int.from_bytes(data[offset : offset + 2], "little")
    return raw >> 13, raw & VALUE_MAX


def block(type_bits: int, payload: bytes, metadata: int = 0) -> bytes:
    return entry(type_bits, len(payload)) + metadata.to_bytes(2, "little") + payload


def raw_block(
    type_bits: int, declared_size: int, metadata: int, payload: bytes
) -> bytes:
    return entry(type_bits, declared_size) + metadata.to_bytes(2, "little") + payload


def links_metadata(leaf_type: int, descent: int, reserved: int = 0) -> int:
    return (
        (leaf_type << LINKS_LEAF_TYPE_SHIFT)
        | (descent << LINKS_DESCENT_DEPTH_SHIFT)
        | (reserved & LINKS_RESERVED_MASK)
    )


def decode_links_metadata(metadata: int) -> tuple[int, int, int]:
    return (
        metadata >> LINKS_LEAF_TYPE_SHIFT,
        (metadata >> LINKS_DESCENT_DEPTH_SHIFT) & LINKS_DESCENT_DEPTH_MASK,
        metadata & LINKS_RESERVED_MASK,
    )


def table_block(payload: bytes, struct_id: int = STRUCT_ID_UNSPECIFIED) -> bytes:
    return block(TABLE, payload, struct_id)


def data_block(payload: bytes, type_bits: int, stride: int) -> bytes:
    return block(type_bits, payload, stride)


def links_block(
    payload: bytes, leaf_type: int, descent: int, reserved: int = 0
) -> bytes:
    return block(LINKS, payload, links_metadata(leaf_type, descent, reserved))


def wrap_table(child: bytes) -> bytes:
    """One TABLE entry. Child starts at offset 4 (2 bytes of alignment padding)."""
    payload = bytearray(4 + len(child))
    payload[0:2] = entry(TABLE, 2)
    payload[4:] = child
    return bytes(payload)


def nest_tables(wrappers: int, core: bytes) -> bytes:
    payload = core
    for _ in range(wrappers):
        payload = wrap_table(payload)
    return payload


def max_nested_tables() -> bytes:
    """Deepest single-block nest that fits: empty table wrapped until SIZE_MAX."""
    payload = b""
    while True:
        wrapped = wrap_table(payload)
        if len(wrapped) > SIZE_MAX:
            return payload
        payload = wrapped


def data1_table(body: bytes) -> bytes:
    payload = bytearray(2 + len(body))
    payload[0:2] = entry(DATA1, 2)
    payload[2:] = body
    return bytes(payload)


def table_with_bodies(parts: list[tuple[int, bytes]]) -> bytes:
    """Build a TABLE payload. ``parts`` is (type, body) in entry order.

    Each entry value is the end offset of the previous span (the cursor before
    this body's alignment padding).
    """
    cursor = len(parts) * 2
    values: list[int] = []
    heap = bytearray()
    for type_bits, body in parts:
        values.append(cursor)
        start = align_up(cursor, ALIGN[type_bits])
        heap.extend(b"\x00" * (start - cursor))
        heap.extend(body)
        cursor = start + len(body)
    payload = bytearray()
    for (type_bits, _), value in zip(parts, values):
        payload.extend(entry(type_bits, value))
    payload.extend(heap)
    return bytes(payload)


def link_bytes(digest: bytes, limit: int) -> bytes:
    if len(digest) != 32:
        raise ValueError("digest must be 32 bytes")
    if not 0 <= limit <= 0xFFFFFFFF:
        raise ValueError(f"limit {limit}")
    return digest + limit.to_bytes(4, "little")


def struct_schema(
    fields: list[tuple[int, str, str] | tuple[int, str, str, dict[str, t.Any]]],
    *,
    name: str = "Root",
    structs: dict[str, t.Any] | None = None,
    struct_id: int | None = None,
) -> dict[str, t.Any]:
    all_structs = dict(structs or {})
    field_dicts = []
    for field in fields:
        index, fname, ftype = field[:3]
        extra = field[3] if len(field) == 4 else {}
        field_dicts.append(
            {"index": index, "name": fname, "type": ftype, **extra}
        )
    all_structs[name] = {"fields": field_dicts}
    if struct_id is not None:
        all_structs[name]["struct_id"] = struct_id
    return {"version": 1, "root": name, "structs": all_structs}



# ---- Spec checker (iterative: the unbounded nest is deeper than sys.getrecursionlimit) ----


def check_links_array(payload: bytes, *, is_block: bool) -> str | None:
    if len(payload) % LINK_SIZE != 0:
        return ERR_LINKS_LENGTH
    count = len(payload) // LINK_SIZE
    if count < 1:
        return ERR_LINKS_EMPTY
    if is_block and count < 2:
        return ERR_LINKS_BLOCK_SHORT
    previous = 0
    for index in range(count):
        offset = index * LINK_SIZE
        limit = int.from_bytes(payload[offset + 32 : offset + 36], "little")
        if limit == 0:
            return ERR_LIMIT_ZERO
        if limit <= previous:
            return ERR_LIMITS
        previous = limit
    return None


def check_links_block(payload: bytes, metadata: int) -> str | None:
    leaf_type, descent, reserved = decode_links_metadata(metadata)
    if reserved:
        return ERR_LINKS_RESERVED
    if leaf_type not in LEAF_TYPES:
        return ERR_LEAF_TYPE
    if descent > DESCENT_DEPTH_MAX - 1:
        return ERR_DESCENT_STORED
    return check_links_array(payload, is_block=True)


def check_data_block(payload: bytes, type_bits: int, metadata: int) -> str | None:
    if metadata >> 13:
        return ERR_DATA_RESERVED
    stride = metadata & VALUE_MAX
    if stride == 0:
        return ERR_STRIDE_ZERO
    if stride > SIZE_MAX:
        return ERR_STRIDE_SIZE
    if stride % ALIGN[type_bits] != 0:
        return ERR_STRIDE_ALIGN
    if len(payload) % stride != 0:
        return ERR_DATA_LENGTH
    return None


def check_table(payload: bytes, depth: int) -> str | None:
    """Validate a table and every table nested in it. ``depth`` is the budget."""
    stack = [(payload, depth)]
    while stack:
        current, current_depth = stack.pop()
        error = _check_table_frame(current, current_depth, stack)
        if error is not None:
            return error
    return None


def _check_table_frame(
    payload: bytes,
    depth: int,
    stack: list[tuple[bytes, int]],
) -> str | None:
    byte_size = len(payload)
    if byte_size == 0:
        return None
    if byte_size < 2:
        return ERR_TABLE_SHORT
    _, heap_start = read_entry(payload, 0)
    if heap_start == 0:
        return ERR_HEAP_ZERO
    if heap_start % 2 != 0:
        return ERR_HEAP_ODD
    if heap_start > byte_size:
        return ERR_HEAP_PAST
    count = heap_start // 2
    entries: list[tuple[int, int]] = []
    for index in range(count):
        type_bits, value = read_entry(payload, index * 2)
        if type_bits in (RESERVED_A, RESERVED_B):
            return ERR_RESERVED_ENTRY
        if value > byte_size:
            return ERR_OFFSET_PAST
        entries.append((type_bits, value))
    for index in range(1, count):
        if entries[index][1] < entries[index - 1][1]:
            return ERR_OFFSETS_DECREASE
    for index, (type_bits, value) in enumerate(entries):
        end = entries[index + 1][1] if index + 1 < count else byte_size
        start = align_up(value, ALIGN[type_bits])
        if start > byte_size or start > end:
            return ERR_ALIGN
        if type_bits == NULL:
            if start != end:
                return ERR_NULL_NONEMPTY
        elif type_bits == TABLE:
            if depth == 0:
                return ERR_NESTING
            stack.append((payload[start:end], depth - 1))
        elif type_bits == LINKS:
            error = check_links_array(payload[start:end], is_block=False)
            if error is not None:
                return error
        elif type_bits not in DATA_TYPES:
            return ERR_RESERVED_ENTRY
    return None


def spec_error(data: bytes) -> str | None:
    """Return why ``data`` is not a valid block, or None.

    Does not follow links. Embedded LINKS arrays are checked only for their
    own bytes (length, non-empty, strictly increasing non-zero limits).
    """
    if len(data) < 4:
        return ERR_TRUNCATED_HEADER
    if len(data) > BLOCK_MAX:
        return ERR_BLOCK_TOO_LONG
    type_bits, size = read_entry(data, 0)
    metadata = int.from_bytes(data[2:4], "little")
    if type_bits in (NULL, RESERVED_A, RESERVED_B):
        return ERR_RESERVED_BLOCK_TYPE
    if size > SIZE_MAX:
        return ERR_CONTENT_SIZE
    if len(data) != 4 + size:
        return ERR_BLOCK_LENGTH
    payload = data[4:]
    if type_bits == TABLE:
        if 0xFF00 <= metadata <= 0xFFFE:
            return ERR_STRUCT_ID
        return check_table(payload, NESTING_DEPTH_MAX)
    if type_bits in DATA_TYPES:
        return check_data_block(payload, type_bits, metadata)
    if type_bits == LINKS:
        return check_links_block(payload, metadata)
    return ERR_RESERVED_BLOCK_TYPE


def element_count(block_bytes: bytes) -> int:
    type_bits, _size = read_entry(block_bytes, 0)
    metadata = int.from_bytes(block_bytes[2:4], "little")
    payload = block_bytes[4:]
    if type_bits in DATA_TYPES:
        stride = metadata & VALUE_MAX
        return len(payload) // stride
    if type_bits == TABLE:
        if not payload:
            return 0
        _type_bits, heap_start = read_entry(payload, 0)
        return heap_start // 2
    if type_bits == LINKS:
        return int.from_bytes(payload[-4:], "little")
    raise AssertionError(f"element count of type {type_bits}")


def link_spans_in_table(payload: bytes) -> list[bytes]:
    spans: list[bytes] = []
    pending = [payload]
    while pending:
        current = pending.pop()
        if not current:
            continue
        _type_bits, heap_start = read_entry(current, 0)
        count = heap_start // 2
        entries = [read_entry(current, index * 2) for index in range(count)]
        for index, (type_bits, value) in enumerate(entries):
            end = entries[index + 1][1] if index + 1 < count else len(current)
            start = align_up(value, ALIGN[type_bits])
            span = current[start:end]
            if type_bits == TABLE:
                pending.append(span)
            elif type_bits == LINKS:
                spans.append(span)
    return spans


def follow_error(blocks: dict[bytes, bytes], root: bytes) -> str | None:
    """Walk links. Each block is expanded once; every edge is still checked.

    Embedded LINKS arrays start at descent budget ``DESCENT_DEPTH_MAX``.
    A fetched LINKS block must store a strictly smaller descent and the same
    leaf type. Stated element counts must match the fetched block.
    """
    root_error = spec_error(root)
    if root_error is not None:
        return root_error

    expanded = {sha(root)}
    queue = [root]
    while queue:
        current = queue.pop()
        type_bits, _size = read_entry(current, 0)
        metadata = int.from_bytes(current[2:4], "little")
        payload = current[4:]
        if type_bits == TABLE:
            edges = [
                (span, None, DESCENT_DEPTH_MAX) for span in link_spans_in_table(payload)
            ]
        elif type_bits == LINKS:
            leaf_type, descent, _reserved = decode_links_metadata(metadata)
            edges = [(payload, leaf_type, descent)]
        else:
            edges = []
        for span, leaf_type, parent_descent in edges:
            error = _follow_links(
                blocks, span, leaf_type, parent_descent, expanded, queue
            )
            if error is not None:
                return error
    return None


def _follow_links(
    blocks: dict[bytes, bytes],
    payload: bytes,
    expected_leaf: int | None,
    parent_descent: int,
    expanded: set[bytes],
    queue: list[bytes],
) -> str | None:
    previous = 0
    for offset in range(0, len(payload), LINK_SIZE):
        digest = payload[offset : offset + 32]
        limit = int.from_bytes(payload[offset + 32 : offset + 36], "little")
        stated = limit - previous
        previous = limit
        child = blocks.get(digest)
        if child is None or sha(child) != digest:
            return ERR_MISSING
        error = spec_error(child)
        if error is not None:
            return error
        if element_count(child) != stated:
            return ERR_COUNT
        child_type, _size = read_entry(child, 0)
        if child_type == LINKS:
            child_leaf, child_descent, _reserved = decode_links_metadata(
                int.from_bytes(child[2:4], "little")
            )
            if expected_leaf is not None and child_leaf != expected_leaf:
                return ERR_LEAF_MISMATCH
            if child_descent >= parent_descent:
                return ERR_DESCENT_EDGE
        elif expected_leaf is not None and child_type != expected_leaf:
            return ERR_BLOCK_LEAF
        if digest in expanded:
            continue
        expanded.add(digest)
        queue.append(child)
    return None


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def store_hex(blocks: dict[bytes, bytes]) -> dict[str, str]:
    return {digest.hex(): body.hex() for digest, body in blocks.items()}


def capture(obj: HashBuffer) -> tuple[bytes, dict[bytes, bytes]]:
    root_bytes, store = obj.encode()
    blocks = {sha(root_bytes): root_bytes}
    for digest, outlink in store.blocks.items():
        body = outlink.block_bytes
        _require(sha(body) == digest, "store digest does not match block bytes")
        blocks[digest] = body
    return root_bytes, blocks


def assert_valid(name: str, blocks: dict[bytes, bytes], root: bytes) -> None:
    for digest, body in blocks.items():
        error = spec_error(body)
        _require(error is None, f"{name}: {error} in {digest.hex()[:12]}")
    error = follow_error(blocks, root)
    _require(error is None, f"{name}: traversal {error}")


def positive(
    name: str,
    description: str,
    root_cls: type[HashBuffer],
    obj: HashBuffer,
    message: dict[str, t.Any],
) -> dict[str, t.Any]:
    root_bytes, blocks = capture(obj)
    assert_valid(name, blocks, root_bytes)
    return {
        "name": name,
        "description": description,
        "level": "schema",
        "schema": dump_schema(root_cls),
        "message": message,
        "root_digest": sha(root_bytes).hex(),
        "store": store_hex(blocks),
        "source": "encoder",
    }


def hand_positive(
    name: str,
    description: str,
    schema: dict[str, t.Any],
    message: dict[str, t.Any],
    blocks: list[bytes],
) -> dict[str, t.Any]:
    root_bytes = blocks[-1]
    mapping = {sha(body): body for body in blocks}
    _require(len(mapping) == len(blocks), f"{name}: duplicate block digest")
    assert_valid(name, mapping, root_bytes)
    return {
        "name": name,
        "description": description,
        "level": "schema",
        "schema": schema,
        "message": message,
        "root_digest": sha(root_bytes).hex(),
        "store": store_hex(mapping),
        "source": "hand",
    }


def codec_positive(
    name: str,
    description: str,
    blocks: list[bytes],
) -> dict[str, t.Any]:
    root_bytes = blocks[-1]
    mapping = {sha(body): body for body in blocks}
    _require(len(mapping) == len(blocks), f"{name}: duplicate block digest")
    assert_valid(name, mapping, root_bytes)
    return {
        "name": name,
        "description": description,
        "level": "codec",
        "root_digest": sha(root_bytes).hex(),
        "store": store_hex(mapping),
        "source": "hand",
    }


def negative(
    name: str,
    description: str,
    root_bytes: bytes,
    error: str,
    extra_blocks: list[bytes] | None = None,
) -> dict[str, t.Any]:
    actual = spec_error(root_bytes)
    _require(actual == error, f"{name}: expected {error!r}, got {actual!r}")
    mapping: dict[bytes, bytes] = {}
    for body in extra_blocks or []:
        mapping[sha(body)] = body
    mapping[sha(root_bytes)] = root_bytes
    return {
        "name": name,
        "description": description,
        "level": "codec",
        "root_digest": sha(root_bytes).hex(),
        "store": store_hex(mapping),
        "error": error,
    }


def graph_negative(
    name: str,
    description: str,
    root_bytes: bytes,
    graph_error: str,
    extra_blocks: list[bytes],
) -> dict[str, t.Any]:
    mapping: dict[bytes, bytes] = {}
    for body in extra_blocks:
        mapping[sha(body)] = body
    mapping[sha(root_bytes)] = root_bytes
    _require(spec_error(root_bytes) is None, f"{name}: root is not codec-valid")
    actual = follow_error(mapping, root_bytes)
    _require(
        actual == graph_error, f"{name}: traversal {actual!r}, expected {graph_error!r}"
    )
    return {
        "name": name,
        "description": description,
        "level": "codec",
        "root_digest": sha(root_bytes).hex(),
        "store": store_hex(mapping),
        "error": graph_error,
        "graph_error": graph_error,
    }


def schema_negative(
    name: str,
    description: str,
    schema: dict[str, t.Any],
    root_bytes: bytes,
    error: str,
    extra_blocks: list[bytes] | None = None,
) -> dict[str, t.Any]:
    mapping: dict[bytes, bytes] = {}
    for body in extra_blocks or []:
        mapping[sha(body)] = body
    mapping[sha(root_bytes)] = root_bytes
    for digest, body in mapping.items():
        actual = spec_error(body)
        _require(
            actual is None,
            f"{name}: {actual} in codec-valid block {digest.hex()[:12]}",
        )
    return {
        "name": name,
        "description": description,
        "level": "schema",
        "schema": schema,
        "root_digest": sha(root_bytes).hex(),
        "store": store_hex(mapping),
        "error": error,
    }


def entry_values(block_bytes: bytes) -> list[int]:
    payload = block_bytes[4:]
    _type_bits, heap_start = read_entry(payload, 0)
    return [read_entry(payload, index * 2)[1] for index in range(heap_start // 2)]


# ============================================================
# Positive test vectors
# ============================================================


def gen_positive() -> list[dict[str, t.Any]]:
    vectors: list[dict[str, t.Any]] = []

    class CompactU8(HashBuffer):
        x: int | None = Field(0, U8, required=False)

    vectors.append(
        positive(
            "compact_u8",
            "u8 value 42 as a one-byte DATA1 span. Struct integers use the shortest "
            "little-endian encoding that fits the value.",
            CompactU8,
            CompactU8(x=42),
            {"x": 42},
        )
    )

    class AllPrims(HashBuffer):
        a: int | None = Field(0, U8, required=False)
        b: int | None = Field(1, U16, required=False)
        c: int | None = Field(2, U32, required=False)
        d: int | None = Field(3, U64, required=False)
        e: int | None = Field(4, I8, required=False)
        f: int | None = Field(5, I16, required=False)
        g: int | None = Field(6, I32, required=False)
        h: int | None = Field(7, I64, required=False)
        i: float | None = Field(8, F32, required=False)
        j: float | None = Field(9, F64, required=False)

    vectors.append(
        positive(
            "all_primitives",
            "All ten primitive types. Integers are compact DATA1; f32 is four "
            "DATA4 bytes; f64 is eight DATA4 bytes.",
            AllPrims,
            AllPrims(
                a=255,
                b=65535,
                c=100_000,
                d=1_000_000_000_000,
                e=-1,
                f=-1000,
                g=-100_000,
                h=-1_000_000_000_000,
                i=1.5,
                j=-2.25,
            ),
            {
                "a": 255,
                "b": 65535,
                "c": 100_000,
                "d": 1_000_000_000_000,
                "e": -1,
                "f": -1000,
                "g": -100_000,
                "h": -1_000_000_000_000,
                "i": 1.5,
                "j": -2.25,
            },
        )
    )

    class SignedNeg(HashBuffer):
        a: int | None = Field(0, I8, required=False)
        b: int | None = Field(1, I16, required=False)
        c: int | None = Field(2, I32, required=False)
        d: int | None = Field(3, I64, required=False)

    vectors.append(
        positive(
            "signed_negative",
            "Most-negative value of each signed integer, compact little-endian.",
            SignedNeg,
            SignedNeg(a=-128, b=-32768, c=-2_147_483_648, d=-9_223_372_036_854_775_808),
            {
                "a": -128,
                "b": -32768,
                "c": -2_147_483_648,
                "d": -9_223_372_036_854_775_808,
            },
        )
    )

    class BoolStruct(HashBuffer):
        flag: bool | None = Field(0, Bool, required=False)
        other: bool | None = Field(1, Bool, required=False)

    vectors.append(
        positive(
            "bool_field",
            "Bool fields stored as compact u8 0 or 1.",
            BoolStruct,
            BoolStruct(flag=True, other=False),
            {"flag": True, "other": False},
        )
    )

    class StringStruct(HashBuffer):
        name: str | None = Field(0, String, required=False)

    vectors.append(
        positive(
            "string_field",
            "String field encoded as UTF-8 bytes in a DATA1 span.",
            StringStruct,
            StringStruct(name="hello world"),
            {"name": "hello world"},
        )
    )

    class BytesStruct(HashBuffer):
        data: bytes | None = Field(0, Bytes, required=False)

    vectors.append(
        positive(
            "bytes_field",
            "Raw bytes field stored as a DATA1 span. Message bytes are hex.",
            BytesStruct,
            BytesStruct(data=b"\xde\xad\xbe\xef"),
            {"data": "deadbeef"},
        )
    )

    class Color(IntEnum):
        RED = 0
        GREEN = 1
        BLUE = 2

    class EnumDefault(HashBuffer):
        color: Color | None = Field(0, EnumType(Color), required=False)

    vectors.append(
        positive(
            "enum_default_repr",
            "Enum stored as a compact integer of its default u8 repr. Message value is the member name.",
            EnumDefault,
            EnumDefault(color=Color.GREEN),
            {"color": "GREEN"},
        )
    )

    class Priority(IntEnum):
        LOW = 1
        MEDIUM = 2
        HIGH = 3

    class EnumU16(HashBuffer):
        priority: Priority | None = Field(0, EnumType(Priority, repr=U16), required=False)

    vectors.append(
        positive(
            "enum_u16_repr",
            "Enum whose repr is u16, still compact (HIGH fits in one byte).",
            EnumU16,
            EnumU16(priority=Priority.HIGH),
            {"priority": "HIGH"},
        )
    )

    class Inner(HashBuffer):
        value: int | None = Field(0, U8, required=False)

    class Nested(HashBuffer):
        inner: Inner | None = Field(0, Inner, required=False)
        tag: int | None = Field(1, U16, required=False)

    vectors.append(
        positive(
            "nested_struct",
            "Struct field encoded as a TABLE nested inside the parent TABLE. "
            "The child counts against the parent's nesting budget.",
            Nested,
            Nested(inner=Inner(value=99), tag=7),
            {"inner": {"value": 99}, "tag": 7},
        )
    )

    class AllNull(HashBuffer):
        a: int | None = Field(0, U32, required=False)
        b: str | None = Field(1, String, required=False)
        c: bytes | None = Field(2, Bytes, required=False)

    vectors.append(
        positive(
            "all_null",
            "Every optional field is absent, so the table is empty (0 payload bytes). "
            "A missing index reads as NULL. Readers must also accept a longer table "
            "that spells the NULL entries out; see explicit_null_entries.",
            AllNull,
            AllNull(),
            {},
        )
    )

    class Required(HashBuffer):
        name: bytes = Field(0, Bytes, required=True)
        value: int = Field(1, U32, required=True)

    vectors.append(
        positive(
            "required_fields",
            "Both required fields present. name is hex in the message.",
            Required,
            Required(name=b"test", value=42),
            {"name": "74657374", "value": 42},
        )
    )

    class FixedArr(HashBuffer):
        vec: t.Sequence[int] | None = Field(0, Array(U32, count=3), required=False)

    vectors.append(
        positive(
            "fixed_array",
            "u32[3] as 12 embedded DATA4 bytes. Stride is a schema fact. An embedded "
            "DATA span has no header, so the stride is not on the wire.",
            FixedArr,
            FixedArr(vec=[10, 20, 30]),
            {"vec": [10, 20, 30]},
        )
    )

    class VarDataArr(HashBuffer):
        ids: t.Sequence[int] | None = Field(0, Array(U32), required=False)

    vectors.append(
        positive(
            "var_data_array",
            "Variable-length u32[] as an embedded DATA4 span. Stride is a schema "
            "fact for embedded DATA; only DATA blocks carry stride in the header.",
            VarDataArr,
            VarDataArr(ids=[100, 200, 300, 400, 500]),
            {"ids": [100, 200, 300, 400, 500]},
        )
    )

    class StringArr(HashBuffer):
        names: t.Sequence[str] | None = Field(0, Array(String), required=False)

    vectors.append(
        positive(
            "string_array",
            "str[] as a nested TABLE of DATA1 spans.",
            StringArr,
            StringArr(names=["alice", "bob", "charlie"]),
            {"names": ["alice", "bob", "charlie"]},
        )
    )

    class BytesArr(HashBuffer):
        blobs: t.Sequence[bytes] | None = Field(0, Array(Bytes), required=False)

    vectors.append(
        positive(
            "bytes_array",
            "bytes[] as a nested TABLE of DATA1 spans, including an empty element. "
            "Empty arrays are embedded; a link cannot name a zero-length array.",
            BytesArr,
            BytesArr(blobs=[b"\x01\x02", b"\x03\x04\x05", b""]),
            {"blobs": ["0102", "030405", ""]},
        )
    )

    class StructArr(HashBuffer):
        items: t.Sequence[Inner] | None = Field(0, Array(Inner), required=False)

    vectors.append(
        positive(
            "struct_array",
            "Inner[] as a nested TABLE whose elements are themselves TABLEs.",
            StructArr,
            StructArr(items=[Inner(value=1), Inner(value=2), Inner(value=3)]),
            {"items": [{"value": 1}, {"value": 2}, {"value": 3}]},
        )
    )

    class StructArrCount(HashBuffer):
        items: t.Sequence[Inner] | None = Field(0, Array(Inner, count=3), required=False)

    vectors.append(
        positive(
            "struct_array_with_count",
            "Fixed-count Inner[3], same wire shape as a variable-length table of that length.",
            StructArrCount,
            StructArrCount(items=[Inner(value=10), Inner(value=20), Inner(value=30)]),
            {"items": [{"value": 10}, {"value": 20}, {"value": 30}]},
        )
    )

    class LargeData(HashBuffer):
        tag: int | None = Field(0, U32, required=False)
        data: bytes | None = Field(1, Bytes, required=False)

    large_bytes = bytes(range(256)) * 32  # 8192 bytes, above SIZE_MAX
    vectors.append(
        positive(
            "large_data_outlink",
            "8192-byte bytestring. SIZE_MAX is 8188, so the bytes are split into "
            "DATA blocks and the parent TABLE holds a LINKS array of those blocks.",
            LargeData,
            LargeData(tag=1, data=large_bytes),
            {"tag": 1, "data": large_bytes.hex()},
        )
    )

    class LargeArray(HashBuffer):
        values: t.Sequence[int] | None = Field(0, Array(U32), required=False)

    large_arr = list(range(3000))
    vectors.append(
        positive(
            "large_array_linktree",
            "3000 u32 values. A DATA block holds at most 2047 of them (stride 4), "
            "so the field is one LINKS array of two DATA blocks, not a nested tree.",
            LargeArray,
            LargeArray(values=large_arr),
            {"values": large_arr},
        )
    )

    class BigInner(HashBuffer):
        data: bytes | None = Field(0, Bytes, required=False)

    class OutlinkNested(HashBuffer):
        a: BigInner | None = Field(0, BigInner, required=False)
        b: BigInner | None = Field(1, BigInner, required=False)

    big_data = bytes(range(256)) * 16  # 4096 bytes each
    vectors.append(
        positive(
            "nested_struct_outlink",
            "Two nested structs, each carrying 4096 bytes. Both do not fit in the "
            "parent, so one stays embedded and the other is a one-link LINKS array "
            "naming a TABLE block. A one-link LINKS array is legal; a one-link "
            "LINKS block is not.",
            OutlinkNested,
            OutlinkNested(a=BigInner(data=big_data), b=BigInner(data=big_data)),
            {"a": {"data": big_data.hex()}, "b": {"data": big_data.hex()}},
        )
    )

    class Sparse(HashBuffer):
        first: int | None = Field(0, U8, required=False)
        third: int | None = Field(3, U16, required=False)
        fifth: int | None = Field(5, U32, required=False)

    vectors.append(
        positive(
            "sparse_indices",
            "Field indexes 0, 3 and 5. The gaps are NULL entries, and NULL entries "
            "count toward the table's element count.",
            Sparse,
            Sparse(first=1, third=2, fifth=3),
            {"first": 1, "third": 2, "fifth": 3},
        )
    )

    class EmptyArr(HashBuffer):
        ids: t.Sequence[int] | None = Field(0, Array(U32), required=False)

    vectors.append(
        positive(
            "empty_array",
            "Empty u32[] is a zero-length DATA span embedded in the table.",
            EmptyArr,
            EmptyArr(ids=[]),
            {"ids": []},
        )
    )

    class CompactInts(HashBuffer):
        zero: int | None = Field(0, U32, required=False)
        one_byte: int | None = Field(1, U32, required=False)
        two_byte: int | None = Field(2, U32, required=False)
        full: int | None = Field(3, U16, required=False)

    vectors.append(
        positive(
            "compact_integers",
            "Zero is an empty DATA1 span. 42 is one byte, 256 is two bytes, and "
            "u16 65535 is two bytes. Width is only the maximum.",
            CompactInts,
            CompactInts(zero=0, one_byte=42, two_byte=256, full=65535),
            {"zero": 0, "one_byte": 42, "two_byte": 256, "full": 65535},
        )
    )

    class ZeroThenValue(HashBuffer):
        first: int | None = Field(0, U8, required=False)
        second: int | None = Field(1, U8, required=False)

    zero_then = positive(
        "equal_offsets_empty_span",
        "u8 0 followed by u8 1. Zero is an empty DATA1 span, so both entries store "
        "the same offset. The first span is empty and the second is one byte. A "
        "reader that hands both entries the bytes from that offset to the end of "
        "the table returns 1 for the zero field.",
        ZeroThenValue,
        ZeroThenValue(first=0, second=1),
        {"first": 0, "second": 1},
    )
    values = entry_values(bytes.fromhex(zero_then["store"][zero_then["root_digest"]]))
    _require(
        len(values) == 2 and values[0] == values[1],
        f"expected equal offsets, got {values}",
    )
    vectors.append(zero_then)

    class MixedBytesArr(HashBuffer):
        blobs: t.Sequence[bytes] | None = Field(0, Array(Bytes), required=False)

    small_elems = [b"hello", b"world", b"!"]
    oversized_elem = bytes(range(256)) * 33  # 8448 bytes, above SIZE_MAX
    mixed_elems = small_elems + [oversized_elem] + [b"after"]
    vectors.append(
        positive(
            "mixed_bytestring_array",
            "bytes[] mixing short embedded elements with one 8448-byte element "
            "that is split into DATA blocks and referenced by a LINKS array.",
            MixedBytesArr,
            MixedBytesArr(blobs=mixed_elems),
            {"blobs": [blob.hex() for blob in mixed_elems]},
        )
    )

    # ---- hand-built positives that the encoder will not reproduce ----

    leaf_byte = b"\x2a"
    exact = table_block(nest_tables(NESTING_DEPTH_MAX, data1_table(leaf_byte)))
    vectors.append(
        codec_positive(
            "nesting_depth_exact_max",
            "Sixteen nested TABLE arrays, the maximum. A TABLE block starts with "
            "nesting budget 16. Each nested TABLE decrements it. The innermost "
            "table holds a DATA1 byte and sits at budget 0, so it must not itself "
            "contain a TABLE. struct_id is 0xffff (not specified). The budget is "
            "not a header field: the reader starts at 16 and counts down.",
            [exact],
        )
    )

    # Non-canonical padding. Readers may ignore padding bytes; only a canonical
    # encoder is required to write zeros.
    float_bits = struct.pack("<f", 1.0)
    padded = bytearray(8)
    padded[0:2] = entry(DATA4, 2)
    padded[2:4] = b"\xa5\x5a"
    padded[4:] = float_bits
    vectors.append(
        codec_positive(
            "nonzero_alignment_padding",
            "f32 1.0. The DATA4 span is aligned to 4, and the two padding bytes "
            "are 0xa5 0x5a rather than zero. The span is still [4, 8). A reader "
            "that requires zero padding rejects a valid block. Canonical encoders "
            "do write zeros.",
            [table_block(bytes(padded))],
        )
    )

    # Schema knows one u8. The table has a second DATA1 member, which must be ignored.
    extra = table_with_bodies([(DATA1, b"\x01"), (DATA1, b"\x02")])
    vectors.append(
        hand_positive(
            "extra_ignored_field",
            "The schema lists one u8, and the table has two DATA1 entries. Readers "
            "must accept a table longer than the schema and ignore the extra member. "
            "The value is the first byte, 1.",
            struct_schema([(0, "x", "u8")]),
            {"x": 1},
            [table_block(extra)],
        )
    )

    # Four explicit NULL entries, all sharing offset 8. Non-canonical: a writer
    # should have emitted an empty table. Element count is 4.
    nulls = b"".join(entry(NULL, 8) for _ in range(4))
    vectors.append(
        hand_positive(
            "explicit_null_entries",
            "Four optional u8 fields, all absent, spelled as NULL entries whose "
            "offsets are equal. Each span is empty. Element count is 4, NULLs "
            "included. The canonical form of this message is the empty table in "
            "all_null; readers must accept both.",
            struct_schema(
                [
                    (0, "a", "u8", {"required": False}),
                    (1, "b", "u8", {"required": False}),
                    (2, "c", "u8", {"required": False}),
                    (3, "d", "u8", {"required": False}),
                ]
            ),
            {},
            [table_block(nulls)],
        )
    )

    # Limit 256 is 00 01 00 00 little-endian. A big-endian read yields 65536.
    endian_leaf = data_block(b"\x11" * 256, DATA1, stride=1)
    endian_link = link_bytes(sha(endian_leaf), 256)
    endian_root = table_block(table_with_bodies([(LINKS, endian_link)]))
    vectors.append(
        codec_positive(
            "little_endian_link_limit",
            "One link whose limit is 256, the byte length of the target DATA1 "
            "block. On the wire the limit is 00 01 00 00. Read as big-endian it "
            "is 65536. A reader that then allocates 65536 elements, or rejects "
            "the count, is wrong: the encoding is valid and the count is 256.",
            [endian_leaf, endian_root],
        )
    )

    # Longest legal link descent: embedded LINKS (budget 5) → blocks 4,3,2,1,0 → DATA.
    # Fan-out 2 at each block so every LINKS block has the required two links.
    # Leaf element count 1; each level's last limit doubles: 2,4,8,16,32.
    descent_leaf = data_block(b"\x11", DATA1, stride=1)
    descent_blocks = [descent_leaf]
    child = descent_leaf
    child_count = 1
    for depth in range(DESCENT_DEPTH_MAX):  # stored depths 0..4, built leaf-up
        limit = 0
        body = bytearray()
        for _ in range(2):
            limit += child_count
            body.extend(link_bytes(sha(child), limit))
        current = links_block(bytes(body), DATA1, depth)
        descent_blocks.append(current)
        child = current
        child_count = limit
    _require(child_count == 32, f"descent leaf count {child_count}")
    embedded = link_bytes(sha(child), child_count)
    descent_root = table_block(table_with_bodies([(LINKS, embedded)]))
    descent_blocks.append(descent_root)
    vectors.append(
        codec_positive(
            "links_descent_exact_max",
            "Longest legal link path. The LINKS array embedded in the root TABLE "
            "starts at descent budget 5 and points at a LINKS block of descent 4, "
            "then 3, 2, 1, 0, then a DATA1 leaf. Each LINKS block has two links to "
            "the same child, so there are 32 leaves and one distinct block per level. "
            "Each LINKS header stores leaf_type DATA1 in the top 3 bits and descent "
            "in the next 3 (4, then 3, 2, 1, 0). The low 10 bits are 0.",
            descent_blocks,
        )
    )

    # ---- additional schema-level positives ----

    class CanonicalTrailing(HashBuffer):
        a: int | None = Field(0, U8, required=False)
        b: int | None = Field(1, U8, required=False)

    vectors.append(
        positive(
            "canonical_trailing_null",
            "Field 0 is present and field 1 is absent. The canonical encoder "
            "truncates the table after the last non-NULL entry, so the TABLE has "
            "one entry.",
            CanonicalTrailing,
            CanonicalTrailing(a=1),
            {"a": 1},
        )
    )

    class EnumArray(HashBuffer):
        colors: t.Sequence[Color] | None = Field(0, Array(EnumType(Color)))

    vectors.append(
        positive(
            "enum_array",
            "Variable-length array of a u8-backed enum, encoded as a DATA1 "
            "array.",
            EnumArray,
            EnumArray(colors=[Color.RED, Color.BLUE]),
            {"colors": ["RED", "BLUE"]},
        )
    )

    class FixedArrayRequired(HashBuffer):
        vec: t.Sequence[int] = Field(0, Array(U32, count=3), required=True)

    vectors.append(
        positive(
            "fixed_array_required",
            "Required fixed-count u32 list encoded as one DATA4 span of 12 "
            "bytes.",
            FixedArrayRequired,
            FixedArrayRequired(vec=[10, 20, 30]),
            {"vec": [10, 20, 30]},
        )
    )

    class NestedArray(HashBuffer):
        arrays: t.Sequence[t.Sequence[int]] | None = Field(0, Array(Array(U32)))

    vectors.append(
        positive(
            "nested_array",
            "Variable list of variable u32 lists, encoded as a TABLE of DATA "
            "arrays.",
            NestedArray,
            NestedArray(arrays=[[1, 2, 3], [], [100, 200]]),
            {"arrays": [[1, 2, 3], [], [100, 200]]},
        )
    )

    class StructIdRoot(HashBuffer):
        STRUCT_ID = 0x1234
        value: int = Field(0, U8, required=True)

    vectors.append(
        positive(
            "struct_id_root",
            "Root TABLE carries struct_id 0x1234 in the block header.",
            StructIdRoot,
            StructIdRoot(value=1),
            {"value": 1},
        )
    )

    class NestedIdInner(HashBuffer):
        STRUCT_ID = 0x1234
        data: bytes = Field(0, Bytes, required=True)

    class NestedIdOuter(HashBuffer):
        STRUCT_ID = 0x10
        inner: NestedIdInner = Field(0, NestedIdInner, required=True)

    vectors.append(
        positive(
            "nested_struct_id",
            "An outlinked nested TABLE keeps its own struct_id in its block "
            "header.",
            NestedIdOuter,
            NestedIdOuter(inner=NestedIdInner(data=b"x" * 8184)),
            {"inner": {"data": ("78" * 8184)}},
        )
    )

    inline_schema = {
        "version": 1,
        "root": "Inline",
        "structs": {
            "Inline": {
                "fields": [
                    {
                        "index": 0,
                        "name": "data",
                        "type": "bytes",
                        "required": False,
                        "inline": True,
                    }
                ]
            }
        },
    }
    inline_block = table_block(data1_table(b"\x00" * 40))
    vectors.append(
        hand_positive(
            "inline_member",
            "An inline bytes member of 40 bytes stays embedded in the parent "
            "TABLE even though a non-inline member of that size could be outlinked.",
            inline_schema,
            {"data": "00" * 40},
            [inline_block],
        )
    )

    # ---- additional codec-level positives ----

    vectors.append(
        codec_positive(
            "data2_block",
            "A DATA2 block with stride 2 and two elements.",
            [data_block(b"\x01\x00\x02\x00", DATA2, stride=2)],
        )
    )

    vectors.append(
        codec_positive(
            "data4_stride8_block",
            "A DATA4 block with stride 8 and two elements. The element size is "
            "not the alignment.",
            [data_block(b"\x00" * 16, DATA4, stride=8)],
        )
    )

    vectors.append(
        codec_positive(
            "table_data2_and_data4",
            "A TABLE with one DATA2 and one DATA4 entry.",
            [table_block(table_with_bodies([(DATA2, b"\x01\x00"), (DATA4, b"\x02\x00\x00\x00")]))],
        )
    )

    links_leaf_1 = table_block(data1_table(b"\x01"))
    links_leaf_2 = table_block(table_with_bodies([(DATA1, b"\x02"), (DATA1, b"\x03")]))
    links_body = link_bytes(sha(links_leaf_1), 1) + link_bytes(sha(links_leaf_2), 3)
    vectors.append(
        codec_positive(
            "links_leaf_type_table",
            "A LINKS block whose leaves are TABLE blocks.",
            [links_leaf_1, links_leaf_2, links_block(links_body, TABLE, 0)],
        )
    )

    links_data2_1 = data_block(b"\x01\x00", DATA2, stride=2)
    links_data2_2 = data_block(b"\x02\x00\x03\x00", DATA2, stride=2)
    links_data2_body = link_bytes(sha(links_data2_1), 1) + link_bytes(
        sha(links_data2_2), 3
    )
    vectors.append(
        codec_positive(
            "links_leaf_type_data2",
            "A LINKS block whose leaves are DATA2 blocks.",
            [links_data2_1, links_data2_2, links_block(links_data2_body, DATA2, 0)],
        )
    )

    tree_leaf_3 = table_block(data1_table(b"\x04"))
    tree_leaf_4 = table_block(table_with_bodies([(DATA1, b"\x05"), (DATA1, b"\x06")]))
    inner1_body = link_bytes(sha(links_leaf_1), 1) + link_bytes(sha(links_leaf_2), 3)
    inner1 = links_block(inner1_body, TABLE, 0)
    inner2_body = link_bytes(sha(tree_leaf_3), 1) + link_bytes(sha(tree_leaf_4), 3)
    inner2 = links_block(inner2_body, TABLE, 0)
    tree_root_body = link_bytes(sha(inner1), 3) + link_bytes(sha(inner2), 6)
    tree_root = table_block(table_with_bodies([(LINKS, tree_root_body)]))
    vectors.append(
        codec_positive(
            "table_link_tree",
            "A two-level TABLE link tree: the root TABLE points at two LINKS "
            "blocks, each pointing at two TABLE leaves.",
            [
                links_leaf_1,
                links_leaf_2,
                tree_leaf_3,
                tree_leaf_4,
                inner1,
                inner2,
                tree_root,
            ],
        )
    )

    vectors.append(
        codec_positive(
            "struct_id_root_block",
            "A root TABLE block with struct_id 0x1234.",
            [table_block(data1_table(b"\x01"), struct_id=0x1234)],
        )
    )

    nested_id_leaf = table_block(data1_table(b"\x01"), struct_id=0x1234)
    nested_id_root = table_block(
        table_with_bodies([(LINKS, link_bytes(sha(nested_id_leaf), 1))])
    )
    vectors.append(
        codec_positive(
            "nested_struct_id_block",
            "A nested outlinked TABLE block with struct_id 0x1234.",
            [nested_id_leaf, nested_id_root],
        )
    )

    vectors.append(
        codec_positive(
            "trailing_null_table",
            "A TABLE with a DATA1 entry followed by an empty NULL entry.",
            [table_block(table_with_bodies([(DATA1, b"\x01"), (NULL, b"")]))],
        )
    )

    vectors.append(
        codec_positive(
            "empty_data_block",
            "A DATA1 block with a zero-length payload.",
            [data_block(b"", DATA1, stride=1)],
        )
    )

    vectors.append(
        codec_positive(
            "empty_table_block",
            "A TABLE block with a zero-length payload.",
            [table_block(b"")],
        )
    )

    vectors.append(
        codec_positive(
            "data_size_max",
            "A DATA1 block whose payload is exactly SIZE_MAX.",
            [data_block(b"\x00" * SIZE_MAX, DATA1, stride=1)],
        )
    )

    vectors.append(
        codec_positive(
            "table_size_max",
            "A TABLE block whose payload is exactly SIZE_MAX: one DATA1 "
            "entry of SIZE_MAX-2 bytes.",
            [table_block(table_with_bodies([(DATA1, b"\x00" * (SIZE_MAX - 2))]))],
        )
    )

    vectors.append(
        codec_positive(
            "table_data4_fit_boundary",
            "A TABLE with a 4-aligned DATA4 entry of SIZE_MAX-4 bytes, the "
            "largest element that fits as the only entry.",
            [table_block(table_with_bodies([(DATA4, b"\x00" * (SIZE_MAX - 4))]))],
        )
    )

    boundary_leaf = data_block(b"\x00" * (SIZE_MAX - 1), DATA1, stride=1)
    boundary_root = table_block(
        table_with_bodies([(LINKS, link_bytes(sha(boundary_leaf), SIZE_MAX - 1))])
    )
    vectors.append(
        codec_positive(
            "fit_boundary_outlink",
            "A TABLE with a one-link LINKS entry to a DATA1 block of "
            "SIZE_MAX-1 bytes.",
            [boundary_leaf, boundary_root],
        )
    )

    two_1 = data_block(b"\x01", DATA1, stride=1)
    two_2 = data_block(b"\x02", DATA1, stride=1)
    two_body = link_bytes(sha(two_1), 1) + link_bytes(sha(two_2), 2)
    vectors.append(
        codec_positive(
            "links_two_links",
            "A LINKS block with exactly two links.",
            [two_1, two_2, links_block(two_body, DATA1, 0)],
        )
    )

    many_leaves = [data_block(bytes([i % 256]), DATA1, stride=1) for i in range(227)]
    many_body = b""
    limit = 0
    for leaf in many_leaves:
        limit += 1
        many_body += link_bytes(sha(leaf), limit)
    vectors.append(
        codec_positive(
            "links_227",
            "A LINKS block with 227 links, the most that fit in SIZE_MAX.",
            [*many_leaves, links_block(many_body, DATA1, 0)],
        )
    )

    many_leaves_228 = [
        data_block(bytes([i % 256]), DATA1, stride=1) for i in range(228)
    ]
    first_inner_body = b""
    second_inner_body = b""
    for i, leaf in enumerate(many_leaves_228[:114], start=1):
        first_inner_body += link_bytes(sha(leaf), i)
    for i, leaf in enumerate(many_leaves_228[114:], start=1):
        second_inner_body += link_bytes(sha(leaf), i)
    first_inner = links_block(first_inner_body, DATA1, 0)
    second_inner = links_block(second_inner_body, DATA1, 0)
    root_228_body = link_bytes(sha(first_inner), 114) + link_bytes(
        sha(second_inner), 228
    )
    vectors.append(
        codec_positive(
            "links_228_tree",
            "228 leaves need a two-level LINKS tree: 114 + 114 under one root.",
            [
                *many_leaves_228,
                first_inner,
                second_inner,
                links_block(root_228_body, DATA1, 1),
            ],
        )
    )

    vectors.append(
        codec_positive(
            "all_null_table",
            "A TABLE with four NULL entries and an empty heap.",
            [table_block(b"".join(entry(NULL, 8) for _ in range(4)))],
        )
    )

    vectors.append(
        codec_positive(
            "data4_nan_payload",
            "A DATA4 block of one f64 with a specific NaN payload. The codec "
            "does not interpret the bytes.",
            [data_block(struct.pack("<d", float("nan")), DATA4, stride=8)],
        )
    )

    return vectors


# ============================================================
# Negative test vectors
# ============================================================


def gen_negative() -> list[dict[str, t.Any]]:
    vectors: list[dict[str, t.Any]] = []

    def add(
        name: str,
        description: str,
        root_bytes: bytes,
        error: str,
    ) -> None:
        vectors.append(negative(name, description, root_bytes, error))

    add(
        "reserved_block_type_null",
        "Block type NULL. NULL is only a TABLE entry type. A switch that lacks a "
        "default may fall through and treat this as an empty table.",
        block(NULL, b""),
        ERR_RESERVED_BLOCK_TYPE,
    )
    add(
        "reserved_block_type_011",
        "Block type 0b011 is reserved. It sits between LINKS and DATA1 and must be "
        "rejected, not parsed as either of those.",
        block(RESERVED_A, b""),
        ERR_RESERVED_BLOCK_TYPE,
    )
    add(
        "reserved_block_type_111",
        "Block type 0b111 is reserved. The header carries a one-byte payload, which "
        "does not make an unknown type legal.",
        raw_block(RESERVED_B, 1, 0, b"\x00"),
        ERR_RESERVED_BLOCK_TYPE,
    )
    add(
        "content_size_8189",
        "Declared content size 8189, which still fits in 13 bits but is one past "
        "SIZE_MAX (8188). The buffer is 8192 bytes, so a reader that only caps the "
        "allocation at 8192 and skips the SIZE_MAX check will accept the header.",
        raw_block(TABLE, 8189, 0, b"\x00" * 8188),
        ERR_CONTENT_SIZE,
    )
    add(
        "content_size_8191",
        "Declared content size 8191, the largest 13-bit value. SIZE_MAX is 8188 "
        "because the 4-byte header has to fit in an 8192-byte buffer.",
        raw_block(TABLE, 8191, 0, b"\x00" * 8188),
        ERR_CONTENT_SIZE,
    )
    add(
        "block_longer_than_8192",
        "8193 bytes offered as one block. The header itself is a legal empty TABLE. "
        "Size-delimited input must be exactly 4 + content size, and never more than 8192.",
        raw_block(TABLE, 0, 0, b"\x00" * 8189),
        ERR_BLOCK_TOO_LONG,
    )
    add(
        "truncated_header",
        "Three bytes. A block header is four bytes; reading a u16 metadata past the end walks off the buffer.",
        b"\x00\x00\x00",
        ERR_TRUNCATED_HEADER,
    )
    add(
        "truncated_payload",
        "Header declares 2 content bytes and only 1 is present. Trusting the declared "
        "size and slicing past the buffer reads adjacent memory.",
        raw_block(TABLE, 2, 0, b"\x00"),
        ERR_BLOCK_LENGTH,
    )
    add(
        "trailing_byte",
        "Legal empty TABLE header plus one trailing byte. The block ends at byte 4. "
        "A reader that ignores trailing data will accept a corrupt frame.",
        raw_block(TABLE, 0, 0, b"\x00"),
        ERR_BLOCK_LENGTH,
    )
    add(
        "table_payload_one_byte",
        "TABLE content size is 1. A non-empty table needs at least one 2-byte entry. "
        "Reading that entry walks one byte past the payload.",
        block(TABLE, b"\x00"),
        ERR_TABLE_SHORT,
    )
    add(
        "heap_start_zero",
        "First entry value is 0. A non-empty table takes heap_start from that value, "
        "and heap_start must be non-zero: the entry table cannot end at the first "
        "byte. The empty table is a 0-byte payload, a different encoding.",
        block(TABLE, entry(DATA1, 0) + b"\x00\x00"),
        ERR_HEAP_ZERO,
    )
    add(
        "heap_start_odd",
        "heap_start is 3. Entry width is 2, so the entry table would end in the middle of an entry.",
        block(TABLE, entry(DATA1, 3) + b"\x00\x00"),
        ERR_HEAP_ODD,
    )
    add(
        "heap_start_past_end",
        "heap_start is 8 and the payload is 6 bytes: one entry-width past the end. "
        "The following read of the entry table is out of bounds.",
        block(TABLE, entry(DATA1, 8) + b"\x00" * 4),
        ERR_HEAP_PAST,
    )
    add(
        "entry_offset_past_end",
        "Second entry value is 5 and the payload is 4 bytes. Raw offsets must be <= byte_size "
        "before any alignment is applied.",
        block(TABLE, entry(DATA1, 4) + entry(DATA1, 5)),
        ERR_OFFSET_PAST,
    )
    add(
        "entry_offsets_decrease",
        "Entry values go 4 then 3. The sequence must be non-decreasing. A reader that "
        "sorts offsets, or that computes span length as a wrapping subtraction, will "
        "invent a huge span.",
        block(TABLE, entry(DATA1, 4) + entry(DATA1, 3)),
        ERR_OFFSETS_DECREASE,
    )
    add(
        "non_empty_null",
        "NULL span is one byte. NULL must be empty (start == end). Treating NULL as "
        "a byte to skip will desynchronize every later field.",
        block(TABLE, entry(NULL, 2) + b"\xff"),
        ERR_NULL_NONEMPTY,
    )
    add(
        "reserved_entry_type_011",
        "TABLE entry type 0b011 is reserved. Accepting it selects an alignment and a "
        "span for a type the format does not define.",
        block(TABLE, entry(RESERVED_A, 2)),
        ERR_RESERVED_ENTRY,
    )
    add(
        "reserved_entry_type_111",
        "TABLE entry type 0b111. Reserved. Same fall-through hazard as the reserved block type.",
        block(TABLE, entry(RESERVED_B, 2)),
        ERR_RESERVED_ENTRY,
    )
    add(
        "struct_id_ff00",
        "struct_id 0xff00, the bottom of the reserved codec range 0xff00-0xfffe. "
        "0xffff is the only reserved value that is legal: it means not specified.",
        block(TABLE, b"", 0xFF00),
        ERR_STRUCT_ID,
    )
    add(
        "struct_id_fffe",
        "struct_id 0xfffe, one below the legal 'not specified' value 0xffff. Off-by-one "
        "on the reserved range accepts this.",
        block(TABLE, b"", 0xFFFE),
        ERR_STRUCT_ID,
    )

    # Raw offsets increase, but DATA4's aligned start is past the payload.
    past_end = bytearray(6)
    past_end[0:2] = entry(DATA1, 4)
    past_end[2:4] = entry(DATA4, 5)
    add(
        "align_up_past_byte_size",
        "Entry values 4, 5 are non-decreasing and both <= byte_size 6. The second "
        "entry is DATA4, so its start is align_up(5, 4) = 8, which is past both the "
        "span end and the payload. A reader that bounds-checks the raw offset and "
        "then reads from the aligned start walks off the buffer.",
        block(TABLE, bytes(past_end)),
        ERR_ALIGN,
    )

    # The case the spec calls out: raw offsets ascend, aligned starts do not,
    # and the aligned start is still inside the buffer.
    inside = bytearray(10)
    inside[0:2] = entry(DATA1, 6)
    inside[2:4] = entry(DATA4, 7)
    inside[4:6] = entry(DATA1, 7)
    add(
        "align_up_start_reordered",
        "Entry values 6, 7, 7 are non-decreasing. The DATA4 entry's aligned start "
        "is align_up(7, 4) = 8, which is past its span end (7) but still inside "
        "the 10-byte payload. The following DATA1 entry starts at 7, so the aligned "
        "starts go 6, 8, 7: ascending on the wire, not after align-up. A check of "
        "only `start <= byte_size` accepts this, and a 4-byte read from offset 8 "
        "overlaps the next span and runs off the end.",
        block(TABLE, bytes(inside)),
        ERR_ALIGN,
    )

    # start == byte_size (so `start <= size` and even `start < 8192` pass) but start > end.
    at_cap = bytearray(SIZE_MAX)
    at_cap[0:2] = entry(DATA1, 6)
    at_cap[2:4] = entry(DATA4, 8185)
    at_cap[4:6] = entry(DATA1, 8186)
    add(
        "align_up_at_size_max",
        "Same shape at the top of the block. DATA4 value 8185 aligns to 8188, which "
        "equals byte_size, so `start <= byte_size` passes, but the span ends at 8186. "
        "The block is exactly 8192 bytes. A 4-byte read from payload offset 8188 "
        "starts at the first byte past the block.",
        block(TABLE, bytes(at_cap)),
        ERR_ALIGN,
    )

    add(
        "nesting_depth_exceeded_by_one",
        "Seventeen nested TABLE arrays around one DATA1 byte. The block starts at "
        "budget 16, so the seventeenth TABLE is entered with budget 0 and must be "
        "rejected. One fewer nesting is nesting_depth_exact_max. A reader that "
        "starts the budget at 17, or that still accepts a TABLE at budget 0, "
        "accepts this.",
        table_block(nest_tables(NESTING_DEPTH_MAX + 1, data1_table(b"\x2a"))),
        ERR_NESTING,
    )
    unbounded = max_nested_tables()
    _require(len(unbounded) == SIZE_MAX, f"unbounded nest is {len(unbounded)} bytes")
    add(
        "nesting_unbounded",
        "2047 nested TABLE arrays, the most that fit in SIZE_MAX (the block is "
        "8192 bytes). Every level is a well-formed one-entry table; the only "
        "defect is depth. A recursive reader overflows the stack around level "
        "1000, hundreds of levels before a correct checker stops (budget hits 0 "
        "after 16). The checker in this generator is iterative for that reason. "
        "Nesting budget also resets on every fetched TABLE block; a chain of "
        "linked tables is a separate, valid, stack bomb (table_outlink_chain).",
        table_block(unbounded),
        ERR_NESTING,
    )

    add(
        "data_stride_zero",
        "DATA1 block whose stride metadata is 0. Element count is len/stride. "
        "A reader that divides before checking the stride crashes.",
        data_block(b"", DATA1, stride=0),
        ERR_STRIDE_ZERO,
    )
    add(
        "data_stride_not_aligned",
        "DATA4 block with stride 2. Stride must be a multiple of the type alignment "
        "(4). An element pointer then is not aligned, and the last element is split.",
        data_block(b"\x00\x00", DATA4, stride=2),
        ERR_STRIDE_ALIGN,
    )
    add(
        "data_stride_exceeds_size_max",
        "DATA1 stride 8189. The 13-bit metadata field can store it, and a 0-byte "
        "payload is a multiple of every stride, but stride must be at most "
        "SIZE_MAX (8188).",
        data_block(b"", DATA1, stride=8189),
        ERR_STRIDE_SIZE,
    )
    add(
        "data_reserved_metadata",
        "Top 3 bits of DATA metadata are set (they must be 0) while stride is 1. "
        "A reader that uses the whole u16 as the stride gets 8193 and then divides "
        "by a value past the buffer.",
        block(DATA1, b"\x00", (1 << 13) | 1),
        ERR_DATA_RESERVED,
    )
    add(
        "data_length_not_multiple_of_stride",
        "DATA4 stride 4 with 5 payload bytes. The last byte is a partial element. "
        "A reader that rounds the count up reads one element past the payload.",
        data_block(b"\x00" * 5, DATA4, stride=4),
        ERR_DATA_LENGTH,
    )

    one_link = link_bytes(b"\x11" * 32, 1)
    add(
        "links_block_one_link",
        "LINKS block with a single link. A block must have at least two; one link "
        "is a pointless redirect and is only legal as a LINKS array inside a TABLE.",
        links_block(one_link, DATA1, 0),
        ERR_LINKS_BLOCK_SHORT,
    )
    add(
        "links_block_empty",
        "LINKS block with an empty payload. There is no link to follow, and element "
        "count taken from 'the last limit' reads off the end of the header.",
        links_block(b"", DATA1, 0),
        ERR_LINKS_EMPTY,
    )
    # Empty LINKS span: two entries, the LINKS one aligned onto an empty range.
    empty_links = entry(LINKS, 4) + entry(NULL, 4)
    add(
        "embedded_empty_links",
        "TABLE entry of type LINKS whose span is empty. A LINKS array must contain "
        "at least one link. Following it reads a digest out of the next field.",
        block(TABLE, empty_links),
        ERR_LINKS_EMPTY,
    )
    two_zero = link_bytes(b"\x22" * 32, 0) + link_bytes(b"\x22" * 32, 1)
    add(
        "link_limit_zero",
        "First link limit is 0. Limits are 1-based cumulative counts and must be "
        "non-zero. A reader that skips a zero limit, or that allocates `limit` "
        "elements, handles this edge instead of rejecting the block.",
        links_block(two_zero, DATA1, 0),
        ERR_LIMIT_ZERO,
    )
    two_equal = link_bytes(b"\x33" * 32, 5) + link_bytes(b"\x33" * 32, 5)
    add(
        "link_limits_equal",
        "Both limits are 5. Limits must strictly increase, so the second stated "
        "count would be 0. A reader that then fetches a block and compares to 0 "
        "disagrees with every legal element count.",
        links_block(two_equal, DATA1, 0),
        ERR_LIMITS,
    )
    two_down = link_bytes(b"\x44" * 32, 2) + link_bytes(b"\x44" * 32, 1)
    add(
        "link_limits_decrease",
        "Limits go 2 then 1. A uint32 subtraction wraps to 2^32-1, so a reader "
        "that does not check the order allocates four billion elements for the "
        "second link.",
        links_block(two_down, DATA1, 0),
        ERR_LIMITS,
    )
    add(
        "links_length_not_multiple",
        "LINKS payload is 73 bytes, one past two links. A reader that rounds up "
        "parses a third link from the trailing byte plus whatever follows the block.",
        links_block(b"\x00" * (LINK_SIZE * 2 + 1), DATA1, 0),
        ERR_LINKS_LENGTH,
    )
    two_ok = link_bytes(b"\x55" * 32, 1) + link_bytes(b"\x55" * 32, 2)
    add(
        "stored_descent_exceeded_by_one",
        "LINKS block stores descent 5. The largest legal stored descent is "
        "DESCENT_DEPTH_MAX - 1 = 4. Budget 5 exists only for a LINKS array "
        "embedded in a TABLE, and it is not written down. Off-by-one here lets "
        "a block claim a deeper tree than a child is allowed to have.",
        links_block(two_ok, DATA1, DESCENT_DEPTH_MAX),
        ERR_DESCENT_STORED,
    )
    add(
        "links_reserved_metadata",
        "Low 10 bits of LINKS metadata are non-zero. Those bits are reserved and "
        "must be zero. leaf_type and descent on this block are otherwise legal, "
        "so a reader that checks only those two fields accepts it.",
        links_block(two_ok, DATA1, 0, reserved=1),
        ERR_LINKS_RESERVED,
    )
    add(
        "leaf_type_links",
        "leaf_type is LINKS. A link tree's leaves are TABLE or DATA, never LINKS. "
        "Accepting this makes the descent countdown unable to reach a leaf.",
        links_block(two_ok, LINKS, 0),
        ERR_LEAF_TYPE,
    )
    add(
        "leaf_type_null",
        "leaf_type is NULL. Not a legal leaf. A fetch that switches on the leaf "
        "type and falls through will treat the target as an empty entry.",
        links_block(two_ok, NULL, 0),
        ERR_LEAF_TYPE,
    )
    add(
        "leaf_type_reserved",
        "leaf_type is reserved type 0b011. The block is otherwise a well-formed "
        "two-link LINKS block of descent 0.",
        links_block(two_ok, RESERVED_A, 0),
        ERR_LEAF_TYPE,
    )
    add(
        "embedded_links_not_multiple",
        "A LINKS entry embedded in a TABLE whose span is 37 bytes, one past a "
        "link. Embedded LINKS arrays have the same multiple-of-36 rule as blocks.",
        block(TABLE, table_with_bodies([(LINKS, b"\x00" * 37)])),
        ERR_LINKS_LENGTH,
    )
    add(
        "data2_stride_not_multiple",
        "A DATA2 block with stride 3. Stride must be a multiple of the type "
        "alignment (2).",
        data_block(b"\x00\x00", DATA2, stride=3),
        ERR_STRIDE_ALIGN,
    )

    inner_leaf_1 = data_block(b"\x01", DATA1, stride=1)
    inner_leaf_2 = data_block(b"\x02", DATA1, stride=1)
    inner_links_body = link_bytes(sha(inner_leaf_1), 1) + link_bytes(
        sha(inner_leaf_2), 2
    )
    inner_links = links_block(inner_links_body, DATA1, 0)
    data2_leaf = data_block(b"\x03\x00", DATA2, stride=2)
    leaf_mismatch_root = links_block(
        link_bytes(sha(inner_links), 2) + link_bytes(sha(data2_leaf), 3),
        DATA2,
        0,
    )
    vectors.append(
        graph_negative(
            "links_leaf_type_mismatch",
            "A LINKS block declares DATA2 but its first child is a LINKS "
            "block with leaf_type DATA1.",
            leaf_mismatch_root,
            ERR_LEAF_MISMATCH,
            [inner_leaf_1, inner_leaf_2, inner_links, data2_leaf],
        )
    )

    block_leaf_data = data_block(b"\x01", DATA1, stride=1)
    block_leaf_table = table_block(data1_table(b"\x02"))
    block_leaf_root = links_block(
        link_bytes(sha(block_leaf_data), 1)
        + link_bytes(sha(block_leaf_table), 2),
        TABLE,
        0,
    )
    vectors.append(
        graph_negative(
            "links_block_leaf_type_mismatch",
            "A LINKS block declares TABLE but its first child is a DATA1 block.",
            block_leaf_root,
            ERR_BLOCK_LEAF,
            [block_leaf_data, block_leaf_table],
        )
    )

    missing_root = links_block(
        link_bytes(b"\x11" * 32, 1) + link_bytes(b"\x22" * 32, 2), DATA1, 0
    )
    vectors.append(
        graph_negative(
            "missing_block",
            "A LINKS block points at a digest that is not in the store.",
            missing_root,
            ERR_MISSING,
            [],
        )
    )

    return vectors


# ============================================================
# Schema-level negative test vectors
#
# Every block is codec-valid; the schema-aware reader must reject it.
# ============================================================


def gen_negative_schema() -> list[dict[str, t.Any]]:
    vectors: list[dict[str, t.Any]] = []

    required_schema = struct_schema([(0, "name", "bytes"), (1, "value", "u32")])
    required_root = table_block(
        table_with_bodies([(NULL, b""), (DATA4, b"\x2a\x00\x00\x00")])
    )
    vectors.append(
        schema_negative(
            "required_field_null",
            "A required bytes field is NULL. The codec accepts the TABLE; the "
            "schema reader must reject the missing required member.",
            required_schema,
            required_root,
            "Required field 'name' is missing",
        )
    )

    vectors.append(
        schema_negative(
            "required_field_missing",
            "A required bytes field is absent from a short TABLE. The codec "
            "accepts the TABLE; the schema reader must reject the missing "
            "required member.",
            required_schema,
            table_block(b""),
            "Required field 'name' is missing",
        )
    )

    overlong_root = table_block(data1_table(b"\x01\x02"))
    vectors.append(
        schema_negative(
            "overlong_compact_u8",
            "A u8 field encoded in two bytes. Compact integers must use the "
            "shortest encoding, and encodings wider than the type are invalid.",
            struct_schema([(0, "x", "u8")]),
            overlong_root,
            "longer",
        )
    )

    wrong_align_root = table_block(data1_table(b"\x00" * 8))
    vectors.append(
        schema_negative(
            "wrong_data_alignment",
            "A u32 list encoded as DATA1 instead of DATA4. The codec accepts "
            "the span; the schema reader must reject the array type.",
            struct_schema([(0, "ids", "u32<..>")]),
            wrong_align_root,
            "Array type mismatch",
        )
    )

    stride_leaf = data_block(b"\x00" * 8, DATA4, stride=8)
    stride_root = table_block(
        table_with_bodies([(LINKS, link_bytes(sha(stride_leaf), 1))])
    )
    vectors.append(
        schema_negative(
            "wrong_data_stride",
            "A u32 list is stored in a DATA4 block with stride 8. The block is "
            "codec-valid, but the schema expects stride 4.",
            struct_schema([(0, "ids", "u32<..>")]),
            stride_root,
            "Expected stride 4, got 8",
            [stride_leaf],
        )
    )

    outlink_leaf = data_block(b"\x2a", DATA1, stride=1)
    outlink_root = table_block(
        table_with_bodies([(LINKS, link_bytes(sha(outlink_leaf), 1))])
    )
    vectors.append(
        schema_negative(
            "outlink_non_outlinkable",
            "A u8 field is stored as a one-link outlink. A u8 cannot be "
            "larger than 36 bytes, so it must stay embedded.",
            struct_schema([(0, "x", "u8")]),
            outlink_root,
            "not outlinkable",
            [outlink_leaf],
        )
    )

    mismatch_root = table_block(data1_table(b"\x01"), struct_id=0x99)
    vectors.append(
        schema_negative(
            "struct_id_mismatch",
            "The root TABLE carries struct_id 0x99 while the schema declares "
            "0x1234.",
            struct_schema([(0, "x", "u8")], struct_id=0x1234),
            mismatch_root,
            "Struct ID mismatch",
        )
    )

    count_leaf = data_block(b"\x01\x02", DATA1, stride=1)
    count_root = table_block(
        table_with_bodies([(LINKS, link_bytes(sha(count_leaf), 1))])
    )
    vectors.append(
        schema_negative(
            "outlink_count_mismatch",
            "A one-link outlink says 1 element, but the target DATA1 block "
            "contains 2. The link's stated element count must match the fetched "
            "block.",
            struct_schema([(0, "data", "bytes")]),
            count_root,
            "Expected 1 entries, got 2",
            [count_leaf],
        )
    )

    null_list_payload = entry(NULL, 2)
    array_root = table_block(table_with_bodies([(TABLE, null_list_payload)]))
    vectors.append(
        schema_negative(
            "table_array_null_element",
            "A list-of-structs TABLE contains a NULL element. Lists of other "
            "types MUST NOT have NULL entries.",
            struct_schema(
                [(0, "items", "Item<..>")],
                structs={
                    "Item": {
                        "fields": [
                            {"index": 0, "name": "x", "type": "u8", "required": False}
                        ]
                    }
                },
            ),
            array_root,
            "NULL field in TABLE-array",
        )
    )

    return vectors


# ============================================================
# Link DAG bombs
#
# Every block is legal on its own. The cost shows up only when links are
# followed. graph_error is null when the graph is legal and the trap is the
# number of paths or the stack depth.
# ============================================================


def _fanout_links(digest: bytes, child_count: int, fanout: int) -> bytes:
    limit = 0
    body = bytearray()
    for _ in range(fanout):
        limit += child_count
        body.extend(link_bytes(digest, limit))
    return bytes(body)


def table_link_dag(fanout: int, levels: int) -> list[bytes]:
    """``levels`` TABLEs above a one-element leaf. Each holds ``fanout`` one-link
    LINKS entries, all naming the single block one level down.

    Stated counts match. Level 1's links say 1 (the leaf). Every higher table
    has ``fanout`` elements, so its parent's links say ``fanout``.
    """
    leaf = table_block(data1_table(b"\x01"))
    blocks = [leaf]
    digest = sha(leaf)
    child_count = 1
    for _ in range(levels):
        bodies = [link_bytes(digest, child_count) for _ in range(fanout)]
        payload = table_with_bodies([(LINKS, body) for body in bodies])
        current = table_block(payload)
        blocks.append(current)
        digest = sha(current)
        child_count = fanout
    return blocks


def links_dag(fanout: int, levels: int, descents: list[int]) -> list[bytes]:
    """``levels`` LINKS blocks above a one-byte DATA1 leaf. Built leaf-up, so
    ``descents[0]`` is the block that points at the leaf and ``descents[-1]``
    is the root. Counts stay consistent: last limit at level ``k`` is ``fanout ** (k+1)``.
    """
    if len(descents) != levels:
        raise ValueError("one descent per level")
    leaf = data_block(b"\x11", DATA1, stride=1)
    blocks = [leaf]
    digest = sha(leaf)
    child_count = 1
    for depth in descents:
        body = _fanout_links(digest, child_count, fanout)
        current = links_block(body, DATA1, depth)
        blocks.append(current)
        digest = sha(current)
        child_count = child_count * fanout
    if child_count > 0xFFFFFFFF:
        raise ValueError("cumulative limit does not fit in u32")
    return blocks


def table_outlink_chain(length: int) -> list[bytes]:
    """``length`` distinct TABLE blocks. Each holds one link to the next. The
    leaf is a one-byte table. Nesting budget restarts at 16 on every fetch.
    """
    leaf = table_block(data1_table(b"\x01"))
    blocks = [leaf]
    digest = sha(leaf)
    for _ in range(length - 1):
        payload = table_with_bodies([(LINKS, link_bytes(digest, 1))])
        current = table_block(payload)
        blocks.append(current)
        digest = sha(current)
    return blocks


def dag_vector(
    name: str,
    description: str,
    blocks: list[bytes],
    *,
    fanout: int,
    levels: int,
    graph_error: str | None,
    extra: dict[str, t.Any] | None = None,
) -> dict[str, t.Any]:
    mapping = {sha(body): body for body in blocks}
    _require(len(mapping) == len(blocks), f"{name}: duplicate digest")
    for digest, body in mapping.items():
        error = spec_error(body)
        _require(error is None, f"{name}: {error} in {digest.hex()[:12]}")
    actual = follow_error(mapping, blocks[-1])
    _require(
        actual == graph_error, f"{name}: traversal {actual!r}, expected {graph_error!r}"
    )
    naive = fanout**levels
    vector: dict[str, t.Any] = {
        "name": name,
        "description": description,
        "level": "codec",
        "root_digest": sha(blocks[-1]).hex(),
        "store": store_hex(mapping),
        "fanout": fanout,
        "levels": levels,
        "unique_blocks": len(blocks),
        "naive_block_validations": str(naive),
        "graph_error": graph_error,
    }
    if extra:
        vector.update(extra)
    return vector


def gen_link_dag_bombs() -> list[dict[str, t.Any]]:
    vectors: list[dict[str, t.Any]] = []

    fanout, levels = 24, 20
    table_blocks = table_link_dag(fanout, levels)
    paths = fanout**levels
    vectors.append(
        dag_vector(
            "table_link_dag_bomb",
            f"A {levels}-level chain of TABLE blocks. Each has {fanout} one-link "
            f"LINKS entries, and every one of those links names the same child. "
            f"The store holds {len(table_blocks)} blocks. There are {paths} "
            f"root-to-leaf paths. Every block is legal, counts match, and table "
            f"nesting restarts on each fetch, so nothing but memoization by digest "
            f"keeps the walk at {len(table_blocks)} block reads. Each fan-out entry "
            f"is its own LINKS span naming the same digest.",
            table_blocks,
            fanout=fanout,
            levels=levels,
            graph_error=None,
        )
    )

    # Depths 0..4 built leaf-up: root stores 4, then 3, 2, 1, 0, then the leaf.
    valid_depth = links_dag(8, DESCENT_DEPTH_MAX, list(range(DESCENT_DEPTH_MAX)))
    vectors.append(
        dag_vector(
            "links_dag_valid_max_depth",
            "Five LINKS blocks with stored descent 4, 3, 2, 1, 0 (root first), "
            "fan-out 8, counts consistent, leaves a 1-byte DATA1 block. This is "
            "the deepest legal link tree (embedded budget 5 is not used; the root "
            "is itself a block, so it stores at most 4). 8**5 = 32768 paths over "
            "6 blocks. A correct traverser accepts it and must still memoize.",
            valid_depth,
            fanout=8,
            levels=DESCENT_DEPTH_MAX,
            graph_error=None,
            extra={"leaf_count": 8**DESCENT_DEPTH_MAX},
        )
    )

    ignored_levels = 10
    ignored = links_dag(8, ignored_levels, [DESCENT_DEPTH_MAX - 1] * ignored_levels)
    vectors.append(
        dag_vector(
            "links_dag_depth_ignored",
            f"{ignored_levels} LINKS blocks, every one storing descent 4 (the "
            f"maximum that fits in a header), fan-out 8, limits consistent "
            f"(8**10 = {8**10}, which still fits in u32). Each block is legal "
            f"alone. The first hop is illegal: a child must store a descent "
            f"strictly below its parent's 4, and this child stores 4. A traverser "
            f"that skips that comparison and does not memoize performs "
            f"{8**ignored_levels} fetches.",
            ignored,
            fanout=8,
            levels=ignored_levels,
            graph_error=ERR_DESCENT_EDGE,
        )
    )

    # Parent stores 1, so a child LINKS block may store at most 0. This child stores 1.
    exceeded = links_dag(2, 2, [1, 1])
    vectors.append(
        dag_vector(
            "links_descent_exceeded_by_one",
            "Two LINKS blocks, both storing descent 1, the upper one pointing at "
            "the lower, the lower pointing at a DATA1 leaf. Both blocks are legal "
            "alone (a descent-1 block may point straight at leaves). On the hop, "
            "the parent allows a child descent of at most 0. The child stores 1, "
            "exactly one more. stored_descent_exceeded_by_one is the matching "
            "in-block off-by-one (a header that says 5).",
            exceeded,
            fanout=2,
            levels=2,
            graph_error=ERR_DESCENT_EDGE,
        )
    )

    chain_len = 1024
    chain = table_outlink_chain(chain_len)
    vectors.append(
        dag_vector(
            "table_outlink_chain",
            f"{chain_len} distinct TABLE blocks, each a single link to the next, "
            f"ending at a one-byte table. Counts match and every block is legal. "
            f"Table nesting restarts at {NESTING_DEPTH_MAX} on every fetch, so "
            f"the nesting countdown does not stop this walk. A reader that "
            f"recurses into links uses {chain_len} frames and overflows a "
            f"1000-frame stack. There is only one path, so "
            f"naive_block_validations is 1; recursive_depth is the stack cost. "
            f"A safe reader keeps an explicit path and can drop the block bytes "
            f"after each step. This is not a hash cycle; a block cannot contain "
            f"its own SHA-256.",
            chain,
            fanout=1,
            levels=chain_len - 1,
            graph_error=None,
            extra={"recursive_depth": chain_len},
        )
    )

    huge_leaf = data_block(b"\x11", DATA1, stride=1)
    huge_body = link_bytes(sha(huge_leaf), 0xFFFFFFFE) + link_bytes(
        sha(huge_leaf), 0xFFFFFFFF
    )
    huge_root = links_block(huge_body, DATA1, 0)
    vectors.append(
        dag_vector(
            "links_huge_limit",
            "A legal LINKS block: two links, limits 0xfffffffe and 0xffffffff, "
            "both naming a 1-byte DATA1 leaf, descent 0. The first stated count "
            "is 4294967294 and the leaf's element count is 1. The mismatch is "
            "only visible after the fetch. A reader that allocates the stated "
            "count before comparing it to the block will exhaust memory on a "
            "header that passed every in-block check.",
            [huge_leaf, huge_root],
            fanout=2,
            levels=1,
            graph_error=ERR_COUNT,
        )
    )

    return vectors


def main() -> None:
    # Sanity: exact max is one level under the failure, and the failure is one level over.
    exact = table_block(nest_tables(NESTING_DEPTH_MAX, data1_table(b"\x2a")))
    over = table_block(nest_tables(NESTING_DEPTH_MAX + 1, data1_table(b"\x2a")))
    _require(spec_error(exact) is None, "exact nesting max must be valid")
    _require(spec_error(over) == ERR_NESTING, "nesting max + 1 must fail")
    _require(len(max_nested_tables()) == SIZE_MAX, "unbounded nest must fill SIZE_MAX")

    pos = gen_positive()
    pos_codec = [v for v in pos if v["level"] == "codec"]
    pos_schema = [v for v in pos if v["level"] == "schema"]
    neg_codec = gen_negative()
    neg_schema = gen_negative_schema()
    bombs = gen_link_dag_bombs()

    outputs = {
        "positive-codec.json": pos_codec,
        "positive-schema.json": pos_schema,
        "negative-codec.json": neg_codec,
        "negative-schema.json": neg_schema,
        "bombs.json": bombs,
    }
    for filename, vectors in outputs.items():
        (OUTPUT_DIR / filename).write_text(json.dumps(vectors, indent=2) + "\n")

    for old_name in ("positive.json", "negative.json", "link-dag-bomb.json"):
        old_path = OUTPUT_DIR / old_name
        if old_path.exists():
            old_path.unlink()

    print(f"Generated {len(pos_codec)} codec positives -> positive-codec.json")
    print(f"Generated {len(pos_schema)} schema positives -> positive-schema.json")
    print(f"Generated {len(neg_codec)} codec negatives -> negative-codec.json")
    print(f"Generated {len(neg_schema)} schema negatives -> negative-schema.json")
    print(f"Generated {len(bombs)} link-DAG bombs -> bombs.json")


if __name__ == "__main__":
    main()
