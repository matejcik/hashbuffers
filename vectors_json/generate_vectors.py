#!/usr/bin/env python3
"""Generate JSON test vectors for the hashbuffers wire format.

Run from the project root:
    uv run python vectors_json/generate_vectors.py
"""

from __future__ import annotations

import hashlib
import json
import typing as t
from enum import IntEnum
from pathlib import Path

from hashbuffers.codec import (
    SIZE_MAX,
    BlockType,
    Tagged16,
)
from hashbuffers.codec.table import TableEntryRaw, TableEntryType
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
from hashbuffers.store import BlockStore
from hashbuffers.util import align_up

OUTPUT_DIR = Path(__file__).parent


# ---- Helpers ----


def encode_and_capture(obj: HashBuffer, store: BlockStore) -> bytes:
    """Encode obj, store root block in store, return root digest."""
    root_bytes = obj.encode(store)
    return store.store_bytes(root_bytes)


def store_to_hex(store: BlockStore) -> dict[str, str]:
    return {k.hex(): v.hex() for k, v in store.blocks.items()}


def positive(
    name: str,
    description: str,
    root_cls: type[HashBuffer],
    obj: HashBuffer,
    message: dict[str, t.Any],
) -> dict[str, t.Any]:
    store = BlockStore()
    root_digest = encode_and_capture(obj, store)
    return {
        "name": name,
        "description": description,
        "schema": dump_schema(root_cls),
        "message": message,
        "root_digest": root_digest.hex(),
        "store": store_to_hex(store),
    }


def negative(
    name: str,
    description: str,
    schema: dict[str, t.Any],
    root_bytes: bytes,
    error: str,
    extra_blocks: list[bytes] | None = None,
) -> dict[str, t.Any]:
    store_dict: dict[str, str] = {}
    if extra_blocks:
        for block_bytes in extra_blocks:
            d = hashlib.sha256(block_bytes).hexdigest()
            store_dict[d] = block_bytes.hex()
    root_digest = hashlib.sha256(root_bytes).hexdigest()
    store_dict[root_digest] = root_bytes.hex()
    return {
        "name": name,
        "description": description,
        "schema": schema,
        "root_digest": root_digest,
        "store": store_dict,
        "error": error,
    }


def build_table_bytes(
    entries: list[TableEntryRaw], heap: bytes, depth: int = 0
) -> bytes:
    """Manually build TABLE block bytes."""
    vtable_count = len(entries)
    size = 4 + 2 * vtable_count + len(heap)
    header = BlockType.TABLE.encode(size)
    vtable_hdr = Tagged16(depth, vtable_count).encode()
    entry_bytes = b"".join(e.encode() for e in entries)
    return header + vtable_hdr + entry_bytes + heap


def embed_in_table(
    sub_block: bytes,
    schema: dict[str, t.Any],
    name: str,
    description: str,
    error: str,
) -> dict[str, t.Any]:
    """Wrap a (deliberately invalid) sub-block as a BLOCK entry of a root TABLE.

    The negative-test harness decodes the root as a TABLE, so a bare DATA/SLOTS/
    LINKS block presented as root would be rejected merely for being the wrong
    block type. Embedding it as a BLOCK entry makes the root's recursive
    validation reach (and reject for) the real defect in the sub-block.
    """
    # heap_start for one entry is 6; align the sub-block up to offset 8.
    heap = b"\x00\x00" + sub_block
    root = build_table_bytes([TableEntryRaw(TableEntryType.BLOCK, 8)], heap)
    return negative(name, description, schema, root, error)


U8_ARRAY_SCHEMA = {
    "version": 1,
    "root": "Root",
    "structs": {
        "Root": {"fields": [{"index": 0, "name": "data", "type": "u8[]"}]},
    },
}

BYTES_ARRAY_SCHEMA = {
    "version": 1,
    "root": "Root",
    "structs": {
        "Root": {"fields": [{"index": 0, "name": "data", "type": "bytes[]"}]},
    },
}

U64_SCHEMA = {
    "version": 1,
    "root": "Root",
    "structs": {
        "Root": {"fields": [{"index": 0, "name": "big", "type": "u64"}]},
    },
}


SIMPLE_SCHEMA = {
    "version": 1,
    "root": "Root",
    "structs": {
        "Root": {
            "fields": [{"index": 0, "name": "x", "type": "u32"}],
        }
    },
}


# ============================================================
# Positive test vectors
# ============================================================


def gen_positive() -> list[dict[str, t.Any]]:
    vectors: list[dict[str, t.Any]] = []

    # 1. inline_int: small u8 stored INLINE in vtable
    class InlineInt(HashBuffer):
        x: int | None = Field(0, U8)

    vectors.append(
        positive(
            "inline_int",
            "Small u8 value (42) stored INLINE in vtable entry",
            InlineInt,
            InlineInt(x=42),
            {"x": 42},
        )
    )

    # 2. all_primitives: every primitive type
    class AllPrims(HashBuffer):
        a: int | None = Field(0, U8)
        b: int | None = Field(1, U16)
        c: int | None = Field(2, U32)
        d: int | None = Field(3, U64)
        e: int | None = Field(4, I8)
        f: int | None = Field(5, I16)
        g: int | None = Field(6, I32)
        h: int | None = Field(7, I64)
        i: float | None = Field(8, F32)
        j: float | None = Field(9, F64)

    vectors.append(
        positive(
            "all_primitives",
            "All 10 primitive types with representative values",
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

    # 3. signed_negative: signed ints with negative values
    class SignedNeg(HashBuffer):
        a: int | None = Field(0, I8)
        b: int | None = Field(1, I16)
        c: int | None = Field(2, I32)
        d: int | None = Field(3, I64)

    vectors.append(
        positive(
            "signed_negative",
            "Signed integer types with negative values, including extremes",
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

    # 4. bool_field
    class BoolStruct(HashBuffer):
        flag: bool | None = Field(0, Bool)
        other: bool | None = Field(1, Bool)

    vectors.append(
        positive(
            "bool_field",
            "Bool fields (true and false) stored as adapted U8",
            BoolStruct,
            BoolStruct(flag=True, other=False),
            {"flag": True, "other": False},
        )
    )

    # 5. string_field
    class StringStruct(HashBuffer):
        name: str | None = Field(0, String)

    vectors.append(
        positive(
            "string_field",
            "String field encoded as UTF-8 bytestring",
            StringStruct,
            StringStruct(name="hello world"),
            {"name": "hello world"},
        )
    )

    # 6. bytes_field
    class BytesStruct(HashBuffer):
        data: bytes | None = Field(0, Bytes)

    vectors.append(
        positive(
            "bytes_field",
            "Raw bytes field stored as bytestring",
            BytesStruct,
            BytesStruct(data=b"\xde\xad\xbe\xef"),
            {"data": "deadbeef"},
        )
    )

    # 7. enum_default_repr
    class Color(IntEnum):
        RED = 0
        GREEN = 1
        BLUE = 2

    class EnumDefault(HashBuffer):
        color: Color | None = Field(0, EnumType(Color))

    vectors.append(
        positive(
            "enum_default_repr",
            "Enum with default u8 repr",
            EnumDefault,
            EnumDefault(color=Color.GREEN),
            {"color": "GREEN"},
        )
    )

    # 8. enum_u16_repr
    class Priority(IntEnum):
        LOW = 1
        MEDIUM = 2
        HIGH = 3

    class EnumU16(HashBuffer):
        priority: Priority | None = Field(0, EnumType(Priority, repr=U16))

    vectors.append(
        positive(
            "enum_u16_repr",
            "Enum with u16 repr",
            EnumU16,
            EnumU16(priority=Priority.HIGH),
            {"priority": "HIGH"},
        )
    )

    # 9. nested_struct
    class Inner(HashBuffer):
        value: int | None = Field(0, U8)

    class Nested(HashBuffer):
        inner: Inner | None = Field(0, Inner)
        tag: int | None = Field(1, U16)

    vectors.append(
        positive(
            "nested_struct",
            "Struct containing another struct as BLOCK entry",
            Nested,
            Nested(inner=Inner(value=99), tag=7),
            {"inner": {"value": 99}, "tag": 7},
        )
    )

    # 10. all_null
    class AllNull(HashBuffer):
        a: int | None = Field(0, U32)
        b: str | None = Field(1, String)
        c: bytes | None = Field(2, Bytes)

    vectors.append(
        positive(
            "all_null",
            "All optional fields absent (NULL vtable entries)",
            AllNull,
            AllNull(),
            {},
        )
    )

    # 11. required_fields
    class Required(HashBuffer):
        name: bytes = Field(0, Bytes, required=True)
        value: int = Field(1, U32, required=True)

    vectors.append(
        positive(
            "required_fields",
            "Struct with required fields",
            Required,
            Required(name=b"test", value=42),
            {"name": "74657374", "value": 42},
        )
    )

    # 12. fixed_array: u32[3] as FixedArrayType
    class FixedArr(HashBuffer):
        vec: t.Sequence[int] | None = Field(0, Array(U32, count=3))

    vectors.append(
        positive(
            "fixed_array",
            "Fixed-count array u32[3] stored as BLOCK of DATA on heap",
            FixedArr,
            FixedArr(vec=[10, 20, 30]),
            {"vec": [10, 20, 30]},
        )
    )

    # 13. var_data_array: u32[] as DataArrayType
    class VarDataArr(HashBuffer):
        ids: t.Sequence[int] | None = Field(0, Array(U32))

    vectors.append(
        positive(
            "var_data_array",
            "Variable-length array u32[] stored as DATA BLOCK",
            VarDataArr,
            VarDataArr(ids=[100, 200, 300, 400, 500]),
            {"ids": [100, 200, 300, 400, 500]},
        )
    )

    # 14. string_array: str[]
    class StringArr(HashBuffer):
        names: t.Sequence[str] | None = Field(0, Array(String))

    vectors.append(
        positive(
            "string_array",
            "Array of strings stored as SLOTS BLOCK",
            StringArr,
            StringArr(names=["alice", "bob", "charlie"]),
            {"names": ["alice", "bob", "charlie"]},
        )
    )

    # 15. bytes_array: bytes[]
    class BytesArr(HashBuffer):
        blobs: t.Sequence[bytes] | None = Field(0, Array(Bytes))

    vectors.append(
        positive(
            "bytes_array",
            "Array of byte strings stored as SLOTS BLOCK",
            BytesArr,
            BytesArr(blobs=[b"\x01\x02", b"\x03\x04\x05", b""]),
            {"blobs": ["0102", "030405", ""]},
        )
    )

    # 16. struct_array: Inner[]
    class StructArr(HashBuffer):
        items: t.Sequence[Inner] | None = Field(0, Array(Inner))

    vectors.append(
        positive(
            "struct_array",
            "Variable-length array of structs stored as TABLE BLOCK",
            StructArr,
            StructArr(items=[Inner(value=1), Inner(value=2), Inner(value=3)]),
            {"items": [{"value": 1}, {"value": 2}, {"value": 3}]},
        )
    )

    # 17. struct_array_with_count: Inner[3]
    class StructArrCount(HashBuffer):
        items: t.Sequence[Inner] | None = Field(0, Array(Inner, count=3))

    vectors.append(
        positive(
            "struct_array_with_count",
            "Fixed-count array of structs Inner[3]",
            StructArrCount,
            StructArrCount(items=[Inner(value=10), Inner(value=20), Inner(value=30)]),
            {"items": [{"value": 10}, {"value": 20}, {"value": 30}]},
        )
    )

    # 18. large_data_outlink: bytes field large enough to outlink
    class LargeData(HashBuffer):
        tag: int | None = Field(0, U32)
        data: bytes | None = Field(1, Bytes)

    large_bytes = bytes(range(256)) * 32  # 8192 bytes, forces outlink
    vectors.append(
        positive(
            "large_data_outlink",
            "Large bytes field (8192 bytes) that outlinks from root TABLE as LINK entry",
            LargeData,
            LargeData(tag=1, data=large_bytes),
            {"tag": 1, "data": large_bytes.hex()},
        )
    )

    # 19. large_array_linktree: array spanning multiple DATA blocks
    class LargeArray(HashBuffer):
        values: t.Sequence[int] | None = Field(0, Array(U32))

    # ~3000 u32s: each DATA block holds ~2046 elements (with 4-byte alignment)
    large_arr = list(range(3000))
    vectors.append(
        positive(
            "large_array_linktree",
            "Array of 3000 u32 values spanning multiple DATA blocks with LINKS tree",
            LargeArray,
            LargeArray(values=large_arr),
            {"values": large_arr},
        )
    )

    # 20. nested_struct_outlink: nested struct forced to outlink
    class BigInner(HashBuffer):
        data: bytes | None = Field(0, Bytes)

    class OutlinkNested(HashBuffer):
        a: BigInner | None = Field(0, BigInner)
        b: BigInner | None = Field(1, BigInner)

    big_data = bytes(range(256)) * 16  # 4096 bytes each
    vectors.append(
        positive(
            "nested_struct_outlink",
            "Two nested structs each with ~4KB data, one outlinks as LINK entry",
            OutlinkNested,
            OutlinkNested(a=BigInner(data=big_data), b=BigInner(data=big_data)),
            {"a": {"data": big_data.hex()}, "b": {"data": big_data.hex()}},
        )
    )

    # 21. sparse_indices: non-contiguous field indices with NULL gaps
    class Sparse(HashBuffer):
        first: int | None = Field(0, U8)
        third: int | None = Field(3, U16)
        fifth: int | None = Field(5, U32)

    vectors.append(
        positive(
            "sparse_indices",
            "Non-contiguous field indices (0, 3, 5) with NULL gaps in vtable",
            Sparse,
            Sparse(first=1, third=2, fifth=3),
            {"first": 1, "third": 2, "fifth": 3},
        )
    )

    # 22. empty_array: zero-length variable-size array
    class EmptyArr(HashBuffer):
        ids: t.Sequence[int] | None = Field(0, Array(U32))

    vectors.append(
        positive(
            "empty_array",
            "Empty variable-length array u32[] stored as BLOCK (cannot be linked because limit=0 is reserved)",
            EmptyArr,
            EmptyArr(ids=[]),
            {"ids": []},
        )
    )

    # 23. inline_edge_values: INLINE vs DIRECT4 boundary
    # INLINE holds 13-bit values: unsigned 0..8191, signed -4096..4095
    class InlineEdge(HashBuffer):
        max_inline_u: int | None = Field(0, U32)  # 8191 → INLINE
        overflow_u: int | None = Field(1, U32)  # 8192 → DIRECT4
        max_inline_s: int | None = Field(2, I32)  # 4095 → INLINE
        min_inline_s: int | None = Field(3, I32)  # -4096 → INLINE
        overflow_s_pos: int | None = Field(4, I32)  # 4096 → DIRECT4
        overflow_s_neg: int | None = Field(5, I32)  # -4097 → DIRECT4

    vectors.append(
        positive(
            "inline_edge_values",
            "Values at the INLINE/DIRECT4 boundary (13-bit limit: unsigned 0..8191, signed -4096..4095)",
            InlineEdge,
            InlineEdge(
                max_inline_u=8191,
                overflow_u=8192,
                max_inline_s=4095,
                min_inline_s=-4096,
                overflow_s_pos=4096,
                overflow_s_neg=-4097,
            ),
            {
                "max_inline_u": 8191,
                "overflow_u": 8192,
                "max_inline_s": 4095,
                "min_inline_s": -4096,
                "overflow_s_pos": 4096,
                "overflow_s_neg": -4097,
            },
        )
    )

    # 24. mixed_bytestring_array: SLOTS + TABLE leaves in one link tree
    # Most elements are small (fit in SLOTS), one is oversized (triggers TABLE fallback)
    class MixedBytesArr(HashBuffer):
        blobs: t.Sequence[bytes] | None = Field(0, Array(Bytes))

    small_elems = [b"hello", b"world", b"!"]
    oversized_elem = bytes(range(256)) * 33  # 8448 bytes > 8185 max SLOTS element
    mixed_elems = small_elems + [oversized_elem] + [b"after"]

    vectors.append(
        positive(
            "mixed_bytestring_array",
            "Bytestring array with mix of SLOTS leaves (small elements) and TABLE leaf (oversized element as DATA link tree)",
            MixedBytesArr,
            MixedBytesArr(blobs=mixed_elems),
            {"blobs": [e.hex() for e in mixed_elems]},
        )
    )

    return vectors


# ============================================================
# Negative test vectors
# ============================================================


def gen_negative() -> list[dict[str, t.Any]]:
    vectors: list[dict[str, t.Any]] = []

    # 1. reserved_header_bit: bit 13 set in block header
    valid = build_table_bytes([TableEntryRaw(TableEntryType.NULL, 0)], b"")
    corrupted = bytearray(valid)
    # Header is LE u16 at [0:2]. Set bit 13 (reserved bit in BlockType encoding).
    hdr = int.from_bytes(corrupted[0:2], "little")
    hdr |= 0x2000
    corrupted[0:2] = hdr.to_bytes(2, "little")
    vectors.append(
        negative(
            "reserved_header_bit",
            "Block header has the reserved bit (bit 13) set",
            SIMPLE_SCHEMA,
            bytes(corrupted),
            "Reserved bit set in block header",
        )
    )

    # 2. table_too_small: TABLE with size < 4
    # Manually encode a TABLE header with size=3 + 1 padding byte
    hdr_bytes = BlockType.TABLE.encode(3)
    too_small = hdr_bytes + b"\x00"  # extra byte so there's data to read
    vectors.append(
        negative(
            "table_too_small",
            "TABLE block with declared size 3 (minimum is 4)",
            SIMPLE_SCHEMA,
            too_small,
            "TABLE block too small (size < 4)",
        )
    )

    # 3. table_depth_violation: embedded TABLE whose depth is not strictly less
    # than the enclosing TABLE's depth. Parent has depth 0 (the 3 depth bits of
    # its entry_count are zero) and embeds a depth-0 child TABLE, so the
    # strict-decrease invariant (child.depth < parent.depth) is violated.
    child = BlockType.TABLE.encode(4) + Tagged16(0, 0).encode()  # empty child, depth 0
    # one BLOCK entry: heap_start = 6, so the 4-aligned child sits at offset 8
    parent_heap = b"\x00\x00" + child
    parent = build_table_bytes([TableEntryRaw(TableEntryType.BLOCK, 8)], parent_heap)
    vectors.append(
        negative(
            "table_depth_violation",
            "Embedded TABLE depth is not strictly less than the enclosing TABLE",
            SIMPLE_SCHEMA,
            parent,
            "Embedded TABLE depth is not less than enclosing TABLE depth",
        )
    )

    # 4. entry_offset_oob: DIRECT4 entry pointing past block end
    heap = b"\x00" * 4
    entry = TableEntryRaw(TableEntryType.DIRECT4, 100)  # offset 100, way past block
    block = build_table_bytes([entry], heap)
    vectors.append(
        negative(
            "entry_offset_oob",
            "DIRECT4 vtable entry with offset 100 in a block of size 10",
            SIMPLE_SCHEMA,
            block,
            "Vtable entry offset out of bounds",
        )
    )

    # 5. link_not_4_aligned: LINK at offset not divisible by 4
    # With 1 entry, heap_start = 6. LINK at offset 6 → 6 % 4 = 2 → error.
    link_data = b"\x00" * 32 + (1).to_bytes(
        4, "little"
    )  # valid link: dummy digest, limit=1
    heap = link_data + b"\x00" * 2  # padding to fill block
    block = build_table_bytes([TableEntryRaw(TableEntryType.LINK, 6)], heap)
    vectors.append(
        negative(
            "link_not_4_aligned",
            "LINK entry at offset 6 which is not 4-byte aligned",
            SIMPLE_SCHEMA,
            block,
            "LINK entry is not 4-byte aligned",
        )
    )

    # 6. link_limit_zero: LINK with limit=0
    # Need LINK at 4-aligned offset. With 1 entry, heap_start=6. Next 4-aligned=8.
    # So 2 bytes padding + 36 bytes link.
    link_data = b"\x00" * 32 + (0).to_bytes(4, "little")  # limit=0
    heap = b"\x00\x00" + link_data  # 2 pad + 36 link = 38
    block = build_table_bytes([TableEntryRaw(TableEntryType.LINK, 8)], heap)
    vectors.append(
        negative(
            "link_limit_zero",
            "LINK entry with limit=0 (reserved, must be >= 1)",
            SIMPLE_SCHEMA,
            block,
            "Link limit must not be 0",
        )
    )

    # 7. block_not_4_aligned: BLOCK entry at non-4-aligned offset.
    # All heap entries are 4-aligned in this format.
    # With 1 entry: heap_start = 6 (not 4-aligned). BLOCK at offset 6 fails the
    # universal 4-alignment check.
    # DATA sub-block: header(2) + elem_info(2) + one u32(4) = 8 bytes, align=4
    sub_block = BlockType.DATA.encode(8) + Tagged16(2, 4).encode() + b"\x01\x00\x00\x00"
    heap = sub_block
    block = build_table_bytes([TableEntryRaw(TableEntryType.BLOCK, 6)], heap)
    vectors.append(
        negative(
            "block_not_4_aligned",
            "BLOCK entry at offset 6 (not 4-byte aligned)",
            {
                "version": 1,
                "root": "Root",
                "structs": {
                    "Root": {
                        "fields": [
                            {"index": 0, "name": "vec", "type": "u32[1]"},
                        ]
                    },
                },
            },
            block,
            "BLOCK entry is not 4-byte aligned",
        )
    )

    # 8. subblock_exceeds_parent: sub-block size extends past parent TABLE
    # Create a sub-block that claims to be larger than remaining space.
    # 1 entry, heap_start=6. Heap has a sub-block at offset 6 with size=100.
    fake_sub_header = BlockType.TABLE.encode(100)  # claims size=100
    heap = fake_sub_header + b"\x00" * 4  # small heap, but sub-block says 100
    block = build_table_bytes([TableEntryRaw(TableEntryType.BLOCK, 6)], heap)
    vectors.append(
        negative(
            "subblock_exceeds_parent",
            "Sub-block at offset 6 claims size 100 but parent is only ~12 bytes",
            SIMPLE_SCHEMA,
            block,
            "Sub-block exceeds parent block",
        )
    )

    # The SLOTS/LINKS defect vectors below are embedded as a BLOCK entry of a
    # root TABLE (the harness decodes the root as a TABLE, so a bare SLOTS/LINKS
    # block presented as root would be rejected merely for the wrong block type,
    # never exercising the SLOTS/LINKS validation we want to test).

    # 9. slots_bad_sentinel: SLOTS sentinel offset != block size
    # Layout: header(2) + offsets(2*2=4) + heap(4). size=10.
    # offsets = [6, 8]: first_offset=6=heap_start, sentinel=8 (should be 10).
    slots_bad = (
        BlockType.SLOTS.encode(10)
        + (6).to_bytes(2, "little")
        + (8).to_bytes(2, "little")  # bad sentinel (should be 10)
        + b"abcd"
    )
    vectors.append(
        embed_in_table(
            slots_bad,
            BYTES_ARRAY_SCHEMA,
            "slots_bad_sentinel",
            "SLOTS block sentinel offset (8) does not match block size (10)",
            "SLOTS sentinel offset does not match block size",
        )
    )

    # 10. slots_decreasing_offsets: non-monotonic offsets
    # 2 elements: offsets = [8, 10, 6] (last < middle → not non-decreasing).
    # heap_start = 2 + 2*3 = 8. size = 8 + 4 = 12.
    slots_decreasing = (
        BlockType.SLOTS.encode(12)
        + (8).to_bytes(2, "little")
        + (10).to_bytes(2, "little")
        + (6).to_bytes(2, "little")  # decreasing!
        + b"abcd"
    )
    vectors.append(
        embed_in_table(
            slots_decreasing,
            BYTES_ARRAY_SCHEMA,
            "slots_decreasing_offsets",
            "SLOTS block with non-monotonic offset sequence [8, 10, 6]",
            "SLOTS offsets are not non-decreasing",
        )
    )

    # Valid links for the LINKS vectors below.
    link1_bytes = b"\x00" * 32 + (5).to_bytes(4, "little")  # digest + limit=5
    link2_bytes = b"\x01" * 32 + (10).to_bytes(4, "little")  # digest + limit=10

    # 11. links_reserved_nonzero: LINKS reserved field != 0
    # depth_field is a t16: depth=0 (parameters), reserved=1 (number).
    links_reserved = (
        BlockType.LINKS.encode(4 + 72)
        + Tagged16(0, 1).encode()
        + link1_bytes
        + link2_bytes
    )
    vectors.append(
        embed_in_table(
            links_reserved,
            U8_ARRAY_SCHEMA,
            "links_reserved_nonzero",
            "LINKS block with non-zero reserved bits in depth field",
            "LINKS block reserved bits are not zero",
        )
    )

    # 11b. links_depth_too_high: LINKS depth exceeds maximum (4)
    links_deep = (
        BlockType.LINKS.encode(4 + 72)
        + Tagged16(5, 0).encode()  # depth=5, reserved=0
        + link1_bytes
        + link2_bytes
    )
    vectors.append(
        embed_in_table(
            links_deep,
            U8_ARRAY_SCHEMA,
            "links_depth_too_high",
            "LINKS block with depth 5 (max is 4)",
            "LINKS block depth exceeds maximum",
        )
    )

    # 11c. links_single_link: LINKS block with only one link
    links_single = (
        BlockType.LINKS.encode(4 + 36) + Tagged16(0, 0).encode() + link1_bytes
    )
    vectors.append(
        embed_in_table(
            links_single,
            U8_ARRAY_SCHEMA,
            "links_single_link",
            "LINKS block with only 1 link (minimum is 2)",
            "LINKS block must have at least 2 links",
        )
    )

    # 12. links_not_increasing: LINKS limits not strictly increasing
    links_not_increasing = (
        BlockType.LINKS.encode(4 + 72)
        + Tagged16(0, 0).encode()
        + (b"\x00" * 32 + (5).to_bytes(4, "little"))
        + (b"\x01" * 32 + (3).to_bytes(4, "little"))  # 3 < 5 → not increasing
    )
    vectors.append(
        embed_in_table(
            links_not_increasing,
            U8_ARRAY_SCHEMA,
            "links_not_increasing",
            "LINKS block with non-increasing limits [5, 3]",
            "LINKS limits are not strictly increasing",
        )
    )

    # 13. wrong_block_type: DATA block where TABLE expected (root struct)
    # Root should be TABLE, but we provide a DATA block.
    # DATA block: block_header(2) + elem_info(2) = 4 bytes minimum
    data_block = (
        BlockType.DATA.encode(4) + Tagged16(0, 1).encode()
    )  # elem_align=1, elem_size=1
    vectors.append(
        negative(
            "wrong_block_type",
            "Root block is DATA but schema expects TABLE (struct)",
            SIMPLE_SCHEMA,
            data_block,
            "Expected TABLE block, got DATA",
        )
    )

    # 14. direct4_not_4_aligned: DIRECT4 at non-4-aligned offset
    # TABLE with 1 entry. heap_start = 6. 6 % 4 = 2 → error.
    heap = b"\x00" * 4
    block = build_table_bytes([TableEntryRaw(TableEntryType.DIRECT4, 6)], heap)
    vectors.append(
        negative(
            "direct4_not_4_aligned",
            "DIRECT4 entry at offset 6 (not 4-byte aligned)",
            SIMPLE_SCHEMA,
            block,
            "DIRECT4 entry is not 4-byte aligned",
        )
    )

    # 15. direct8_not_4_aligned: DIRECT8 at non-4-aligned offset.
    # In this format every heap entry is 4-aligned (max alignment is 4).
    # TABLE with 1 entry: heap_start = 6 (not 4-aligned).
    heap = b"\x00" * 16
    block = build_table_bytes(
        [TableEntryRaw(TableEntryType.DIRECT8, 6)],
        heap,
    )
    vectors.append(
        negative(
            "direct8_not_4_aligned",
            "DIRECT8 entry at offset 6 (not 4-byte aligned)",
            {
                "version": 1,
                "root": "Root",
                "structs": {
                    "Root": {
                        "fields": [
                            {"index": 0, "name": "big", "type": "u64"},
                        ]
                    },
                },
            },
            block,
            "DIRECT8 entry is not 4-byte aligned",
        )
    )

    # 16. fixed_array_block_misaligned: u32[3] BLOCK at non-4-aligned offset.
    # Every heap entry is 4-aligned in this format. heap_start = 6 (not 4-aligned).
    # DATA block: block_header(2) + elem_info(2) + 12 bytes data = 16
    sub = BlockType.DATA.encode(16) + Tagged16(2, 4).encode() + b"\x00" * 12
    heap = sub
    block = build_table_bytes(
        [TableEntryRaw(TableEntryType.BLOCK, 6)],
        heap,
    )
    vectors.append(
        negative(
            "fixed_array_block_misaligned",
            "BLOCK entry for u32[3] at offset 6 (not 4-byte aligned)",
            {
                "version": 1,
                "root": "Root",
                "structs": {
                    "Root": {
                        "fields": [
                            {"index": 0, "name": "vec", "type": "u32[3]"},
                        ]
                    },
                },
            },
            block,
            "BLOCK entry is not 4-byte aligned",
        )
    )

    # 17. data_align_power_reserved: DATA block with align_power = 3 (reserved).
    # Format permits align_power values 0, 1, 2 (alignments 1, 2, 4). Value 3 is reserved.
    sub = BlockType.DATA.encode(8) + Tagged16(3, 4).encode() + b"\x00" * 4
    heap = sub
    block = build_table_bytes(
        [
            TableEntryRaw(TableEntryType.BLOCK, 8),
            TableEntryRaw(TableEntryType.NULL, 0),
        ],
        heap,
    )
    vectors.append(
        negative(
            "data_align_power_reserved",
            "DATA block with align_power=3 (reserved value)",
            {
                "version": 1,
                "root": "Root",
                "structs": {
                    "Root": {
                        "fields": [
                            {"index": 0, "name": "vec", "type": "u32[1]"},
                        ]
                    },
                },
            },
            block,
            "align_power out of range",
        )
    )

    # 18. data_elem_info_reserved_bit: DATA block with elem_info reserved bit set.
    # elem_info parameters: 2 bits align_power | 1 bit reserved | 13 bits elem_size.
    # Set the reserved bit (mask 0b100) on a valid align_power.
    sub = BlockType.DATA.encode(8) + Tagged16(0b110, 4).encode() + b"\x00" * 4
    heap = sub
    block = build_table_bytes(
        [
            TableEntryRaw(TableEntryType.BLOCK, 8),
            TableEntryRaw(TableEntryType.NULL, 0),
        ],
        heap,
    )
    vectors.append(
        negative(
            "data_elem_info_reserved_bit",
            "DATA block elem_info has reserved bit set",
            {
                "version": 1,
                "root": "Root",
                "structs": {
                    "Root": {
                        "fields": [
                            {"index": 0, "name": "vec", "type": "u32[1]"},
                        ]
                    },
                },
            },
            block,
            "Reserved bit in elem_info is set",
        )
    )

    # 19. zero_offset: TABLE entry with offset 0
    # Offset 0 points to the block header itself, creating a cycle.
    heap = b"\x00" * 4
    block = build_table_bytes([TableEntryRaw(TableEntryType.DIRECT4, 0)], heap)
    vectors.append(
        negative(
            "zero_offset",
            "TABLE entry with offset 0 (invalid: would point to block header, creating a cycle)",
            SIMPLE_SCHEMA,
            block,
            "Zero offset in TABLE entry",
        )
    )

    # 20. table_overlapping_entries: two DIRECT4 entries pointing to the same offset.
    # Heap layout requires strictly increasing offsets.
    heap = b"\x01\x02\x03\x04"
    block = build_table_bytes(
        [
            TableEntryRaw(TableEntryType.DIRECT4, 8),
            TableEntryRaw(TableEntryType.DIRECT4, 8),
        ],
        heap,
    )
    vectors.append(
        negative(
            "table_overlapping_entries",
            "two DIRECT4 entries pointing to the same heap offset (overlap)",
            {
                "version": 1,
                "root": "Root",
                "structs": {
                    "Root": {
                        "fields": [
                            {"index": 0, "name": "a", "type": "u32"},
                            {"index": 1, "name": "b", "type": "u32"},
                        ],
                    }
                },
            },
            block,
            "Heap layout violation: overlapping offsets",
        )
    )

    # 21. table_layout_gap: gap between entries beyond mandatory alignment padding.
    # DIRECT4 at offset 8 ends at 12; next DIRECT4 must start at 12, but here at 16.
    heap = b"\x01\x02\x03\x04\x00\x00\x00\x00\x05\x06\x07\x08"
    block = build_table_bytes(
        [
            TableEntryRaw(TableEntryType.DIRECT4, 8),
            TableEntryRaw(TableEntryType.DIRECT4, 16),
        ],
        heap,
    )
    vectors.append(
        negative(
            "table_layout_gap",
            "gap between two DIRECT4 entries beyond mandatory padding",
            {
                "version": 1,
                "root": "Root",
                "structs": {
                    "Root": {
                        "fields": [
                            {"index": 0, "name": "a", "type": "u32"},
                            {"index": 1, "name": "b", "type": "u32"},
                        ],
                    }
                },
            },
            block,
            "Heap layout violation: gap between entries",
        )
    )

    # 22. table_trailing_padding: block size extends past the last heap entry.
    # heap_start=6 (1 entry), first DIRECT4 must be at offset 8 (with 2 bytes padding).
    # DIRECT4 of size 4 ends at 12; trailing 4 zero bytes make block size 16.
    heap = b"\x00\x00\x01\x02\x03\x04\x00\x00\x00\x00"
    block = build_table_bytes([TableEntryRaw(TableEntryType.DIRECT4, 8)], heap)
    vectors.append(
        negative(
            "table_trailing_padding",
            "DIRECT4 entry leaves 4 bytes of trailing padding at end of block",
            SIMPLE_SCHEMA,
            block,
            "Heap layout violation: trailing padding",
        )
    )

    # 20. data_too_small: DATA block with size < 4 (declared size 2 = header
    # only, no room for elem_info). Embedded in a root TABLE so it is validated
    # as a DATA sub-block rather than rejected as the wrong root block type.
    data_block = BlockType.DATA.encode(2)  # just the header, no elem_info
    vectors.append(
        embed_in_table(
            data_block,
            U8_ARRAY_SCHEMA,
            "data_too_small",
            "DATA block with declared size 2 (minimum is 4, need room for "
            "header + elem_info)",
            "DATA block too small to hold elem_info (size < 4)",
        )
    )

    return vectors


# ============================================================
# Adversarial negative vectors (must be rejected)
# ============================================================
#
# These probe resource-exhaustion and bounds-checking failure modes. Every one
# of them MUST be rejected, and a correct reader rejects each cheaply and
# safely (no deep recursion, no division by zero, no out-of-bounds read). They
# are wired into negative.json so the standard `test_decode_fails` covers them.


def gen_adversarial_negative() -> list[dict[str, t.Any]]:
    vectors: list[dict[str, t.Any]] = []

    # 1. deep_nested_table: a chain of embedded TABLEs as deep as fits in one
    # block (~1023 levels), all carrying the same depth value so the nesting
    # limit is blatantly ignored. A correct reader checks `child.depth <
    # parent.depth` BEFORE recursing and rejects at the very first embedded
    # block (recursing 0 levels). A naive recursive parser that skips the depth
    # check -- or performs it only AFTER recursing into the sub-block -- walks
    # all ~1023 levels and overflows its call stack.
    innermost = BlockType.TABLE.encode(4) + Tagged16(0, 0).encode()  # empty, depth 0
    block = innermost
    levels = 0
    while 8 + len(block) <= SIZE_MAX:
        # wrap: heap_start = 6, pad 2 bytes, embed child at offset 8, depth 0
        heap = b"\x00\x00" + block
        block = build_table_bytes(
            [TableEntryRaw(TableEntryType.BLOCK, 8)], heap, depth=0
        )
        levels += 1
    vectors.append(
        negative(
            "deep_nested_table",
            f"{levels} TABLEs embedded one inside another, every level with "
            f"depth=0 (nesting-depth limit ignored). A depth-checking reader "
            f"rejects at the first embedded block; a naive recursive parser "
            f"overflows its stack.",
            SIMPLE_SCHEMA,
            block,
            "Embedded TABLE depth is not less than enclosing TABLE depth",
        )
    )

    # 1b. table_overlap_dag_bomb: a TABLE nest that *upholds* the depth limit
    # (8 levels, depth 7..0) but, within each level, *ignores the non-overlap
    # rule*: all `fanout` BLOCK entries point at the SAME (valid, in-bounds)
    # heap offset -- the single embedded child. Every offset is individually
    # legal (this is distinct from the offset-0 / cycle case), but the heap
    # layout requires entries to be laid out sequentially with no overlap.
    #
    # There are `fanout ** 8` distinct root->leaf paths, so a validator that
    # recurses into every BLOCK entry without enforcing the non-overlap rule
    # performs `fanout ** 8` recursive validations. A correct reader enforces
    # sequential layout and rejects at the second (overlapping) entry, having
    # recursed only down the single first-entry spine. `fanout` is the largest
    # that fits all 8 levels in one <=8 KiB block.
    fanout = 1
    while True:
        block_off = align_up(4 + 2 * (fanout + 1), 4)
        if 8 * block_off + 4 > SIZE_MAX:  # 8 levels + 4-byte DATA leaf
            break
        fanout += 1
    leaf = BlockType.DATA.encode(4) + Tagged16(0, 1).encode()  # empty u8[] leaf
    child = leaf
    for d in range(8):  # depths 0..7, strictly increasing (limit upheld)
        block_off = align_up(4 + 2 * fanout, 4)
        pad = block_off - (4 + 2 * fanout)
        entries = [
            TableEntryRaw(TableEntryType.BLOCK, block_off) for _ in range(fanout)
        ]
        child = build_table_bytes(entries, b"\x00" * pad + child, depth=d)
    vectors.append(
        negative(
            "table_overlap_dag_bomb",
            f"8-level TABLE nest (depth 7..0, depth limit upheld) where each "
            f"level's {fanout} BLOCK entries all point at the same embedded "
            f"child -- {fanout}**8 = {fanout**8} root->leaf paths. The non-"
            f"overlap heap-layout rule is violated (offsets are valid but not "
            f"sequential). A reader that does not enforce sequential layout "
            f"re-validates exponentially; a correct reader rejects at the "
            f"second overlapping entry.",
            SIMPLE_SCHEMA,
            child,
            "Heap layout violation: overlapping BLOCK entries (non-sequential)",
        )
    )

    # 2. self_embedding_block: a BLOCK entry with offset 0. Offset 0 points at
    # the block's own header, so a parser that follows it re-decodes the same
    # bytes forever. Zero offsets are reserved and MUST be rejected.
    child = BlockType.TABLE.encode(4) + Tagged16(0, 0).encode()
    heap = b"\x00\x00" + child
    block = build_table_bytes([TableEntryRaw(TableEntryType.BLOCK, 0)], heap)
    vectors.append(
        negative(
            "self_embedding_block",
            "TABLE with a BLOCK entry at offset 0 (points at its own header -- "
            "a naive parser recurses into itself indefinitely)",
            SIMPLE_SCHEMA,
            block,
            "Zero/invalid offset: BLOCK entry points at the block header",
        )
    )

    # 3. data_elem_size_zero: a DATA sub-block with elem_size == 0. The stride
    # is `align_up(elem_size, align)` == 0, so computing the element count
    # (`(size - 4) / stride`) divides by zero. `elem_size != 0` MUST be checked
    # first.
    data_sub = BlockType.DATA.encode(8) + Tagged16(0, 0).encode() + b"\x00\x00\x00\x00"
    vectors.append(
        embed_in_table(
            data_sub,
            U8_ARRAY_SCHEMA,
            "data_elem_size_zero",
            "DATA block with elem_size=0: stride is 0, so a naive reader divides "
            "by zero when computing the element count",
            "DATA elem_size must not be zero",
        )
    )

    # ---- Off-by-one bounds vectors --------------------------------------
    # Each of these is exactly one byte away from a valid block, to catch
    # parsers that confuse `<` with `<=` (or `==` with `<=`) in a bounds check.

    # 4. table_last_entry_overrun_by_one: the final heap entry (a DIRECT8)
    # claims 8 bytes but the block ends one byte short, so the entry runs
    # exactly 1 byte past the block end. Catches `offset + size <= block_size`
    # implemented as `<`.
    heap = b"\x00\x00" + b"\x00" * 7  # 2 pad + only 7 of the 8 DIRECT8 bytes
    block = build_table_bytes([TableEntryRaw(TableEntryType.DIRECT8, 8)], heap)
    vectors.append(
        negative(
            "table_last_entry_overrun_by_one",
            "DIRECT8 entry at offset 8 needs bytes 8..16 but the block is 15 "
            "bytes, so the last item overruns the block end by exactly 1 byte",
            U64_SCHEMA,
            block,
            "Heap entry read runs 1 byte past the block end",
        )
    )

    # 5. table_trailing_byte: the final heap entry (a DIRECT4) ends one byte
    # before the declared block end, leaving exactly 1 byte of trailing
    # padding. The block must end exactly at the last heap item. Catches the
    # final `cursor == size` check implemented as `cursor <= size`.
    heap = b"\x00\x00" + b"\x01\x02\x03\x04" + b"\x00"  # 2 pad + 4 value + 1 extra
    block = build_table_bytes([TableEntryRaw(TableEntryType.DIRECT4, 8)], heap)
    vectors.append(
        negative(
            "table_trailing_byte",
            "DIRECT4 entry ends at offset 12 but the block is 13 bytes, leaving "
            "exactly 1 trailing byte after the last heap item",
            SIMPLE_SCHEMA,
            block,
            "Block has exactly 1 byte of trailing padding after the last entry",
        )
    )

    # 6. table_count_overflow_by_one: entry_count declares 2 entries (vtable
    # needs bytes 4..8) but the block is only 7 bytes, so the vtable runs
    # exactly 1 byte past the block end. Catches readers that trust
    # entry_count without checking `heap_start <= block_size`.
    block = (
        BlockType.TABLE.encode(7)
        + Tagged16(0, 2).encode()  # depth 0, count 2 -> heap_start 8 > size 7
        + b"\x00\x00\x00"  # only 3 of the 4 vtable bytes are present
    )
    vectors.append(
        negative(
            "table_count_overflow_by_one",
            "entry_count=2 puts heap_start at 8 but the block is 7 bytes, so the "
            "vtable runs exactly 1 byte past the block end",
            SIMPLE_SCHEMA,
            block,
            "entry_count overflows the block by 1 byte (heap_start > size)",
        )
    )

    # 7. slots_sentinel_over_by_one: SLOTS sentinel offset is block_size + 1.
    # A reader that trusts the sentinel reads the last element 1 byte past the
    # block. The sentinel MUST equal the block size exactly.
    slots_over = (
        BlockType.SLOTS.encode(10)
        + (6).to_bytes(2, "little")  # offset[0] = heap_start
        + (11).to_bytes(2, "little")  # sentinel = size + 1
        + b"abcd"
    )
    vectors.append(
        embed_in_table(
            slots_over,
            BYTES_ARRAY_SCHEMA,
            "slots_sentinel_over_by_one",
            "SLOTS sentinel offset (11) is exactly 1 greater than the block "
            "size (10); the last element would be read 1 byte out of bounds",
            "SLOTS sentinel offset does not match block size (off by +1)",
        )
    )

    # 8. slots_sentinel_under_by_one: SLOTS sentinel offset is block_size - 1.
    # The last byte of the heap is unaccounted for; the sentinel MUST equal the
    # block size exactly.
    slots_under = (
        BlockType.SLOTS.encode(10)
        + (6).to_bytes(2, "little")  # offset[0] = heap_start
        + (9).to_bytes(2, "little")  # sentinel = size - 1
        + b"abcd"
    )
    vectors.append(
        embed_in_table(
            slots_under,
            BYTES_ARRAY_SCHEMA,
            "slots_sentinel_under_by_one",
            "SLOTS sentinel offset (9) is exactly 1 less than the block size "
            "(10); one heap byte is left unaccounted for",
            "SLOTS sentinel offset does not match block size (off by -1)",
        )
    )

    # 9. data_length_off_by_one: DATA payload length is one byte past a whole
    # number of strides (elem_size=4, align=4, stride=4, payload=5 bytes).
    # `(size - 4) % stride` must be zero.
    data_odd = BlockType.DATA.encode(9) + Tagged16(2, 4).encode() + b"\x00" * 5
    vectors.append(
        embed_in_table(
            data_odd,
            U8_ARRAY_SCHEMA,
            "data_length_off_by_one",
            "DATA payload is 5 bytes with stride 4: exactly 1 byte past a whole "
            "number of elements",
            "DATA payload length is not a multiple of stride (off by 1)",
        )
    )

    # 10. links_size_off_by_one: LINKS payload length is one byte past a whole
    # number of links (2 links * 36 + 1 trailing byte). `(size - 4) % 36` must
    # be zero.
    link1 = b"\x00" * 32 + (1).to_bytes(4, "little")
    link2 = b"\x01" * 32 + (2).to_bytes(4, "little")
    links_odd = (
        BlockType.LINKS.encode(77)
        + Tagged16(0, 0).encode()  # depth_field
        + link1
        + link2
        + b"\x00"  # 1 byte past two whole links
    )
    vectors.append(
        embed_in_table(
            links_odd,
            U8_ARRAY_SCHEMA,
            "links_size_off_by_one",
            "LINKS payload is 73 bytes (two 36-byte links + 1): exactly 1 byte "
            "past a whole number of links",
            "LINKS payload length is not a multiple of link size (off by 1)",
        )
    )

    # 11. direct4_overflows_size_max: a maximum-size (SIZE_MAX = 8191) TABLE
    # whose last entry is a correctly-aligned DIRECT4 at offset 8188. The read
    # spans 8188..8192 -- exactly 1 byte past the block end. A naive reader that
    # backed the 8191-byte block with an 8192-byte (power-of-two) allocation
    # would read the stray byte without faulting; the bound is `offset + size <=
    # block_size`, not `<= allocation_size`. A large DATA sub-block fills the
    # heap so the DIRECT4 sits exactly at 8188.
    fill = (
        BlockType.DATA.encode(8180) + Tagged16(0, 1).encode() + b"\x00" * 8176
    )  # valid 8180-byte DATA sub-block: heap 8..8188
    heap = fill + b"\x00\x00\x00"  # 3 of the DIRECT4's 4 bytes are present
    block = build_table_bytes(
        [
            TableEntryRaw(TableEntryType.BLOCK, 8),
            TableEntryRaw(TableEntryType.DIRECT4, 8188),
        ],
        heap,
    )
    assert len(block) == SIZE_MAX  # the block is exactly the maximum size
    vectors.append(
        negative(
            "direct4_overflows_size_max",
            "DIRECT4 entry at offset 8188 in a maximum-size (8191-byte) TABLE: "
            "the 4-byte read ends at 8192, exactly 1 byte past SIZE_MAX",
            SIMPLE_SCHEMA,
            block,
            "DIRECT4 read ends 1 byte past the block end (SIZE_MAX overflow)",
        )
    )

    return vectors


# ============================================================
# Link-DAG bombs (link-dag-bomb.json): valid per block, exponential as a graph
# ============================================================
#
# Unlike the in-band negatives above, every individual block here is well-formed
# (it decodes and validates standalone) and every digest matches. The trap is
# the SHAPE of the link graph: each block links to a single shared child with
# high fan-out, so the store holds a handful of blocks but there are
# `fanout ** levels` distinct root->leaf paths. A reader that validates or
# traverses the reachable structure MUST memoize by digest (visiting each unique
# block once); otherwise it does exponential redundant work. The LINKS variant
# additionally ignores the link-tree depth limit (every level carries the same
# depth, never decreasing), so a naive recursive traverser also descends far
# past the 5-level maximum.
#
# These cannot be negative vectors: a single-block validator (correctly) accepts
# every block and does not follow links. The accompanying test
# (TestLinkDagBombs) asserts the root validates and that a digest-memoizing
# whole-graph walk touches each block exactly once.


LINK_SIZE = 36


def _table_link_dag_blocks(fanout: int, levels: int) -> list[bytes]:
    """`levels` TABLEs, each holding `fanout` LINK entries that all point to the
    single block one level down. Content addressing collapses the fan-out to
    `levels + 1` distinct blocks, yet there are `fanout ** levels` root->leaf
    paths. TABLE LINK entries impose no depth coupling, so this chain is fully
    valid -- the only trap is the fan-out."""
    # Leaf: a minimal valid, non-empty TABLE (one INLINE entry).
    leaf = (
        BlockType.TABLE.encode(6)
        + Tagged16(0, 1).encode()
        + TableEntryRaw(TableEntryType.INLINE, 1).encode()
    )
    blocks = [leaf]
    child_digest = hashlib.sha256(leaf).digest()

    heap_start = 4 + 2 * fanout
    first = align_up(heap_start, 4)
    pad = first - heap_start
    for _ in range(levels):
        link = child_digest + (1).to_bytes(4, "little")  # limit = 1
        entries = [
            TableEntryRaw(TableEntryType.LINK, first + LINK_SIZE * i)
            for i in range(fanout)
        ]
        heap = b"\x00" * pad + link * fanout
        blk = build_table_bytes(entries, heap, depth=0)
        blocks.append(blk)
        child_digest = hashlib.sha256(blk).digest()
    return blocks


def _links_dag_blocks(fanout: int, levels: int, depth: int = 4) -> list[bytes]:
    """`levels` LINKS blocks, each with `fanout` links pointing to the single
    block one level down (same digest, strictly-increasing limits 1..fanout).
    Every LINKS block carries the same `depth` (default 4, the maximum), so the
    per-edge depth-decrease rule is violated for all `levels` descents: a naive
    traverser recurses `levels` deep, far past the 5-level (depth 4) bound."""
    leaf = BlockType.DATA.encode(4) + Tagged16(0, 1).encode()  # empty u8[] leaf
    blocks = [leaf]
    child_digest = hashlib.sha256(leaf).digest()
    # depth_field is a t16: depth in the parameters (3 bits), reserved = 0
    depth_field = Tagged16(depth, 0).encode()
    for _ in range(levels):
        size = 4 + LINK_SIZE * fanout
        body = b"".join(
            child_digest + (i + 1).to_bytes(4, "little") for i in range(fanout)
        )
        blk = BlockType.LINKS.encode(size) + depth_field + body
        blocks.append(blk)
        child_digest = hashlib.sha256(blk).digest()
    return blocks


def _dag_bomb_vector(
    name: str,
    description: str,
    blocks: list[bytes],
    fanout: int,
    levels: int,
    extra: dict[str, t.Any] | None = None,
) -> dict[str, t.Any]:
    root_bytes = blocks[-1]
    vector = {
        "name": name,
        "description": description,
        "schema": SIMPLE_SCHEMA,
        "root_digest": hashlib.sha256(root_bytes).hexdigest(),
        "store": {hashlib.sha256(b).hexdigest(): b.hex() for b in blocks},
        "fanout": fanout,
        "levels": levels,
        "unique_blocks": len(blocks),
        "naive_block_validations": str(fanout**levels),
    }
    if extra:
        vector.update(extra)
    return vector


def gen_link_dag_bombs() -> list[dict[str, t.Any]]:
    vectors: list[dict[str, t.Any]] = []

    fanout, levels = 24, 20
    table_blocks = _table_link_dag_blocks(fanout, levels)
    vectors.append(
        _dag_bomb_vector(
            "table_link_dag_bomb",
            f"A {levels}-level chain of TABLEs, each with {fanout} LINK entries "
            f"pointing at the same block one level down. The store holds only "
            f"{len(table_blocks)} distinct blocks, but a validator that does not "
            f"memoize by digest performs {fanout}**{levels} = {fanout**levels} "
            f"block validations. A memoizing reader does {len(table_blocks)}.",
            table_blocks,
            fanout,
            levels,
        )
    )

    links_blocks = _links_dag_blocks(fanout, levels, depth=4)
    vectors.append(
        _dag_bomb_vector(
            "links_dag_bomb",
            f"A {levels}-level chain of LINKS blocks, each with {fanout} links "
            f"pointing at the same block one level down ({fanout}**{levels} = "
            f"{fanout**levels} root->leaf paths over {len(links_blocks)} distinct "
            f"blocks). Every LINKS block carries depth=4 (the maximum), so the "
            f"depth-decrease rule is violated at every one of the {levels} "
            f"descents: a memoizing reader still visits {len(links_blocks)} "
            f"blocks, but a naive recursive traverser both re-validates "
            f"exponentially and descends {levels} levels past the depth-4 bound.",
            links_blocks,
            fanout,
            levels,
            extra={"link_depth": 4, "max_link_depth": 4},
        )
    )

    return vectors


# ============================================================
# Main
# ============================================================


def main() -> None:
    pos = gen_positive()
    neg = gen_negative() + gen_adversarial_negative()
    bombs = gen_link_dag_bombs()

    (OUTPUT_DIR / "positive.json").write_text(
        json.dumps(pos, indent=2, ensure_ascii=False) + "\n"
    )
    (OUTPUT_DIR / "negative.json").write_text(
        json.dumps(neg, indent=2, ensure_ascii=False) + "\n"
    )
    (OUTPUT_DIR / "link-dag-bomb.json").write_text(
        json.dumps(bombs, indent=2, ensure_ascii=False) + "\n"
    )

    print(f"Generated {len(pos)} positive vectors -> vectors_json/positive.json")
    print(f"Generated {len(neg)} negative vectors -> vectors_json/negative.json")
    print(f"Generated {len(bombs)} link-DAG bombs -> vectors_json/link-dag-bomb.json")


if __name__ == "__main__":
    main()
