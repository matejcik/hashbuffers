//! Whole-block parsing and encoding.
//!
//! A block is a [`BlockHeader`] followed by one array payload. [`Block::parse`]
//! checks the header and the payload. [`encode_block`] writes both into a
//! caller-provided buffer.

use zerocopy::{FromBytes, Immutable, IntoBytes, KnownLayout, Unaligned};

use super::constants::*;
use super::data::Data;
use super::entry::{Entry, EntryType};
use super::error::{DecodeError, EncodeError};
use super::links::Links;
use super::slice::SizeMaxSlice;
use super::table::Table;
use super::{Array, ArrayFromBytes, ArrayToBytes, U16};

/// A decoded block header.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct BlockHeader {
    /// Tagged entry; `entry.value` is the payload size.
    pub entry: Entry,
    /// Type-specific metadata.
    pub metadata: u16,
}

/// Wire image of a block header. Packed and unaligned by construction.
#[derive(FromBytes, IntoBytes, KnownLayout, Immutable, Unaligned)]
#[repr(C, packed)]
struct HeaderWire {
    entry: U16,
    metadata: U16,
}

const _: () = assert!(core::mem::size_of::<HeaderWire>() == HEADER_SIZE);
const _: () = assert!(core::mem::align_of::<HeaderWire>() == 1);

impl BlockHeader {
    /// Builds a header for `array` as a standalone block.
    ///
    /// # Errors
    ///
    /// Returns an error when the payload exceeds [`SIZE_MAX`], when
    /// [`ArrayToBytes::validate_block`] rejects the array, or when block
    /// metadata is missing.
    pub fn from_array(array: &impl ArrayToBytes) -> Result<Self, EncodeError> {
        let byte_size = array.byte_size();
        if byte_size > SIZE_MAX {
            return Err(EncodeError::too_large("content size exceeds SIZE_MAX"));
        }
        array.validate_block()?;
        let metadata = array.build_metadata()?;
        let entry = Entry::new(array.entry_type(), byte_size as u16)
            .expect("byte_size must be <= SIZE_MAX");
        Ok(Self { entry, metadata })
    }

    /// Parses a block header, returning it and the remaining bytes.
    ///
    /// # Errors
    ///
    /// Returns a length error if `bytes` is shorter than four bytes.
    pub fn parse(bytes: &[u8]) -> Result<(Self, &[u8]), DecodeError> {
        let (wire, rest) = HeaderWire::ref_from_prefix(bytes)
            .map_err(|_| DecodeError::length("truncated header"))?;
        let header = Self {
            entry: Entry::from_raw(wire.entry.get()),
            metadata: wire.metadata.get(),
        };
        Ok((header, rest))
    }

    /// Encodes the header as four little-endian bytes.
    pub fn to_bytes(self) -> [u8; HEADER_SIZE] {
        let wire = HeaderWire {
            entry: U16::new(self.entry.to_raw()),
            metadata: U16::new(self.metadata),
        };
        let mut out = [0u8; HEADER_SIZE];
        out.copy_from_slice(wire.as_bytes());
        out
    }

    /// Writes the header into the first four bytes of `out`.
    ///
    /// # Errors
    ///
    /// Returns [`EncodeError::BufferTooSmall`] if `out` is shorter than four
    /// bytes.
    pub fn write_to(self, out: &mut [u8]) -> Result<(), EncodeError> {
        if out.len() < HEADER_SIZE {
            return Err(EncodeError::BufferTooSmall);
        }
        out[..HEADER_SIZE].copy_from_slice(&self.to_bytes());
        Ok(())
    }
}

/// A validated zero-copy view of one block.
#[derive(Clone, Copy, Debug)]
pub struct Block<'a> {
    header: BlockHeader,
    payload: SizeMaxSlice<'a>,
}

impl<'a> Block<'a> {
    /// Parses and fully validates one block.
    ///
    /// # Errors
    ///
    /// Returns an error if the block is malformed or any array invariant is
    /// violated. Errors for all checks are reported, including nested tables.
    pub fn parse(bytes: &'a [u8]) -> Result<Self, DecodeError> {
        if bytes.len() < HEADER_SIZE {
            return Err(DecodeError::length("truncated header"));
        }
        if bytes.len() > BLOCK_MAX {
            return Err(DecodeError::length("block longer than 8192"));
        }

        let (header, payload) = BlockHeader::parse(bytes)?;
        let declared = usize::from(header.entry.value());
        if declared > SIZE_MAX {
            return Err(DecodeError::length("content size exceeds SIZE_MAX"));
        }
        let payload = SizeMaxSlice::new(payload)
            .map_err(|_| DecodeError::length("content size exceeds SIZE_MAX"))?;
        if payload.len() != declared {
            return Err(DecodeError::length("block length does not match header"));
        }

        // validation by construction
        match header.entry.type_() {
            EntryType::DATA => Array::Data(Data::from_untrusted(
                payload,
                Some(header.metadata),
                NESTING_DEPTH_MAX,
            )?),
            EntryType::TABLE => Array::Table(Table::from_untrusted(
                payload,
                Some(header.metadata),
                NESTING_DEPTH_MAX,
            )?),
            EntryType::LINKS => Array::Links(Links::from_untrusted(
                payload,
                Some(header.metadata),
                NESTING_DEPTH_MAX,
            )?),
            _ => return Err(DecodeError::reserved("reserved block type")),
        };

        Ok(Self { header, payload })
    }

    /// Returns the block header.
    pub const fn header(&self) -> BlockHeader {
        self.header
    }

    /// Returns the parsed array.
    ///
    /// [`Block::parse`] has already validated the payload, so this rebuilds the
    /// view without repeating those checks.
    pub fn array(&self) -> Array<'a> {
        let metadata = Some(self.header.metadata);
        match self.header.entry.type_() {
            EntryType::DATA => Array::Data(Data::from_trusted(
                self.payload,
                metadata,
                NESTING_DEPTH_MAX,
            )),
            EntryType::TABLE => Array::Table(Table::from_trusted(
                self.payload,
                metadata,
                NESTING_DEPTH_MAX,
            )),
            EntryType::LINKS => Array::Links(Links::from_trusted(
                self.payload,
                metadata,
                NESTING_DEPTH_MAX,
            )),
            _ => unreachable!("parsed block has a valid array type"),
        }
    }

    /// Returns the payload bytes (excluding the header).
    pub const fn payload(&self) -> SizeMaxSlice<'a> {
        self.payload
    }

    /// Returns the block's entry type.
    pub const fn entry_type(&self) -> EntryType {
        self.header.entry.type_()
    }

    /// Returns the logical element count.
    pub fn element_count(&self) -> u32 {
        self.array().element_count()
    }

    /// Returns the block's total size in bytes, including the header.
    pub const fn byte_size(&self) -> usize {
        HEADER_SIZE + self.payload.len()
    }

    /// Encodes the block (header plus payload) into `out`.
    ///
    /// A parsed block still contains its original wire bytes, so encoding is a
    /// copy. This is useful for round-trip checks and for moving a block into
    /// an output buffer.
    ///
    /// # Errors
    ///
    /// Returns [`EncodeError::BufferTooSmall`] if `out` cannot hold the block.
    pub fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        let total = self.byte_size();
        if out.len() < total {
            return Err(EncodeError::BufferTooSmall);
        }
        out[..HEADER_SIZE].copy_from_slice(&self.header.to_bytes());
        out[HEADER_SIZE..total].copy_from_slice(&self.payload);
        Ok(total)
    }
}

/// Encodes `array` as a block (header plus payload) into `out`.
///
/// # Errors
///
/// Returns the error from [`BlockHeader::from_array`], or
/// [`EncodeError::BufferTooSmall`] when `out` cannot hold the block.
pub fn encode_block(array: &impl ArrayToBytes, out: &mut [u8]) -> Result<usize, EncodeError> {
    let header = BlockHeader::from_array(array)?;
    let total = HEADER_SIZE + array.byte_size();
    if out.len() < total {
        return Err(EncodeError::BufferTooSmall);
    }
    out[..HEADER_SIZE].copy_from_slice(&header.to_bytes());
    array.encode_into(&mut out[HEADER_SIZE..total])?;
    Ok(total)
}

/// Helpers shared by the codec unit tests.
#[cfg(test)]
pub mod tests {
    extern crate alloc;

    use alloc::vec::Vec;

    use super::*;

    /// Builds a header plus `payload` without validating the payload.
    pub fn make_block(entry_type: EntryType, metadata: u16, payload: &[u8]) -> Vec<u8> {
        assert!(payload.len() <= SIZE_MAX);
        let header = BlockHeader {
            entry: Entry::new(entry_type, payload.len() as u16).unwrap(),
            metadata,
        };
        let mut bytes = header.to_bytes().to_vec();
        bytes.extend_from_slice(payload);
        bytes
    }

    #[test]
    fn header_parses_and_encodes() {
        let bytes = [0x20, 0x62, 0xff, 0xff, 0xaa, 0xbb];
        let (header, rest) = BlockHeader::parse(&bytes).unwrap();
        assert_eq!(header.entry.type_(), EntryType::DATA);
        assert_eq!(header.entry.value(), 0x220);
        assert_eq!(header.metadata, 0xffff);
        assert_eq!(rest, &[0xaa, 0xbb]);
        assert_eq!(&header.to_bytes(), &bytes[..4]);

        assert_eq!(
            BlockHeader::parse(&[0, 0, 0]).unwrap_err(),
            DecodeError::length("truncated header")
        );
    }
}
