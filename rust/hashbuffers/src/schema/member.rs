//! Member validation and accessor helpers.
//!
//! Generated struct accessors are one call into this module each. A helper
//! validates one member against its schema family and returns the decoded
//! view; `open` propagates the error, while the accessor re-runs the same call
//! and unwraps it, because `open` has already validated every member.
//!
//! The helpers also own the three shapes a member can have on the wire:
//!
//! * an absent member: the entry is `NULL`, or its index is past the end of the
//!   table, which the spec says is the same thing;
//! * an embedded array;
//! * a `LINKS` array, which is only legal for an outlinkable member.

use super::error::Error;
use super::resolve::{Outlink, Resolvable, SchemaType};
use crate::codec::table::StructId;
use crate::codec::{Block, EntryType, Slot, Table};

/// Checks a table's `struct_id` against the schema's.
///
/// An embedded table carries no id, so [`StructId::Unspecified`] always passes:
/// the spec only requires the id to match when it is present.
///
/// # Errors
///
/// Returns [`Error::StructIdMismatch`] when the table names an id that the
/// struct does not declare.
pub fn check_struct_id(struct_id: StructId, expected: Option<u16>) -> Result<(), Error> {
    match struct_id {
        StructId::Unspecified => Ok(()),
        StructId::Specified(id) if Some(id) == expected => Ok(()),
        StructId::Specified(_) | StructId::Reserved(_) => Err(Error::StructIdMismatch),
    }
}

/// Parses a block and returns its `TABLE` payload.
///
/// # Errors
///
/// Returns [`Error::Codec`] when the block is malformed, and
/// [`Error::WrongArrayType`] when it is not a `TABLE` block.
pub fn decode_table(block: &[u8]) -> Result<Table<'_>, Error> {
    let block = Block::parse(block)?;
    block
        .array()
        .as_table()
        .ok_or(Error::WrongArrayType { index: 0 })
}

/// Returns the slot for `index`, treating an index past the end as `NULL`.
fn slot_of<'a>(table: &Table<'a>, index: u16) -> Option<Slot<'a>> {
    let slot = table.slot(usize::from(index))?;
    if slot.is_null() {
        None
    } else {
        Some(slot)
    }
}

/// Validates a required member and returns its value.
///
/// # Errors
///
/// Returns [`Error::MissingRequired`] when the member is `NULL` or absent, or
/// the family's error when the embedded array is invalid.
pub fn required<'a, T: SchemaType>(table: &Table<'a>, index: u16) -> Result<T::View<'a>, Error> {
    match slot_of(table, index) {
        None => Err(Error::MissingRequired { index }),
        Some(slot) => embedded_from_slot::<T>(slot).map_err(|err| err.at(index)),
    }
}

/// Validates an optional member, returning `None` when it is absent.
///
/// # Errors
///
/// Returns the family's error when the embedded array is invalid.
pub fn optional<'a, T: SchemaType>(
    table: &Table<'a>,
    index: u16,
) -> Result<Option<T::View<'a>>, Error> {
    match slot_of(table, index) {
        None => Ok(None),
        Some(slot) => embedded_from_slot::<T>(slot)
            .map(Some)
            .map_err(|err| err.at(index)),
    }
}

/// Validates a member with a default value, returning the default when absent.
///
/// `default` is the schema's default for a scalar or string member, and the
/// empty view (for example [`ScalarList::empty`](super::ScalarList::empty)) for
/// a list with `default=empty`.
///
/// # Errors
///
/// Returns the family's error when a present member is invalid.
pub fn with_default<'a, T: SchemaType>(
    table: &Table<'a>,
    index: u16,
    default: T::View<'a>,
) -> Result<T::View<'a>, Error> {
    Ok(optional::<T>(table, index)?.unwrap_or(default))
}

/// Validates a required outlinkable member.
///
/// The value is either embedded in this table or in a linked block, so the
/// caller gets a [`Resolvable`].
///
/// # Errors
///
/// Returns [`Error::MissingRequired`] when the member is absent,
/// [`Error::CountOutOfRange`] when a `LINKS` entry's element count is outside
/// the schema's range, or the family's error when the embedded array is
/// invalid.
pub fn required_resolvable<'a, T: SchemaType>(
    table: &Table<'a>,
    index: u16,
) -> Result<Resolvable<'a, T>, Error> {
    match slot_of(table, index) {
        None => Err(Error::MissingRequired { index }),
        Some(slot) => resolvable_from_slot::<T>(slot).map_err(|err| err.at(index)),
    }
}

/// Validates an optional outlinkable member.
///
/// # Errors
///
/// Returns the same errors as [`required_resolvable`], except that an absent
/// member yields `Ok(None)`.
pub fn optional_resolvable<'a, T: SchemaType>(
    table: &Table<'a>,
    index: u16,
) -> Result<Option<Resolvable<'a, T>>, Error> {
    match slot_of(table, index) {
        None => Ok(None),
        Some(slot) => resolvable_from_slot::<T>(slot)
            .map(Some)
            .map_err(|err| err.at(index)),
    }
}

/// Validates an outlinkable member with a default value.
///
/// An absent member yields `Ready(default)`; a present one yields whatever the
/// entry holds.
///
/// # Errors
///
/// Returns the same errors as [`required_resolvable`], except for an absent
/// member.
pub fn with_default_resolvable<'a, T: SchemaType>(
    table: &Table<'a>,
    index: u16,
    default: T::View<'a>,
) -> Result<Resolvable<'a, T>, Error> {
    Ok(optional_resolvable::<T>(table, index)?.unwrap_or(Resolvable::Ready(default)))
}

/// Validates a slot that must hold an embedded (never linked) value.
///
/// # Errors
///
/// Returns [`Error::UnexpectedLink`] for a `LINKS` entry, which the schema
/// forbids for a non-outlinkable member, or the family's error when the array
/// is invalid.
pub(crate) fn embedded_from_slot<'a, T: SchemaType>(slot: Slot<'a>) -> Result<T::View<'a>, Error> {
    if slot.entry.type_() == EntryType::LINKS {
        return Err(Error::UnexpectedLink { index: 0 });
    }
    let array = slot.array().ok_or(Error::WrongArrayType { index: 0 })?;
    T::open(array)
}

/// Validates a slot that may hold either an embedded value or a link.
///
/// A one-link `LINKS` array becomes [`Resolvable::Link`]; an array with more
/// links — a link tree — becomes [`Resolvable::Tree`], because trees cannot be
/// resolved yet.
///
/// # Errors
///
/// Returns [`Error::CountOutOfRange`] when the link's element limit is outside
/// the schema's range, or the family's error when the embedded array is
/// invalid.
pub(crate) fn resolvable_from_slot<'a, T: SchemaType>(
    slot: Slot<'a>,
) -> Result<Resolvable<'a, T>, Error> {
    if slot.entry.type_() != EntryType::LINKS {
        return embedded_from_slot::<T>(slot).map(Resolvable::Ready);
    }
    let links = slot
        .array()
        .and_then(|array| array.as_links())
        .ok_or(Error::WrongArrayType { index: 0 })?;
    // Following links is not part of validation, so only the element count is
    // checked here; the schema checks run when the caller resolves.
    if !T::RANGE.contains(links.element_count()) {
        return Err(Error::CountOutOfRange { index: 0 });
    }
    Ok(match links.len() {
        1 => Resolvable::Link(Outlink::new(*links.get(0).expect("one link"))),
        _ => Resolvable::Tree(links),
    })
}

#[cfg(test)]
mod tests {
    extern crate alloc;

    use super::*;
    use crate::codec::{Entry, SizeMaxSlice, Table, NESTING_DEPTH_MAX};
    use crate::schema::fixtures::{block_of, TestInner, TestWide};
    use crate::schema::range::UNBOUNDED;
    use crate::schema::scalar::ScalarOf;

    /// Builds a table whose entries point at `spans` in order.
    fn table_of(spans: &[(EntryType, &[u8])]) -> alloc::vec::Vec<u8> {
        let mut entries = alloc::vec::Vec::new();
        let mut heap = alloc::vec::Vec::new();
        let mut offset = 2 * spans.len();
        for (entry_type, bytes) in spans {
            entries.extend_from_slice(&Entry::new(*entry_type, offset as u16).unwrap().to_bytes());
            heap.extend_from_slice(bytes);
            offset += bytes.len();
        }
        entries.extend_from_slice(&heap);
        entries
    }

    fn parse_table(bytes: &[u8]) -> Table<'_> {
        Table::parse(
            SizeMaxSlice::new(bytes).expect("fits"),
            NESTING_DEPTH_MAX,
            None,
        )
        .expect("valid table")
    }

    #[test]
    fn struct_id_rules() {
        assert_eq!(check_struct_id(StructId::Unspecified, Some(7)), Ok(()));
        assert_eq!(check_struct_id(StructId::Unspecified, None), Ok(()));
        assert_eq!(check_struct_id(StructId::Specified(7), Some(7)), Ok(()));
        assert_eq!(
            check_struct_id(StructId::Specified(8), Some(7)),
            Err(Error::StructIdMismatch)
        );
        assert_eq!(
            check_struct_id(StructId::Specified(7), None),
            Err(Error::StructIdMismatch)
        );
        assert_eq!(
            check_struct_id(StructId::Reserved(0xff00), None),
            Err(Error::StructIdMismatch)
        );
    }

    #[test]
    fn required_and_optional_shapes() {
        // @0 = 42 embedded, @1 absent (past the end)
        let bytes = table_of(&[(EntryType::DATA, &[42])]);
        let table = parse_table(&bytes);
        assert_eq!(required::<ScalarOf<u8>>(&table, 0), Ok(42));
        assert_eq!(
            required::<ScalarOf<u8>>(&table, 1),
            Err(Error::MissingRequired { index: 1 })
        );
        assert_eq!(optional::<ScalarOf<u8>>(&table, 0), Ok(Some(42)));
        assert_eq!(optional::<ScalarOf<u8>>(&table, 1), Ok(None));
        assert_eq!(optional::<ScalarOf<u8>>(&table, 9), Ok(None));
    }

    #[test]
    fn null_entry_is_absent() {
        // One NULL entry, so index 0 exists but holds nothing.
        let payload = [2, 0];
        let table = parse_table(&payload);
        assert_eq!(table.len(), 1);
        assert_eq!(
            required::<ScalarOf<u8>>(&table, 0),
            Err(Error::MissingRequired { index: 0 })
        );
        assert_eq!(optional::<ScalarOf<u8>>(&table, 0), Ok(None));
    }

    #[test]
    fn default_is_used_when_absent() {
        let payload = [2, 0];
        let table = parse_table(&payload);
        assert_eq!(with_default::<ScalarOf<u8>>(&table, 0, 7), Ok(7));

        let bytes = table_of(&[(EntryType::DATA, &[9])]);
        let table = parse_table(&bytes);
        assert_eq!(with_default::<ScalarOf<u8>>(&table, 0, 7), Ok(9));
    }

    #[test]
    fn errors_carry_the_member_index() {
        // @2 is a two-byte compact integer, too wide for a u8.
        let bytes = table_of(&[
            (EntryType::DATA, &[1]),
            (EntryType::DATA, &[1]),
            (EntryType::DATA, &[1, 1]),
        ]);
        let table = parse_table(&bytes);
        assert_eq!(
            required::<ScalarOf<u8>>(&table, 2),
            Err(Error::IntegerTooWide { index: 2 })
        );
        assert_eq!(
            optional::<ScalarOf<u8>>(&table, 2),
            Err(Error::IntegerTooWide { index: 2 })
        );
    }

    #[test]
    fn links_are_rejected_in_non_outlinkable_members() {
        let mut link = [0u8; 36];
        link[32..].copy_from_slice(&1u32.to_le_bytes());
        let bytes = table_of(&[(EntryType::LINKS, &link)]);
        let table = parse_table(&bytes);
        assert_eq!(
            required::<ScalarOf<u8>>(&table, 0),
            Err(Error::UnexpectedLink { index: 0 })
        );
        assert_eq!(
            optional::<ScalarOf<u8>>(&table, 0),
            Err(Error::UnexpectedLink { index: 0 })
        );
    }

    #[test]
    fn one_link_becomes_a_resolvable_link() {
        let mut bytes = [0u8; 36];
        bytes[..32].copy_from_slice(&[3u8; 32]);
        bytes[32..].copy_from_slice(&2u32.to_le_bytes());
        let payload = table_of(&[(EntryType::LINKS, &bytes)]);
        let table = parse_table(&payload);
        let value = required_resolvable::<crate::schema::Utf8<0, UNBOUNDED>>(&table, 0).unwrap();
        match value {
            Resolvable::Link(link) => {
                assert_eq!(link.digest(), [3u8; 32]);
                assert_eq!(link.limit(), 2);
            }
            _ => panic!("expected a link"),
        }
        assert!(
            optional_resolvable::<crate::schema::Utf8<0, UNBOUNDED>>(&table, 0)
                .unwrap()
                .is_some()
        );
        assert!(
            optional_resolvable::<crate::schema::Utf8<0, UNBOUNDED>>(&table, 1)
                .unwrap()
                .is_none()
        );
        match with_default_resolvable::<crate::schema::Utf8<0, UNBOUNDED>>(&table, 1, "x") {
            Ok(Resolvable::Ready(value)) => assert_eq!(value, "x"),
            other => panic!("expected a ready default, got {other:?}"),
        }
    }

    #[test]
    fn link_count_must_fit_the_range() {
        let mut bytes = [0u8; 36];
        bytes[32..].copy_from_slice(&9u32.to_le_bytes());
        let payload = table_of(&[(EntryType::LINKS, &bytes)]);
        let table = parse_table(&payload);
        assert_eq!(
            required_resolvable::<crate::schema::Utf8<0, 4>>(&table, 0).err(),
            Some(Error::CountOutOfRange { index: 0 })
        );
    }

    #[test]
    fn multiple_links_become_a_tree() {
        let mut bytes = [0u8; 72];
        bytes[..32].copy_from_slice(&[1u8; 32]);
        bytes[32..36].copy_from_slice(&1u32.to_le_bytes());
        bytes[36..68].copy_from_slice(&[2u8; 32]);
        bytes[68..].copy_from_slice(&2u32.to_le_bytes());
        let payload = table_of(&[(EntryType::LINKS, &bytes)]);
        let table = parse_table(&payload);
        match required_resolvable::<crate::schema::Utf8<0, UNBOUNDED>>(&table, 0).unwrap() {
            Resolvable::Tree(links) => assert_eq!(links.len(), 2),
            _ => panic!("expected a tree"),
        }
    }

    #[test]
    fn open_enum_defaults_are_known_values() {
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        enum TestOpen {
            A,
            B,
        }

        impl crate::schema::Scalar for TestOpen {
            const WIDTH: usize = 1;
            const INVALID: &'static str = "unknown enum value";

            fn from_compact(bytes: &[u8]) -> Option<Self> {
                match crate::schema::scalar::compact_value(bytes, 1, false)? as u8 {
                    0 => Some(Self::A),
                    1 => Some(Self::B),
                    _ => None,
                }
            }

            fn from_fixed(bytes: &[u8]) -> Option<Self> {
                match crate::schema::scalar::fixed_value(bytes, 1)? as u8 {
                    0 => Some(Self::A),
                    1 => Some(Self::B),
                    _ => None,
                }
            }

            fn to_u64(self) -> u64 {
                match self {
                    Self::A => 0,
                    Self::B => 1,
                }
            }
        }

        type OpenTest = crate::schema::ScalarOf<crate::schema::Open<TestOpen>>;
        let default = crate::schema::Open::Known(TestOpen::A);

        // Absent: the getter fills in a known value, not a bare enum.
        let payload = [2, 0];
        let table = parse_table(&payload);
        assert_eq!(with_default::<OpenTest>(&table, 0, default), Ok(default));
        match with_default_resolvable::<OpenTest>(&table, 0, default) {
            Ok(Resolvable::Ready(value)) => assert_eq!(value, default),
            other => panic!("expected a ready default, got {other:?}"),
        }

        // Present: the encoded value wins, and unknown discriminants survive.
        let payload = table_of(&[(EntryType::DATA, &[7])]);
        let table = parse_table(&payload);
        assert_eq!(
            with_default::<OpenTest>(&table, 0, default),
            Ok(crate::schema::Open::Unknown(7))
        );
        let payload = table_of(&[(EntryType::DATA, &[1])]);
        let table = parse_table(&payload);
        assert_eq!(
            with_default::<OpenTest>(&table, 0, default),
            Ok(crate::schema::Open::Known(TestOpen::B))
        );
    }

    #[test]
    fn decode_table_checks_the_block_type() {
        let payload = table_of(&[(EntryType::DATA, &[0x2a])]);
        let block = block_of(&payload, 0xffff);
        let table = decode_table(&block).unwrap();
        assert_eq!(table.len(), 1);

        let data_block = [0x01, 0x60, 0x01, 0x00, 0x2a];
        assert_eq!(
            decode_table(&data_block).err(),
            Some(Error::WrongArrayType { index: 0 })
        );
        assert_eq!(
            decode_table(&[0, 0]).err(),
            Some(Error::Codec(crate::codec::DecodeError::length(
                "truncated header"
            )))
        );
    }

    #[test]
    fn wide_fixture_reads_every_shape() {
        // @0 u8 = 5, @1 absent, @2 default, @3 string "hey", @6 empty list,
        // @8 inner table with value 9.
        let inner = [0x02, 0x60, 9];
        let bytes = table_of(&[
            (EntryType::DATA, &[5]),
            (EntryType::NULL, &[]),
            (EntryType::NULL, &[]),
            (EntryType::DATA, b"hey"),
            (EntryType::NULL, &[]),
            (EntryType::NULL, &[]),
            (EntryType::DATA, &[]),
            (EntryType::NULL, &[]),
            (EntryType::TABLE, &inner),
            (EntryType::NULL, &[]),
            (EntryType::NULL, &[]),
        ]);
        let table = parse_table(&bytes);
        let wide = TestWide::open(table).unwrap();
        assert_eq!(wide.req_u8(), 5);
        assert_eq!(wide.opt_i16(), None);
        assert_eq!(wide.def_u32(), 7);
        assert_eq!(wide.req_str(), "hey");
        assert_eq!(wide.opt_str(), None);
        assert_eq!(wide.def_str(), "hi");
        assert_eq!(wide.nums().len(), 0);
        assert!(wide.maybe().is_none());
        assert_eq!(wide.inner().value(), 9);
        assert!(wide.opt_inner().is_none());
        assert_eq!(wide.flag(), None);
    }

    #[test]
    fn inner_fixture_checks_struct_id() {
        let payload = table_of(&[(EntryType::DATA, &[9])]);
        let block = block_of(&payload, 7);
        let table = decode_table(&block).unwrap();
        assert_eq!(TestInner::open(table).unwrap().value(), 9);

        // A block naming another struct id is rejected.
        let mut wrong = block.clone();
        wrong[2] = 8;
        wrong[3] = 0;
        let table = decode_table(&wrong).unwrap();
        assert_eq!(TestInner::open(table).err(), Some(Error::StructIdMismatch));
    }
}
