"""Tests for the LINKS array and the LINKS block.

Block-level rules live here: the "at least 2 links" restriction and the
header metadata layout. Element-level `Link` primitives are in `test_primitives.py`.
"""

import pytest

from hashbuffers import codec as ec


def two_links() -> list[ec.Link]:
    return [ec.Link(b"a" * 32, 10), ec.Link(b"b" * 32, 20)]


def make_links(
    descent_depth: int = 0, leaf_type: ec.EntryType | None = ec.EntryType.DATA1
) -> ec.Links:
    return ec.Links(descent_depth=descent_depth, leaf_type=leaf_type, links=two_links())


class TestLinksArray:
    def test_roundtrip(self):
        array = make_links()
        assert list(array) == two_links()

    def test_element_count_is_last_limit(self):
        array = ec.Links(
            descent_depth=0,
            leaf_type=ec.EntryType.DATA1,
            links=[ec.Link(b"a" * 32, 5), ec.Link(b"b" * 32, 9)],
        )
        assert array.element_count() == 9

    def test_block_header_field_requires_leaf_type(self):
        with pytest.raises(ValueError, match="leaf type"):
            make_links(leaf_type=None).block_header_field()

    def test_empty(self):
        assert ec.Links.empty().links == []


class TestLinksBlock:
    def test_roundtrip(self):
        block = ec.Block.from_array(make_links(descent_depth=2))
        decoded = ec.Block.decode(block.encode())
        assert isinstance(decoded.body, ec.Links)
        assert decoded.body.links == two_links()

    def test_single_link_rejected(self):
        block = ec.Block.from_array(
            ec.Links(
                descent_depth=0,
                leaf_type=ec.EntryType.DATA1,
                links=[ec.Link(b"a" * 32, 50)],
            )
        )
        with pytest.raises(ValueError, match="at least 2 links"):
            block.validate()

    def test_empty_rejected(self):
        block = ec.Block.from_array(
            ec.Links(descent_depth=0, leaf_type=ec.EntryType.DATA1, links=[])
        )
        with pytest.raises(ValueError, match="Empty LINKS array"):
            block.validate()

    def test_non_increasing_limits_rejected(self):
        block = ec.Block.from_array(
            ec.Links(
                descent_depth=0,
                leaf_type=ec.EntryType.DATA1,
                links=[ec.Link(b"a" * 32, 10), ec.Link(b"b" * 32, 5)],
            )
        )
        with pytest.raises(ValueError, match="not ascending"):
            block.validate()

    def test_decode_rejects_non_multiple_of_link_size(self):
        """A LINKS block whose payload is not a multiple of 36 bytes is invalid."""
        entry = ec.Entry(ec.EntryType.LINKS, 37).encode()
        metadata = (0).to_bytes(2, "little")
        payload = two_links()[0].encode() + b"\x00"
        with pytest.raises(ValueError, match="not a multiple of link size"):
            ec.Block.decode(entry + metadata + payload)

    def test_decode_rejects_trailing_data(self):
        encoded = ec.Block.from_array(make_links()).encode()
        with pytest.raises(IOError, match="Unparsed trailing data"):
            ec.Block.decode(encoded + b"x")

    def test_leaf_type_must_be_a_leaf_or_links(self):
        for bad in (
            ec.EntryType.NULL,
            ec.EntryType.RESERVED,
            ec.EntryType.RESERVED_DATA8,
        ):
            with pytest.raises(ValueError, match="Invalid leaf type"):
                make_links(leaf_type=bad).validate()

    def test_leaf_type_required_for_a_links_block(self):
        """A stand-alone LINKS block must name its leaf type."""
        block = ec.LinksBlock(
            ec.BlockHeader(ec.Entry(ec.EntryType.LINKS, 72), 0),
            ec.Links(descent_depth=0, leaf_type=None, links=two_links()),
        )
        with pytest.raises(ValueError, match="Invalid leaf type"):
            block.validate()

    def test_descent_depth_bounds(self):
        make_links(descent_depth=ec.DESCENT_DEPTH_MAX).validate()
        with pytest.raises(ValueError, match="out of bounds"):
            make_links(descent_depth=ec.DESCENT_DEPTH_MAX + 1).validate()


def test_leaf_type_of():
    assert ec.leaf_type_of(ec.Data.empty(1)) == ec.EntryType.DATA1
    assert ec.leaf_type_of(make_links()) == ec.EntryType.DATA1
    with pytest.raises(ValueError, match="has no leaf type"):
        ec.leaf_type_of(make_links(leaf_type=None))
