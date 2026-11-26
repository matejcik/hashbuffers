//! Codec errors, split by the operation that failed.
//!
//! [`DecodeError`] is what [`crate::codec::Block::parse`] returns.
//! [`ConstructionError`] is what array constructors return when a value cannot
//! be represented. [`AuxValueMissing`] is what
//! [`crate::codec::ArrayToBytes::build_metadata`] returns when a decoded array
//! has no stride or leaf type. [`EncodeError`] is the error from writing a
//! block: a construction failure, a missing auxiliary value, or an output
//! buffer that is too small. [`FollowError`] is the error from fetching a link.
//!
//! Each error's [`as_str`](DecodeError::as_str) sentence is stable and matches
//! the JSON test vectors.

use core::fmt;

/// A parsed block or array is not valid.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum DecodeError {
    /// The buffer is shorter than a header, longer than a block, or not the
    /// size the header declares.
    Length(&'static str),
    /// Nested tables are deeper than [`crate::codec::NESTING_DEPTH_MAX`].
    LimitExceeded(&'static str),
    /// A reserved type, `struct_id`, or metadata bit is set.
    Reserved(&'static str),
    /// Some other wire invariant failed. The string names the check.
    Invalid(&'static str),
}

/// The class of a [`DecodeError`], without the diagnostic sentence.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum DecodeKind {
    /// [`DecodeError::Length`].
    Length,
    /// [`DecodeError::LimitExceeded`].
    LimitExceeded,
    /// [`DecodeError::Reserved`].
    Reserved,
    /// [`DecodeError::Invalid`].
    Invalid,
}

impl DecodeError {
    /// A buffer whose length is not a valid block size.
    pub const fn length(reason: &'static str) -> Self {
        Self::Length(reason)
    }

    /// Nesting deeper than the format allows.
    pub const fn limit_exceeded(reason: &'static str) -> Self {
        Self::LimitExceeded(reason)
    }

    /// A reserved type or metadata field.
    pub const fn reserved(reason: &'static str) -> Self {
        Self::Reserved(reason)
    }

    /// A wire invariant other than length, nesting, or reserved bits.
    pub const fn invalid(reason: &'static str) -> Self {
        Self::Invalid(reason)
    }

    /// Maps a constructor failure onto the decode error with the same sentence.
    ///
    /// Size overflows become [`DecodeError::Length`]. Every other constructor
    /// failure becomes [`DecodeError::Invalid`].
    pub const fn from_construction(err: ConstructionError) -> Self {
        match err {
            ConstructionError::TooLarge(reason) => Self::Length(reason),
            ConstructionError::InvalidValue(reason) => Self::Invalid(reason),
        }
    }

    /// The class of this error.
    pub const fn kind(self) -> DecodeKind {
        match self {
            Self::Length(_) => DecodeKind::Length,
            Self::LimitExceeded(_) => DecodeKind::LimitExceeded,
            Self::Reserved(_) => DecodeKind::Reserved,
            Self::Invalid(_) => DecodeKind::Invalid,
        }
    }

    /// The stable diagnostic sentence.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Length(reason)
            | Self::LimitExceeded(reason)
            | Self::Reserved(reason)
            | Self::Invalid(reason) => reason,
        }
    }
}

impl fmt::Display for DecodeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

impl core::error::Error for DecodeError {}

/// A value cannot be represented as an array.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum ConstructionError {
    /// Too many bytes, links, or entries for one array.
    TooLarge(&'static str),
    /// The value breaks a constructor rule. The string names the rule.
    InvalidValue(&'static str),
}

/// The class of a [`ConstructionError`], without the diagnostic sentence.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum ConstructionKind {
    /// [`ConstructionError::TooLarge`].
    TooLarge,
    /// [`ConstructionError::InvalidValue`].
    InvalidValue,
}

impl ConstructionError {
    /// The value does not fit in one array.
    pub const fn too_large(reason: &'static str) -> Self {
        Self::TooLarge(reason)
    }

    /// The value is not a legal array of its type.
    pub const fn invalid(reason: &'static str) -> Self {
        Self::InvalidValue(reason)
    }

    /// The class of this error.
    pub const fn kind(self) -> ConstructionKind {
        match self {
            Self::TooLarge(_) => ConstructionKind::TooLarge,
            Self::InvalidValue(_) => ConstructionKind::InvalidValue,
        }
    }

    /// The stable diagnostic sentence.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::TooLarge(reason) | Self::InvalidValue(reason) => reason,
        }
    }
}

impl fmt::Display for ConstructionError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

impl core::error::Error for ConstructionError {}

/// [`crate::codec::ArrayToBytes::build_metadata`] failed because a decoded
/// array has no block auxiliary value.
///
/// `DATA` needs a stride. `LINKS` needs a leaf type. Embedded arrays do not
/// carry either, so encoding one as a block fails here until the caller sets
/// the missing value.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct AuxValueMissing;

impl AuxValueMissing {
    /// The stable diagnostic sentence.
    pub const fn as_str(self) -> &'static str {
        "auxiliary value missing"
    }
}

impl fmt::Display for AuxValueMissing {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

impl core::error::Error for AuxValueMissing {}

/// Failure while writing an encoded block into a caller buffer.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum EncodeError {
    /// The array value itself cannot be encoded.
    Construction(ConstructionError),
    /// Block metadata could not be built.
    AuxValueMissing(AuxValueMissing),
    /// `out` is shorter than the encoded block.
    BufferTooSmall,
}

impl EncodeError {
    /// Wraps a "does not fit" construction failure.
    pub const fn too_large(reason: &'static str) -> Self {
        Self::Construction(ConstructionError::too_large(reason))
    }

    /// Wraps an invalid-value construction failure.
    pub const fn invalid(reason: &'static str) -> Self {
        Self::Construction(ConstructionError::invalid(reason))
    }

    /// The stable diagnostic sentence.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Construction(err) => err.as_str(),
            Self::AuxValueMissing(err) => err.as_str(),
            Self::BufferTooSmall => "output buffer too small",
        }
    }
}

impl From<ConstructionError> for EncodeError {
    fn from(err: ConstructionError) -> Self {
        Self::Construction(err)
    }
}

impl From<AuxValueMissing> for EncodeError {
    fn from(err: AuxValueMissing) -> Self {
        Self::AuxValueMissing(err)
    }
}

impl fmt::Display for EncodeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

impl core::error::Error for EncodeError {
    fn source(&self) -> Option<&(dyn core::error::Error + 'static)> {
        match self {
            Self::Construction(err) => Some(err),
            Self::AuxValueMissing(err) => Some(err),
            Self::BufferTooSmall => None,
        }
    }
}

/// Failure while fetching one link from an untrusted block store.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum FollowError {
    /// The link index is outside this array.
    IndexOutOfRange,
    /// The store has no block for the digest.
    Missing,
    /// The stored bytes do not hash to the requested digest.
    DigestMismatch,
    /// The fetched bytes are not a valid block.
    Decode(DecodeError),
    /// The fetched block parsed, but does not fit this link.
    Mismatch(&'static str),
}

impl FollowError {
    /// The stable diagnostic sentence.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::IndexOutOfRange => "link index out of range",
            Self::Missing => "missing block",
            Self::DigestMismatch => "digest mismatch",
            Self::Decode(err) => err.as_str(),
            Self::Mismatch(reason) => reason,
        }
    }
}

impl fmt::Display for FollowError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

impl core::error::Error for FollowError {
    fn source(&self) -> Option<&(dyn core::error::Error + 'static)> {
        match self {
            Self::Decode(err) => Some(err),
            _ => None,
        }
    }
}
