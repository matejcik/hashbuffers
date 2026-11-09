"""Unit tests for linktree_reduce — empty, single, multi, and depth.

`linktree_reduce` takes headerless `Array`s (leaf blocks' bodies) and returns a
`BlockTree` whose root is either the single input or a `LINKS` array.
"""

import pytest

from hashbuffers import codec as ec
from hashbuffers.arrays import limits_to_cumulative, linktree_reduce


def make_leaf(data: bytes = b"x") -> ec.Data:
    return ec.Data(data=memoryview(data), align=1, stride=1)


class TestLinktreeReduce:
    def test_empty_raises(self):
        with pytest.raises(ValueError, match="empty"):
            linktree_reduce([])

    def test_single_passthrough(self):
        leaf = make_leaf()
        result = linktree_reduce([leaf])
        assert result.root is leaf

    def test_two_elements(self):
        leaves = [make_leaf(b"a"), make_leaf(b"b")]
        result = linktree_reduce(leaves)
        assert isinstance(result.root, ec.Links)
        assert result.root.descent_depth == 0
        assert result.root.leaf_type == ec.EntryType.DATA1

    def test_many_elements(self):
        leaves = [make_leaf() for _ in range(50)]
        result = linktree_reduce(leaves)
        assert isinstance(result.root, ec.Links)
        assert result.root.element_count() == 50
        assert result.root.descent_depth == 0

    def test_tail_optimization(self):
        """More links than fit in one block splits into a second tree level."""
        max_links_per_block = ec.SIZE_MAX // ec.Link.SIZE
        leaves = [make_leaf() for _ in range(max_links_per_block + 1)]
        result = linktree_reduce(leaves)
        assert isinstance(result.root, ec.Links)
        assert result.root.element_count() == max_links_per_block + 1
        # Root has descent_depth 1: its children are the depth-0 LINKS nodes.
        assert result.root.descent_depth == 1

    def test_depth_limit_raises(self):
        with pytest.raises(ValueError, match="exceeds maximum"):
            linktree_reduce([make_leaf()], depth=ec.DESCENT_DEPTH_MAX)

    def test_leaves_are_reachable_from_the_root(self):
        leaves = [make_leaf(bytes([i])) for i in range(10)]
        result = linktree_reduce(leaves)
        assert isinstance(result.root, ec.Links)
        fetched = [
            result.outlinks.fetch(link.digest).body for link in result.root.links
        ]
        assert [bytes(leaf.data) for leaf in fetched] == [bytes([i]) for i in range(10)]


class TestLimitsToCumulative:
    def _link(self, digest_byte: int, limit: int) -> ec.Link:
        return ec.Link(bytes([digest_byte]) * 32, limit)

    def test_single_link(self):
        links = [self._link(0, 5)]
        result = limits_to_cumulative(links)
        assert result[0].limit == 5
        assert result[0].digest == links[0].digest

    def test_multiple_links(self):
        links = [self._link(0, 3), self._link(1, 5), self._link(2, 2)]
        result = limits_to_cumulative(links)
        assert [link.limit for link in result] == [3, 8, 10]
