//! Encoding: values to arrays, without outlinking.
//!
//! The encoder never outlinks. Every value is embedded in its parent, so one
//! value is always one block: a struct whose members do not fit fails with an
//! error instead of spilling into a linked block. That keeps the encoder small
//! and makes its output canonical by construction.
//!
//! A generated value type (`FooEnc`) is a plain struct with public fields. It
//! implements [`ArrayToBytes`] for the `TABLE` wire form, and [`Encode`] for
//! the nesting-depth check. [`encode_root`] writes the whole block.
//!
//! # Canonical encoding
//!
//! * A required member is always written, including a required zero integer,
//!   which is an *empty* `DATA` array rather than a `NULL` entry.
//! * A member equal to its default is written as `NULL`, and an empty list with
//!   `default=empty` is `NULL` too.
//! * Trailing `NULL` entries are truncated, so a struct with no present members
//!   is an empty `TABLE`.
//! * Only the root block stores a `struct_id`; embedded tables carry none.

use super::range::Range;
use super::scalar::Scalar;
use crate::codec::block::encode_block;
use crate::codec::table::write_table_entry;
use crate::codec::{
    ArrayToBytes, AuxValueMissing, ConstructionError, EncodeError, EntryType, NESTING_DEPTH_MAX,
    SIZE_MAX, STRUCT_ID_UNSPECIFIED,
};

/// A value that can be written as one block: an array plus its nesting depth.
pub trait Encode: ArrayToBytes {
    /// The `TABLE` nesting height of this value as an array.
    ///
    /// Zero when the value holds no nested `TABLE`, otherwise one more than the
    /// deepest nested one. [`encode_root`] rejects values above
    /// [`NESTING_DEPTH_MAX`], which the codec would reject on read.
    fn nesting_depth(&self) -> u8;
}

/// Writes `value` as a block into `out`, returning the block's size.
///
/// # Errors
///
/// Returns an error when the value nests deeper than [`NESTING_DEPTH_MAX`],
/// needs more than [`SIZE_MAX`] payload bytes (a value that does not fit in one
/// block is not split), breaks a member's count range, or when `out` is too
/// small.
pub fn encode_root(value: &impl Encode, out: &mut [u8]) -> Result<usize, EncodeError> {
    if value.nesting_depth() > NESTING_DEPTH_MAX {
        return Err(EncodeError::invalid("nesting depth exceeded"));
    }
    if value.byte_size() > SIZE_MAX {
        return Err(EncodeError::too_large("content size exceeds SIZE_MAX"));
    }
    encode_block(value, out)
}

/// The block metadata for a struct: its `struct_id`, or `0xffff`.
///
/// # Errors
///
/// The signature matches [`ArrayToBytes::build_metadata`]; a struct always has
/// metadata, so this never fails.
pub const fn struct_id_metadata(struct_id: Option<u16>) -> Result<u16, AuxValueMissing> {
    Ok(match struct_id {
        Some(id) => id,
        None => STRUCT_ID_UNSPECIFIED,
    })
}

/// A compact integer member.
///
/// The encoding is the shortest little-endian run that decodes back to the
/// value: zero is an empty array, and an unsigned value keeps a zero byte when
/// dropping it would make the last byte's sign bit change the value.
pub struct CompactInt {
    bytes: [u8; 8],
    len: u8,
}

impl CompactInt {
    /// Encodes `value` in its shortest form.
    ///
    /// The length is the shortest prefix of the value's little-endian bytes
    /// that decodes back to the same bits, which is what "shortest
    /// encoding" means for both signed and unsigned types: `u16` 255 is
    /// `[0xff]`, `i16` -1 is `[0xff]`, and `i16` 255 is `[0xff, 0x00]`
    /// (dropping the zero byte would make it -1).
    pub fn new<T: Scalar>(value: T) -> Self {
        let width = T::WIDTH;
        let mut bytes = [0u8; 8];
        bytes[..width].copy_from_slice(&value.to_u64().to_le_bytes()[..width]);

        let mut len = width;
        while len > 0 && T::from_compact(&bytes[..len - 1]).map(T::to_u64) == Some(value.to_u64()) {
            len -= 1;
        }
        Self {
            bytes,
            len: len as u8,
        }
    }

    /// Returns the encoded bytes.
    pub fn as_bytes(&self) -> &[u8] {
        &self.bytes[..usize::from(self.len)]
    }
}

impl ArrayToBytes for CompactInt {
    fn entry_type(&self) -> EntryType {
        EntryType::DATA
    }

    fn byte_size(&self) -> usize {
        usize::from(self.len)
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        Ok(1)
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        let len = self.byte_size();
        if out.len() < len {
            return Err(EncodeError::BufferTooSmall);
        }
        out[..len].copy_from_slice(self.as_bytes());
        Ok(len)
    }
}

/// A list of fixed-width scalars: integers, `bool`, or enums.
pub struct ScalarListEnc<'a, T: Scalar> {
    values: &'a [T],
    range: Range,
}

impl<'a, T: Scalar> ScalarListEnc<'a, T> {
    /// Encodes `values`, which must hold between `range`'s bounds.
    pub const fn new(values: &'a [T], range: Range) -> Self {
        Self { values, range }
    }
}

impl<T: Scalar> ArrayToBytes for ScalarListEnc<'_, T> {
    fn entry_type(&self) -> EntryType {
        EntryType::DATA
    }

    fn byte_size(&self) -> usize {
        self.values.len() * T::WIDTH
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        Ok(T::WIDTH as u16)
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        check_range(self.values.len(), self.range, COUNT_OUT_OF_RANGE)?;
        let size = self.byte_size();
        if out.len() < size {
            return Err(EncodeError::BufferTooSmall);
        }
        for (element, chunk) in self
            .values
            .iter()
            .zip(out[..size].chunks_exact_mut(T::WIDTH))
        {
            chunk.copy_from_slice(&element.to_u64().to_le_bytes()[..T::WIDTH]);
        }
        Ok(size)
    }
}

/// A byte string: a `utf8<..>` member, or a `u8<..>` list.
///
/// Both are `DATA` arrays with stride 1; a string's bytes are already valid
/// UTF-8, so the encoder does not re-check them.
pub struct BytesEnc<'a> {
    bytes: &'a [u8],
    range: Range,
}

impl<'a> BytesEnc<'a> {
    /// Encodes `bytes`, which must be between `range`'s bounds.
    pub const fn new(bytes: &'a [u8], range: Range) -> Self {
        Self { bytes, range }
    }
}

impl ArrayToBytes for BytesEnc<'_> {
    fn entry_type(&self) -> EntryType {
        EntryType::DATA
    }

    fn byte_size(&self) -> usize {
        self.bytes.len()
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        Ok(1)
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        check_range(self.bytes.len(), self.range, COUNT_OUT_OF_RANGE)?;
        let size = self.bytes.len();
        if out.len() < size {
            return Err(EncodeError::BufferTooSmall);
        }
        out[..size].copy_from_slice(self.bytes);
        Ok(size)
    }
}

/// A list of strings: a `TABLE` whose entries are `DATA` arrays.
pub struct StrListEnc<'a> {
    items: &'a [&'a str],
    range: Range,
    element_range: Range,
}

impl<'a> StrListEnc<'a> {
    /// Encodes `items`, which must hold between `range`'s bounds, with each
    /// string between `element_range`'s bounds.
    pub const fn new(items: &'a [&'a str], range: Range, element_range: Range) -> Self {
        Self {
            items,
            range,
            element_range,
        }
    }
}

impl ArrayToBytes for StrListEnc<'_> {
    fn entry_type(&self) -> EntryType {
        EntryType::TABLE
    }

    fn byte_size(&self) -> usize {
        2 * self.items.len() + self.items.iter().map(|item| item.len()).sum::<usize>()
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        // An embedded list is a list; a block holding it has no struct of its own.
        Ok(STRUCT_ID_UNSPECIFIED)
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        check_range(self.items.len(), self.range, COUNT_OUT_OF_RANGE)?;
        let size = self.byte_size();
        if out.len() < size {
            return Err(EncodeError::BufferTooSmall);
        }
        let mut heap_offset = 2 * self.items.len();
        for (index, item) in self.items.iter().enumerate() {
            check_range(item.len(), self.element_range, ELEMENT_OUT_OF_RANGE)?;
            let element = BytesEnc::new(item.as_bytes(), self.element_range);
            heap_offset = write_table_entry(out, index, heap_offset, Some(&element))?;
        }
        Ok(heap_offset)
    }
}

impl Encode for StrListEnc<'_> {
    fn nesting_depth(&self) -> u8 {
        0
    }
}

/// A list of values that are themselves arrays, such as a list of structs.
pub struct TableListEnc<'a, E: ArrayToBytes> {
    items: &'a [E],
    range: Range,
}

impl<'a, E: ArrayToBytes> TableListEnc<'a, E> {
    /// Encodes `items`, which must hold between `range`'s bounds.
    pub const fn new(items: &'a [E], range: Range) -> Self {
        Self { items, range }
    }
}

impl<E: ArrayToBytes> ArrayToBytes for TableListEnc<'_, E> {
    fn entry_type(&self) -> EntryType {
        EntryType::TABLE
    }

    fn byte_size(&self) -> usize {
        2 * self.items.len()
            + self
                .items
                .iter()
                .map(ArrayToBytes::byte_size)
                .sum::<usize>()
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        Ok(STRUCT_ID_UNSPECIFIED)
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        check_range(self.items.len(), self.range, COUNT_OUT_OF_RANGE)?;
        let size = self.byte_size();
        if out.len() < size {
            return Err(EncodeError::BufferTooSmall);
        }
        let mut heap_offset = 2 * self.items.len();
        for (index, item) in self.items.iter().enumerate() {
            heap_offset = write_table_entry(out, index, heap_offset, Some(item))?;
        }
        Ok(heap_offset)
    }
}

impl<E: Encode> Encode for TableListEnc<'_, E> {
    fn nesting_depth(&self) -> u8 {
        list_nesting_depth(self.items)
    }
}

/// The `TABLE` nesting height of a list holding `items`.
///
/// A list of values is one `TABLE` deep, plus the deepest element. An empty
/// list has no nested tables at all.
pub fn list_nesting_depth<E: Encode>(items: &[E]) -> u8 {
    let mut depth = 0;
    for item in items {
        depth = depth.max(item.nesting_depth().saturating_add(1));
    }
    depth
}

/// Writes a struct's members as a `TABLE` payload.
///
/// `items` is indexed by member index; `None` is an absent member. Trailing
/// absent members are dropped, so a struct whose members are all absent encodes
/// to an empty `TABLE`.
///
/// # Errors
///
/// Returns an error when a member does not fit its array, or when `out` is too
/// small.
pub fn encode_table(
    items: &[Option<&dyn ArrayToBytes>],
    out: &mut [u8],
) -> Result<usize, EncodeError> {
    let count = entry_count(items);
    let size = table_byte_size(items);
    if out.len() < size {
        return Err(EncodeError::BufferTooSmall);
    }
    let mut heap_offset = 2 * count;
    for (index, item) in items.iter().take(count).enumerate() {
        heap_offset = write_table_entry(out, index, heap_offset, *item)?;
    }
    Ok(heap_offset)
}

/// The payload size [`encode_table`] produces for `items`.
pub fn table_byte_size(items: &[Option<&dyn ArrayToBytes>]) -> usize {
    let count = entry_count(items);
    2 * count
        + items
            .iter()
            .take(count)
            .map(|item| item.map_or(0, ArrayToBytes::byte_size))
            .sum::<usize>()
}

/// The number of entries a struct writes: the last present member plus one.
fn entry_count(items: &[Option<&dyn ArrayToBytes>]) -> usize {
    items
        .iter()
        .rposition(Option::is_some)
        .map_or(0, |index| index + 1)
}

/// Error reason for a list whose element count is outside the schema's range.
pub const COUNT_OUT_OF_RANGE: &str = "element count out of range";
/// Error reason for a list element outside the element type's range.
pub const ELEMENT_OUT_OF_RANGE: &str = "element size out of range";

/// Checks a count against a schema range.
fn check_range(count: usize, range: Range, reason: &'static str) -> Result<(), EncodeError> {
    match u32::try_from(count) {
        Ok(count) if range.contains(count) => Ok(()),
        _ => Err(EncodeError::Construction(ConstructionError::invalid(
            reason,
        ))),
    }
}

#[cfg(test)]
mod tests {
    extern crate alloc;

    use alloc::vec;
    use alloc::vec::Vec;

    use super::*;
    use crate::codec::{Block, EntryType, NESTING_DEPTH_MAX, SIZE_MAX};
    use crate::schema::fixtures::{TestInnerEnc, TestWide, TestWideEnc};
    use crate::schema::scalar::Scalar;

    /// A `TestWideEnc` with every optional member absent and every default
    /// equal to its default.
    fn minimal() -> TestWideEnc<'static> {
        TestWideEnc {
            req_u8: 0,
            opt_i16: None,
            def_u32: 7,
            req_str: "",
            opt_str: None,
            def_str: "hi",
            nums: &[],
            maybe: None,
            inner: TestInnerEnc { value: 0 },
            opt_inner: None,
            flag: None,
        }
    }

    fn encode(value: &impl Encode) -> Vec<u8> {
        let mut out = vec![0u8; SIZE_MAX + 4];
        let len = encode_root(value, &mut out).expect("encodes");
        out.truncate(len);
        out
    }

    /// The canonical compact encodings, computed with the Python
    /// implementation (`hashbuffers.util.bit_length` + `int.to_bytes`).
    ///
    /// This is the cross-implementation contract: the same value must produce
    /// the same bytes, so a struct encoded by either writer is byte-identical.
    const PYTHON_U8: &[(u8, &[u8])] = &[
        (0, &[]),
        (1, &[1]),
        (127, &[127]),
        (128, &[128]),
        (200, &[200]),
        (255, &[255]),
    ];
    const PYTHON_U16: &[(u16, &[u8])] = &[
        (0, &[]),
        (1, &[1]),
        (255, &[255]),
        (256, &[0, 1]),
        (32767, &[255, 127]),
        (32768, &[0, 128]),
        (65535, &[255, 255]),
    ];
    const PYTHON_U32: &[(u32, &[u8])] = &[
        (0, &[]),
        (255, &[255]),
        (256, &[0, 1]),
        (65535, &[255, 255]),
        (65536, &[0, 0, 1]),
        (2147483648, &[0, 0, 0, 128]),
        (4294967295, &[255, 255, 255, 255]),
    ];
    const PYTHON_U64: &[(u64, &[u8])] = &[
        (0, &[]),
        (255, &[255]),
        (4294967296, &[0, 0, 0, 0, 1]),
        (9223372036854775808, &[0, 0, 0, 0, 0, 0, 0, 128]),
        (u64::MAX, &[255; 8]),
    ];
    const PYTHON_I8: &[(i8, &[u8])] = &[
        (-128, &[128]),
        (-127, &[129]),
        (-1, &[255]),
        (0, &[]),
        (1, &[1]),
        (127, &[127]),
    ];
    const PYTHON_I16: &[(i16, &[u8])] = &[
        (-32768, &[0, 128]),
        (-256, &[0, 255]),
        (-129, &[127, 255]),
        (-128, &[128]),
        (-1, &[255]),
        (0, &[]),
        (1, &[1]),
        (127, &[127]),
        (128, &[128, 0]),
        (255, &[255, 0]),
        (256, &[0, 1]),
        (32767, &[255, 127]),
    ];
    const PYTHON_I32: &[(i32, &[u8])] = &[
        (i32::MIN, &[0, 0, 0, 128]),
        (-1, &[255]),
        (0, &[]),
        (1, &[1]),
        (i32::MAX, &[255, 255, 255, 127]),
    ];
    const PYTHON_I64: &[(i64, &[u8])] = &[
        (i64::MIN, &[0, 0, 0, 0, 0, 0, 0, 128]),
        (-1, &[255]),
        (0, &[]),
        (1, &[1]),
        (i64::MAX, &[255, 255, 255, 255, 255, 255, 255, 127]),
    ];

    #[test]
    fn compact_integers_match_the_python_encoder() {
        for (value, expected) in PYTHON_U8 {
            assert_eq!(CompactInt::new(*value).as_bytes(), *expected, "u8 {value}");
        }
        for (value, expected) in PYTHON_U16 {
            assert_eq!(CompactInt::new(*value).as_bytes(), *expected, "u16 {value}");
        }
        for (value, expected) in PYTHON_U32 {
            assert_eq!(CompactInt::new(*value).as_bytes(), *expected, "u32 {value}");
        }
        for (value, expected) in PYTHON_U64 {
            assert_eq!(CompactInt::new(*value).as_bytes(), *expected, "u64 {value}");
        }
        for (value, expected) in PYTHON_I8 {
            assert_eq!(CompactInt::new(*value).as_bytes(), *expected, "i8 {value}");
        }
        for (value, expected) in PYTHON_I16 {
            assert_eq!(CompactInt::new(*value).as_bytes(), *expected, "i16 {value}");
        }
        for (value, expected) in PYTHON_I32 {
            assert_eq!(CompactInt::new(*value).as_bytes(), *expected, "i32 {value}");
        }
        for (value, expected) in PYTHON_I64 {
            assert_eq!(CompactInt::new(*value).as_bytes(), *expected, "i64 {value}");
        }

        // Booleans follow the same rule: `false` is the empty array.
        assert_eq!(CompactInt::new(false).as_bytes(), &[] as &[u8]);
        assert_eq!(CompactInt::new(true).as_bytes(), &[1]);
    }

    #[test]
    fn compact_integers_decode_back_to_their_value() {
        // Unsigned types zero-fill, so a single high-bit byte is a small value.
        assert_eq!(u16::from_compact(&[0xff]), Some(255));
        assert_eq!(u32::from_compact(&[0xff]), Some(255));
        assert_eq!(i16::from_compact(&[0xff]), Some(-1));
        for value in [0u8, 1, 127, 128, 200, 255] {
            assert_eq!(
                u8::from_compact(CompactInt::new(value).as_bytes()),
                Some(value)
            );
        }
        for value in [0u16, 1, 255, 256, 32767, 32768, 65535] {
            assert_eq!(
                u16::from_compact(CompactInt::new(value).as_bytes()),
                Some(value)
            );
        }
        for value in [i16::MIN, -256, -128, -1, 0, 1, 127, 128, 255, i16::MAX] {
            assert_eq!(
                i16::from_compact(CompactInt::new(value).as_bytes()),
                Some(value)
            );
        }
        for value in [i64::MIN, -1, 0, 1, i64::MAX] {
            assert_eq!(
                i64::from_compact(CompactInt::new(value).as_bytes()),
                Some(value)
            );
        }
        for value in [0u64, 1, u64::MAX] {
            assert_eq!(
                u64::from_compact(CompactInt::new(value).as_bytes()),
                Some(value)
            );
        }
    }

    /// A struct with no required member: `u8 required`, `u32 default=7`,
    /// `bool optional`.
    struct DefaultsEnc {
        required: u8,
        defaulted: u32,
        optional: Option<bool>,
    }

    /// The member slots of [`DefaultsEnc`], emitted inline like codegen does.
    macro_rules! defaults_items {
        ($this:expr, $items:ident) => {
            let required = CompactInt::new($this.required);
            let defaulted = CompactInt::new($this.defaulted);
            let optional = $this.optional.map(CompactInt::new);
            let $items: [Option<&dyn ArrayToBytes>; 3] = [
                Some(&required),
                if $this.defaulted == 7 {
                    None
                } else {
                    Some(&defaulted)
                },
                optional.as_ref().map(|value| value as &dyn ArrayToBytes),
            ];
        };
    }

    impl ArrayToBytes for DefaultsEnc {
        fn entry_type(&self) -> EntryType {
            EntryType::TABLE
        }

        fn byte_size(&self) -> usize {
            defaults_items!(self, items);
            table_byte_size(&items)
        }

        fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
            defaults_items!(self, items);
            encode_table(&items, out)
        }

        fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
            struct_id_metadata(None)
        }
    }

    impl Encode for DefaultsEnc {
        fn nesting_depth(&self) -> u8 {
            0
        }
    }

    /// The entry array size and entry types of a block payload.
    fn entries(block: &[u8]) -> Vec<(EntryType, u16)> {
        let payload = &block[4..];
        let heap_start = crate::codec::Entry::from_bytes([payload[0], payload[1]]).value() as usize;
        (0..heap_start / 2)
            .map(|index| {
                let entry =
                    crate::codec::Entry::from_bytes([payload[2 * index], payload[2 * index + 1]]);
                (entry.type_(), entry.value())
            })
            .collect()
    }

    #[test]
    fn a_struct_of_absent_members_is_an_empty_table() {
        // Only `@0` is required; nothing else is present.
        let value = DefaultsEnc {
            required: 0,
            defaulted: 7,
            optional: None,
        };
        let bytes = encode(&value);
        assert_eq!(bytes.len(), 6, "header plus one entry");
        let block = Block::parse(&bytes).unwrap();
        assert_eq!(block.entry_type(), EntryType::TABLE);
        assert_eq!(block.header().metadata, 0xffff, "no struct_id");
        assert_eq!(
            entries(&bytes),
            vec![(EntryType::DATA, 2)],
            "a required zero is an empty DATA array, not NULL"
        );
        assert_eq!(
            Block::parse(&bytes).unwrap().element_count(),
            1,
            "trailing NULL entries are truncated"
        );
    }

    #[test]
    fn defaults_are_omitted() {
        let value = DefaultsEnc {
            required: 1,
            defaulted: 8,
            optional: None,
        };
        let bytes = encode(&value);
        assert_eq!(
            entries(&bytes),
            vec![(EntryType::DATA, 4), (EntryType::DATA, 5)],
            "`@1` differs from its default, so it is written"
        );

        let value = DefaultsEnc {
            required: 1,
            defaulted: 7,
            optional: Some(true),
        };
        let bytes = encode(&value);
        assert_eq!(
            entries(&bytes),
            vec![
                (EntryType::DATA, 6),
                (EntryType::NULL, 7),
                (EntryType::DATA, 7)
            ],
            "`@1` matches its default, so it is NULL"
        );
    }

    #[test]
    fn required_zero_is_an_empty_data_array() {
        let value = DefaultsEnc {
            required: 0,
            defaulted: 7,
            optional: None,
        };
        let bytes = encode(&value);
        // The `@0` span is empty, and the entry type is still DATA.
        assert_eq!(entries(&bytes)[0], (EntryType::DATA, 2));
        assert_eq!(bytes.len(), 6);
    }

    #[test]
    fn an_optional_empty_list_is_written() {
        let mut value = minimal();
        value.maybe = Some(&[]);
        let bytes = encode(&value);
        let view = TestWide::open(Block::parse(&bytes).unwrap().array().as_table().unwrap())
            .expect("round-trips");
        let maybe = view.maybe().expect("present");
        assert_eq!(maybe.len(), 0);
    }

    #[test]
    fn an_empty_defaulted_list_is_omitted() {
        let mut value = minimal();
        value.nums = &[1, 2, 3];
        let bytes = encode(&value);
        let view = TestWide::open(Block::parse(&bytes).unwrap().array().as_table().unwrap())
            .expect("round-trips");
        assert_eq!(view.nums().as_bytes(), &[1, 2, 3]);

        // The same value with an empty list omits the member entirely.
        value.nums = &[];
        let bytes = encode(&value);
        let view = TestWide::open(Block::parse(&bytes).unwrap().array().as_table().unwrap())
            .expect("round-trips");
        assert_eq!(view.nums().len(), 0);
    }

    #[test]
    fn count_ranges_are_enforced() {
        let mut out = [0u8; 64];
        let fixed = ScalarListEnc::new(&[1u8, 2][..], Range::fixed(3));
        assert_eq!(
            fixed.encode_into(&mut out).map(|_| ()).err(),
            Some(EncodeError::invalid(COUNT_OUT_OF_RANGE))
        );
        let too_many = ScalarListEnc::new(&[1u8, 2][..], Range::max(1));
        assert_eq!(
            too_many.encode_into(&mut out).map(|_| ()).err(),
            Some(EncodeError::invalid(COUNT_OUT_OF_RANGE))
        );
        let string = BytesEnc::new(b"toolong", Range::max(2));
        assert_eq!(
            string.encode_into(&mut out).map(|_| ()).err(),
            Some(EncodeError::invalid(COUNT_OUT_OF_RANGE))
        );
        let list = StrListEnc::new(&["ok", "toolong"][..], Range::UNBOUNDED, Range::max(2));
        assert_eq!(
            list.encode_into(&mut out).map(|_| ()).err(),
            Some(EncodeError::invalid(ELEMENT_OUT_OF_RANGE))
        );
        // A short buffer is an error, not a truncation.
        let empty = ScalarListEnc::new(&[1u8, 2, 3][..], Range::UNBOUNDED);
        assert_eq!(
            empty.encode_into(&mut [0u8; 2]).map(|_| ()).err(),
            Some(EncodeError::BufferTooSmall)
        );
    }

    #[test]
    fn values_too_deep_or_too_large_are_rejected() {
        /// Reports a chosen nesting depth and payload size.
        struct Stub {
            depth: u8,
            size: usize,
        }

        impl ArrayToBytes for Stub {
            fn entry_type(&self) -> EntryType {
                EntryType::TABLE
            }
            fn byte_size(&self) -> usize {
                self.size
            }
            fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
                Ok(STRUCT_ID_UNSPECIFIED)
            }
            fn encode_into(&self, _out: &mut [u8]) -> Result<usize, EncodeError> {
                Ok(0)
            }
        }

        impl Encode for Stub {
            fn nesting_depth(&self) -> u8 {
                self.depth
            }
        }

        let mut out = [0u8; 64];
        let at_limit = Stub {
            depth: NESTING_DEPTH_MAX,
            size: 0,
        };
        assert_eq!(encode_root(&at_limit, &mut out).map(|_| ()).err(), None);

        let too_deep = Stub {
            depth: NESTING_DEPTH_MAX + 1,
            size: 0,
        };
        assert_eq!(
            encode_root(&too_deep, &mut out).map(|_| ()).err(),
            Some(EncodeError::invalid("nesting depth exceeded"))
        );

        let too_large = Stub {
            depth: 0,
            size: SIZE_MAX + 1,
        };
        assert_eq!(
            encode_root(&too_large, &mut out).map(|_| ()).err(),
            Some(EncodeError::too_large("content size exceeds SIZE_MAX"))
        );
    }

    #[test]
    fn a_string_list_counts_as_a_nested_table() {
        /// `struct Names { @0 names utf8<..><..4> }`: one `TABLE` member whose
        /// own elements are `DATA`, so the struct is one level deep.
        struct NamesEnc<'a> {
            names: &'a [&'a str],
        }

        macro_rules! names_items {
            ($this:expr, $items:ident) => {
                let names = StrListEnc::new($this.names, Range::max(4), Range::UNBOUNDED);
                let $items: [Option<&dyn ArrayToBytes>; 1] = [if $this.names.is_empty() {
                    None
                } else {
                    Some(&names)
                }];
            };
        }

        impl ArrayToBytes for NamesEnc<'_> {
            fn entry_type(&self) -> EntryType {
                EntryType::TABLE
            }
            fn byte_size(&self) -> usize {
                names_items!(self, items);
                table_byte_size(&items)
            }
            fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
                names_items!(self, items);
                encode_table(&items, out)
            }
            fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
                struct_id_metadata(None)
            }
        }

        impl Encode for NamesEnc<'_> {
            fn nesting_depth(&self) -> u8 {
                if self.names.is_empty() {
                    0
                } else {
                    1
                }
            }
        }

        let value = NamesEnc {
            names: &["alice", "bob"],
        };
        let bytes = encode(&value);
        let block = Block::parse(&bytes).unwrap();
        let table = block.array().as_table().unwrap();
        assert_eq!(
            table.height(),
            value.nesting_depth(),
            "a string list is a nested TABLE"
        );
        assert_eq!(value.nesting_depth(), 1);

        // An empty list is omitted, so the struct stays flat.
        let empty = NamesEnc { names: &[] };
        assert_eq!(
            Block::parse(&encode(&empty))
                .unwrap()
                .array()
                .as_table()
                .unwrap()
                .height(),
            empty.nesting_depth()
        );
    }

    /// `struct Root { @0 x T optional }`, as codegen would emit it.
    struct OneScalarEnc {
        x: Option<CompactInt>,
    }

    impl OneScalarEnc {
        fn new<T: Scalar>(x: Option<T>) -> Self {
            Self {
                x: x.map(CompactInt::new),
            }
        }
    }

    impl ArrayToBytes for OneScalarEnc {
        fn entry_type(&self) -> EntryType {
            EntryType::TABLE
        }
        fn byte_size(&self) -> usize {
            let items: [Option<&dyn ArrayToBytes>; 1] =
                [self.x.as_ref().map(|value| value as &dyn ArrayToBytes)];
            table_byte_size(&items)
        }
        fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
            let items: [Option<&dyn ArrayToBytes>; 1] =
                [self.x.as_ref().map(|value| value as &dyn ArrayToBytes)];
            encode_table(&items, out)
        }
        fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
            struct_id_metadata(None)
        }
    }

    impl Encode for OneScalarEnc {
        fn nesting_depth(&self) -> u8 {
            0
        }
    }

    /// `struct Root { @0 a u32, @1 b i8 optional }`.
    struct TwoScalarEnc {
        a: CompactInt,
        b: Option<CompactInt>,
    }

    impl ArrayToBytes for TwoScalarEnc {
        fn entry_type(&self) -> EntryType {
            EntryType::TABLE
        }
        fn byte_size(&self) -> usize {
            let items: [Option<&dyn ArrayToBytes>; 2] = [
                Some(&self.a),
                self.b.as_ref().map(|value| value as &dyn ArrayToBytes),
            ];
            table_byte_size(&items)
        }
        fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
            let items: [Option<&dyn ArrayToBytes>; 2] = [
                Some(&self.a),
                self.b.as_ref().map(|value| value as &dyn ArrayToBytes),
            ];
            encode_table(&items, out)
        }
        fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
            struct_id_metadata(None)
        }
    }

    impl Encode for TwoScalarEnc {
        fn nesting_depth(&self) -> u8 {
            0
        }
    }

    fn assert_block<E: Encode>(value: &E, expected_hex: &str) {
        let expected = hex::decode(expected_hex).expect("hex");
        assert_eq!(encode(value), expected, "block bytes");
    }

    #[test]
    fn blocks_match_the_python_encoder() {
        // Blocks produced by the Python implementation
        // (`hashbuffers.schema_json` + `codec.Block`) for
        // `struct Root { @0 x u16 optional }`.
        let unsigned: &[(u16, &str)] = &[
            (0, "0220ffff0260"),
            (1, "0320ffff026001"),
            (255, "0320ffff0260ff"),
            (256, "0420ffff02600001"),
            (32767, "0420ffff0260ff7f"),
            (32768, "0420ffff02600080"),
            (65535, "0420ffff0260ffff"),
        ];
        for (value, expected) in unsigned {
            assert_block(&OneScalarEnc::new(Some(*value)), expected);
        }

        // The same for `struct Root { @0 x i16 optional }`.
        let signed: &[(i16, &str)] = &[
            (-32768, "0420ffff02600080"),
            (-256, "0420ffff026000ff"),
            (-129, "0420ffff02607fff"),
            (-128, "0320ffff026080"),
            (-1, "0320ffff0260ff"),
            (0, "0220ffff0260"),
            (1, "0320ffff026001"),
            (127, "0320ffff02607f"),
            (128, "0420ffff02608000"),
            (255, "0420ffff0260ff00"),
            (256, "0420ffff02600001"),
            (32767, "0420ffff0260ff7f"),
        ];
        for (value, expected) in signed {
            assert_block(&OneScalarEnc::new(Some(*value)), expected);
        }

        // `struct Root { @0 a u32, @1 b i8 optional }`: the required zero is a
        // present but empty DATA entry, and the negative is one byte.
        assert_block(
            &TwoScalarEnc {
                a: CompactInt::new(0u32),
                b: None,
            },
            "0220ffff0260",
        );
        assert_block(
            &TwoScalarEnc {
                a: CompactInt::new(255u32),
                b: Some(CompactInt::new(-1i8)),
            },
            "0620ffff04600560ffff",
        );
        assert_block(
            &TwoScalarEnc {
                a: CompactInt::new(u32::MAX),
                b: Some(CompactInt::new(127i8)),
            },
            "0920ffff04600860ffffffff7f",
        );

        // The same Python block, read back as each signedness: one byte with
        // the high bit set is 255 for an unsigned type and -1 for a signed one.
        let block = hex::decode("0320ffff0260ff").expect("hex");
        let parsed = crate::codec::Block::parse(&block).expect("valid block");
        let table = parsed.array().as_table().expect("a table");
        assert_eq!(
            crate::schema::member::optional::<crate::schema::ScalarOf<u16>>(&table, 0),
            Ok(Some(255))
        );
        assert_eq!(
            crate::schema::member::optional::<crate::schema::ScalarOf<i16>>(&table, 0),
            Ok(Some(-1))
        );
    }

    #[test]
    fn canonical_block_from_a_full_value() {
        let value = TestWideEnc {
            req_u8: 42,
            opt_i16: Some(-1),
            def_u32: 7,
            req_str: "hey",
            opt_str: None,
            def_str: "hi",
            nums: &[7, 8],
            maybe: Some(&[1]),
            inner: TestInnerEnc { value: 9 },
            opt_inner: Some(&TestInnerEnc { value: 3 }),
            flag: Some(true),
        };
        let bytes = encode(&value);
        let block = Block::parse(&bytes).expect("valid block");
        let view = TestWide::open(block.array().as_table().unwrap()).expect("round-trips");
        assert_eq!(view.req_u8(), 42);
        assert_eq!(view.opt_i16(), Some(-1));
        assert_eq!(view.def_u32(), 7);
        assert_eq!(view.req_str(), "hey");
        assert_eq!(view.opt_str(), None);
        assert_eq!(view.def_str(), "hi");
        assert_eq!(view.nums().as_bytes(), &[7, 8]);
        assert_eq!(view.maybe().map(|list| list.len()), Some(1));
        assert_eq!(view.inner().value(), 9);
        assert_eq!(view.opt_inner().map(|inner| inner.value()), Some(3));
        assert_eq!(view.flag(), Some(true));

        // Re-encoding the decoded value is byte-identical: the encoder is
        // canonical.
        let again = encode(&value);
        assert_eq!(again, bytes);
    }

    #[test]
    fn nested_tables_carry_no_struct_id() {
        let value = TestWideEnc {
            req_u8: 1,
            opt_i16: None,
            def_u32: 7,
            req_str: "",
            opt_str: None,
            def_str: "hi",
            nums: &[],
            maybe: None,
            inner: TestInnerEnc { value: 2 },
            opt_inner: None,
            flag: None,
        };
        let bytes = encode(&value);
        let payload = &bytes[4..];
        let heap_start = crate::codec::Entry::from_bytes([payload[0], payload[1]]).value() as usize;
        let inner_entry =
            crate::codec::Entry::from_bytes([payload[heap_start - 2], payload[heap_start - 1]]);
        // The embedded element table starts with its own entry array, not a header.
        assert_eq!(inner_entry.type_(), EntryType::TABLE);
        let element = &payload[inner_entry.value() as usize..];
        let element_entry = crate::codec::Entry::from_bytes([element[0], element[1]]);
        assert_eq!(element_entry.type_(), EntryType::DATA);
    }
}
