//! Hand-written schema views used by the runtime's unit tests.
//!
//! These are exactly what codegen emits, written by hand: one type per schema
//! struct, an `open` that validates every member, infallible getters, and a
//! `SchemaType` impl on the `'static` form. Keeping them here lets the runtime
//! be tested without depending on the generator.

// The fixtures are shared by several test modules, so a given module uses only
// part of them.
#![allow(dead_code)]

extern crate alloc;

use alloc::vec::Vec;

use super::error::Error;
use super::list::{ScalarList, StrList, StructList};
use super::member;
use super::range::{Range, UNBOUNDED};
use super::resolve::{Resolvable, SchemaType};
use super::scalar::{ScalarListOf, ScalarOf};
use super::string::{StrListOf, Utf8};
use crate::codec::{
    Array, ArrayFromBytes, Data, Entry, EntryType, SizeMaxSlice, Table, NESTING_DEPTH_MAX,
};

/// Builds a `TABLE` payload whose entries point at `spans` in order.
///
/// Each span is `(entry type, bytes)`. `NULL` spans must be empty, as the codec
/// requires.
pub(crate) fn table_of(spans: &[(EntryType, &[u8])]) -> Vec<u8> {
    let mut entries = Vec::new();
    let mut heap = Vec::new();
    let mut offset = 2 * spans.len();
    for (entry_type, bytes) in spans {
        let entry = Entry::new(*entry_type, offset as u16).expect("span offset fits");
        entries.extend_from_slice(&entry.to_bytes());
        heap.extend_from_slice(bytes);
        offset += bytes.len();
    }
    entries.extend_from_slice(&heap);
    entries
}

/// Parses a `TABLE` payload as an embedded table.
pub(crate) fn parse_table(bytes: &[u8]) -> Table<'_> {
    Table::parse(
        SizeMaxSlice::new(bytes).expect("payload fits"),
        NESTING_DEPTH_MAX,
        None,
    )
    .expect("valid table")
}

/// An `Array` shaped like a `DATA` span embedded in a `TABLE`.
pub(crate) fn embedded_data(bytes: &[u8]) -> Array<'_> {
    Array::Data(Data::from_trusted(
        SizeMaxSlice::new(bytes).expect("payload fits"),
        None,
        NESTING_DEPTH_MAX,
    ))
}

/// An `Array` shaped like a `DATA` block payload, with a stored stride.
pub(crate) fn block_data(bytes: &[u8], stride: u16) -> Array<'_> {
    Array::Data(
        Data::new(SizeMaxSlice::new(bytes).expect("payload fits"), stride).expect("valid stride"),
    )
}

/// A `DATA` block: header, stride, and payload.
pub(crate) fn data_block_of(payload: &[u8], stride: u16) -> Vec<u8> {
    let mut bytes = Entry::new(EntryType::DATA, payload.len() as u16)
        .expect("payload fits")
        .to_bytes()
        .to_vec();
    bytes.extend_from_slice(&stride.to_le_bytes());
    bytes.extend_from_slice(payload);
    bytes
}

/// A `LINKS` block with one link per `(digest, limit)` pair.
pub(crate) fn links_block_of(links: &[(crate::codec::links::Digest, u32)]) -> Vec<u8> {
    let mut payload = Vec::new();
    for (digest, limit) in links {
        payload.extend_from_slice(digest);
        payload.extend_from_slice(&limit.to_le_bytes());
    }
    let mut bytes = Entry::new(EntryType::LINKS, payload.len() as u16)
        .expect("payload fits")
        .to_bytes()
        .to_vec();
    // leaf_type = DATA (3) in the top bits, descent depth 0.
    bytes.extend_from_slice(&(3u16 << 13).to_le_bytes());
    bytes.extend_from_slice(&payload);
    bytes
}

/// A `TABLE` block payload with `struct_id` in its metadata.
pub(crate) fn block_of(payload: &[u8], struct_id: u16) -> Vec<u8> {
    let mut bytes = Entry::new(EntryType::TABLE, payload.len() as u16)
        .expect("payload fits")
        .to_bytes()
        .to_vec();
    bytes.extend_from_slice(&struct_id.to_le_bytes());
    bytes.extend_from_slice(payload);
    bytes
}

/// `struct Inner @7 { @0 value u8 }` — a nested struct with a `struct_id`.
#[derive(Clone, Copy)]
pub(crate) struct TestInner<'a> {
    table: Table<'a>,
}

impl<'a> TestInner<'a> {
    /// The schema's `struct_id`.
    pub(crate) const STRUCT_ID: Option<u16> = Some(7);

    /// Validates an embedded or block table.
    pub(crate) fn open(table: Table<'a>) -> Result<Self, Error> {
        member::check_struct_id(table.struct_id(), Self::STRUCT_ID)?;
        member::required::<ScalarOf<u8>>(&table, 0)?;
        Ok(Self { table })
    }

    /// Parses a block, then validates it.
    pub(crate) fn decode(block: &'a [u8]) -> Result<Self, Error> {
        Self::open(member::decode_table(block)?)
    }

    /// Member `@0`.
    pub(crate) fn value(&self) -> u8 {
        member::required::<ScalarOf<u8>>(&self.table, 0).expect("validated by open")
    }

    /// The underlying table.
    pub(crate) fn table(&self) -> Table<'a> {
        self.table
    }
}

impl SchemaType for TestInner<'static> {
    type View<'a> = TestInner<'a>;

    const LEAF: EntryType = EntryType::TABLE;
    const RANGE: Range = Range::UNBOUNDED;

    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error> {
        let table = array.as_table().ok_or(Error::WrongArrayType { index: 0 })?;
        TestInner::open(table)
    }
}

/// A struct whose members all stay embedded, one per getter shape.
///
/// ```text
/// struct Wide {
///     @0  req_u8    u8              required
///     @1  opt_i16   i16             optional
///     @2  def_u32   u32             default=7
///     @3  req_str   utf8<..36>      required
///     @4  opt_str   utf8<..36>      optional
///     @5  def_str   utf8<..36>      default="hi"
///     @6  nums      u8<..4>         default=empty
///     @7  maybe     u16<..4>        optional
///     @8  inner     Inner inline    required
///     @9  opt_inner Inner inline    optional
///     @10 flag      bool            optional
/// }
/// ```
#[derive(Clone, Copy)]
pub(crate) struct TestWide<'a> {
    table: Table<'a>,
}

impl<'a> TestWide<'a> {
    /// Validates an embedded or block table.
    pub(crate) fn open(table: Table<'a>) -> Result<Self, Error> {
        member::check_struct_id(table.struct_id(), None)?;
        member::required::<ScalarOf<u8>>(&table, 0)?;
        member::optional::<ScalarOf<i16>>(&table, 1)?;
        member::with_default::<ScalarOf<u32>>(&table, 2, 7)?;
        member::required::<Utf8<0, 36>>(&table, 3)?;
        member::optional::<Utf8<0, 36>>(&table, 4)?;
        member::with_default::<Utf8<0, 36>>(&table, 5, "hi")?;
        member::with_default::<ScalarListOf<u8, 0, 4>>(&table, 6, ScalarList::empty())?;
        member::optional::<ScalarListOf<u16, 0, 4>>(&table, 7)?;
        member::required::<TestInner<'static>>(&table, 8)?;
        member::optional::<TestInner<'static>>(&table, 9)?;
        member::optional::<ScalarOf<bool>>(&table, 10)?;
        Ok(Self { table })
    }

    pub(crate) fn req_u8(&self) -> u8 {
        member::required::<ScalarOf<u8>>(&self.table, 0).expect("validated by open")
    }

    pub(crate) fn opt_i16(&self) -> Option<i16> {
        member::optional::<ScalarOf<i16>>(&self.table, 1).expect("validated by open")
    }

    pub(crate) fn def_u32(&self) -> u32 {
        member::with_default::<ScalarOf<u32>>(&self.table, 2, 7).expect("validated by open")
    }

    pub(crate) fn req_str(&self) -> &'a str {
        member::required::<Utf8<0, 36>>(&self.table, 3).expect("validated by open")
    }

    pub(crate) fn opt_str(&self) -> Option<&'a str> {
        member::optional::<Utf8<0, 36>>(&self.table, 4).expect("validated by open")
    }

    pub(crate) fn def_str(&self) -> &'a str {
        member::with_default::<Utf8<0, 36>>(&self.table, 5, "hi").expect("validated by open")
    }

    pub(crate) fn nums(&self) -> ScalarList<'a, u8> {
        member::with_default::<ScalarListOf<u8, 0, 4>>(&self.table, 6, ScalarList::empty())
            .expect("validated by open")
    }

    pub(crate) fn maybe(&self) -> Option<ScalarList<'a, u16>> {
        member::optional::<ScalarListOf<u16, 0, 4>>(&self.table, 7).expect("validated by open")
    }

    pub(crate) fn inner(&self) -> TestInner<'a> {
        member::required::<TestInner<'static>>(&self.table, 8).expect("validated by open")
    }

    pub(crate) fn opt_inner(&self) -> Option<TestInner<'a>> {
        member::optional::<TestInner<'static>>(&self.table, 9).expect("validated by open")
    }

    pub(crate) fn flag(&self) -> Option<bool> {
        member::optional::<ScalarOf<bool>>(&self.table, 10).expect("validated by open")
    }
}

impl SchemaType for TestWide<'static> {
    type View<'a> = TestWide<'a>;

    const LEAF: EntryType = EntryType::TABLE;
    const RANGE: Range = Range::UNBOUNDED;

    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error> {
        let table = array.as_table().ok_or(Error::WrongArrayType { index: 0 })?;
        TestWide::open(table)
    }
}

/// A struct whose members are all outlinkable, one per getter shape.
///
/// ```text
/// struct Linked {
///     @0 name   utf8<..>        required
///     @1 inner  Inner           optional
///     @2 nums   u16<..>         optional
///     @3 names  utf8<..><..4>   default=empty
///     @4 items  Inner<..4>      optional
///     @5 blob   u8<..>          default=empty
/// }
/// ```
#[derive(Clone, Copy)]
pub(crate) struct TestLinked<'a> {
    table: Table<'a>,
}

impl<'a> TestLinked<'a> {
    pub(crate) fn open(table: Table<'a>) -> Result<Self, Error> {
        member::check_struct_id(table.struct_id(), None)?;
        member::required_resolvable::<Utf8<0, UNBOUNDED>>(&table, 0)?;
        member::optional_resolvable::<TestInner<'static>>(&table, 1)?;
        member::optional_resolvable::<ScalarListOf<u16, 0, UNBOUNDED>>(&table, 2)?;
        member::with_default_resolvable::<StrListOf<0, 4, 0, UNBOUNDED>>(
            &table,
            3,
            StrList::empty(),
        )?;
        member::optional_resolvable::<StructListOfInner>(&table, 4)?;
        member::with_default_resolvable::<ScalarListOf<u8, 0, UNBOUNDED>>(
            &table,
            5,
            ScalarList::empty(),
        )?;
        Ok(Self { table })
    }

    pub(crate) fn name(&self) -> Resolvable<'a, Utf8<0, UNBOUNDED>> {
        member::required_resolvable::<Utf8<0, UNBOUNDED>>(&self.table, 0)
            .expect("validated by open")
    }

    pub(crate) fn inner(&self) -> Option<Resolvable<'a, TestInner<'static>>> {
        member::optional_resolvable::<TestInner<'static>>(&self.table, 1)
            .expect("validated by open")
    }

    pub(crate) fn nums(&self) -> Option<Resolvable<'a, ScalarListOf<u16, 0, UNBOUNDED>>> {
        member::optional_resolvable::<ScalarListOf<u16, 0, UNBOUNDED>>(&self.table, 2)
            .expect("validated by open")
    }

    pub(crate) fn names(&self) -> Resolvable<'a, StrListOf<0, 4, 0, UNBOUNDED>> {
        member::with_default_resolvable::<StrListOf<0, 4, 0, UNBOUNDED>>(
            &self.table,
            3,
            StrList::empty(),
        )
        .expect("validated by open")
    }

    pub(crate) fn items(&self) -> Option<Resolvable<'a, StructListOfInner>> {
        member::optional_resolvable::<StructListOfInner>(&self.table, 4).expect("validated by open")
    }

    pub(crate) fn blob(&self) -> Resolvable<'a, ScalarListOf<u8, 0, UNBOUNDED>> {
        member::with_default_resolvable::<ScalarListOf<u8, 0, UNBOUNDED>>(
            &self.table,
            5,
            ScalarList::empty(),
        )
        .expect("validated by open")
    }
}

impl SchemaType for TestLinked<'static> {
    type View<'a> = TestLinked<'a>;

    const LEAF: EntryType = EntryType::TABLE;
    const RANGE: Range = Range::UNBOUNDED;

    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error> {
        let table = array.as_table().ok_or(Error::WrongArrayType { index: 0 })?;
        TestLinked::open(table)
    }
}

/// `Inner<..4>`: a list of at most four `Inner` structs.
pub(crate) type StructListOfInner = super::list::StructListOf<TestInner<'static>, 0, 4>;

/// `Inner<..4>` as a view, for signatures.
pub(crate) type InnerList<'a> = StructList<'a, TestInner<'static>>;

// --- Encoders -------------------------------------------------------------
//
// Hand-written versions of the value types codegen emits, so the runtime's
// encoding rules can be tested without the generator.

use super::encode::{
    encode_table, struct_id_metadata, table_byte_size, BytesEnc, CompactInt, Encode, ScalarListEnc,
};
use crate::codec::{ArrayToBytes, AuxValueMissing, EncodeError};

/// The value form of [`TestInner`].
pub(crate) struct TestInnerEnc {
    pub(crate) value: u8,
}

impl TestInnerEnc {
    pub(crate) const STRUCT_ID: Option<u16> = Some(7);
}

impl ArrayToBytes for TestInnerEnc {
    fn entry_type(&self) -> EntryType {
        EntryType::TABLE
    }

    fn byte_size(&self) -> usize {
        let value = CompactInt::new(self.value);
        let items: [Option<&dyn ArrayToBytes>; 1] = [Some(&value)];
        table_byte_size(&items)
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        let value = CompactInt::new(self.value);
        let items: [Option<&dyn ArrayToBytes>; 1] = [Some(&value)];
        encode_table(&items, out)
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        struct_id_metadata(Self::STRUCT_ID)
    }
}

impl Encode for TestInnerEnc {
    fn nesting_depth(&self) -> u8 {
        0
    }
}

/// The value form of [`TestWide`], member for member.
pub(crate) struct TestWideEnc<'a> {
    pub(crate) req_u8: u8,
    pub(crate) opt_i16: Option<i16>,
    pub(crate) def_u32: u32,
    pub(crate) req_str: &'a str,
    pub(crate) opt_str: Option<&'a str>,
    pub(crate) def_str: &'a str,
    pub(crate) nums: &'a [u8],
    pub(crate) maybe: Option<&'a [u16]>,
    pub(crate) inner: TestInnerEnc,
    pub(crate) opt_inner: Option<&'a TestInnerEnc>,
    pub(crate) flag: Option<bool>,
}

impl TestWideEnc<'_> {
    pub(crate) const STRUCT_ID: Option<u16> = None;
}

/// The member slots both writers use, emitted inline like codegen does.
macro_rules! wide_items {
    ($this:expr, $items:ident) => {
        let req_u8 = CompactInt::new($this.req_u8);
        let opt_i16 = $this.opt_i16.map(CompactInt::new);
        let def_u32 = CompactInt::new($this.def_u32);
        let req_str = BytesEnc::new($this.req_str.as_bytes(), Range::max(36));
        let opt_str = $this
            .opt_str
            .map(|value| BytesEnc::new(value.as_bytes(), Range::max(36)));
        let def_str = BytesEnc::new($this.def_str.as_bytes(), Range::max(36));
        let nums = ScalarListEnc::new($this.nums, Range::max(4));
        let maybe = $this
            .maybe
            .map(|value| ScalarListEnc::new(value, Range::max(4)));
        let flag = $this.flag.map(CompactInt::new);
        let $items: [Option<&dyn ArrayToBytes>; 11] = [
            Some(&req_u8),
            opt_i16.as_ref().map(|value| value as &dyn ArrayToBytes),
            if $this.def_u32 == 7 {
                None
            } else {
                Some(&def_u32)
            },
            Some(&req_str),
            opt_str.as_ref().map(|value| value as &dyn ArrayToBytes),
            if $this.def_str == "hi" {
                None
            } else {
                Some(&def_str)
            },
            if $this.nums.is_empty() {
                None
            } else {
                Some(&nums)
            },
            maybe.as_ref().map(|value| value as &dyn ArrayToBytes),
            Some(&$this.inner),
            $this.opt_inner.map(|value| value as &dyn ArrayToBytes),
            flag.as_ref().map(|value| value as &dyn ArrayToBytes),
        ];
    };
}

impl ArrayToBytes for TestWideEnc<'_> {
    fn entry_type(&self) -> EntryType {
        EntryType::TABLE
    }

    fn byte_size(&self) -> usize {
        wide_items!(self, items);
        table_byte_size(&items)
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        wide_items!(self, items);
        encode_table(&items, out)
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        struct_id_metadata(Self::STRUCT_ID)
    }
}

impl Encode for TestWideEnc<'_> {
    fn nesting_depth(&self) -> u8 {
        let mut depth = 0u8;
        depth = depth.max(self.inner.nesting_depth().saturating_add(1));
        if let Some(value) = self.opt_inner {
            depth = depth.max(value.nesting_depth().saturating_add(1));
        }
        depth
    }
}
