//! `DATA` arrays: stride-checked element views and block encoding.

use core::fmt;

use zerocopy::{FromBytes, Immutable, Unaligned};

use super::constants::*;
use super::entry::{Entry, EntryType};
use super::error::{AuxValueMissing, ConstructionError, DecodeError, EncodeError};
use super::slice::SizeMaxSlice;
use super::{ArrayFromBytes, ArrayToBytes};

/// A zero-copy view of a `DATA` array.
#[derive(Clone, Copy)]
pub struct Data<'a> {
    bytes: SizeMaxSlice<'a>,
    stride: Option<u16>,
}

impl<'a> Data<'a> {
    /// Validates and wraps a `DATA` payload.
    ///
    /// # Errors
    ///
    /// Returns a [`ConstructionError`] when `stride` is zero, larger than
    /// [`SIZE_MAX`](crate::codec::SIZE_MAX), or does not divide `bytes`.
    pub const fn new(bytes: SizeMaxSlice<'a>, stride: u16) -> Result<Self, ConstructionError> {
        let new = Self {
            bytes,
            stride: Some(stride),
        };
        // const compatible spelling of `new.validate()?; Ok(new)`
        match new.validate() {
            Ok(()) => Ok(new),
            Err(e) => Err(e),
        }
    }

    /// Returns an empty `DATA` array with `stride`.
    ///
    /// This is the encoding of an empty list, which a `default=empty` member
    /// returns when it is absent from the block.
    ///
    /// # Panics
    ///
    /// Panics when `stride` is zero, which no array may have. Schema element
    /// widths are at least one byte, so callers cannot trigger it.
    pub const fn empty(stride: u16) -> Self {
        assert!(stride != 0, "stride is zero");
        Self {
            bytes: SizeMaxSlice::empty(),
            stride: Some(stride),
        }
    }

    /// Checks the stride rules for this array.
    ///
    /// A missing stride is accepted: an embedded `DATA` span does not carry
    /// one. A present stride must be non-zero, at most
    /// [`SIZE_MAX`](crate::codec::SIZE_MAX), and must divide the payload.
    ///
    /// # Errors
    ///
    /// Returns a [`ConstructionError`] when a present stride breaks one of
    /// those rules.
    pub const fn validate(&self) -> Result<(), ConstructionError> {
        let Some(stride) = self.stride else {
            return Ok(());
        };
        if stride == 0 {
            return Err(ConstructionError::invalid("stride is zero"));
        }
        if (stride as usize) > SIZE_MAX {
            return Err(ConstructionError::invalid("stride exceeds SIZE_MAX"));
        }
        if self.bytes.len() % (stride as usize) != 0 {
            return Err(ConstructionError::invalid(
                "data length is not a multiple of stride",
            ));
        }
        Ok(())
    }

    /// Returns the payload bytes.
    pub const fn bytes(&self) -> SizeMaxSlice<'a> {
        self.bytes
    }

    /// Returns the element stride.
    pub const fn stride(&self) -> Option<u16> {
        self.stride
    }

    /// Returns the element count.
    pub const fn len(&self) -> usize {
        // If the array was loaded from a block, stride is known from metadata.
        // When loaded from a TABLE span, it is unknown until schema sets it.
        // Schema-less readers are unlikely to query the DATA element count,
        // because they know it's meaningless, so we default to assuming stride 1
        // to make `len()` return something sensible, instead of making it fallible.
        let stride = match self.stride {
            Some(stride) => stride as usize,
            None => 1,
        };
        self.bytes.len() / stride
    }

    /// Returns true if the array has no elements.
    pub const fn is_empty(&self) -> bool {
        self.bytes.is_empty()
    }

    /// Returns element `index`, or `None` if it is out of range.
    pub fn get(&self, index: usize) -> Option<&'a [u8]> {
        if index >= self.len() {
            return None;
        }
        let stride = usize::from(self.stride?);
        let start = index * stride;
        Some(&self.bytes.as_slice()[start..start + stride])
    }

    /// Views the DATA array as a slice of `T` elements.
    pub fn as_slice_of<T: FromBytes + Unaligned + Immutable>(
        &self,
    ) -> Result<&[T], ConstructionError> {
        <[T] as zerocopy::FromBytes>::ref_from_bytes(&self.bytes)
            .map_err(|_| ConstructionError::invalid("data length is not a multiple of stride"))
    }
}

impl fmt::Debug for Data<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Data")
            .field("stride", &self.stride)
            .field("len", &self.len())
            .finish()
    }
}

impl<'a> ArrayFromBytes<'a> for Data<'a> {
    fn from_untrusted(
        bytes: SizeMaxSlice<'a>,
        metadata: Option<u16>,
        _nesting_depth: u8,
    ) -> Result<Self, DecodeError> {
        let metadata_entry = metadata.map(Entry::from_raw);
        let stride = if let Some(entry) = metadata_entry {
            if entry.type_() != EntryType::NULL {
                return Err(DecodeError::reserved("data reserved metadata"));
            }
            Some(entry.value())
        } else {
            None
        };
        let new = Self { bytes, stride };
        new.validate().map_err(DecodeError::from_construction)?;
        Ok(new)
    }

    fn from_trusted(bytes: SizeMaxSlice<'a>, metadata: Option<u16>, _nesting_depth: u8) -> Self {
        let stride = metadata.map(|m| Entry::from_raw(m).value());
        Self { bytes, stride }
    }
}

impl ArrayToBytes for Data<'_> {
    fn entry_type(&self) -> EntryType {
        EntryType::DATA
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        out[..self.bytes.len()].copy_from_slice(&self.bytes);
        Ok(self.bytes.len())
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        self.stride.ok_or(AuxValueMissing)
    }

    fn byte_size(&self) -> usize {
        self.bytes.len()
    }
}

#[cfg(test)]
mod tests {
    extern crate alloc;

    use alloc::vec;
    use alloc::vec::Vec;

    use super::*;
    use crate::codec::block::encode_block;
    use crate::codec::block::tests::make_block;
    use crate::codec::{Block, ConstructionError, DecodeError, EncodeError};

    fn make_data_block(payload: &[u8], stride: u16) -> Vec<u8> {
        make_block(EntryType::DATA, stride, payload)
    }

    fn encode_data_block(
        payload: &[u8],
        stride: u16,
        out: &mut [u8],
    ) -> Result<usize, EncodeError> {
        let data = Data::new(
            SizeMaxSlice::new(payload)
                .map_err(|_| ConstructionError::too_large("content size exceeds SIZE_MAX"))?,
            stride,
        )?;
        encode_block(&data, out)
    }

    #[test]
    fn empty_data_block() {
        let bytes = make_data_block(&[], 1);
        let block = Block::parse(&bytes).unwrap();
        let data = block.array().as_data().unwrap();
        assert_eq!(data.stride(), Some(1));
        assert_eq!(data.len(), 0);
        assert!(data.is_empty());
        assert_eq!(data.get(0), None);
        assert_eq!(block.element_count(), 0);
    }

    #[test]
    fn data_elements_are_stride_sized() {
        let bytes = make_data_block(&[1, 2, 3, 4, 5, 6], 3);
        let block = Block::parse(&bytes).unwrap();
        let data = block.array().as_data().unwrap();
        assert_eq!(data.len(), 2);
        assert_eq!(data.get(0), Some(&[1, 2, 3][..]));
        assert_eq!(data.get(1), Some(&[4, 5, 6][..]));
        assert_eq!(data.get(2), None);
        let elements = data.as_slice_of::<[u8; 3]>().unwrap();
        assert_eq!(elements, &[[1, 2, 3], [4, 5, 6]]);

        let direct = Data::new(SizeMaxSlice::new(&[1, 2, 3, 4]).unwrap(), 2).unwrap();
        assert_eq!(direct.len(), 2);
        assert_eq!(direct.get(1), Some(&[3, 4][..]));

        let empty = Data::empty(3);
        assert_eq!(empty.len(), 0);
        assert!(empty.is_empty());
        assert_eq!(empty.stride(), Some(3));
        assert_eq!(empty.get(0), None);
    }

    #[test]
    fn data_validation_errors() {
        assert_eq!(
            Data::new(SizeMaxSlice::empty(), 0).unwrap_err(),
            ConstructionError::invalid("stride is zero")
        );
        assert_eq!(
            Data::new(SizeMaxSlice::empty(), (SIZE_MAX + 1) as u16).unwrap_err(),
            ConstructionError::invalid("stride exceeds SIZE_MAX")
        );
        assert_eq!(
            Data::new(SizeMaxSlice::new(&[1, 2, 3]).unwrap(), 2).unwrap_err(),
            ConstructionError::invalid("data length is not a multiple of stride")
        );

        let bytes = make_data_block(&[1, 2, 3], 4);
        assert_eq!(
            Block::parse(&bytes).unwrap_err(),
            DecodeError::invalid("data length is not a multiple of stride")
        );
    }

    #[test]
    fn data_block_metadata_errors() {
        assert_eq!(
            Block::parse(&make_data_block(&[], 0)).unwrap_err(),
            DecodeError::invalid("stride is zero")
        );
        assert_eq!(
            Block::parse(&make_data_block(&[], 8189)).unwrap_err(),
            DecodeError::invalid("stride exceeds SIZE_MAX")
        );
        assert_eq!(
            Block::parse(&make_block(EntryType::DATA, 0x2001, &[])).unwrap_err(),
            DecodeError::reserved("data reserved metadata")
        );
    }

    #[test]
    fn encoder_data_block_roundtrip() {
        let payload = [1, 2, 3, 4, 5, 6];
        let mut out = [0u8; 8192];
        let len = encode_data_block(&payload, 3, &mut out).unwrap();
        assert_eq!(len, 4 + payload.len());

        let block = Block::parse(&out[..len]).unwrap();
        let data = block.array().as_data().unwrap();
        assert_eq!(data.stride(), Some(3));
        assert_eq!(data.len(), 2);
        assert_eq!(data.bytes().as_slice(), &payload);

        let mut empty = [0u8; 4];
        let len = encode_data_block(&[], 1, &mut empty).unwrap();
        assert_eq!(len, 4);
        let block = Block::parse(&empty[..len]).unwrap();
        assert!(block.array().as_data().unwrap().is_empty());

        assert_eq!(
            encode_data_block(&[], 0, &mut out).unwrap_err(),
            EncodeError::invalid("stride is zero")
        );
        assert_eq!(
            encode_data_block(&[], 8189, &mut out).unwrap_err(),
            EncodeError::invalid("stride exceeds SIZE_MAX")
        );
        assert_eq!(
            encode_data_block(&[1, 2, 3], 2, &mut out).unwrap_err(),
            EncodeError::invalid("data length is not a multiple of stride")
        );
        assert_eq!(
            encode_data_block(&[1], 1, &mut [0u8; 4]).unwrap_err(),
            EncodeError::BufferTooSmall
        );

        let oversized = vec![0u8; SIZE_MAX + 1];
        assert_eq!(
            encode_data_block(&oversized, 1, &mut out).unwrap_err(),
            EncodeError::too_large("content size exceeds SIZE_MAX")
        );
    }
}
