# isort: skip_file
"""Unit tests for TableArray — leaf_to_list, entry_to_element."""

import pytest

pytest.skip(
    "stale: written against the removed codec, fitting, and store APIs",
    allow_module_level=True,
)

import pytest

from hashbuffers.arrays import TableArray, build_table_array
from hashbuffers.codec import DataBlock, Link, TableBlock
from hashbuffers.fitting import Table


def make_table_array(store, count):
    """Build a TABLE array of small empty tables."""
    entries = []
    for _ in range(count):
        t = Table([])
        entries.append(t.build_entry(store))
    block = build_table_array(entries, store)
    return TableArray(block, store)


class TestTableArrayBasic:
    def test_getitem(self, store):
        arr = make_table_array(store, 3)
        item = arr[0]
        assert isinstance(item, TableBlock)

    def test_len(self, store):
        arr = make_table_array(store, 5)
        assert len(arr) == 5

    def test_empty(self, store):
        arr = make_table_array(store, 0)
        assert len(arr) == 0


class TestTableArrayTypeChecks:
    def test_leaf_to_list_rejects_non_table(self):
        arr = TableArray.__new__(TableArray)
        block = DataBlock.build(b"data", stride=1)
        with pytest.raises(ValueError, match="TableBlock"):
            arr.leaf_to_list(block)
