"""Unit tests for DataArray — leaf_length, leaf_to_list, __getitem__, __eq__."""

import typing as t

import pytest
import typing_extensions as tx

from hashbuffers import codec as ec
from hashbuffers.arrays import TreeArray, build_data_array


def make_data_array(values: t.Iterable[int]) -> TreeArray[int, memoryview]:
    byte_values = [v.to_bytes(4, "little") for v in values]
    tree = build_data_array(byte_values, 4)
    return TreeArray(
        tree.root,
        tree.outlinks.fetch,
        decode_element=lambda b: int.from_bytes(b, "little"),
        leaf_type=ec.EntryType.DATA4,
    )


class TestBuildDataArray:
    def test_roundtrip_across_blocks(self):
        """More elements than one DATA block holds still roundtrip in order.

        This is the path that builds a LINKS node. A one-block array never
        calls limits_to_cumulative.
        """
        per_block = ec.SIZE_MAX // 4
        values = list(range(per_block + 3))
        arr = make_data_array(values)
        assert isinstance(arr.tree.root, ec.Links)
        assert list(arr) == values
        assert arr[0] == values[0]
        assert arr[per_block] == values[per_block]
        assert arr[len(values) - 1] == values[-1]


class TestDataArrayLen:
    def test_len(self):
        arr = make_data_array([10, 20, 30])
        assert len(arr) == 3

    def test_len_empty(self):
        arr = make_data_array([])
        assert len(arr) == 0


class TestDataArrayGetitem:
    def test_int_index(self):
        arr = make_data_array([10, 20, 30])
        assert arr[0] == 10
        assert arr[2] == 30

    def test_full_slice(self):
        arr = make_data_array([10, 20, 30])
        assert arr[:] == [10, 20, 30]

    def test_partial_slice_single_leaf(self):
        """Partial slice on a single-leaf array should return the correct sub-range."""
        arr = make_data_array([10, 20, 30, 40, 50])
        result = arr[1:4]
        assert result == [20, 30, 40]

    def test_slice_step_raises(self):
        arr = make_data_array([10, 20, 30])
        with pytest.raises(NotImplementedError, match="Step"):
            arr[::2]


class TestDataArrayEq:
    def test_equal_to_list(self):
        arr = make_data_array([10, 20, 30])
        assert arr == [10, 20, 30]

    def test_not_equal_to_list(self):
        arr = make_data_array([10, 20, 30])
        assert not (arr == [10, 20, 99])

    def test_not_equal_to_non_sequence(self):
        arr = make_data_array([10, 20, 30])
        assert arr.__eq__(42) is NotImplemented


class TestDataArrayTypeChecks:
    def test_leaf_to_list_rejects_non_data(self):
        arr = make_data_array([0])
        table = ec.fit_struct([None, None, None]).root
        outlink = ec.OutlinkedBlock.outlink(table)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        store = ec.BlockStore([outlink])

        def no_decode(b: memoryview) -> int:
            assert False, "should not be called"

        arr = TreeArray(links, store.fetch, ec.EntryType.DATA1, no_decode)
        with pytest.raises(ValueError, match="DATA1 leaf"):
            arr[0]
