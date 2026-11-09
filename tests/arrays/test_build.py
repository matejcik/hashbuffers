"""Unit tests for the encode-side array builders in arrays.py."""

import pytest

from hashbuffers import codec as ec
from hashbuffers.arrays import (
    TreeArray,
    build_data_array,
    build_data_array_from_buffer,
    build_table_array,
)


def _int_array(tree: ec.BlockTree) -> TreeArray[int, memoryview]:
    return TreeArray(
        tree.root,
        tree.outlinks.fetch,
        ec.EntryType.DATA4,
        lambda b: int.from_bytes(b, "little"),
    )


def _bytes_array(
    tree: ec.BlockTree, leaf_type: ec.EntryType = ec.EntryType.DATA1
) -> TreeArray[bytes, memoryview]:
    return TreeArray(
        tree.root,
        tree.outlinks.fetch,
        leaf_type,
        bytes,
    )


def _table_array(
    tree: ec.BlockTree,
) -> TreeArray[ec.Array | None, ec.Slot]:
    return TreeArray(
        tree.root,
        tree.outlinks.fetch,
        ec.EntryType.TABLE,
        lambda slot: slot.decode(),
    )


class TestBuildDataArray:
    def test_empty(self) -> None:
        tree = build_data_array([], align=4)

        assert isinstance(tree.root, ec.Data)
        assert tree.root.align == 4
        assert tree.root.stride == 4
        assert tree.root.element_count() == 0
        assert not tree.outlinks.blocks

    def test_single_block(self) -> None:
        values = [i.to_bytes(4, "little") for i in range(10)]
        tree = build_data_array(values, align=4)

        assert isinstance(tree.root, ec.Data)
        assert tree.root.stride == 4
        assert _int_array(tree)[:] == list(range(10))

    def test_alignment_pads_each_element(self) -> None:
        tree = build_data_array([b"abc", b"def"], align=4)

        assert isinstance(tree.root, ec.Data)
        assert tree.root.stride == 4
        assert bytes(tree.root.data) == b"abc\x00def\x00"
        assert _bytes_array(tree, ec.EntryType.DATA4)[:] == [
            b"abc\x00",
            b"def\x00",
        ]

    def test_multiple_blocks(self) -> None:
        per_block = ec.SIZE_MAX // 4
        values = [i.to_bytes(4, "little") for i in range(per_block + 3)]
        tree = build_data_array(values, align=4)

        assert isinstance(tree.root, ec.Links)
        assert _int_array(tree)[:] == list(range(per_block + 3))

    def test_stride_too_large(self) -> None:
        with pytest.raises(ValueError, match="too large"):
            build_data_array([b"x" * (ec.SIZE_MAX + 1)], align=1)

    def test_element_count(self) -> None:
        tree = build_data_array([b"aa", b"bb", b"cc"], align=2)
        assert tree.root.element_count() == 3

    def test_fair_chunking(self) -> None:
        per_block = ec.SIZE_MAX // 4
        count = per_block * 2 + 1
        tree = build_data_array([b"\x00" * 4] * count, 4)
        root = tree.root
        assert isinstance(root, ec.Links)
        limits = [link.limit for link in root.links]
        assert len(limits) == 3
        assert limits[-1] == count
        # the first two chunks hold the same number of elements
        assert limits[1] - limits[0] == limits[0]

    def test_mixed_element_sizes(self) -> None:
        with pytest.raises(ValueError, match="same length"):
            build_data_array([b"a", b"bb"], align=2)


class TestBuildDataArrayFromBuffer:
    def test_empty(self) -> None:
        tree = build_data_array_from_buffer(b"", align=4, stride=4)

        assert isinstance(tree.root, ec.Data)
        assert tree.root.align == 4
        assert tree.root.stride == 4
        assert tree.root.element_count() == 0

    def test_single_block(self) -> None:
        buffer = b"".join(i.to_bytes(4, "little") for i in range(10))
        tree = build_data_array_from_buffer(buffer, align=4, stride=4)

        assert isinstance(tree.root, ec.Data)
        assert _int_array(tree)[:] == list(range(10))

    def test_multiple_blocks(self) -> None:
        per_block = ec.SIZE_MAX // 4
        count = per_block + 3
        buffer = b"".join(i.to_bytes(4, "little") for i in range(count))
        tree = build_data_array_from_buffer(buffer, align=4, stride=4)

        assert isinstance(tree.root, ec.Links)
        assert _int_array(tree)[:] == list(range(count))

    def test_bytestring_stride_one(self) -> None:
        tree = build_data_array_from_buffer(b"hello", align=1, stride=1)

        assert isinstance(tree.root, ec.Data)
        assert _bytes_array(tree)[:] == [b"h", b"e", b"l", b"l", b"o"]

    def test_stride_too_large(self) -> None:
        with pytest.raises(ValueError, match="too large"):
            build_data_array_from_buffer(
                b"x" * (ec.SIZE_MAX + 1),
                align=1,
                stride=ec.SIZE_MAX + 1,
            )


class TestBuildTableArray:
    def test_empty(self) -> None:
        tree = build_table_array([])

        assert isinstance(tree.root, ec.Table)
        assert tree.root.element_count() == 0
        assert not tree.outlinks.blocks

    def test_single_block(self) -> None:
        elements = [ec.Table.empty() for _ in range(3)]
        tree = build_table_array(elements)

        assert isinstance(tree.root, ec.Table)
        assert len(_table_array(tree)) == 3

    def test_multiple_blocks(self) -> None:
        elements = [
            ec.Data(align=4, stride=4, data=memoryview(b"\x00" * 2000))
            for _ in range(10)
        ]
        tree = build_table_array(elements)

        assert isinstance(tree.root, ec.Links)
        assert len(_table_array(tree)) == 10

    def test_data_elements_roundtrip(self) -> None:
        elements = [
            ec.Data(align=1, stride=1, data=memoryview(bytes([i]))) for i in range(10)
        ]
        tree = build_table_array(elements)
        decoded = _table_array(tree)

        assert [bytes(slot.data) for slot in decoded if isinstance(slot, ec.Data)] == [
            bytes([i]) for i in range(10)
        ]
