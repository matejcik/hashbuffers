//! Byte slices that fit in one block payload.

use super::constants::SIZE_MAX;

/// A byte slice longer than [`SIZE_MAX`](super::SIZE_MAX).
#[derive(Debug)]
pub struct SliceTooLong;

impl core::fmt::Display for SliceTooLong {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        write!(f, "slice too long")
    }
}

impl core::error::Error for SliceTooLong {}

/// A byte slice no longer than [`SIZE_MAX`](super::SIZE_MAX).
#[repr(transparent)]
#[derive(Copy, Clone, Debug, PartialEq, Eq, Hash)]
pub struct SizeMaxSlice<'a>(&'a [u8]);

impl<'a> SizeMaxSlice<'a> {
    /// Wraps `bytes` when it fits in one block payload.
    ///
    /// # Errors
    ///
    /// Returns [`SliceTooLong`] when `bytes` is longer than
    /// [`SIZE_MAX`](super::SIZE_MAX).
    pub const fn new(bytes: &'a [u8]) -> Result<Self, SliceTooLong> {
        if bytes.len() > SIZE_MAX {
            return Err(SliceTooLong);
        }
        Ok(Self(bytes))
    }

    /// Returns an empty slice.
    pub const fn empty() -> Self {
        Self(&[])
    }

    /// Returns the borrowed bytes.
    pub const fn as_slice(&self) -> &'a [u8] {
        self.0
    }

    /// Returns the number of bytes.
    pub const fn len(&self) -> usize {
        self.0.len()
    }

    /// Returns true when the slice contains no bytes.
    pub const fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// Returns the bytes at `range`, or `None` when the range is out of bounds.
    pub fn subslice<I>(&self, range: I) -> Option<Self>
    where
        I: core::slice::SliceIndex<[u8], Output = [u8]>,
    {
        self.0.get(range).map(Self)
    }
}

impl<'a> TryFrom<&'a [u8]> for SizeMaxSlice<'a> {
    type Error = SliceTooLong;

    fn try_from(value: &'a [u8]) -> Result<Self, Self::Error> {
        Self::new(value)
    }
}

impl<'a> core::ops::Deref for SizeMaxSlice<'a> {
    type Target = [u8];

    fn deref(&self) -> &Self::Target {
        self.as_slice()
    }
}

impl<'a> From<SizeMaxSlice<'a>> for &'a [u8] {
    fn from(slice: SizeMaxSlice<'a>) -> Self {
        slice.as_slice()
    }
}
