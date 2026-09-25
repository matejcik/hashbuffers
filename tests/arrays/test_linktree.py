"""Unit tests for LinkTree — __len__, find_leaf, collect_leaves.

LinkTree is tested in isolation using manually constructed block trees.
"""

import typing as t

import pytest

from hashbuffers import codec as ec
from hashbuffers.arrays import LinkTree, limits_to_cumulative


def test_limits_to_cumulative_from_generator():
    """Each cumulative limit stays paired with that link's digest.

    Passing a generator used to let accumulate and zip each consume a link,
    so limits and digests were taken from different entries.
    """
    raw = (ec.Link(bytes([i]) * 32, 10) for i in range(3))
    result = limits_to_cumulative(raw)
    assert [link.digest[0] for link in result] == [0, 1, 2]
    assert [link.limit for link in result] == [10, 20, 30]


def data_leaf(data: bytes) -> ec.Data:
    return ec.Data(data=memoryview(data), align=1, stride=1)


def assert_leaf_data(array: ec.Array, expected: bytes) -> None:
    assert isinstance(array, ec.Data)
    assert bytes(array.data) == expected


def build_links_block(
    leaves: t.Iterable[ec.Array],
    claims: t.Iterable[int] | None = None,
    depth: int = 0,
    leaf_type: ec.EntryType = ec.EntryType.DATA1,
) -> ec.BlockTree:
    """Build a LINKS array from children, in order, with cumulative element limits."""
    leaves = list(leaves)
    outlinks = [ec.OutlinkedBlock.outlink(leaf) for leaf in leaves]
    links_raw = [outlink.link for outlink in outlinks]
    if claims is not None:
        links_raw = [
            ec.Link(link.digest, claim) for link, claim in zip(links_raw, claims)
        ]
    links = limits_to_cumulative(links_raw)
    return ec.BlockTree(
        ec.Links(descent_depth=depth, leaf_type=leaf_type, links=links),
        ec.BlockStore(outlinks),
    )


def build_two_level_tree(leaf_groups: list[list[ec.Data]]) -> ec.BlockTree:
    """Build a 2-level tree: root LinksBlock -> inner LinksBlocks -> leaf DataBlocks."""
    inner_outlinks = [build_links_block(group, depth=0) for group in leaf_groups]
    outer_result = build_links_block((i.root for i in inner_outlinks), depth=1)
    for outlink in inner_outlinks:
        outer_result.outlinks.update(outlink.outlinks)
    return outer_result


def null_fetch(digest: bytes) -> ec.Block:
    raise AssertionError("Should not have been fetched")


def link_tree_from_leaf(leaf: ec.Array) -> LinkTree:
    return LinkTree(leaf, null_fetch, leaf.entry_type())


def link_tree_from_tree(tree: ec.BlockTree) -> LinkTree:
    return LinkTree(tree.root, tree.outlinks.fetch, ec.EntryType.DATA1)


class TestLinkTreeLen:
    def test_leaf_root(self) -> None:
        leaf = data_leaf(b"hello")
        tree = link_tree_from_leaf(leaf)
        assert len(tree) == 5

    def test_links_root(self) -> None:
        leaf1 = data_leaf(b"abc")
        leaf2 = data_leaf(b"de")
        root = build_links_block([leaf1, leaf2])
        tree = link_tree_from_tree(root)
        assert len(tree) == 5


class TestLinkTreeFindLeaf:
    def test_single_link_root_to_one_element_leaf(self) -> None:
        """A one-link LINKS array is a tree root, including a one-element leaf."""
        leaf = data_leaf(b"Z")
        root = build_links_block([leaf])
        tree = link_tree_from_tree(root)
        assert len(tree) == 1
        idx, block = tree.find_leaf(0)
        assert idx == 0
        assert_leaf_data(block, b"Z")
        collected = list(tree.collect_leaves())
        assert len(collected) == 1
        assert collected[0][0] == 0
        assert_leaf_data(collected[0][1], b"Z")

    def test_short_circuit_non_links(self) -> None:
        leaf = data_leaf(b"hello")
        tree = link_tree_from_leaf(leaf)
        idx, block = tree.find_leaf(2)
        assert idx == 2
        assert block is leaf

    def test_single_level_descent(self) -> None:
        leaf1 = data_leaf(b"abc")
        leaf2 = data_leaf(b"de")
        root = build_links_block([leaf1, leaf2])
        tree = link_tree_from_tree(root)

        # Index 0 should land in leaf1
        idx, block = tree.find_leaf(0)
        assert idx == 0
        assert_leaf_data(block, b"abc")

        # Index 2 should also land in leaf1 (last element)
        idx, block = tree.find_leaf(2)
        assert idx == 2
        assert_leaf_data(block, b"abc")

    def test_single_level_boundary(self) -> None:
        """Index exactly at a cumulative limit boundary should go to the next child."""
        leaf1 = data_leaf(b"abc")  # elements [0, 3)
        leaf2 = data_leaf(b"de")  # elements [3, 5)
        root = build_links_block([leaf1, leaf2])
        tree = link_tree_from_tree(root)

        # Index 3 should land in leaf2 (relative index 0 within leaf2)
        idx, block = tree.find_leaf(3)
        assert idx == 0
        assert_leaf_data(block, b"de")

    def test_two_level_descent(self) -> None:
        leaves1 = [data_leaf(b"ab"), data_leaf(b"cd")]
        leaves2 = [data_leaf(b"efg"), data_leaf(b"hi")]
        root = build_two_level_tree([leaves1, leaves2])
        tree = link_tree_from_tree(root)

        # Total: 2+2+3+2 = 9 bytes
        assert len(tree) == 9

        # Index 0 → first leaf of first group
        idx, block = tree.find_leaf(0)
        assert idx == 0
        assert_leaf_data(block, b"ab")

        # Index 3 → second leaf of first group (relative index 1)
        idx, block = tree.find_leaf(3)
        assert idx == 1
        assert_leaf_data(block, b"cd")

    def test_two_level_boundary(self) -> None:
        """Index at the boundary between two inner groups."""
        leaves1 = [data_leaf(b"ab"), data_leaf(b"cd")]  # 4 elements total
        leaves2 = [data_leaf(b"efg"), data_leaf(b"hi")]  # 5 elements
        root = build_two_level_tree([leaves1, leaves2])
        tree = link_tree_from_tree(root)

        # Index 4 → first element of second group
        idx, block = tree.find_leaf(4)
        assert idx == 0
        assert_leaf_data(block, b"efg")

    def test_inner_size_mismatch_raises(self) -> None:
        """A child LINKS block whose real element count differs from the parent link."""
        leaf1 = data_leaf(b"abc")
        leaf2 = data_leaf(b"de")
        inner = build_links_block([leaf1, leaf2], depth=0)
        dummy = data_leaf(b"x")
        root = build_links_block([inner.root, dummy], claims=(999, 1), depth=1)
        root.outlinks.update(inner.outlinks)
        tree = link_tree_from_tree(root)
        with pytest.raises(ValueError, match="Expected 999 elements, got 5"):
            tree.find_leaf(0)

    def test_leaf_size_mismatch_raises(self) -> None:
        """When the leaf's actual length doesn't match what the parent link promised."""
        leaf1 = data_leaf(b"abc")  # actual length = 3
        leaf2 = data_leaf(b"de")
        root = build_links_block([leaf1, leaf2], claims=(10, 2), depth=0)
        tree = link_tree_from_tree(root)
        with pytest.raises(ValueError, match="Expected 10 elements, got 3"):
            tree.find_leaf(0)


class TestLinkTreeCollectLeaves:
    def test_non_links_root(self) -> None:
        leaf = data_leaf(b"hello")
        tree = link_tree_from_leaf(leaf)
        assert list(tree.collect_leaves()) == [(0, leaf)]

    def test_empty_range(self) -> None:
        leaf = data_leaf(b"hello")
        tree = link_tree_from_leaf(leaf)
        assert list(tree.collect_leaves(slice(3, 3))) == []

    def test_step_not_supported(self) -> None:
        leaf = data_leaf(b"hello")
        tree = link_tree_from_leaf(leaf)
        with pytest.raises(NotImplementedError, match="Step"):
            list(tree.collect_leaves(slice(0, 5, 2)))

    def test_all_leaves_from_links(self) -> None:
        leaf1 = data_leaf(b"abc")
        leaf2 = data_leaf(b"de")
        root = build_links_block([leaf1, leaf2])
        tree = link_tree_from_tree(root)
        collected = list(tree.collect_leaves())
        assert [start for start, _ in collected] == [0, 3]
        assert_leaf_data(collected[0][1], b"abc")
        assert_leaf_data(collected[1][1], b"de")

    def test_partial_overlap(self) -> None:
        """Only collect leaves overlapping the requested range."""
        leaf1 = data_leaf(b"abc")  # elements 0-2
        leaf2 = data_leaf(b"de")  # elements 3-4
        leaf3 = data_leaf(b"fgh")  # elements 5-7
        root = build_links_block([leaf1, leaf2, leaf3])
        tree = link_tree_from_tree(root)
        collected = list(tree.collect_leaves(slice(3, 5)))
        assert len(collected) == 1
        start, leaf = collected[0]
        assert start == 3
        assert_leaf_data(leaf, b"de")

    def test_multi_level_dfs(self) -> None:
        leaves1 = [data_leaf(b"ab"), data_leaf(b"cd")]
        leaves2 = [data_leaf(b"efg"), data_leaf(b"hi")]
        root = build_two_level_tree([leaves1, leaves2])
        tree = link_tree_from_tree(root)
        collected = list(tree.collect_leaves())
        assert [start for start, _ in collected] == [0, 2, 4, 7]
        assert_leaf_data(collected[0][1], b"ab")
        assert_leaf_data(collected[2][1], b"efg")

    def test_inner_size_mismatch_raises(self) -> None:
        leaf1 = data_leaf(b"abc")
        leaf2 = data_leaf(b"de")
        inner = build_links_block([leaf1, leaf2], depth=0)
        dummy = data_leaf(b"x")
        root = build_links_block([inner.root, dummy], claims=(999, 1), depth=1)
        root.outlinks.update(inner.outlinks)
        tree = link_tree_from_tree(root)
        with pytest.raises(ValueError, match="Expected 999 elements, got 5"):
            list(tree.collect_leaves())

    def test_leaf_size_mismatch_in_dfs_raises(self) -> None:
        """Leaf size mismatch caught during DFS collection."""
        leaf1 = data_leaf(b"abc")  # actual = 3
        leaf2 = data_leaf(b"de")
        root = build_links_block([leaf1, leaf2], claims=(10, 2), depth=0)
        tree = link_tree_from_tree(root)
        with pytest.raises(ValueError, match="Expected 10 elements, got 3"):
            list(tree.collect_leaves())


class TestDepthValidation:
    """Depth countdown is verified during traversal."""

    def test_find_leaf_rejects_depth_not_decreasing(self) -> None:
        """Child LINKS depth must be strictly less than parent's."""
        leaf1 = data_leaf(b"ab")
        leaf2 = data_leaf(b"cd")
        inner = build_links_block([leaf1, leaf2], depth=1)
        dummy = data_leaf(b"x")
        root = build_links_block([inner.root, dummy], claims=(4, 1), depth=1)
        root.outlinks.update(inner.outlinks)
        tree = link_tree_from_tree(root)
        with pytest.raises(ValueError, match="not less than"):
            tree.find_leaf(0)

    def test_collect_leaves_rejects_depth_not_decreasing(self) -> None:
        leaf1 = data_leaf(b"ab")
        leaf2 = data_leaf(b"cd")
        inner = build_links_block([leaf1, leaf2], depth=1)
        dummy = data_leaf(b"x")
        root = build_links_block([inner.root, dummy], claims=(4, 1), depth=1)
        root.outlinks.update(inner.outlinks)
        tree = link_tree_from_tree(root)
        with pytest.raises(ValueError, match="not less than"):
            list(tree.collect_leaves())

    def test_valid_depth_countdown(self) -> None:
        """Properly decreasing depth traverses without error."""
        leaves1 = [data_leaf(b"ab"), data_leaf(b"cd")]
        leaves2 = [data_leaf(b"efg"), data_leaf(b"hi")]
        root = build_two_level_tree([leaves1, leaves2])
        assert isinstance(root.root, ec.Links)
        assert root.root.descent_depth == 1
        tree = link_tree_from_tree(root)
        idx, block = tree.find_leaf(0)
        assert idx == 0
        assert_leaf_data(block, b"ab")
