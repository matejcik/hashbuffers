//! Shared wire primitives: limits, errors, entries, and block headers.
//!
//! [`crate::codec::data`], [`crate::codec::table`], and [`crate::codec::links`]
//! implement the three array kinds. [`crate::codec::Block`] validates a whole
//! block and dispatches to them.

use core::fmt;

use zerocopy::{FromBytes, Immutable, IntoBytes, KnownLayout, Unaligned};

use super::error::ConstructionError;
use super::U16;

/// Number of bits occupied by the entry value.
const VALUE_BITS: u32 = 13;

/// Mask of the 13-bit entry value.
const VALUE_MASK: u16 = (1 << VALUE_BITS) - 1;

/// A 3-bit entry type.
///
/// All values with the high bit set (`0b100..=0b111`) are reserved.

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
#[repr(u8)]
pub enum EntryType {
    /// A `NULL` entry.
    NULL = 0b000,
    /// A `TABLE` entry.
    TABLE = 0b001,
    /// A `LINKS` entry.
    LINKS = 0b010,
    /// A `DATA` entry.
    DATA = 0b011,
    /// A reserved entry type.
    RESERVED(u8),
}

impl EntryType {
    /// Constructs an entry type from its raw 3-bit value.
    ///
    /// Higher bits are ignored, because callers extract the type from a tagged
    /// 16-bit entry.
    pub(super) const fn from_raw(raw: u8) -> Self {
        match raw & 0b111 {
            0b000 => Self::NULL,
            0b001 => Self::TABLE,
            0b010 => Self::LINKS,
            0b011 => Self::DATA,
            _ => Self::RESERVED(raw),
        }
    }

    /// Returns the raw 3-bit value.
    pub const fn raw(self) -> u8 {
        match self {
            Self::NULL => 0b000,
            Self::TABLE => 0b001,
            Self::LINKS => 0b010,
            Self::DATA => 0b011,
            Self::RESERVED(raw) => raw,
        }
    }

    /// Returns true for reserved types (`0b100..=0b111`).
    pub const fn is_reserved(self) -> bool {
        matches!(self, Self::RESERVED(_))
    }

    /// Returns true for the valid block types: `TABLE`, `LINKS`, `DATA`.
    pub const fn is_valid_block(self) -> bool {
        matches!(self, Self::TABLE | Self::LINKS | Self::DATA)
    }

    /// Returns true for types that a `LINKS` array may point at.
    pub const fn is_leaf(self) -> bool {
        matches!(self, Self::TABLE | Self::DATA)
    }

    /// Returns the type's name.
    pub const fn name(self) -> &'static str {
        match self {
            Self::NULL => "NULL",
            Self::TABLE => "TABLE",
            Self::LINKS => "LINKS",
            Self::DATA => "DATA",
            Self::RESERVED(_) => "RESERVED",
        }
    }
}

impl fmt::Display for EntryType {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.name())
    }
}

/// A decoded tagged 16-bit entry.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, Hash, FromBytes, IntoBytes, KnownLayout, Immutable, Unaligned,
)]
#[repr(transparent)]
pub struct Entry(U16);

impl Entry {
    /// Constructs an entry from a type and a 13-bit value.
    pub const fn new(entry_type: EntryType, value: u16) -> Result<Self, ConstructionError> {
        if value > VALUE_MASK {
            return Err(ConstructionError::too_large(
                "content size exceeds SIZE_MAX",
            ));
        }
        Ok(Self(U16::new(
            (entry_type.raw() as u16) << VALUE_BITS | value,
        )))
    }

    /// Decodes a tagged 16-bit integer.
    pub const fn from_raw(raw: u16) -> Self {
        Self(U16::new(raw))
    }

    /// Encodes the entry as a little-endian tagged 16-bit integer.
    pub const fn to_raw(self) -> u16 {
        self.0.get()
    }

    /// Decodes an entry from two little-endian bytes.
    pub fn from_bytes(bytes: [u8; 2]) -> Self {
        Self(U16::from_bytes(bytes))
    }

    /// Encodes the entry as two little-endian bytes.
    pub const fn to_bytes(self) -> [u8; 2] {
        self.to_raw().to_le_bytes()
    }

    /// Returns the entry type.
    pub const fn type_(self) -> EntryType {
        EntryType::from_raw((self.0.get() >> VALUE_BITS) as u8)
    }

    /// Returns the entry value.
    pub const fn value(self) -> u16 {
        self.0.get() & VALUE_MASK
    }
}

impl From<u16> for Entry {
    fn from(raw: u16) -> Self {
        Self::from_raw(raw)
    }
}

impl From<U16> for Entry {
    fn from(wire: U16) -> Self {
        Self::from_raw(wire.get())
    }
}

impl From<Entry> for u16 {
    fn from(entry: Entry) -> Self {
        entry.to_raw()
    }
}

#[cfg(test)]
mod tests {
    use super::{Entry, EntryType};

    #[test]
    fn entry_roundtrips_every_type_and_value() {
        for type_raw in 0..8 {
            let entry_type = EntryType::from_raw(type_raw);
            for value in [0, 1, 42, 0x1fff] {
                let entry = Entry::new(entry_type, value).unwrap();
                let raw = entry.to_raw();
                assert_eq!(raw, Entry::from_raw(raw).to_raw());
                assert_eq!(Entry::from_raw(raw), entry);
                assert_eq!(entry.to_bytes(), raw.to_le_bytes());
            }
        }
    }

    #[test]
    fn entry_type_classification() {
        assert!(!EntryType::NULL.is_reserved());
        assert!(EntryType::TABLE.is_valid_block());
        assert!(EntryType::LINKS.is_valid_block());
        assert!(EntryType::DATA.is_valid_block());
        assert!(!EntryType::NULL.is_valid_block());
        assert!(EntryType::DATA.is_leaf());
        assert!(EntryType::TABLE.is_leaf());
        assert!(!EntryType::LINKS.is_leaf());
        for raw in 4..=7 {
            let reserved = EntryType::from_raw(raw);
            assert!(reserved.is_reserved());
            assert!(!reserved.is_valid_block());
            assert!(!reserved.is_leaf());
        }
    }
}
