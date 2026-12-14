//! `TABLE` arrays: packed entry spans, nesting, and block encoding.

use core::fmt;

use zerocopy::FromBytes;

use super::constants::*;
use super::data::Data;
use super::entry::{Entry, EntryType};
use super::error::{AuxValueMissing, ConstructionError, DecodeError, EncodeError};
use super::links::Links;
use super::slice::SizeMaxSlice;
use super::{Array, ArrayFromBytes, ArrayToBytes};

/// A zero-copy view of one `TABLE` entry and its span.
#[derive(Clone, Copy, Debug)]
pub struct Slot<'a> {
    /// The entry decoded from the table's entry array.
    pub entry: Entry,
    bytes: SizeMaxSlice<'a>,
    parent_nesting_depth: u8,
}

impl<'a> Slot<'a> {
    /// Returns the span bytes.
    pub const fn data(&self) -> SizeMaxSlice<'a> {
        self.bytes
    }

    /// Returns true for a `NULL` slot.
    pub const fn is_null(&self) -> bool {
        matches!(self.entry.type_(), EntryType::NULL)
    }

    /// Decodes the slot's array.
    ///
    /// A `NULL` slot decodes to `None`. An embedded `DATA` array has no stride
    /// on the wire; this schema-less method uses a stride of 1. A schema-aware
    /// reader should validate the real stride with [`Data::new`].
    ///
    /// # Errors
    ///
    /// Returns an error if the slot is malformed. This cannot happen for slots
    /// obtained from a block that was already accepted by
    /// [`crate::codec::Block::parse`].
    pub fn array(&self) -> Option<Array<'a>> {
        match self.entry.type_() {
            EntryType::NULL => None,
            EntryType::DATA => {
                let data = Data::from_trusted(self.bytes, None, self.parent_nesting_depth - 1);
                Some(Array::Data(data))
            }
            EntryType::TABLE => {
                let table = Table::from_trusted(self.bytes, None, self.parent_nesting_depth - 1);
                Some(Array::Table(table))
            }
            EntryType::LINKS => {
                let links = Links::from_trusted(self.bytes, None, self.parent_nesting_depth);
                Some(Array::Links(links))
            }
            _ => unreachable!("parsed table has a valid array type"),
        }
    }
}

/// A `TABLE` `struct_id`.
///
/// `0xffff` means the id is not specified. Values from
/// [`STRUCT_ID_RESERVED_MIN`] upward, except `0xffff`, are reserved for the
/// codec.
#[derive(Copy, Clone, Debug, PartialEq, Eq, Hash)]
pub enum StructId {
    /// A schema id below the reserved range.
    Specified(u16),
    /// An id in the reserved range.
    Reserved(u16),
    /// [`STRUCT_ID_UNSPECIFIED`] (`0xffff`).
    Unspecified,
}

impl StructId {
    /// Returns true for an id in the reserved range.
    pub const fn is_reserved(self) -> bool {
        matches!(self, Self::Reserved(_))
    }

    /// Returns the 16-bit wire value.
    pub const fn to_raw(self) -> u16 {
        match self {
            Self::Specified(id) => id,
            Self::Reserved(id) => id,
            Self::Unspecified => STRUCT_ID_UNSPECIFIED,
        }
    }
}

impl From<u16> for StructId {
    fn from(value: u16) -> Self {
        if value == STRUCT_ID_UNSPECIFIED {
            Self::Unspecified
        } else if value >= STRUCT_ID_RESERVED_MIN {
            Self::Reserved(value)
        } else {
            Self::Specified(value)
        }
    }
}

impl From<Option<u16>> for StructId {
    fn from(value: Option<u16>) -> Self {
        value.map(StructId::from).unwrap_or(StructId::Unspecified)
    }
}

/// A zero-copy view of a `TABLE` array.
#[derive(Clone, Copy)]
pub struct Table<'a> {
    bytes: SizeMaxSlice<'a>,
    entries: &'a [Entry],
    nesting_depth: u8,
    struct_id: StructId,
}

impl<'a> Table<'a> {
    /// Returns an empty table.
    ///
    /// This is the encoding of a struct whose members are all absent, and the
    /// value a `default=empty` list returns when it is absent from the block.
    pub const fn empty() -> Self {
        Self {
            bytes: SizeMaxSlice::empty(),
            entries: &[],
            nesting_depth: NESTING_DEPTH_MAX,
            struct_id: StructId::Unspecified,
        }
    }

    /// Validates and wraps a `TABLE` payload.
    ///
    /// `nesting_depth` is the remaining nesting budget. A block starts at
    /// [`NESTING_DEPTH_MAX`]; an embedded table gets its parent's budget minus
    /// one. `struct_id` is `Some` for a `TABLE` block and `None` for a table
    /// embedded in another table.
    ///
    /// # Errors
    ///
    /// Returns an error for any violation of the `TABLE` invariants, including
    /// malformed nested tables and links.
    pub fn parse(
        bytes: SizeMaxSlice<'a>,
        nesting_depth: u8,
        struct_id: Option<u16>,
    ) -> Result<Self, DecodeError> {
        if nesting_depth > NESTING_DEPTH_MAX {
            return Err(DecodeError::invalid("invalid nesting depth"));
        }
        let struct_id = StructId::from(struct_id);
        if struct_id.is_reserved() {
            return Err(DecodeError::reserved("reserved struct_id"));
        }

        if bytes.is_empty() {
            return Ok(Self {
                bytes,
                entries: &[],
                nesting_depth,
                struct_id,
            });
        }

        let Some(entry_bytes) = bytes.as_slice().get(..2) else {
            return Err(DecodeError::invalid("table shorter than one entry"));
        };
        let first_entry = Entry::from_bytes(entry_bytes.try_into().unwrap());
        let heap_start = first_entry.value() as usize;
        if heap_start == 0 {
            return Err(DecodeError::invalid("heap_start is zero"));
        }
        if heap_start > bytes.len() {
            return Err(DecodeError::invalid("heap_start past end"));
        }
        if heap_start % 2 != 0 {
            return Err(DecodeError::invalid("heap_start is odd"));
        }

        let entries = <[Entry]>::ref_from_bytes(bytes.subslice(0..heap_start).unwrap().as_slice())
            .map_err(|_| DecodeError::invalid("heap_start is odd"))?;

        // Pass 1: validate entry types and the offset sequence.
        for (index, entry) in entries.iter().enumerate() {
            let start = usize::from(entry.value());
            let end = if index + 1 < entries.len() {
                usize::from(entries[index + 1].value())
            } else {
                bytes.len()
            };
            if end < start {
                return Err(DecodeError::invalid("entry offsets decrease"));
            }
            if end > bytes.len() {
                return Err(DecodeError::invalid("entry offset past end"));
            }
            // at this moment, start is already guaranteed valid:
            // * either it is the first entry, which was validated before entering the loop
            // * or it is the previous entry's end, which was validated in the previous
            //   iteration

            let span = bytes.subslice(start..end).unwrap();
            match entry.type_() {
                EntryType::NULL => {
                    if start != end {
                        return Err(DecodeError::invalid("non-empty NULL span"));
                    }
                }
                EntryType::TABLE => {
                    if nesting_depth == 0 {
                        return Err(DecodeError::limit_exceeded("nesting depth exceeded"));
                    }
                    Table::from_untrusted(span, None, nesting_depth - 1)?;
                }
                EntryType::LINKS => {
                    Links::parse_embedded(span)?;
                }
                EntryType::DATA => {
                    Data::from_untrusted(span, None, NESTING_DEPTH_MAX)?;
                }
                _ => return Err(DecodeError::reserved("reserved entry type")),
            }
        }

        Ok(Self {
            bytes,
            entries,
            nesting_depth,
            struct_id,
        })
    }

    /// Returns the payload bytes.
    pub const fn bytes(&self) -> SizeMaxSlice<'a> {
        self.bytes
    }

    /// Returns the number of entries.
    pub const fn len(&self) -> usize {
        self.entries.len()
    }

    /// Returns the actual nesting height of this table.
    ///
    /// An empty table has height 0. A table containing nested tables has height
    /// `1 + max(child height)`. This is the construction-side value of
    /// `nesting_depth`; the parsing budget stored in [`Table::nesting_depth`]
    /// is an upper bound and can be larger.
    pub fn height(&self) -> u8 {
        let mut maximum = 0u8;
        let mut has_nested = false;
        for slot in self.iter() {
            if slot.entry.type_() == EntryType::TABLE {
                has_nested = true;
                if let Some(Array::Table(child)) = slot.array() {
                    maximum = maximum.max(child.height());
                }
            }
        }
        if has_nested {
            maximum.saturating_add(1)
        } else {
            0
        }
    }

    /// Returns true if the table has no entries.
    pub const fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Returns the remaining nesting budget.
    pub const fn nesting_depth(&self) -> u8 {
        self.nesting_depth
    }

    /// Returns the `struct_id`, if the table came from a block.
    pub const fn struct_id(&self) -> StructId {
        self.struct_id
    }

    /// Returns entry `index`, or `None` if it is out of range.
    pub fn entry(&self, index: usize) -> Option<Entry> {
        self.entries.get(index).cloned()
    }

    /// Returns slot `index`, or `None` if it is out of range.
    ///
    /// A `NULL` entry produces a slot whose [`Slot::is_null`] is true.
    pub fn slot(&self, index: usize) -> Option<Slot<'a>> {
        let entry = *self.entries.get(index)?;
        let start = usize::from(entry.value());
        let end = if index + 1 < self.entries.len() {
            usize::from(self.entries[index + 1].value())
        } else {
            self.bytes.len()
        };
        Some(Slot {
            entry,
            bytes: self.bytes.subslice(start..end).unwrap(),
            parent_nesting_depth: self.nesting_depth,
        })
    }

    /// Iterates over all slots.
    pub fn iter(&self) -> impl Iterator<Item = Slot<'a>> + '_ {
        (0..self.len()).map(move |index| self.slot(index).unwrap())
    }
}

impl fmt::Debug for Table<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Table")
            .field("entries", &self.len())
            .field("nesting_depth", &self.nesting_depth)
            .field("struct_id", &self.struct_id)
            .finish()
    }
}

impl<'a> ArrayFromBytes<'a> for Table<'a> {
    fn from_untrusted(
        bytes: SizeMaxSlice<'a>,
        metadata: Option<u16>,
        nesting_depth: u8,
    ) -> Result<Self, DecodeError> {
        Table::parse(bytes, nesting_depth, metadata)
    }

    fn from_trusted(bytes: SizeMaxSlice<'a>, metadata: Option<u16>, nesting_depth: u8) -> Self {
        if bytes.is_empty() {
            return Self {
                bytes,
                entries: &[],
                nesting_depth,
                struct_id: metadata.into(),
            };
        }

        let first_entry = Entry::from_bytes(bytes[..2].try_into().unwrap());
        let heap_start = first_entry.value() as usize;

        let entries =
            <[Entry]>::ref_from_bytes(bytes.subslice(0..heap_start).unwrap().as_slice()).unwrap();
        Self {
            bytes,
            entries,
            nesting_depth,
            struct_id: metadata.into(),
        }
    }
}

/// Writes one entry of a `TABLE` payload and its span, returning the next heap
/// offset.
///
/// `None` writes a `NULL` entry, whose span is empty: its offset stays the
/// start of the next entry's data, which is the current heap offset.
///
/// # Errors
///
/// Returns an error when the offset does not fit an entry, when the item cannot
/// be encoded, or when `payload` is too small.
pub fn write_table_entry(
    payload: &mut [u8],
    index: usize,
    heap_offset: usize,
    item: Option<&dyn ArrayToBytes>,
) -> Result<usize, EncodeError> {
    let entry = Entry::new(
        item.map_or(EntryType::NULL, |item| item.entry_type()),
        heap_offset as u16,
    )?;
    let Some(entry_slot) = payload.get_mut(2 * index..2 * index + 2) else {
        return Err(EncodeError::BufferTooSmall);
    };
    entry_slot.copy_from_slice(&entry.to_bytes());

    let Some(item) = item else {
        // A `NULL` entry's span is empty: it starts where the next one does.
        return Ok(heap_offset);
    };
    let size = item.byte_size();
    let Some(span) = payload.get_mut(heap_offset..heap_offset + size) else {
        return Err(EncodeError::BufferTooSmall);
    };
    let written = item.encode_into(span)?;
    Ok(heap_offset + written)
}

/// Encoder for a `TABLE` array.
///
/// A `None` item is a `NULL` slot. Entry offsets are packed with no padding,
/// and each item is written through [`ArrayToBytes`].
pub struct TableEncoder<'a> {
    struct_id: StructId,
    items: &'a [Option<&'a dyn ArrayToBytes>],
}

impl<'a> TableEncoder<'a> {
    /// Creates an encoder for `items`.
    ///
    /// `struct_id` is stored as the block metadata. Embedded tables use
    /// [`StructId::Unspecified`].
    pub const fn new(struct_id: StructId, items: &'a [Option<&'a dyn ArrayToBytes>]) -> Self {
        Self { struct_id, items }
    }
}

impl ArrayToBytes for Table<'_> {
    fn entry_type(&self) -> EntryType {
        EntryType::TABLE
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        out[..self.byte_size()].copy_from_slice(self.bytes.as_slice());
        Ok(self.byte_size())
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        Ok(self.struct_id.to_raw())
    }

    fn byte_size(&self) -> usize {
        self.bytes.len()
    }
}

impl ArrayToBytes for TableEncoder<'_> {
    fn entry_type(&self) -> EntryType {
        EntryType::TABLE
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        let mut heap_offset = 2 * self.items.len();
        for (index, item) in self.items.iter().enumerate() {
            heap_offset = write_table_entry(out, index, heap_offset, *item)?;
        }
        Ok(heap_offset)
    }

    fn validate_block(&self) -> Result<(), ConstructionError> {
        if self.struct_id.is_reserved() {
            return Err(ConstructionError::invalid("reserved struct_id"));
        }
        Ok(())
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        Ok(self.struct_id.to_raw())
    }

    fn byte_size(&self) -> usize {
        2 * self.items.len()
            + self
                .items
                .iter()
                .map(|item| item.map_or(0, |item| item.byte_size()))
                .sum::<usize>()
    }
}

#[cfg(test)]
mod tests {
    extern crate alloc;

    use alloc::vec;
    use alloc::vec::Vec;

    use super::super::Block;
    use super::*;
    use crate::codec::block::encode_block;
    use crate::codec::block::tests::make_block;
    use crate::codec::Link;

    fn make_table_block(payload: &[u8], struct_id: u16) -> Vec<u8> {
        make_block(EntryType::TABLE, struct_id, payload)
    }

    fn encode_table_block(
        items: &[Option<&dyn ArrayToBytes>],
        struct_id: u16,
        out: &mut [u8],
    ) -> Result<usize, EncodeError> {
        let table = TableEncoder::new(StructId::from(struct_id), items);
        encode_block(&table, out)
    }

    fn wrap_table(child: &[u8]) -> Vec<u8> {
        let mut payload = Entry::new(EntryType::TABLE, 2).unwrap().to_bytes().to_vec();
        payload.extend_from_slice(child);
        payload
    }

    fn table_payload(entries: &[Entry], heap: &[u8]) -> Vec<u8> {
        let mut payload = Vec::new();
        for entry in entries {
            payload.extend_from_slice(&entry.to_bytes());
        }
        payload.extend_from_slice(heap);
        payload
    }

    #[test]
    fn empty_table_block() {
        let bytes = make_table_block(&[], STRUCT_ID_UNSPECIFIED);
        let block = Block::parse(&bytes).unwrap();
        let table = block.array().as_table().unwrap();
        assert_eq!(table.len(), 0);
        assert!(table.is_empty());
        assert_eq!(table.struct_id(), StructId::Unspecified);
        assert_eq!(table.nesting_depth(), NESTING_DEPTH_MAX);
        assert_eq!(table.entry(0), None);
        assert!(table.slot(0).is_none());
        assert_eq!(table.iter().count(), 0);
    }

    #[test]
    fn table_slots_pack_spans_without_padding() {
        // Three entries: DATA "aa", NULL, DATA "bbcc". The heap starts at 6.
        let payload = table_payload(
            &[
                Entry::new(EntryType::DATA, 6).unwrap(),
                Entry::new(EntryType::NULL, 7).unwrap(),
                Entry::new(EntryType::DATA, 7).unwrap(),
            ],
            &[0xaa, 0xbb, 0xcc],
        );
        let bytes = make_table_block(&payload, 0x1234);
        let block = Block::parse(&bytes).unwrap();
        assert_eq!(block.element_count(), 3);
        let table = block.array().as_table().unwrap();
        assert_eq!(table.struct_id(), StructId::Specified(0x1234));
        assert_eq!(table.bytes().as_slice(), payload.as_slice());

        let first = table.slot(0).unwrap();
        assert_eq!(first.entry.type_(), EntryType::DATA);
        assert_eq!(first.data().as_slice(), &[0xaa]);
        assert!(!first.is_null());
        assert_eq!(
            first.array().unwrap().as_data().unwrap().bytes().as_slice(),
            &[0xaa]
        );

        let second = table.slot(1).unwrap();
        assert!(second.is_null());
        assert!(second.data().is_empty());
        assert!(second.array().is_none());

        let third = table.slot(2).unwrap();
        assert_eq!(third.data().as_slice(), &[0xbb, 0xcc]);
        assert_eq!(third.array().unwrap().as_data().unwrap().len(), 2);

        let slots: Vec<_> = table.iter().map(|slot| slot.data().as_slice()).collect();
        assert_eq!(slots, vec![&[0xaa][..], &[][..], &[0xbb, 0xcc][..]]);
    }

    #[test]
    fn table_validation_errors() {
        assert_eq!(
            Block::parse(&make_table_block(&[0], STRUCT_ID_UNSPECIFIED)).unwrap_err(),
            DecodeError::invalid("table shorter than one entry")
        );

        let zero = table_payload(&[Entry::new(EntryType::NULL, 0).unwrap()], &[]);
        assert_eq!(
            Block::parse(&make_table_block(&zero, STRUCT_ID_UNSPECIFIED)).unwrap_err(),
            DecodeError::invalid("heap_start is zero")
        );

        let odd = table_payload(&[Entry::new(EntryType::NULL, 3).unwrap()], &[0]);
        assert_eq!(
            Block::parse(&make_table_block(&odd, STRUCT_ID_UNSPECIFIED)).unwrap_err(),
            DecodeError::invalid("heap_start is odd")
        );

        let past = table_payload(&[Entry::new(EntryType::NULL, 8).unwrap()], &[0, 0, 0, 0]);
        assert_eq!(
            Block::parse(&make_table_block(&past, STRUCT_ID_UNSPECIFIED)).unwrap_err(),
            DecodeError::invalid("heap_start past end")
        );

        let entry_past = table_payload(
            &[
                Entry::new(EntryType::DATA, 4).unwrap(),
                Entry::new(EntryType::DATA, 5).unwrap(),
            ],
            &[],
        );
        assert_eq!(
            Block::parse(&make_table_block(&entry_past, STRUCT_ID_UNSPECIFIED)).unwrap_err(),
            DecodeError::invalid("entry offset past end")
        );

        let decreasing = table_payload(
            &[
                Entry::new(EntryType::DATA, 4).unwrap(),
                Entry::new(EntryType::DATA, 3).unwrap(),
            ],
            &[0],
        );
        assert_eq!(
            Block::parse(&make_table_block(&decreasing, STRUCT_ID_UNSPECIFIED)).unwrap_err(),
            DecodeError::invalid("entry offsets decrease")
        );

        let non_empty_null = table_payload(&[Entry::new(EntryType::NULL, 2).unwrap()], &[0, 0]);
        assert_eq!(
            Block::parse(&make_table_block(&non_empty_null, STRUCT_ID_UNSPECIFIED)).unwrap_err(),
            DecodeError::invalid("non-empty NULL span")
        );

        let reserved = table_payload(&[Entry::new(EntryType::RESERVED(4), 2).unwrap()], &[]);
        assert_eq!(
            Block::parse(&make_table_block(&reserved, STRUCT_ID_UNSPECIFIED)).unwrap_err(),
            DecodeError::reserved("reserved entry type")
        );

        assert_eq!(
            Block::parse(&make_table_block(&[], 0xff00)).unwrap_err(),
            DecodeError::reserved("reserved struct_id")
        );
        assert_eq!(
            Table::parse(SizeMaxSlice::empty(), NESTING_DEPTH_MAX + 1, None).unwrap_err(),
            DecodeError::invalid("invalid nesting depth")
        );
    }

    #[test]
    fn nested_table_depth_is_bounded() {
        let mut payload = Vec::new();
        for _ in 0..NESTING_DEPTH_MAX {
            payload = wrap_table(&payload);
        }
        let bytes = make_table_block(&payload, STRUCT_ID_UNSPECIFIED);
        Block::parse(&bytes).unwrap();

        let too_deep = wrap_table(&payload);
        assert_eq!(
            Block::parse(&make_table_block(&too_deep, STRUCT_ID_UNSPECIFIED)).unwrap_err(),
            DecodeError::limit_exceeded("nesting depth exceeded")
        );
    }

    #[test]
    fn embedded_table_depth_and_data() {
        // A TABLE entry containing a DATA entry.
        let child_payload = table_payload(&[Entry::new(EntryType::DATA, 2).unwrap()], &[0x2a]);
        let mut payload = Entry::new(EntryType::TABLE, 2).unwrap().to_bytes().to_vec();
        payload.extend_from_slice(&child_payload);
        let bytes = make_table_block(&payload, STRUCT_ID_UNSPECIFIED);
        let block = Block::parse(&bytes).unwrap();

        let outer = block.array().as_table().unwrap();
        let child = outer.slot(0).unwrap().array().unwrap().as_table().unwrap();
        assert_eq!(child.nesting_depth(), NESTING_DEPTH_MAX - 1);
        assert_eq!(child.struct_id(), StructId::Unspecified);
        assert_eq!(
            child
                .slot(0)
                .unwrap()
                .array()
                .unwrap()
                .as_data()
                .unwrap()
                .bytes()
                .as_slice(),
            &[0x2a]
        );
    }

    #[test]
    fn encoder_table_roundtrip_and_packing() {
        let inner_bytes = [0x2a];
        let inner_data = Data::new(SizeMaxSlice::new(&inner_bytes).unwrap(), 1).unwrap();
        let inner_items = [Some(&inner_data as &dyn ArrayToBytes)];
        let inner = TableEncoder::new(StructId::Unspecified, &inner_items);
        let mut inner_payload = [0u8; 16];
        let inner_len = inner.encode_into(&mut inner_payload).unwrap();
        assert_eq!(inner_len, 3);
        assert_eq!(inner.byte_size(), 3);
        let inner_table = Table::parse(
            SizeMaxSlice::new(&inner_payload[..inner_len]).unwrap(),
            NESTING_DEPTH_MAX,
            None,
        )
        .unwrap();
        assert_eq!(inner_table.height(), 0);

        let links = [Link::new([7; 32], 1), Link::new([8; 32], 2)];
        let links_array = Links::new(&links, EntryType::DATA, 0).unwrap();
        let first_data = Data::new(SizeMaxSlice::new(&[0xaa]).unwrap(), 1).unwrap();
        let second_data = Data::new(SizeMaxSlice::new(&[0xbb, 0xcc]).unwrap(), 1).unwrap();
        let items = [
            None,
            Some(&first_data as &dyn ArrayToBytes),
            Some(&second_data as &dyn ArrayToBytes),
            Some(&links_array as &dyn ArrayToBytes),
            Some(&inner as &dyn ArrayToBytes),
        ];

        let mut payload = vec![0u8; SIZE_MAX];
        let encoded_len = TableEncoder::new(StructId::Unspecified, &items)
            .encode_into(&mut payload)
            .unwrap();
        assert_eq!(encoded_len, 10 + 1 + 2 + 72 + 3);

        let table = Table::parse(
            SizeMaxSlice::new(&payload[..encoded_len]).unwrap(),
            NESTING_DEPTH_MAX,
            None,
        )
        .unwrap();
        assert_eq!(table.len(), 5);
        assert_eq!(table.height(), 1);
        assert_eq!(table.entry(0).unwrap().value(), 10);
        assert_eq!(table.entry(1).unwrap().value(), 10);
        assert_eq!(table.entry(2).unwrap().value(), 11);
        assert_eq!(table.entry(3).unwrap().value(), 13);
        assert_eq!(table.entry(4).unwrap().value(), 85);

        assert!(table.slot(0).unwrap().is_null());
        assert_eq!(table.slot(1).unwrap().data().as_slice(), &[0xaa]);
        assert_eq!(table.slot(2).unwrap().data().as_slice(), &[0xbb, 0xcc]);
        let links_view = table.slot(3).unwrap().array().unwrap().as_links().unwrap();
        assert_eq!(links_view.len(), 2);
        assert_eq!(links_view.get(0).unwrap().limit(), 1);
        assert_eq!(
            table
                .slot(4)
                .unwrap()
                .array()
                .unwrap()
                .as_table()
                .unwrap()
                .height(),
            0
        );

        let mut block_out = vec![0u8; SIZE_MAX + 4];
        let block_len = encode_table_block(&items, 0x1234, &mut block_out).unwrap();
        assert_eq!(block_len, 4 + encoded_len);
        let block = Block::parse(&block_out[..block_len]).unwrap();
        let root = block.array().as_table().unwrap();
        assert_eq!(root.struct_id(), StructId::Specified(0x1234));
        assert_eq!(root.len(), 5);
        assert_eq!(root.height(), 1);

        let mut empty = [0u8; 4];
        let empty_len = encode_table_block(&[], STRUCT_ID_UNSPECIFIED, &mut empty).unwrap();
        assert_eq!(empty_len, 4);
        let block = Block::parse(&empty).unwrap();
        let root = block.array().as_table().unwrap();
        assert!(root.is_empty());
        assert_eq!(root.height(), 0);
    }

    #[test]
    fn encoder_table_validation_errors() {
        assert_eq!(
            Links::new(&[], EntryType::DATA, 0).unwrap_err(),
            ConstructionError::invalid("empty links array")
        );
        assert_eq!(
            Table::parse(SizeMaxSlice::new(&[0]).unwrap(), NESTING_DEPTH_MAX, None).unwrap_err(),
            DecodeError::invalid("table shorter than one entry")
        );

        let mut out = [0u8; 8192];
        assert_eq!(
            encode_table_block(&[], 0xff00, &mut out).unwrap_err(),
            EncodeError::invalid("reserved struct_id")
        );

        let one_byte = Data::new(SizeMaxSlice::new(&[1]).unwrap(), 1).unwrap();
        let data_element = [Some(&one_byte as &dyn ArrayToBytes)];
        assert_eq!(
            encode_table_block(&data_element, STRUCT_ID_UNSPECIFIED, &mut [0u8; 4]).unwrap_err(),
            EncodeError::BufferTooSmall
        );

        let oversized = vec![0u8; SIZE_MAX];
        let oversized_data = Data::new(SizeMaxSlice::new(&oversized).unwrap(), 1).unwrap();
        let oversized_elements = [Some(&oversized_data as &dyn ArrayToBytes)];
        let mut oversized_out = vec![0u8; SIZE_MAX + 4];
        assert_eq!(
            encode_table_block(
                &oversized_elements,
                STRUCT_ID_UNSPECIFIED,
                &mut oversized_out
            )
            .unwrap_err(),
            EncodeError::too_large("content size exceeds SIZE_MAX")
        );

        let mut nested_payload = Vec::new();
        for _ in 0..NESTING_DEPTH_MAX {
            let inner = Table::parse(
                SizeMaxSlice::new(&nested_payload).unwrap(),
                NESTING_DEPTH_MAX,
                None,
            )
            .unwrap();
            let items = [Some(&inner as &dyn ArrayToBytes)];
            let encoder = TableEncoder::new(StructId::Unspecified, &items);
            let mut buffer = vec![0u8; encoder.byte_size()];
            let written = encoder.encode_into(&mut buffer).unwrap();
            assert_eq!(written, encoder.byte_size());
            nested_payload = buffer;
        }
        let parsed = Table::parse(
            SizeMaxSlice::new(&nested_payload).unwrap(),
            NESTING_DEPTH_MAX,
            None,
        )
        .unwrap();
        assert_eq!(parsed.height(), NESTING_DEPTH_MAX);

        let too_deep_items = [Some(&parsed as &dyn ArrayToBytes)];
        let too_deep = TableEncoder::new(StructId::Unspecified, &too_deep_items);
        let mut buffer = vec![0u8; too_deep.byte_size()];
        let written = too_deep.encode_into(&mut buffer).unwrap();
        assert_eq!(
            Table::parse(
                SizeMaxSlice::new(&buffer[..written]).unwrap(),
                NESTING_DEPTH_MAX,
                None,
            )
            .unwrap_err(),
            DecodeError::limit_exceeded("nesting depth exceeded")
        );
    }

    #[test]
    fn empty_table_is_a_valid_view() {
        let table = Table::empty();
        assert_eq!(table.len(), 0);
        assert!(table.is_empty());
        assert_eq!(table.height(), 0);
        assert_eq!(table.struct_id(), StructId::Unspecified);
        assert!(table.bytes().is_empty());
        assert_eq!(table.entry(0), None);
    }

    #[test]
    fn struct_id_reserved_range() {
        assert!(!StructId::from(0).is_reserved());
        assert!(!StructId::from(0x1234).is_reserved());
        assert!(StructId::from(0xff00).is_reserved());
        assert!(StructId::from(0xfffe).is_reserved());
        assert!(!StructId::from(STRUCT_ID_UNSPECIFIED).is_reserved());
    }
}
