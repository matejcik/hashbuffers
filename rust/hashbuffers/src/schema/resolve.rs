//! Value families, and values that may live in a linked block.
//!
//! [`SchemaType`] is the runtime half of a generated type: it says which wire
//! array holds the value, how many elements it may contain, and how to validate
//! it. Generated structs implement it for `Foo<'static>`; the runtime
//! implements it for scalars, strings, and their lists.
//!
//! A member that the schema allows to be outlinked does not return its value
//! directly. It returns [`Resolvable`], which the caller either unwraps (the
//! value is embedded in the block it already has) or resolves after fetching
//! the linked block ([`Outlink::resolve`]). The runtime never fetches anything:
//! there is no block store and no callback, so the caller decides when and how
//! to load a block.

use core::marker::PhantomData;

use super::error::{Error, ResolveError};
use super::range::Range;
use crate::codec::links::Digest;
use crate::codec::{Array, Block, EntryType, Link, Links};

/// Error reason for a `LINKS` block where a value block was expected.
pub const LINK_TREES: &str = "link trees are not supported yet";
/// Error reason for a resolved block of the wrong array type.
pub const WRONG_BLOCK_TYPE: &str = "wrong block type";
/// Error reason for a resolved block whose element count differs from the link.
pub const COUNT_MISMATCH: &str = "element count does not match link limit";

/// A family of schema values of one type.
///
/// `View<'a>` is the borrowed value handed to the caller. The family itself is
/// a marker type with no lifetime, so it can be named in a generated getter's
/// return type while the view borrows from the block.
pub trait SchemaType {
    /// The borrowed value.
    type View<'a>: Copy;

    /// The wire type of a block holding this value.
    ///
    /// `TABLE` for structs and for lists of strings or structs; `DATA` for
    /// scalars, strings, and lists of fixed-width elements.
    const LEAF: EntryType;

    /// The allowed element count, or [`Range::UNBOUNDED`] when the value has
    /// none.
    ///
    /// For a string this counts bytes.
    const RANGE: Range;

    /// Validates and wraps an array that is either embedded in a table or the
    /// payload of a block.
    ///
    /// # Errors
    ///
    /// Returns [`Error`] when the array breaks the schema: wrong array type,
    /// bad stride, a count outside [`RANGE`](Self::RANGE), an invalid value, or
    /// a mismatched `struct_id`.
    fn open<'a>(array: Array<'a>) -> Result<Self::View<'a>, Error>;
}

/// A value that is either already available or needs a linked block fetched.
///
/// This enum is `non_exhaustive`: link *trees* (a `LINKS` array with more than
/// one link) are valid wire data but not yet resolvable, so
/// [`Tree`](Self::Tree) currently exposes only the raw links. Callers must
/// match with a wildcard arm.
#[non_exhaustive]
pub enum Resolvable<'a, T: SchemaType> {
    /// The value is embedded in the block the caller already has.
    Ready(T::View<'a>),
    /// The value is in another block; fetch it and call
    /// [`Outlink::resolve`].
    Link(Outlink<T>),
    /// The value is a link tree, which this runtime does not resolve yet.
    Tree(Links<'a>),
}

impl<'a, T: SchemaType> Clone for Resolvable<'a, T> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<'a, T: SchemaType> Copy for Resolvable<'a, T> {}

impl<T: SchemaType> core::fmt::Debug for Resolvable<'_, T> {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        match self {
            Self::Ready(_) => f.write_str("Resolvable::Ready(..)"),
            Self::Link(link) => f.debug_tuple("Resolvable::Link").field(link).finish(),
            Self::Tree(links) => f.debug_tuple("Resolvable::Tree").field(links).finish(),
        }
    }
}

/// A reference to a value in another block.
///
/// The 36-byte link is copied out of the parent block, so the parent buffer can
/// be dropped (or reused for the fetched block) before
/// [`resolve`](Self::resolve) is called.
pub struct Outlink<T: SchemaType> {
    link: Link,
    _t: PhantomData<T>,
}

impl<T: SchemaType> Outlink<T> {
    /// Wraps a wire link.
    pub const fn new(link: Link) -> Self {
        Self {
            link,
            _t: PhantomData,
        }
    }

    /// Returns the wire link: digest plus element limit.
    pub const fn link(&self) -> &Link {
        &self.link
    }

    /// Returns the digest of the block holding the value.
    pub const fn digest(&self) -> Digest {
        self.link.digest()
    }

    /// Returns the element count the fetched block must have.
    pub const fn limit(&self) -> u32 {
        self.link.limit()
    }

    /// Resolves the link against a fetched block.
    ///
    /// Verifies the digest, parses the block, checks its array type and element
    /// count against the link, then validates the value against the schema.
    ///
    /// # Errors
    ///
    /// Returns [`ResolveError::DigestMismatch`] when `block` is not the block
    /// the link names, [`ResolveError::Decode`] when it is not a valid block,
    /// [`ResolveError::Mismatch`] when its type or element count does not fit
    /// the link, and [`ResolveError::Schema`] when the value breaks the schema.
    /// A `LINKS` block here is [`Error::Unsupported`] with [`LINK_TREES`],
    /// because link trees cannot be resolved yet.
    pub fn resolve<'b>(&self, block: &'b [u8]) -> Result<T::View<'b>, ResolveError> {
        if !self.link.verify(block) {
            return Err(ResolveError::DigestMismatch);
        }
        let parsed = Block::parse(block)?;
        if parsed.entry_type() == EntryType::LINKS {
            return Err(ResolveError::Schema(Error::Unsupported(LINK_TREES)));
        }
        if parsed.entry_type() != T::LEAF {
            return Err(ResolveError::Mismatch(WRONG_BLOCK_TYPE));
        }
        if parsed.element_count() != self.link.limit() {
            return Err(ResolveError::Mismatch(COUNT_MISMATCH));
        }
        T::open(parsed.array()).map_err(ResolveError::Schema)
    }
}

impl<T: SchemaType> Clone for Outlink<T> {
    fn clone(&self) -> Self {
        *self
    }
}

impl<T: SchemaType> Copy for Outlink<T> {}

impl<T: SchemaType> core::fmt::Debug for Outlink<T> {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("Outlink").field("link", &self.link).finish()
    }
}

#[cfg(test)]
mod tests {
    extern crate alloc;

    use super::*;
    use crate::codec::links::digest_of;
    use crate::codec::{DecodeError, EntryType, SizeMaxSlice, LINK_SIZE};
    use crate::schema::fixtures::{
        data_block_of, links_block_of, parse_table, table_of, TestLinked,
    };
    use crate::schema::range::UNBOUNDED;
    use crate::schema::Utf8;

    /// A one-link `LINKS` span for `digest` with element `limit`.
    fn link_bytes(digest: Digest, limit: u32) -> [u8; LINK_SIZE] {
        let mut bytes = [0u8; LINK_SIZE];
        bytes[..32].copy_from_slice(&digest);
        bytes[32..].copy_from_slice(&limit.to_le_bytes());
        bytes
    }

    /// An outlink for a `Utf8` value with `limit` bytes.
    fn outlink_of(block: &[u8], limit: u32) -> Outlink<Utf8<0, UNBOUNDED>> {
        Outlink::new(Link::new(digest_of(block), limit))
    }

    #[test]
    fn resolvable_ready_copies() {
        let ready: Resolvable<'_, Utf8<0, 4>> = Resolvable::Ready("abcd");
        let copy = ready;
        match copy {
            Resolvable::Ready(value) => assert_eq!(value, "abcd"),
            _ => panic!("expected a ready value"),
        }
        assert!(alloc::format!("{ready:?}").contains("Ready"));
    }

    #[test]
    fn outlink_exposes_the_link() {
        let link = Link::new([7u8; 32], 5);
        let outlink = Outlink::<Utf8<0, 1024>>::new(link);
        assert_eq!(outlink.digest(), [7u8; 32]);
        assert_eq!(outlink.limit(), 5);
        assert_eq!(outlink.link().limit(), 5);
        assert_eq!(core::mem::size_of::<Link>(), LINK_SIZE);

        // The outlink copies the link out of the array it came from.
        let payload = link_bytes([7u8; 32], 5);
        let copied = {
            let parent = Links::parse_embedded(SizeMaxSlice::new(&payload).expect("fits")).unwrap();
            Outlink::<Utf8<0, 1024>>::new(*parent.get(0).unwrap())
        };
        assert_eq!(copied.limit(), 5);
        assert!(alloc::format!("{copied:?}").contains("Link"));
    }

    #[test]
    fn resolve_returns_the_linked_value() {
        let block = data_block_of(b"abcd", 1);
        let value = outlink_of(&block, 4).resolve(&block).unwrap();
        assert_eq!(value, "abcd");

        // An empty string is an empty `DATA` block.
        let empty = data_block_of(b"", 1);
        assert_eq!(outlink_of(&empty, 0).resolve(&empty).unwrap(), "");
    }

    #[test]
    fn resolve_verifies_the_digest_first() {
        let block = data_block_of(b"abcd", 1);
        let mut tampered = block.clone();
        tampered[5] ^= 0xff;
        assert_eq!(
            outlink_of(&block, 4).resolve(&tampered).unwrap_err(),
            ResolveError::DigestMismatch
        );
    }

    #[test]
    fn resolve_reports_decode_failures() {
        // Two zero bytes hash to themselves but are not a block.
        let block = [0u8, 0];
        assert_eq!(
            outlink_of(&block, 0).resolve(&block).unwrap_err(),
            ResolveError::Decode(DecodeError::length("truncated header"))
        );
    }

    #[test]
    fn resolve_checks_the_block_type_and_count() {
        // A TABLE block where a string (DATA) was expected.
        let table_block = crate::schema::fixtures::block_of(&[2, 0], 0xffff);
        assert_eq!(
            outlink_of(&table_block, 0)
                .resolve(&table_block)
                .unwrap_err(),
            ResolveError::Mismatch(WRONG_BLOCK_TYPE)
        );

        // The link's limit must equal the block's element count.
        let block = data_block_of(b"abcd", 1);
        assert_eq!(
            outlink_of(&block, 3).resolve(&block).unwrap_err(),
            ResolveError::Mismatch(COUNT_MISMATCH)
        );
    }

    #[test]
    fn resolve_validates_against_the_schema() {
        // A DATA block whose bytes are not UTF-8.
        let block = data_block_of(&[0xff], 1);
        assert_eq!(
            outlink_of(&block, 1).resolve(&block).unwrap_err(),
            ResolveError::Schema(Error::InvalidValue {
                index: 0,
                reason: crate::schema::string::INVALID_UTF8
            })
        );

        // A DATA block with the wrong stride for the element type.
        let strided = data_block_of(&[0, 0, 0, 0], 4);
        let outlink = Outlink::<super::super::ScalarListOf<u8, 0, UNBOUNDED>>::new(Link::new(
            digest_of(&strided),
            1,
        ));
        assert_eq!(
            outlink.resolve(&strided).unwrap_err(),
            ResolveError::Schema(Error::BadStride { index: 0 })
        );
    }

    #[test]
    fn link_trees_are_not_resolvable() {
        let block = links_block_of(&[([1u8; 32], 1), ([2u8; 32], 2)]);
        let outlink = outlink_of(&block, 2);
        assert_eq!(
            outlink.resolve(&block).unwrap_err(),
            ResolveError::Schema(Error::Unsupported(LINK_TREES))
        );
    }

    #[test]
    fn a_struct_block_is_checked_for_its_struct_id() {
        let payload = table_of(&[(EntryType::DATA, &[9])]);
        let block = crate::schema::fixtures::block_of(&payload, 7);
        let outlink = Outlink::<crate::schema::fixtures::TestInner<'static>>::new(Link::new(
            digest_of(&block),
            1,
        ));
        assert_eq!(outlink.resolve(&block).unwrap().value(), 9);

        // The same value under a different schema id is rejected.
        let payload = table_of(&[(EntryType::DATA, &[9])]);
        let wrong = crate::schema::fixtures::block_of(&payload, 8);
        let other = Outlink::<crate::schema::fixtures::TestInner<'static>>::new(Link::new(
            digest_of(&wrong),
            1,
        ));
        assert_eq!(
            other.resolve(&wrong).map(|value| value.value()).err(),
            Some(ResolveError::Schema(Error::StructIdMismatch))
        );
    }

    #[test]
    fn outlink_survives_parent_buffer_reuse() {
        let child = data_block_of(b"ab", 1);
        let digest = digest_of(&child);
        let link = link_bytes(digest, 2);
        // The parent is a `TABLE` whose required `@0` is the link.
        let mut buffer = table_of(&[(EntryType::LINKS, &link)]);

        let outlink = {
            let table = parse_table(&buffer);
            match TestLinked::open(table).unwrap().name() {
                Resolvable::Link(outlink) => outlink,
                _ => panic!("expected a link"),
            }
        };

        // Reuse the parent's allocation for the fetched child.
        buffer.clear();
        buffer.extend_from_slice(&child);
        assert_eq!(outlink.resolve(&buffer).unwrap(), "ab");
    }
}
