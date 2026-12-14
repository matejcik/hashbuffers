//! Strings: `utf8<..>`, `utf8<N>`, `utf8<..N>`, and the `string` alias.
//!
//! A string is a `DATA` array of UTF-8 bytes. Its range counts *bytes*, not
//! characters. A list of strings is a `TABLE` of `DATA` elements.
//!
//! Whether a string member may be outlinked follows the schema's rule: it is
//! outlinkable unless the schema marks it `inline` or its maximum encoded size
//! is statically known to be at most
//! [`OUTLINK_THRESHOLD`](super::OUTLINK_THRESHOLD) bytes. That decision is
//! already made by codegen when it picks a getter type, but the runtime applies
//! the same rule to list elements, where there is no per-element `inline`.

use super::error::Error;
use super::list::{StrList, StrListEmbedded};
use super::range::Range;
use super::resolve::SchemaType;
use super::scalar::{check_unit_stride, data_of};
use super::{member, OUTLINK_THRESHOLD};
use crate::codec::{Array, EntryType, Table};

/// Error reason for bytes that are not well-formed UTF-8.
pub const INVALID_UTF8: &str = "invalid utf8";

/// The schema family of a single string.
///
/// `MIN..=MAX` is the allowed byte length; `MAX == u32::MAX` is `utf8<..>`.
pub struct Utf8<const MIN: u32, const MAX: u32>;

impl<const MIN: u32, const MAX: u32> SchemaType for Utf8<MIN, MAX> {
    type View<'a> = &'a str;

    const LEAF: EntryType = EntryType::DATA;
    const RANGE: Range = Range::new(MIN, MAX);

    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error> {
        let data = data_of(array)?;
        check_unit_stride(data)?;
        let bytes = data.bytes();
        if !Self::RANGE.contains(bytes.len() as u32) {
            return Err(Error::CountOutOfRange { index: 0 });
        }
        core::str::from_utf8(bytes.as_slice()).map_err(|_| Error::InvalidValue {
            index: 0,
            reason: INVALID_UTF8,
        })
    }
}

impl<const MIN: u32, const MAX: u32> Clone for Utf8<MIN, MAX> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<const MIN: u32, const MAX: u32> Copy for Utf8<MIN, MAX> {}

impl<const MIN: u32, const MAX: u32> core::fmt::Debug for Utf8<MIN, MAX> {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        write!(f, "Utf8<{MIN}, {MAX}>")
    }
}

/// The schema family of a list of strings whose elements may be outlinked.
///
/// `MIN..=MAX` counts elements; `EMIN..=EMAX` is each element's byte range.
pub struct StrListOf<const MIN: u32, const MAX: u32, const EMIN: u32, const EMAX: u32>;

impl<const MIN: u32, const MAX: u32, const EMIN: u32, const EMAX: u32> SchemaType
    for StrListOf<MIN, MAX, EMIN, EMAX>
{
    type View<'a> = StrList<'a, EMIN, EMAX>;

    const LEAF: EntryType = EntryType::TABLE;
    const RANGE: Range = Range::new(MIN, MAX);

    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error> {
        let table = string_table(array, Self::RANGE)?;
        for index in 0..table.len() {
            let slot = table.slot(index).expect("index is in range");
            member::resolvable_from_slot::<Utf8<EMIN, EMAX>>(slot)
                .map_err(|err| err.at(index as u16))?;
        }
        Ok(StrList::new(table))
    }
}

/// The schema family of a list of strings whose elements must stay embedded.
///
/// This is the family of a list of statically short strings, such as
/// `utf8<10><..4>`. Such an element is not outlinkable, so a `LINKS` entry is a
/// schema violation.
pub struct EmbeddedStrListOf<const MIN: u32, const MAX: u32, const EMIN: u32, const EMAX: u32>;

impl<const MIN: u32, const MAX: u32, const EMIN: u32, const EMAX: u32> SchemaType
    for EmbeddedStrListOf<MIN, MAX, EMIN, EMAX>
{
    type View<'a> = StrListEmbedded<'a>;

    const LEAF: EntryType = EntryType::TABLE;
    const RANGE: Range = Range::new(MIN, MAX);

    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error> {
        let table = string_table(array, Self::RANGE)?;
        for index in 0..table.len() {
            let slot = table.slot(index).expect("index is in range");
            member::embedded_from_slot::<Utf8<EMIN, EMAX>>(slot)
                .map_err(|err| err.at(index as u16))?;
        }
        Ok(StrListEmbedded::new(table))
    }
}

/// Returns the `TABLE` of a string list after checking its element count.
fn string_table<'a>(array: Array<'a>, range: Range) -> Result<Table<'a>, Error> {
    let table = array.as_table().ok_or(Error::WrongArrayType { index: 0 })?;
    if !range.contains(table.len() as u32) {
        return Err(Error::CountOutOfRange { index: 0 });
    }
    for index in 0..table.len() {
        if table.slot(index).expect("index is in range").is_null() {
            return Err(Error::InvalidValue {
                index: index as u16,
                reason: "list element is NULL",
            });
        }
    }
    Ok(table)
}

/// Whether a string with a maximum byte length of `max` can be outlinked.
///
/// A string whose maximum encoded size is known and small must stay embedded,
/// so it is not outlinkable. An unbounded string is always outlinkable.
pub const fn is_outlinkable(max: u32) -> bool {
    max > OUTLINK_THRESHOLD
}

#[cfg(test)]
mod tests {
    extern crate alloc;

    use super::*;
    use crate::codec::{EntryType, NESTING_DEPTH_MAX, SIZE_MAX};
    use crate::schema::fixtures::{embedded_data, parse_table, table_of};
    use crate::schema::range::UNBOUNDED;
    use crate::schema::resolve::Resolvable;

    fn open_utf8<const MIN: u32, const MAX: u32>(bytes: &[u8]) -> Result<&str, Error> {
        <Utf8<MIN, MAX> as SchemaType>::open(embedded_data(bytes))
    }

    #[test]
    fn utf8_validates_bytes_range_and_encoding() {
        assert_eq!(open_utf8::<0, UNBOUNDED>(b"hello"), Ok("hello"));
        assert_eq!(open_utf8::<0, UNBOUNDED>(b""), Ok(""));
        assert_eq!(open_utf8::<5, 5>(b"hello"), Ok("hello"));
        assert_eq!(
            open_utf8::<5, 5>(b"hell"),
            Err(Error::CountOutOfRange { index: 0 })
        );
        assert_eq!(
            open_utf8::<0, 3>(b"hello"),
            Err(Error::CountOutOfRange { index: 0 })
        );
        // 0xff is never a valid UTF-8 byte.
        assert_eq!(
            open_utf8::<0, UNBOUNDED>(&[0xff]),
            Err(Error::InvalidValue {
                index: 0,
                reason: INVALID_UTF8
            })
        );
        // A truncated two-byte sequence.
        assert_eq!(
            open_utf8::<0, UNBOUNDED>(&[0xc3]),
            Err(Error::InvalidValue {
                index: 0,
                reason: INVALID_UTF8
            })
        );
        // Multi-byte characters count as bytes, not characters.
        assert_eq!(open_utf8::<2, 2>("é".as_bytes()), Ok("é"));
        assert_eq!(
            open_utf8::<1, 1>("é".as_bytes()),
            Err(Error::CountOutOfRange { index: 0 })
        );
    }

    #[test]
    fn utf8_rejects_wrong_arrays_and_strides() {
        assert_eq!(
            <Utf8<0, UNBOUNDED> as SchemaType>::open(Array::Table(Table::empty())),
            Err(Error::WrongArrayType { index: 0 })
        );
        let wide =
            crate::codec::Data::new(crate::codec::SizeMaxSlice::new(b"ab").unwrap(), 2).unwrap();
        assert_eq!(
            <Utf8<0, UNBOUNDED> as SchemaType>::open(Array::Data(wide)).err(),
            Some(Error::BadStride { index: 0 })
        );
    }

    #[test]
    fn outlinkability_rule() {
        assert!(!is_outlinkable(0));
        assert!(!is_outlinkable(1));
        assert!(!is_outlinkable(OUTLINK_THRESHOLD));
        assert!(is_outlinkable(OUTLINK_THRESHOLD + 1));
        assert!(is_outlinkable(256));
        assert!(is_outlinkable(u32::MAX));
        assert_eq!(OUTLINK_THRESHOLD, 36);
    }

    #[test]
    fn string_lists_accept_embedded_and_linked_elements() {
        // Two embedded strings.
        let payload = table_of(&[(EntryType::DATA, b"ab"), (EntryType::DATA, b"cde")]);
        let table = parse_table(&payload);
        let list =
            <StrListOf<2, 2, 0, UNBOUNDED> as SchemaType>::open(Array::Table(table)).unwrap();
        assert_eq!(list.len(), 2);
        match list.get(0).unwrap() {
            Resolvable::Ready(value) => assert_eq!(value, "ab"),
            _ => panic!("expected an embedded element"),
        }
        match list.get(1).unwrap() {
            Resolvable::Ready(value) => assert_eq!(value, "cde"),
            _ => panic!("expected an embedded element"),
        }
        assert_eq!(list.iter().count(), 2);
        assert_eq!(list.table().len(), 2);
        assert!(alloc::format!("{list:?}").contains("StrList"));
        let copy = list;
        assert_eq!(copy.len(), 2);

        // A single-link element.
        let mut link = [0u8; 36];
        link[..32].copy_from_slice(&[5u8; 32]);
        link[32..].copy_from_slice(&3u32.to_le_bytes());
        let payload = table_of(&[(EntryType::LINKS, &link)]);
        let table = parse_table(&payload);
        let list =
            <StrListOf<1, 1, 0, UNBOUNDED> as SchemaType>::open(Array::Table(table)).unwrap();
        match list.get(0).unwrap() {
            Resolvable::Link(outlink) => {
                assert_eq!(outlink.digest(), [5u8; 32]);
                assert_eq!(outlink.limit(), 3);
            }
            _ => panic!("expected a link"),
        }
    }

    #[test]
    fn string_lists_validate_elements() {
        // Element byte count outside the element range.
        let payload = table_of(&[(EntryType::DATA, b"toolong")]);
        let table = parse_table(&payload);
        assert_eq!(
            <StrListOf<0, 4, 0, 3> as SchemaType>::open(Array::Table(table)).err(),
            Some(Error::CountOutOfRange { index: 0 })
        );

        // Element count outside the list range.
        let payload = table_of(&[(EntryType::DATA, b"a")]);
        let table = parse_table(&payload);
        assert_eq!(
            <StrListOf<2, 4, 0, 3> as SchemaType>::open(Array::Table(table)).err(),
            Some(Error::CountOutOfRange { index: 0 })
        );

        // Invalid UTF-8 in an element.
        let payload = table_of(&[(EntryType::DATA, &[0xff])]);
        let table = parse_table(&payload);
        assert_eq!(
            <StrListOf<0, 4, 0, 3> as SchemaType>::open(Array::Table(table)).err(),
            Some(Error::InvalidValue {
                index: 0,
                reason: INVALID_UTF8
            })
        );

        // A NULL element.
        let payload = [2, 0];
        let table = parse_table(&payload);
        assert_eq!(
            <StrListOf<0, 4, 0, 3> as SchemaType>::open(Array::Table(table)).err(),
            Some(Error::InvalidValue {
                index: 0,
                reason: "list element is NULL"
            })
        );

        // Wrong array type.
        assert_eq!(
            <StrListOf<0, 4, 0, 3> as SchemaType>::open(embedded_data(b"x")).err(),
            Some(Error::WrongArrayType { index: 0 })
        );
    }

    #[test]
    fn embedded_string_lists_reject_links() {
        let mut link = [0u8; 36];
        link[32..].copy_from_slice(&1u32.to_le_bytes());
        let payload = table_of(&[(EntryType::LINKS, &link)]);
        let table = parse_table(&payload);
        assert_eq!(
            <EmbeddedStrListOf<0, 4, 0, 36> as SchemaType>::open(Array::Table(table)).err(),
            Some(Error::UnexpectedLink { index: 0 })
        );

        let payload = table_of(&[(EntryType::DATA, b"short")]);
        let table = parse_table(&payload);
        let list =
            <EmbeddedStrListOf<1, 1, 0, 36> as SchemaType>::open(Array::Table(table)).unwrap();
        assert_eq!(list.len(), 1);
        assert_eq!(list.get(0), Some("short"));
        assert!(list.get(1).is_none());
        assert_eq!(
            list.iter().collect::<alloc::vec::Vec<_>>(),
            alloc::vec!["short"]
        );
        assert_eq!(list.table().len(), 1);
        assert!(alloc::format!("{list:?}").contains("StrListEmbedded"));
        let copy = list;
        assert_eq!(copy.len(), 1);
        assert_eq!(StrListEmbedded::empty().len(), 0);
        assert_eq!(StrList::<0, 36>::empty().len(), 0);
    }

    #[test]
    fn empty_string_lists_are_valid() {
        let table = Table::empty();
        let list = <StrListOf<0, 4, 0, 3> as SchemaType>::open(Array::Table(table)).unwrap();
        assert_eq!(list.len(), 0);
        assert!(list.is_empty());
        assert!(list.get(0).is_none());
        assert_eq!(list.iter().count(), 0);
        let _ = SIZE_MAX;
        let _ = NESTING_DEPTH_MAX;
    }
}
