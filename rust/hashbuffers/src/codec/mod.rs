//! Single-block codec for the Hashbuffers wire format.
//!
//! # Wire layout
//!
//! A block is a 4-byte header followed by an array payload. The header is a
//! tagged 16-bit entry (`type` in the top 3 bits, `value` in the low 13 bits)
//! and 16 bits of type-specific metadata. `entry.value` is the payload size.
//!
//! The format has no alignment requirements. This module therefore reads all
//! multi-byte fields with [`zerocopy`]'s unaligned little-endian types and
//! `repr(C, packed)` wire structs.
//!
//! # Validation
//!
//! [`Block::parse`] performs every check the specification requires of a
//! schema-less reader, including recursive validation of nested tables. The
//! returned views are safe to access without further bounds checks.
//!
//! # Allocation
//!
//! This module never allocates. Block views borrow the input, and encoding
//! writes into caller-provided buffers.
//!
//! The implementation is split by array kind. [`common`] holds entries,
//! headers, limits, and errors. [`data`], [`table`], and [`links`] hold the
//! three array types and their encoders. Those items are re-exported here, so
//! existing `codec::Block` paths stay valid.

pub mod block;
pub mod constants;
pub mod data;
pub mod entry;
pub mod error;
pub mod links;
pub mod slice;
pub mod table;

pub use block::{Block, BlockHeader};
pub use constants::*;
pub use data::Data;
pub use entry::{Entry, EntryType};
pub use error::{AuxValueMissing, ConstructionError, DecodeError, EncodeError, FollowError};
pub use links::{Link, Links};
pub use slice::SizeMaxSlice;
pub use table::{write_table_entry, Slot, StructId, Table, TableEncoder};

/// Unaligned little-endian `u16`, as stored on the wire.
pub type U16 = zerocopy::byteorder::U16<zerocopy::byteorder::LE>;
/// Unaligned little-endian `u32`, as stored on the wire.
pub type U32 = zerocopy::byteorder::U32<zerocopy::byteorder::LE>;

/// Builds an array view from payload bytes.
pub trait ArrayFromBytes<'a>: Sized {
    /// Parses and validates `bytes`.
    ///
    /// `metadata` is the block header's metadata for a standalone block, and
    /// `None` for an array embedded in a table. `nesting_depth` is the
    /// remaining `TABLE` nesting budget.
    ///
    /// # Errors
    ///
    /// Returns a [`DecodeError`] when `bytes` breaks an invariant of this
    /// array type.
    fn from_untrusted(
        bytes: SizeMaxSlice<'a>,
        metadata: Option<u16>,
        nesting_depth: u8,
    ) -> Result<Self, DecodeError>;

    /// Builds a view of bytes that [`Block::parse`] has already accepted.
    fn from_trusted(bytes: SizeMaxSlice<'a>, metadata: Option<u16>, nesting_depth: u8) -> Self;
}

/// Encodes an array as a block payload.
pub trait ArrayToBytes {
    /// Returns the wire type of this array.
    fn entry_type(&self) -> EntryType;
    /// Returns the encoded payload size in bytes.
    fn byte_size(&self) -> usize;
    /// Block metadata. Fails when a decoded array has no stride or leaf type.
    fn build_metadata(&self) -> Result<u16, AuxValueMissing>;
    /// Rules that apply only when this array is a whole block.
    ///
    /// The default accepts every array. `LINKS` rejects fewer than two links,
    /// and a `TABLE` encoder rejects a reserved `struct_id`.
    fn validate_block(&self) -> Result<(), ConstructionError> {
        Ok(())
    }
    /// Writes the payload into `out`.
    ///
    /// # Errors
    ///
    /// Returns [`EncodeError::BufferTooSmall`] when `out` is shorter than
    /// [`byte_size`](Self::byte_size), or a construction error when a nested
    /// value cannot be encoded.
    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError>;
}

/// A parsed array: the payload of a block or an embedded table slot.
#[derive(Clone, Copy, Debug)]
pub enum Array<'a> {
    /// A `DATA` array.
    Data(Data<'a>),
    /// A `TABLE` array.
    Table(Table<'a>),
    /// A `LINKS` array.
    Links(Links<'a>),
}

impl<'a> Array<'a> {
    /// Returns the array's entry type.
    pub const fn entry_type(&self) -> EntryType {
        match self {
            Self::Data(_) => EntryType::DATA,
            Self::Table(_) => EntryType::TABLE,
            Self::Links(_) => EntryType::LINKS,
        }
    }

    /// Returns the array's encoded byte size.
    pub fn byte_size(&self) -> usize {
        self.bytes().len()
    }

    /// Returns the encoded payload bytes.
    pub fn bytes(&self) -> SizeMaxSlice<'a> {
        match self {
            Self::Data(data) => data.bytes(),
            Self::Table(table) => table.bytes(),
            Self::Links(links) => links.bytes(),
        }
    }

    /// Returns the logical element count.
    pub fn element_count(&self) -> u32 {
        match self {
            Self::Data(data) => data.len() as u32,
            Self::Table(table) => table.len() as u32,
            Self::Links(links) => links.element_count(),
        }
    }

    /// Returns the `DATA` view, if this is a `DATA` array.
    pub const fn as_data(&self) -> Option<Data<'a>> {
        match self {
            Self::Data(data) => Some(*data),
            _ => None,
        }
    }

    /// Returns the `TABLE` view, if this is a `TABLE` array.
    pub const fn as_table(&self) -> Option<Table<'a>> {
        match self {
            Self::Table(table) => Some(*table),
            _ => None,
        }
    }

    /// Returns the `LINKS` view, if this is a `LINKS` array.
    pub const fn as_links(&self) -> Option<Links<'a>> {
        match self {
            Self::Links(links) => Some(*links),
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    extern crate alloc;

    use alloc::vec;
    use alloc::vec::Vec;

    use super::{
        Block, BlockHeader, DecodeError, EncodeError, Entry, EntryType, SIZE_MAX,
        STRUCT_ID_UNSPECIFIED,
    };

    fn make_block(entry_type: EntryType, metadata: u16, payload: &[u8]) -> Vec<u8> {
        assert!(payload.len() <= SIZE_MAX);
        let header = BlockHeader {
            entry: Entry::new(entry_type, payload.len() as u16).unwrap(),
            metadata,
        };
        let mut bytes = header.to_bytes().to_vec();
        bytes.extend_from_slice(payload);
        bytes
    }

    fn data_block(payload: &[u8], stride: u16) -> Vec<u8> {
        make_block(EntryType::DATA, stride, payload)
    }

    fn table_block(payload: &[u8], struct_id: u16) -> Vec<u8> {
        make_block(EntryType::TABLE, struct_id, payload)
    }

    #[test]
    fn block_size_and_type_errors() {
        assert_eq!(
            Block::parse(&[]).unwrap_err(),
            DecodeError::length("truncated header")
        );
        assert_eq!(
            Block::parse(&[0, 0, 0, 0]).unwrap_err(),
            DecodeError::reserved("reserved block type")
        );
        for raw in 4..=7 {
            let header = BlockHeader {
                entry: Entry::new(EntryType::RESERVED(raw), 0).unwrap(),
                metadata: 0,
            };
            assert_eq!(
                Block::parse(&header.to_bytes()).unwrap_err(),
                DecodeError::reserved("reserved block type")
            );
        }

        let big = vec![0; 8193];
        assert_eq!(
            Block::parse(&big).unwrap_err(),
            DecodeError::length("block longer than 8192")
        );

        let mut too_large = BlockHeader {
            entry: Entry::new(EntryType::DATA, 8189).unwrap(),
            metadata: 1,
        }
        .to_bytes()
        .to_vec();
        too_large.resize(8192, 0);
        assert_eq!(
            Block::parse(&too_large).unwrap_err(),
            DecodeError::length("content size exceeds SIZE_MAX")
        );

        let mut trailing = table_block(&[], STRUCT_ID_UNSPECIFIED);
        trailing.push(0);
        assert_eq!(
            Block::parse(&trailing).unwrap_err(),
            DecodeError::length("block length does not match header")
        );

        let mut truncated_payload = table_block(&[2, 1], STRUCT_ID_UNSPECIFIED);
        truncated_payload.pop();
        assert_eq!(
            Block::parse(&truncated_payload).unwrap_err(),
            DecodeError::length("block length does not match header")
        );
    }

    #[test]
    fn block_encoding_roundtrips() {
        let bytes = data_block(&[1, 2, 3], 1);
        let block = Block::parse(&bytes).unwrap();
        let mut out = [0u8; 16];
        assert_eq!(block.encode_into(&mut out).unwrap(), bytes.len());
        assert_eq!(&out[..bytes.len()], bytes.as_slice());
        assert_eq!(
            block.encode_into(&mut out[..bytes.len() - 1]).unwrap_err(),
            EncodeError::BufferTooSmall
        );
        assert_eq!(
            block.header().write_to(&mut [0u8; 3]).unwrap_err(),
            EncodeError::BufferTooSmall
        );

        let empty_table = table_block(&[], STRUCT_ID_UNSPECIFIED);
        let table = Block::parse(&empty_table).unwrap();
        assert_eq!(table.byte_size(), 4);
        assert_eq!(table.element_count(), 0);
    }
}
