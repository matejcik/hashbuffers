//! Schema-layer errors.
//!
//! [`Error`] is what the read path returns: everything [`open`] checks after
//! the schema-less codec has accepted the block. [`ResolveError`] adds the
//! failures that only appear when a caller fetches a linked block.
//!
//! Both are `Copy`: a `no_std`, allocation-free crate cannot build error chains
//! at runtime, so every error carries a static reason string.
//!
//! [`open`]: crate::schema::SchemaType::open

use core::fmt;

use crate::codec::{DecodeError, FollowError};

/// A value does not match its schema.
///
/// Per-member errors carry the member index. For a value nested inside another
/// struct or a list, the index refers to the innermost member that failed; the
/// member accessor that is finally called rewrites it to its own index.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Error {
    /// The block or array itself is malformed.
    Codec(DecodeError),
    /// A required member is absent (a `NULL` entry, or an index past the end).
    MissingRequired {
        /// Member index.
        index: u16,
    },
    /// The member's array has the wrong wire type (`TABLE` where `DATA` was
    /// expected, or vice versa).
    WrongArrayType {
        /// Member index.
        index: u16,
    },
    /// The element count or byte count is outside the schema's range.
    CountOutOfRange {
        /// Member index.
        index: u16,
    },
    /// A compact integer spans more bytes than its type is wide.
    IntegerTooWide {
        /// Member index.
        index: u16,
    },
    /// A `DATA` array's stride does not match the element type, or its byte
    /// length is not a whole number of elements.
    BadStride {
        /// Member index.
        index: u16,
    },
    /// A value is not legal for its type: a `bool` other than 0/1, an unknown
    /// sealed enum member, or invalid UTF-8.
    InvalidValue {
        /// Member index.
        index: u16,
        /// What was rejected.
        reason: &'static str,
    },
    /// A member that the schema guarantees stays embedded holds a `LINKS`
    /// array.
    UnexpectedLink {
        /// Member index.
        index: u16,
    },
    /// The `TABLE`'s `struct_id` is specified and differs from the schema's.
    StructIdMismatch,
    /// The value needs a schema feature this runtime does not implement.
    Unsupported(&'static str),
}

impl Error {
    /// Rewrites a per-member error to `index`.
    ///
    /// Errors that are not member-scoped are returned unchanged. Struct-level
    /// accessors use this so a failure is reported against the member the
    /// caller asked for.
    pub const fn at(self, index: u16) -> Self {
        match self {
            Self::MissingRequired { .. } => Self::MissingRequired { index },
            Self::WrongArrayType { .. } => Self::WrongArrayType { index },
            Self::CountOutOfRange { .. } => Self::CountOutOfRange { index },
            Self::IntegerTooWide { .. } => Self::IntegerTooWide { index },
            Self::BadStride { .. } => Self::BadStride { index },
            Self::InvalidValue { reason, .. } => Self::InvalidValue { index, reason },
            Self::UnexpectedLink { .. } => Self::UnexpectedLink { index },
            other => other,
        }
    }

    /// A stable, human-readable description.
    pub const fn as_str(&self) -> &'static str {
        match self {
            Self::Codec(err) => err.as_str(),
            Self::MissingRequired { .. } => "required member is missing",
            Self::WrongArrayType { .. } => "wrong array type for member",
            Self::CountOutOfRange { .. } => "count out of range",
            Self::IntegerTooWide { .. } => "integer too wide",
            Self::BadStride { .. } => "bad stride",
            Self::InvalidValue { reason, .. } => reason,
            Self::UnexpectedLink { .. } => "unexpected link",
            Self::StructIdMismatch => "struct_id mismatch",
            Self::Unsupported(reason) => reason,
        }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Codec(err) => write!(f, "{err}"),
            Self::MissingRequired { index } => {
                write!(f, "required member @{index} is missing")
            }
            Self::WrongArrayType { index } => {
                write!(f, "member @{index} has the wrong array type")
            }
            Self::CountOutOfRange { index } => {
                write!(f, "member @{index} has a count out of range")
            }
            Self::IntegerTooWide { index } => {
                write!(f, "member @{index} holds a too-wide compact integer")
            }
            Self::BadStride { index } => {
                write!(f, "member @{index} has a bad stride")
            }
            Self::InvalidValue { index, reason } => {
                write!(f, "member @{index} has an invalid value: {reason}")
            }
            Self::UnexpectedLink { index } => {
                write!(f, "member @{index} is not outlinkable but holds a link")
            }
            Self::StructIdMismatch => f.write_str("struct_id mismatch"),
            Self::Unsupported(reason) => f.write_str(reason),
        }
    }
}

impl core::error::Error for Error {
    fn source(&self) -> Option<&(dyn core::error::Error + 'static)> {
        match self {
            Self::Codec(err) => Some(err),
            _ => None,
        }
    }
}

impl From<DecodeError> for Error {
    fn from(err: DecodeError) -> Self {
        Self::Codec(err)
    }
}

/// Failure while resolving an outlink.
///
/// This mirrors [`crate::codec::FollowError`], which cannot express a schema
/// violation of the fetched block.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum ResolveError {
    /// The fetched bytes do not hash to the link's digest.
    DigestMismatch,
    /// The fetched bytes are not a valid block.
    Decode(DecodeError),
    /// The block is valid but does not fit the link: wrong array type, or an
    /// element count that differs from the link's limit.
    Mismatch(&'static str),
    /// The block parsed but violates the schema.
    Schema(Error),
}

impl ResolveError {
    /// A stable, human-readable description.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::DigestMismatch => "digest mismatch",
            Self::Decode(err) => err.as_str(),
            Self::Mismatch(reason) => reason,
            Self::Schema(err) => err.as_str(),
        }
    }
}

impl fmt::Display for ResolveError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::DigestMismatch => f.write_str("digest mismatch"),
            Self::Decode(err) => write!(f, "{err}"),
            Self::Mismatch(reason) => f.write_str(reason),
            Self::Schema(err) => write!(f, "{err}"),
        }
    }
}

impl core::error::Error for ResolveError {
    fn source(&self) -> Option<&(dyn core::error::Error + 'static)> {
        match self {
            Self::Decode(err) => Some(err),
            Self::Schema(err) => Some(err),
            _ => None,
        }
    }
}

impl From<DecodeError> for ResolveError {
    fn from(err: DecodeError) -> Self {
        Self::Decode(err)
    }
}

impl From<Error> for ResolveError {
    fn from(err: Error) -> Self {
        Self::Schema(err)
    }
}

impl From<FollowError> for ResolveError {
    fn from(err: FollowError) -> Self {
        match err {
            FollowError::DigestMismatch => Self::DigestMismatch,
            FollowError::Decode(err) => Self::Decode(err),
            FollowError::Mismatch(reason) => Self::Mismatch(reason),
            FollowError::IndexOutOfRange => Self::Mismatch("link index out of range"),
            FollowError::Missing => Self::Mismatch("missing block"),
        }
    }
}

#[cfg(test)]
mod tests {
    extern crate alloc;

    use alloc::string::ToString;

    use super::{Error, ResolveError};
    use crate::codec::DecodeError;

    #[test]
    fn member_errors_are_rewritten_and_others_kept() {
        assert_eq!(
            Error::MissingRequired { index: 0 }.at(7),
            Error::MissingRequired { index: 7 }
        );
        assert_eq!(
            Error::InvalidValue {
                index: 1,
                reason: "invalid utf8"
            }
            .at(9),
            Error::InvalidValue {
                index: 9,
                reason: "invalid utf8"
            }
        );
        assert_eq!(Error::StructIdMismatch.at(3), Error::StructIdMismatch);
        assert_eq!(
            Error::Unsupported("link trees").at(3),
            Error::Unsupported("link trees")
        );
        assert_eq!(
            Error::Codec(DecodeError::length("truncated header")).at(3),
            Error::Codec(DecodeError::length("truncated header"))
        );
    }

    #[test]
    fn display_and_sources() {
        assert_eq!(
            Error::MissingRequired { index: 2 }.to_string(),
            "required member @2 is missing"
        );
        assert_eq!(
            Error::Codec(DecodeError::length("truncated header")).to_string(),
            "truncated header"
        );
        assert_eq!(Error::StructIdMismatch.to_string(), "struct_id mismatch");
        assert_eq!(
            Error::InvalidValue {
                index: 1,
                reason: "invalid utf8"
            }
            .as_str(),
            "invalid utf8"
        );
        assert!(core::error::Error::source(&Error::StructIdMismatch).is_none());
        assert!(core::error::Error::source(&Error::Codec(DecodeError::length("x"))).is_some());

        assert_eq!(ResolveError::DigestMismatch.to_string(), "digest mismatch");
        assert_eq!(
            ResolveError::Mismatch("wrong block type").to_string(),
            "wrong block type"
        );
        assert_eq!(
            ResolveError::Schema(Error::StructIdMismatch).to_string(),
            "struct_id mismatch"
        );
        assert_eq!(
            ResolveError::from(Error::StructIdMismatch),
            ResolveError::Schema(Error::StructIdMismatch)
        );
        assert_eq!(
            ResolveError::from(DecodeError::length("truncated header")),
            ResolveError::Decode(DecodeError::length("truncated header"))
        );
    }
}
