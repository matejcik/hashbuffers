"""Tests for the LINKS array, LINKS block, and LINKS metadata.

Block-level rules live here: the "at least 2 links" restriction, header metadata
layout, leaf type, and descent depth. Element-level `Link` primitives are in
`test_entries.py`.
"""

import pytest

from hashbuffers import codec as ec


def two_links() -> list[ec.Link]:
    return [ec.Link(b"a" * 32, 10), ec.Link(b"b" * 32, 20)]


def make_links(
    descent_depth: int = 0, leaf_type: ec.EntryType | None = ec.EntryType.DATA
) -> ec.Links:
    return ec.Links(descent_depth=descent_depth, leaf_type=leaf_type, links=two_links())


class TestLinksArray:
    def test_roundtrip(self):
        array = make_links()
        block = ec.Block.from_array(array)
        decoded = ec.Block.decode(block.encode()).body
        assert isinstance(decoded, ec.Links)
        assert list(decoded) == two_links()

    def test_empty(self):
        assert ec.Links.empty().links == []

    def test_element_count_is_last_limit(self):
        array = ec.Links(
            descent_depth=0,
            leaf_type=ec.EntryType.DATA,
            links=[ec.Link(b"a" * 32, 5), ec.Link(b"b" * 32, 9)],
        )
        assert array.element_count() == 9

    def test_block_header_field_requires_leaf_type(self):
        with pytest.raises(ValueError, match="leaf type"):
            make_links(leaf_type=None).block_header_field()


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
                leaf_type=ec.EntryType.DATA,
                links=[ec.Link(b"a" * 32, 50)],
            )
        )
        with pytest.raises(ValueError, match="at least 2 links"):
            block.validate()

    def test_empty_rejected(self):
        block = ec.Block.from_array(
            ec.Links(descent_depth=0, leaf_type=ec.EntryType.DATA, links=[])
        )
        with pytest.raises(ValueError, match="Empty LINKS array"):
            block.validate()

    def test_non_increasing_limits_rejected(self):
        block = ec.Block.from_array(
            ec.Links(
                descent_depth=0,
                leaf_type=ec.EntryType.DATA,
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

    def test_leaf_type_must_be_a_leaf_or_links(self):
        for bad in (
            ec.EntryType.NULL,
            ec.EntryType.RESERVED_4,
            ec.EntryType.RESERVED_5,
            ec.EntryType.RESERVED_6,
            ec.EntryType.RESERVED_7,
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


class TestLinksMetadata:
    def _links(self, descent: int, leaf_type: ec.EntryType) -> ec.Links:
        return ec.Links(
            descent_depth=descent,
            leaf_type=leaf_type,
            links=[ec.Link(b"\x01" * 32, 5), ec.Link(b"\x02" * 32, 9)],
        )

    def test_metadata_layout(self):
        links = self._links(3, ec.EntryType.DATA)
        block = ec.Block.from_array(links)
        metadata = block.header.metadata
        assert metadata >> ec.LINKS_LEAF_TYPE_SHIFT == ec.EntryType.DATA
        assert (metadata >> ec.LINKS_DESCENT_DEPTH_SHIFT) & 0x7 == 3
        assert metadata & ec.LINKS_RESERVED_MASK == 0

    def test_leaf_type_and_depth_roundtrip(self):
        links = self._links(3, ec.EntryType.DATA)
        decoded = ec.Block.decode(ec.Block.from_array(links).encode()).body
        assert isinstance(decoded, ec.Links)
        assert decoded.leaf_type == ec.EntryType.DATA
        assert decoded.descent_depth == 3

    def test_reserved_bits_rejected(self):
        links = self._links(0, ec.EntryType.DATA)
        encoded = bytearray(ec.Block.from_array(links).encode())
        metadata = int.from_bytes(encoded[2:4], "little") | 0x1
        encoded[2:4] = metadata.to_bytes(2, "little")
        with pytest.raises(ValueError, match="LINKS reserved"):
            ec.Block.decode(bytes(encoded))

    def test_invalid_leaf_type_rejected(self):
        links = ec.Links(
            descent_depth=0,
            leaf_type=ec.EntryType.NULL,
            links=[ec.Link(b"\x01" * 32, 5), ec.Link(b"\x02" * 32, 9)],
        )
        with pytest.raises(ValueError, match="Invalid leaf type"):
            links.validate()

    def test_stored_descent_depth_rejected(self):
        links = self._links(ec.DESCENT_DEPTH_MAX, ec.EntryType.DATA)
        block = ec.Block.from_array(links)
        with pytest.raises(ValueError, match="descent depth"):
            block.validate()

    def test_stored_descent_depth_max_allowed(self):
        links = self._links(ec.DESCENT_DEPTH_MAX - 1, ec.EntryType.DATA)
        ec.Block.from_array(links).validate()

    def test_empty_links_rejected(self):
        links = ec.Links(descent_depth=0, leaf_type=ec.EntryType.DATA, links=[])
        with pytest.raises(ValueError, match="Empty LINKS"):
            links.validate()

    def test_embedded_links_budget(self):
        links = ec.Links(
            descent_depth=ec.DESCENT_DEPTH_MAX,
            leaf_type=ec.EntryType.DATA,
            links=[ec.Link(b"\x01" * 32, 5)],
        )
        table = ec.Table(depth=1, slots=[ec.Slot.new(links)])
        decoded = table.slots[0].decode()
        assert isinstance(decoded, ec.Links)
        assert decoded.descent_depth == ec.DESCENT_DEPTH_MAX


def test_leaf_type_of():
    assert ec.leaf_type_of(ec.Data.empty()) == ec.EntryType.DATA
    assert ec.leaf_type_of(make_links()) == ec.EntryType.DATA
    with pytest.raises(ValueError, match="has no leaf type"):
        ec.leaf_type_of(make_links(leaf_type=None))
