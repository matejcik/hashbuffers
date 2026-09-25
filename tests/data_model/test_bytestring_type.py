"""Unit tests for data_model.array.BytestringType — encode, decode, null."""

from hashbuffers import codec as ec
from hashbuffers.data_model.array import BytestringType


class TestBytestringType:
    def test_encode_decode_roundtrip(self):
        bt = BytestringType()
        tree = bt.encode(b"hello")
        assert isinstance(tree.root, ec.Data)
        assert bt.decode(tree.root, tree.outlinks.fetch) == b"hello"

    def test_decode_link(self):
        """A one-link outlink to a DATA block is fetched and decoded."""
        from hashbuffers.arrays import build_data_array_from_buffer

        bt = BytestringType()
        # a `bytes` field is a flat `u8<..>` array, so stride 1
        array = build_data_array_from_buffer(b"linked data", align=1, stride=1).root
        outlink = ec.OutlinkedBlock.outlink(array)
        links = ec.Links(descent_depth=0, links=[outlink.link])
        store = ec.BlockStore([outlink])
        result = bt.decode(links, store.fetch)
        assert result == b"linked data"

    def test_encode_empty(self):
        bt = BytestringType()
        tree = bt.encode(b"")
        result = bt.decode(tree.root, tree.outlinks.fetch)
        assert result == b""

    def test_oversized_bytestring_is_split_across_blocks(self):
        """A byte string bigger than one block is a DATA link tree.

        A single Data of this size cannot be a table slot: Entry.value is 13
        bits, and a block's content cannot exceed SIZE_MAX, so the struct
        fitter cannot outlink it whole.
        """
        bt = BytestringType()
        payload = b"x" * (ec.SIZE_MAX + 100)
        tree = bt.encode(payload)

        assert tree.root.byte_size() <= ec.SIZE_MAX
        for outlink in tree.outlinks.blocks.values():
            block = ec.Block.decode(outlink.block_bytes)
            assert block.header.data_size <= ec.SIZE_MAX

        assert bt.decode(tree.root, tree.outlinks.fetch) == payload
