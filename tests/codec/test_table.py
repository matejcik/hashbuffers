"""Tests for Table / TableBlock and TABLE metadata.

The table is a vtable of typed slots (NULL, DATA, TABLE, LINKS) plus a packed
heap. Depth and, for nested tables, struct id are not on the wire. Stride of an
embedded DATA span is not on the wire either: decode leaves it at 1 until the
schema configures it.
"""

import pytest

from hashbuffers.codec import (
    DESCENT_DEPTH_MAX,
    NESTING_DEPTH_MAX,
    SIZE_MAX,
    STRUCT_ID_UNSPECIFIED,
    Block,
    Data,
    Entry,
    EntryType,
    Link,
    Links,
    Slot,
    Table,
)


def _data(payload: bytes, stride: int = 1) -> Data:
    return Data(stride=stride, data=memoryview(payload))


def _table(
    *arrays: Data | Table | Links | None,
    depth: int = 1,
    struct_id: int = STRUCT_ID_UNSPECIFIED,
) -> Table:
    return Table(depth=depth, slots=[Slot.new(a) for a in arrays], struct_id=struct_id)


def test_encode_decode_mixed_slots():
    """NULL and DATA slots roundtrip; the heap is packed with no padding."""
    table = _table(None, _data(b"Z"), _data(b"ABCD", stride=4))
    encoded_body = table.encode()
    # vtable 6 bytes, then 'Z', then 'ABCD' right after it
    assert len(encoded_body) == table.byte_size() == 11
    assert encoded_body[6:11] == b"ZABCD"
    # each entry stores the start of its element
    assert encoded_body[0:2] == Entry(EntryType.NULL, 6).encode()
    assert encoded_body[2:4] == Entry(EntryType.DATA, 6).encode()
    assert encoded_body[4:6] == Entry(EntryType.DATA, 7).encode()

    decoded = table.slots  # in-memory
    assert decoded[0].decode() is None
    assert bytes(decoded[1].decode().data) == b"Z"  # type: ignore[union-attr]
    assert bytes(decoded[2].decode().data) == b"ABCD"  # type: ignore[union-attr]

    block = Block.from_array(table)
    roundtrip = Block.decode(block.encode()).body
    assert isinstance(roundtrip, Table)
    assert [s.entry.type for s in roundtrip.slots] == [
        EntryType.NULL,
        EntryType.DATA,
        EntryType.DATA,
    ]
    assert roundtrip.slots[0].decode() is None
    first = roundtrip.slots[1].decode()
    second = roundtrip.slots[2].decode()
    assert isinstance(first, Data) and bytes(first.data) == b"Z"
    assert isinstance(second, Data) and bytes(second.data) == b"ABCD"


def test_embedded_data_stride_is_not_on_the_wire():
    """Headerless DATA does not store stride; decode treats it as bytes."""
    table = _table(_data(b"ABCDEFGH", stride=8))
    decoded = table.slots[0].decode()
    assert isinstance(decoded, Data)
    assert decoded.stride == 1
    assert decoded.element_count() == 8


def test_empty_table():
    table = Table.empty()
    assert table.byte_size() == 0
    assert table.encode() == b""
    block = Block.from_array(table)
    assert len(block.encode()) == 4
    decoded = Block.decode(block.encode()).body
    assert isinstance(decoded, Table)
    assert list(decoded) == []
    assert decoded.struct_id == STRUCT_ID_UNSPECIFIED


def test_struct_id_roundtrip_on_root_block_only():
    inner = Table.empty()
    inner.struct_id = 99
    outer = _table(inner, struct_id=0x1234)
    block = Block.from_array(outer)
    assert block.header.metadata == 0x1234

    decoded = Block.decode(block.encode()).body
    assert isinstance(decoded, Table)
    assert decoded.struct_id == 0x1234
    nested = decoded.slots[0].decode()
    assert isinstance(nested, Table)
    # struct_id lives only in the block header, never in an embedded TABLE.
    assert nested.struct_id == STRUCT_ID_UNSPECIFIED


def test_depth_is_not_on_the_wire():
    """Block decode always assigns NESTING_DEPTH_MAX, then depth-1 per slot."""
    table = _table(_data(b"ab"), depth=3)
    decoded = Block.decode(Block.from_array(table).encode()).body
    assert isinstance(decoded, Table)
    assert decoded.depth == NESTING_DEPTH_MAX
    assert decoded.slots[0].depth == NESTING_DEPTH_MAX - 1


def test_nested_table_roundtrip():
    inner = _table(_data(b"xyz"), depth=0)
    # child depth 0 requires parent depth > 0
    outer = _table(inner, None, depth=1)
    outer.validate()

    decoded_outer = Block.decode(Block.from_array(outer).encode()).body
    assert isinstance(decoded_outer, Table)
    nested = decoded_outer.slots[0].decode()
    assert isinstance(nested, Table)
    assert len(nested) == 1
    payload = nested.slots[0].decode()
    assert isinstance(payload, Data)
    assert bytes(payload.data) == b"xyz"
    assert decoded_outer.slots[1].decode() is None


def test_embedded_links_roundtrip_and_drop_descent_depth():
    digest = b"\xab" * 32
    links = Links(descent_depth=3, links=[Link(digest, 7)])
    table = _table(links)
    # 2-byte vtable, then the 36-byte link
    assert table.byte_size() == 2 + Link.SIZE

    decoded = table.slots[0].decode()
    assert isinstance(decoded, Links)
    # An embedded LINKS array does not store depth: the budget starts at max.
    assert decoded.descent_depth == DESCENT_DEPTH_MAX
    assert len(decoded) == 1
    assert decoded[0].digest == digest
    assert decoded[0].limit == 7
    table.validate()


def test_table_block_exceeds_max_size():
    huge = _data(b"A" * SIZE_MAX)
    table = _table(huge)
    assert table.byte_size() == SIZE_MAX + 2
    with pytest.raises(ValueError, match="too large"):
        Block.from_array(table)


def test_decode_rejects_malformed_vtable_end():
    """The first entry's offset must land on the end of the vtable."""
    content = Entry(EntryType.NULL, 0).encode()
    header = Entry(EntryType.TABLE, len(content)).encode() + (0).to_bytes(2, "little")
    with pytest.raises(ValueError, match="out of bounds"):
        Block.decode(header + content)


def test_decode_rejects_offset_before_cursor():
    content = Entry(EntryType.NULL, 4).encode() + Entry(EntryType.NULL, 2).encode()
    header = Entry(EntryType.TABLE, len(content)).encode() + (0).to_bytes(2, "little")
    with pytest.raises(ValueError, match="invalid"):
        Block.decode(header + content)


def test_decode_rejects_offset_past_end():
    content = Entry(EntryType.NULL, 4).encode() + Entry(EntryType.DATA, 100).encode()
    header = Entry(EntryType.TABLE, len(content)).encode() + (0).to_bytes(2, "little")
    with pytest.raises(ValueError, match="invalid"):
        Block.decode(header + content)


def test_validate_rejects_depth_over_max():
    table = Table(depth=NESTING_DEPTH_MAX + 1, slots=[])
    with pytest.raises(ValueError, match="out of bounds"):
        table.validate()


def test_validate_rejects_negative_depth():
    table = Table(depth=-1, slots=[])
    with pytest.raises(ValueError, match="out of bounds"):
        table.validate()


def test_validate_rejects_nondescending_depth():
    child = Table.empty()
    child.depth = 2
    table = _table(child, depth=2)
    with pytest.raises(ValueError, match="Nondescending"):
        table.validate()


def test_validate_rejects_struct_id_out_of_range():
    table = Table(depth=0, slots=[], struct_id=0x1_0000)
    with pytest.raises(ValueError, match="Struct ID"):
        table.validate()
    table.struct_id = -1
    with pytest.raises(ValueError, match="Struct ID"):
        table.validate()


def test_validate_rejects_null_with_payload():
    slot = Slot(entry=Entry(EntryType.NULL, 0), body_bytes=memoryview(b"x"), depth=0)
    table = Table(depth=1, slots=[slot])
    with pytest.raises(ValueError, match="Non-empty data for NULL"):
        table.validate()


def test_validate_rejects_unsorted_embedded_links():
    links = Links(
        descent_depth=0,
        links=[Link(b"\x01" * 32, 5), Link(b"\x02" * 32, 5)],
    )
    table = _table(links)
    with pytest.raises(ValueError, match="not ascending"):
        table.validate()


@pytest.mark.parametrize(
    "entry_type",
    [
        EntryType.RESERVED_4,
        EntryType.RESERVED_5,
        EntryType.RESERVED_6,
        EntryType.RESERVED_7,
    ],
)
def test_decode_rejects_reserved_slot_type(entry_type):
    content = Entry(EntryType.NULL, 4).encode() + Entry(entry_type, 4).encode()
    header = Entry(EntryType.TABLE, len(content)).encode() + (0).to_bytes(2, "little")
    with pytest.raises(ValueError, match="Reserved slot"):
        Block.decode(header + content)


def test_sequence_protocol():
    table = _table(_data(b"a"), None, Table.empty())
    assert len(table) == 3
    assert table.element_count() == 3
    assert isinstance(table[0], Slot)
    assert table[1].is_null()
    assert [type(s) for s in table] == [Slot, Slot, Slot]
    assert [s.entry.type for s in table[0:2]] == [EntryType.DATA, EntryType.NULL]
    assert [s.entry.type for s in table[::2]] == [EntryType.DATA, EntryType.TABLE]
    with pytest.raises(IndexError):
        table[3]


def test_negative_index():
    table = _table(_data(b"a"), None)
    assert table[-1].is_null()


def test_slot_null_and_outlinkable():
    assert Slot.null().is_null()
    assert Slot.new(None).decode() is None
    small = Slot.new(_data(b"x"))
    assert not small.is_outlinkable()
    big = Slot.new(_data(b"A" * (Link.SIZE + 1)))
    assert big.is_outlinkable()


def test_get_in_range():
    table = _table(_data(b"a"))
    assert table.get(0) is table.slots[0]


def test_get_out_of_range_returns_null():
    """wire-format-schema.md § Structs: an index past element_count is NULL."""
    table = _table(_data(b"a"))
    assert table.get(1).is_null()
    assert table.get(-1).is_null()
    assert Table.empty().get(0).is_null()


def test_decode_rejects_one_byte_table():
    """A non-empty TABLE needs at least one full entry plus a heap."""
    header = Entry(EntryType.TABLE, 1).encode() + (0).to_bytes(2, "little")
    with pytest.raises(ValueError, match="out of bounds"):
        Block.decode(header + b"\x00")


def test_decode_rejects_odd_heap_start():
    content = Entry(EntryType.TABLE, 3).encode() + b"\x00"
    header = Entry(EntryType.TABLE, len(content)).encode() + (0).to_bytes(2, "little")
    with pytest.raises(ValueError, match="heap start is not even"):
        Block.decode(header + content)


# ---- Span / slot tests ----


def test_empty_span_entry() -> None:
    table = _table(_data(b""), _data(b"x"))
    decoded = Block.decode(Block.from_array(table).encode()).body
    assert isinstance(decoded, Table)
    first = decoded.slots[0].decode()
    second = decoded.slots[1].decode()
    assert isinstance(first, Data)
    assert isinstance(second, Data)
    assert bytes(first.data) == b""
    assert bytes(second.data) == b"x"


def test_span_mixed_with_link() -> None:
    """A LINKS entry can sit between DATA spans, at any offset."""
    digest = b"\xab" * 32
    links = Links(descent_depth=0, links=[Link(digest, 1)], leaf_type=None)
    table = _table(_data(b"a"), links, _data(b"xyz"))
    # vtable 6, 'a' at 6, link at 7, 'xyz' at 43
    assert table.byte_size() == 6 + 1 + Link.SIZE + 3

    decoded = Block.decode(Block.from_array(table).encode()).body
    assert isinstance(decoded, Table)
    assert [slot.entry.type for slot in decoded.slots] == [
        EntryType.DATA,
        EntryType.LINKS,
        EntryType.DATA,
    ]
    first = decoded.slots[0].decode()
    second = decoded.slots[1].decode()
    third = decoded.slots[2].decode()
    assert isinstance(first, Data)
    assert isinstance(second, Links)
    assert isinstance(third, Data)
    assert bytes(first.data) == b"a"
    assert second.links[0].digest == digest
    assert bytes(third.data) == b"xyz"


# ---- TABLE metadata ----


class TestTableMetadata:
    def test_struct_id_default_is_unspecified(self):
        assert Table.empty().struct_id == STRUCT_ID_UNSPECIFIED

    def test_struct_id_roundtrip(self):
        table = Table(depth=0, slots=[], struct_id=0x1234)
        decoded = Block.decode(Block.from_array(table).encode()).body
        assert isinstance(decoded, Table)
        assert decoded.struct_id == 0x1234

    def test_struct_id_unspecified_roundtrip(self):
        table = Table.empty()
        decoded = Block.decode(Block.from_array(table).encode()).body
        assert isinstance(decoded, Table)
        assert decoded.struct_id == STRUCT_ID_UNSPECIFIED

    @pytest.mark.parametrize("struct_id", [0xFF00, 0xFF01, 0xFFFE])
    def test_reserved_struct_id_rejected(self, struct_id):
        table = Table(depth=0, slots=[], struct_id=struct_id)
        with pytest.raises(ValueError, match="reserved range"):
            table.validate()

    def test_unspecified_struct_id_allowed(self):
        Table(depth=0, slots=[], struct_id=STRUCT_ID_UNSPECIFIED).validate()

    def test_max_user_struct_id_allowed(self):
        Table(depth=0, slots=[], struct_id=0xFEFF).validate()
