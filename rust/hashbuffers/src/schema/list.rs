//! List views over `DATA` and `TABLE` arrays.
//!
//! A list of fixed-width elements (integers, `bool`, enums) is a `DATA` array
//! whose stride is the element width. A list of strings or a list of structs is
//! a `TABLE` whose entries are `DATA` or `TABLE` elements.
//!
//! Whether a `TABLE` element may be a single-link `LINKS` array instead of an
//! embedded element depends on the schema's outlinkability rule. Elements that
//! may be linked come back as [`Resolvable`]; elements that must stay embedded
//! come back as the view type directly, which is why a list of short strings
//! has its own view type ([`StrListEmbedded`]).

use core::marker::PhantomData;

use super::error::Error;
use super::member;
use super::range::Range;
use super::resolve::{Resolvable, SchemaType};
use super::scalar::Scalar;
use super::string::Utf8;
use crate::codec::{Array, Data, EntryType, Table};

/// A list of fixed-width scalars.
///
/// The view is infallible: [`SchemaType::open`] has already checked the stride,
/// the element count, and every element's value.
pub struct ScalarList<'a, T: Scalar> {
    data: Data<'a>,
    _t: PhantomData<T>,
}

impl<'a, T: Scalar> ScalarList<'a, T> {
    /// Wraps a validated `DATA` array whose stride is `T::WIDTH`.
    pub(crate) const fn new(data: Data<'a>) -> Self {
        Self {
            data,
            _t: PhantomData,
        }
    }

    /// Returns an empty list.
    pub const fn empty() -> Self {
        Self::new(Data::empty(T::WIDTH as u16))
    }

    /// Returns the number of elements.
    pub const fn len(&self) -> usize {
        self.data.len()
    }

    /// Returns true when the list has no elements.
    pub const fn is_empty(&self) -> bool {
        self.data.is_empty()
    }

    /// Returns element `index`, or `None` when it is out of range.
    pub fn get(&self, index: usize) -> Option<T> {
        self.data.get(index).and_then(T::from_fixed)
    }

    /// Iterates over the elements.
    pub fn iter(&self) -> impl Iterator<Item = T> + '_ {
        (0..self.len()).filter_map(move |index| self.get(index))
    }

    /// Returns the underlying array.
    pub const fn data(&self) -> Data<'a> {
        self.data
    }
}

impl<'a> ScalarList<'a, u8> {
    /// Returns the elements as bytes.
    ///
    /// A `u8` list is a byte string, so its stride is 1 and its payload is
    /// already the answer.
    pub const fn as_bytes(&self) -> &'a [u8] {
        self.data.bytes().as_slice()
    }
}

impl<T: Scalar> Clone for ScalarList<'_, T> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<T: Scalar> Copy for ScalarList<'_, T> {}

impl<T: Scalar> core::fmt::Debug for ScalarList<'_, T> {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("ScalarList")
            .field("len", &self.len())
            .field("data", &self.data)
            .finish()
    }
}

/// A list of structs.
///
/// Each entry of the `TABLE` is either an embedded element `TABLE` or a
/// single-link `LINKS` array pointing at one, so items are [`Resolvable`].
pub struct StructList<'a, S: SchemaType> {
    table: Table<'a>,
    _s: PhantomData<S>,
}

impl<'a, S: SchemaType> StructList<'a, S> {
    /// Wraps a validated `TABLE`.
    pub(crate) const fn new(table: Table<'a>) -> Self {
        Self {
            table,
            _s: PhantomData,
        }
    }

    /// Returns an empty list.
    pub const fn empty() -> Self {
        Self::new(Table::empty())
    }

    /// Returns the number of elements.
    pub const fn len(&self) -> usize {
        self.table.len()
    }

    /// Returns true when the list has no elements.
    pub const fn is_empty(&self) -> bool {
        self.table.is_empty()
    }

    /// Returns element `index`, or `None` when it is out of range.
    ///
    /// # Panics
    ///
    /// Panics when the block was not validated by [`SchemaType::open`], which
    /// guarantees that every element is present and valid.
    pub fn get(&self, index: usize) -> Option<Resolvable<'a, S>> {
        let slot = self.table.slot(index)?;
        if slot.is_null() {
            return None;
        }
        Some(member::resolvable_from_slot::<S>(slot).expect("validated by open"))
    }

    /// Iterates over the elements.
    pub fn iter(&self) -> impl Iterator<Item = Resolvable<'a, S>> + '_ {
        (0..self.len()).filter_map(move |index| self.get(index))
    }

    /// Returns the underlying array.
    pub const fn table(&self) -> Table<'a> {
        self.table
    }
}

impl<S: SchemaType> Clone for StructList<'_, S> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<S: SchemaType> Copy for StructList<'_, S> {}

impl<S: SchemaType> core::fmt::Debug for StructList<'_, S> {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("StructList")
            .field("len", &self.len())
            .field("table", &self.table)
            .finish()
    }
}

/// The schema family of a list of structs.
///
/// `MIN..=MAX` is the allowed element count.
pub struct StructListOf<S: SchemaType, const MIN: u32, const MAX: u32>(PhantomData<S>);

impl<S: SchemaType, const MIN: u32, const MAX: u32> SchemaType for StructListOf<S, MIN, MAX> {
    type View<'a> = StructList<'a, S>;

    /// A list of structs is a `TABLE` of `TABLE`s.
    const LEAF: EntryType = EntryType::TABLE;
    const RANGE: Range = Range::new(MIN, MAX);

    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error> {
        let table = array.as_table().ok_or(Error::WrongArrayType { index: 0 })?;
        if !Self::RANGE.contains(table.len() as u32) {
            return Err(Error::CountOutOfRange { index: 0 });
        }
        for index in 0..table.len() {
            let slot = table.slot(index).expect("index is in range");
            if slot.is_null() {
                return Err(Error::InvalidValue {
                    index: index as u16,
                    reason: "list element is NULL",
                });
            }
            member::resolvable_from_slot::<S>(slot).map_err(|err| err.at(index as u16))?;
        }
        Ok(StructList::new(table))
    }
}

/// A list of strings whose elements may be outlinked.
///
/// `EMIN..=EMAX` is the allowed byte length of each element, so the list
/// carries its element family in its type. Items are [`Resolvable`] because an
/// element may live in its own block.
pub struct StrList<'a, const EMIN: u32, const EMAX: u32> {
    table: Table<'a>,
}

impl<'a, const EMIN: u32, const EMAX: u32> StrList<'a, EMIN, EMAX> {
    /// Wraps a validated `TABLE`.
    pub(crate) const fn new(table: Table<'a>) -> Self {
        Self { table }
    }

    /// Returns an empty list.
    pub const fn empty() -> Self {
        Self::new(Table::empty())
    }

    /// Returns the number of elements.
    pub const fn len(&self) -> usize {
        self.table.len()
    }

    /// Returns true when the list has no elements.
    pub const fn is_empty(&self) -> bool {
        self.table.is_empty()
    }

    /// Returns element `index`, or `None` when it is out of range.
    ///
    /// # Panics
    ///
    /// Panics when the block was not validated by [`SchemaType::open`].
    pub fn get(&self, index: usize) -> Option<Resolvable<'a, Utf8<EMIN, EMAX>>> {
        let slot = self.table.slot(index)?;
        if slot.is_null() {
            return None;
        }
        Some(member::resolvable_from_slot::<Utf8<EMIN, EMAX>>(slot).expect("validated by open"))
    }

    /// Iterates over the elements.
    pub fn iter(&self) -> impl Iterator<Item = Resolvable<'a, Utf8<EMIN, EMAX>>> + '_ {
        (0..self.len()).filter_map(move |index| self.get(index))
    }

    /// Returns the underlying array.
    pub const fn table(&self) -> Table<'a> {
        self.table
    }
}

impl<const EMIN: u32, const EMAX: u32> Clone for StrList<'_, EMIN, EMAX> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<const EMIN: u32, const EMAX: u32> Copy for StrList<'_, EMIN, EMAX> {}

impl<const EMIN: u32, const EMAX: u32> core::fmt::Debug for StrList<'_, EMIN, EMAX> {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("StrList")
            .field("len", &self.len())
            .field("table", &self.table)
            .finish()
    }
}

/// A list of strings whose elements must stay embedded.
///
/// This is the view for a list of statically short strings, such as
/// `utf8<10><..4>`: such an element can never be outlinked, so items are plain
/// `&str`.
pub struct StrListEmbedded<'a> {
    table: Table<'a>,
}

impl<'a> StrListEmbedded<'a> {
    /// Wraps a validated `TABLE`.
    pub(crate) const fn new(table: Table<'a>) -> Self {
        Self { table }
    }

    /// Returns an empty list.
    pub const fn empty() -> Self {
        Self::new(Table::empty())
    }

    /// Returns the number of elements.
    pub const fn len(&self) -> usize {
        self.table.len()
    }

    /// Returns true when the list has no elements.
    pub const fn is_empty(&self) -> bool {
        self.table.is_empty()
    }

    /// Returns element `index`, or `None` when it is out of range.
    ///
    /// # Panics
    ///
    /// Panics when the block was not validated by [`SchemaType::open`], which
    /// guarantees that every element is well-formed UTF-8.
    pub fn get(&self, index: usize) -> Option<&'a str> {
        let slot = self.table.slot(index)?;
        if slot.is_null() {
            return None;
        }
        Some(core::str::from_utf8(slot.data().as_slice()).expect("validated by open"))
    }

    /// Iterates over the elements.
    pub fn iter(&self) -> impl Iterator<Item = &'a str> + '_ {
        (0..self.len()).filter_map(move |index| self.get(index))
    }

    /// Returns the underlying array.
    pub const fn table(&self) -> Table<'a> {
        self.table
    }
}

impl Clone for StrListEmbedded<'_> {
    fn clone(&self) -> Self {
        *self
    }
}

impl Copy for StrListEmbedded<'_> {}

impl core::fmt::Debug for StrListEmbedded<'_> {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("StrListEmbedded")
            .field("len", &self.len())
            .field("table", &self.table)
            .finish()
    }
}

#[cfg(test)]
mod tests {
    extern crate alloc;

    use super::*;
    use crate::codec::{EntryType, Table, NESTING_DEPTH_MAX};
    use crate::schema::fixtures::{embedded_data, parse_table, table_of, TestInner};
    use crate::schema::{ScalarListOf, UNBOUNDED};

    #[test]
    fn scalar_list_reads_elements() {
        let list = <ScalarListOf<u16, 0, 8>>::open(embedded_data(&[1, 0, 2, 0, 3, 0])).unwrap();
        assert_eq!(list.len(), 3);
        assert!(!list.is_empty());
        assert_eq!(list.get(0), Some(1));
        assert_eq!(list.get(2), Some(3));
        assert_eq!(list.get(3), None);
        let values: alloc::vec::Vec<_> = list.iter().collect();
        assert_eq!(values, alloc::vec![1, 2, 3]);
        assert_eq!(list.data().stride(), Some(2));
        assert!(alloc::format!("{list:?}").contains("ScalarList"));
        let copy = list;
        assert_eq!(copy.len(), 3);
    }

    #[test]
    fn byte_list_exposes_bytes_and_empty_default() {
        let list = <ScalarListOf<u8, 0, 8>>::open(embedded_data(b"abc")).unwrap();
        assert_eq!(list.as_bytes(), b"abc");
        assert_eq!(ScalarList::<u8>::empty().len(), 0);
        assert!(ScalarList::<u8>::empty().is_empty());
        assert_eq!(ScalarList::<u8>::empty().as_bytes(), b"");
    }

    #[test]
    fn struct_list_reads_and_copies() {
        let element = table_of(&[(EntryType::DATA, &[42])]);
        let payload = table_of(&[(EntryType::TABLE, &element)]);
        let table = parse_table(&payload);
        let list = <StructListOf<TestInner<'static>, 1, 1>>::open(Array::Table(table)).unwrap();
        assert_eq!(list.len(), 1);
        match list.get(0).expect("element") {
            Resolvable::Ready(value) => assert_eq!(value.value(), 42),
            _ => panic!("embedded element must be ready"),
        }
        assert_eq!(list.iter().count(), 1);
        assert_eq!(list.table().len(), 1);
        assert!(alloc::format!("{list:?}").contains("StructList"));
        let copy = list;
        assert_eq!(copy.len(), 1);
        assert_eq!(StructList::<TestInner<'static>>::empty().len(), 0);
    }

    #[test]
    fn struct_list_validation() {
        assert_eq!(
            <StructListOf<TestInner<'static>, 1, 3>>::open(Array::Table(Table::empty())).err(),
            Some(Error::CountOutOfRange { index: 0 })
        );
        assert_eq!(
            <StructListOf<TestInner<'static>, 0, 3>>::open(embedded_data(&[1])).err(),
            Some(Error::WrongArrayType { index: 0 })
        );
    }

    #[test]
    fn struct_list_rejects_null_elements() {
        let table = parse_table(&[2, 0]);
        assert_eq!(table.len(), 1);
        assert_eq!(
            <StructListOf<TestInner<'static>, 0, 3>>::open(Array::Table(table)).err(),
            Some(Error::InvalidValue {
                index: 0,
                reason: "list element is NULL"
            })
        );
    }

    #[test]
    fn struct_list_open_requires_element_tables() {
        let payload = table_of(&[(EntryType::DATA, &[42])]);
        let table = parse_table(&payload);
        assert_eq!(
            <StructListOf<TestInner<'static>, 0, 3>>::open(Array::Table(table)).err(),
            Some(Error::WrongArrayType { index: 0 })
        );
    }

    #[test]
    fn struct_list_accepts_linked_elements() {
        let mut link = [0u8; 36];
        link[..32].copy_from_slice(&[4u8; 32]);
        link[32..].copy_from_slice(&1u32.to_le_bytes());
        let payload = table_of(&[(EntryType::LINKS, &link)]);
        let table = parse_table(&payload);
        let list = <StructListOf<TestInner<'static>, 1, 1>>::open(Array::Table(table)).unwrap();
        match list.get(0).unwrap() {
            Resolvable::Link(outlink) => {
                assert_eq!(outlink.digest(), [4u8; 32]);
                assert_eq!(outlink.limit(), 1);
            }
            _ => panic!("expected a link"),
        }
    }

    #[test]
    fn struct_list_propagates_element_errors() {
        // The element is an Inner whose required @0 is missing.
        let element = table_of(&[]);
        let payload = table_of(&[(EntryType::TABLE, &element)]);
        let table = parse_table(&payload);
        assert_eq!(
            <StructListOf<TestInner<'static>, 0, 3>>::open(Array::Table(table)).err(),
            Some(Error::MissingRequired { index: 0 })
        );
        let _ = (NESTING_DEPTH_MAX, UNBOUNDED);
    }
}
