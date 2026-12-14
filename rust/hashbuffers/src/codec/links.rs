//! `LINKS` arrays: digests, link records, and block encoding.

use core::fmt;

use zerocopy::{FromBytes, Immutable, IntoBytes, KnownLayout, Unaligned};

use super::constants::*;
use super::entry::EntryType;
use super::error::{AuxValueMissing, ConstructionError, DecodeError, EncodeError};
use super::slice::SizeMaxSlice;
use super::{ArrayFromBytes, ArrayToBytes, U32};

/// Mask of the reserved low bits in `LINKS` metadata.
const LINKS_RESERVED_MASK: u16 = (1 << 10) - 1;

/// Shift of `descent_depth` in `LINKS` metadata.
const LINKS_DESCENT_DEPTH_SHIFT: u32 = 10;

/// Shift of `leaf_type` in `LINKS` metadata.
const LINKS_LEAF_TYPE_SHIFT: u32 = 13;

/// A SHA-256 block digest.
pub type Digest = [u8; 32];

/// Wire image of one link. Packed and unaligned by construction.
#[derive(Clone, Copy, FromBytes, IntoBytes, KnownLayout, Immutable, Unaligned, PartialEq, Eq)]
#[repr(C, packed)]
pub struct Link {
    digest: Digest,
    limit: U32,
}

const _: () = assert!(core::mem::size_of::<Link>() == LINK_SIZE);
const _: () = assert!(core::mem::align_of::<Link>() == 1);

impl Link {
    /// Creates a new link.
    pub const fn new(digest: Digest, limit: u32) -> Self {
        Self {
            digest,
            limit: U32::new(limit),
        }
    }

    /// Returns the target block digest.
    pub const fn digest(&self) -> Digest {
        self.digest
    }

    /// Returns the cumulative element limit.
    pub const fn limit(&self) -> u32 {
        self.limit.get()
    }

    /// Returns true when `block` is the block this link names.
    ///
    /// This hashes `block` with SHA-256 and compares it with
    /// [`digest`](Self::digest). Fetching is the caller's job, so a reader can
    /// verify a block it obtained by any means, or verify a digest before
    /// trusting a cache entry.
    pub fn verify(&self, block: &[u8]) -> bool {
        self.digest() == digest_of(block)
    }
}

/// Returns the SHA-256 digest of `block`.
///
/// A block's identity is its digest: the byte string a link stores to name it.
pub fn digest_of(block: &[u8]) -> Digest {
    use sha2::Digest as _;

    let mut digest = [0u8; 32];
    digest.copy_from_slice(&sha2::Sha256::digest(block));
    digest
}

impl fmt::Debug for Link {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Link {{ digest: ")?;
        for byte in self.digest() {
            write!(f, "{byte:02x}")?;
        }
        write!(f, ", limit: {} }}", self.limit())
    }
}

#[repr(transparent)]
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
struct LinksMetadata(u16);

impl LinksMetadata {
    pub const fn new(leaf_type: EntryType, descent_depth: u8) -> Self {
        Self(
            (leaf_type.raw() as u16) << LINKS_LEAF_TYPE_SHIFT
                | (descent_depth as u16) << LINKS_DESCENT_DEPTH_SHIFT,
        )
    }

    pub const fn from_raw(raw: u16) -> Result<Self, DecodeError> {
        if raw & LINKS_RESERVED_MASK != 0 {
            return Err(DecodeError::reserved("links reserved metadata"));
        }
        Ok(Self(raw))
    }

    pub const fn into_raw(self) -> u16 {
        self.0
    }

    pub const fn leaf_type(&self) -> EntryType {
        EntryType::from_raw((self.0 >> LINKS_LEAF_TYPE_SHIFT) as u8)
    }

    pub const fn descent_depth(&self) -> u8 {
        ((self.0 >> LINKS_DESCENT_DEPTH_SHIFT) & 0b111) as u8
    }
}

/// A zero-copy view of a `LINKS` array.
#[derive(Clone, Copy)]
pub struct Links<'a> {
    links: &'a [Link],
    leaf_type: Option<EntryType>,
    descent_depth: u8,
}

impl<'a> Links<'a> {
    /// Validates and wraps a `LINKS` array embedded in a `TABLE`.
    ///
    /// An embedded array has no leaf type on the wire and starts its descent
    /// budget at [`DESCENT_DEPTH_MAX`]. Use [`Links::with_leaf_type`] before
    /// following its links.
    ///
    /// # Errors
    ///
    /// Returns an error if the array is empty, is not a whole number of links,
    /// or has non-increasing limits.
    pub fn parse_embedded(bytes: SizeMaxSlice<'a>) -> Result<Self, DecodeError> {
        let links = <[Link]>::ref_from_bytes(bytes.as_slice())
            .map_err(|_| DecodeError::invalid("links length not multiple of 36"))?;
        if links.is_empty() {
            return Err(DecodeError::invalid("empty links array"));
        }
        validate_limits(links).map_err(DecodeError::from_construction)?;
        Ok(Self {
            links,
            leaf_type: None,
            descent_depth: DESCENT_DEPTH_MAX,
        })
    }

    /// Validates and wraps a standalone `LINKS` block payload.
    ///
    /// # Errors
    ///
    /// In addition to the embedded-array checks, requires a valid leaf type
    /// and a stored descent depth below [`DESCENT_DEPTH_MAX`]. A standalone
    /// block also needs at least two links; that check runs when the array
    /// is encoded as a block.
    pub fn new(
        links: &'a [Link],
        leaf_type: EntryType,
        descent_depth: u8,
    ) -> Result<Self, ConstructionError> {
        if !leaf_type.is_leaf() {
            return Err(ConstructionError::invalid("invalid leaf type"));
        }
        if descent_depth >= DESCENT_DEPTH_MAX {
            return Err(ConstructionError::invalid("stored descent depth exceeded"));
        }
        if links.is_empty() {
            return Err(ConstructionError::invalid("empty links array"));
        }
        validate_limits(links)?;
        Ok(Self {
            links,
            leaf_type: Some(leaf_type),
            descent_depth,
        })
    }

    /// Returns the number of links.
    pub const fn len(&self) -> usize {
        self.links.len()
    }

    /// Returns true if there are no links.
    ///
    /// A parsed `LINKS` array is never empty; this is provided for
    /// completeness.
    pub const fn is_empty(&self) -> bool {
        self.links.is_empty()
    }

    /// Returns the logical element count: the last link's limit.
    pub fn element_count(&self) -> u32 {
        self.links.last().map_or(0, |wire| wire.limit.get())
    }

    /// Returns link `index`, or `None` if it is out of range.
    pub fn get(&self, index: usize) -> Option<&'a Link> {
        self.links.get(index)
    }

    /// Iterates over the links.
    pub fn as_slice(&self) -> &'a [Link] {
        self.links
    }

    /// Returns the leaf type, if known.
    ///
    /// Standalone `LINKS` blocks carry it in their metadata; embedded arrays do
    /// not.
    pub const fn leaf_type(&self) -> Option<EntryType> {
        self.leaf_type
    }

    /// Returns the descent budget of this node.
    ///
    /// This is [`DESCENT_DEPTH_MAX`] for an embedded array, and the stored
    /// value for a standalone block.
    pub const fn descent_depth(&self) -> u8 {
        self.descent_depth
    }

    /// Returns a copy with the schema-supplied leaf type set.
    ///
    /// This is intended for embedded arrays, which do not carry a leaf type.
    /// A standalone block already has one; attempting to replace it with a
    /// different type is rejected.
    ///
    /// # Errors
    ///
    /// Returns an invalid-value error unless `leaf_type` is `TABLE` or
    /// `DATA`, and when this array already declares a different leaf type.
    pub fn with_leaf_type(mut self, leaf_type: EntryType) -> Result<Self, ConstructionError> {
        if !leaf_type.is_leaf() {
            return Err(ConstructionError::invalid("invalid leaf type"));
        }
        if self.leaf_type.is_some() && self.leaf_type != Some(leaf_type) {
            return Err(ConstructionError::invalid("leaf type mismatch"));
        }
        self.leaf_type = Some(leaf_type);
        Ok(self)
    }

    /// Returns the payload bytes.
    pub fn bytes(&self) -> SizeMaxSlice<'a> {
        SizeMaxSlice::new(self.links.as_bytes()).expect("links too long")
    }
}

impl fmt::Debug for Links<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Links")
            .field("links", &self.len())
            .field("leaf_type", &self.leaf_type)
            .field("descent_depth", &self.descent_depth)
            .finish()
    }
}

impl<'a> ArrayFromBytes<'a> for Links<'a> {
    fn from_untrusted(
        bytes: SizeMaxSlice<'a>,
        metadata: Option<u16>,
        _nesting_depth: u8,
    ) -> Result<Self, DecodeError> {
        if let Some(metadata) = metadata {
            // block context
            let metadata = LinksMetadata::from_raw(metadata)?;
            let links = <[Link]>::ref_from_bytes(bytes.as_slice())
                .map_err(|_| DecodeError::invalid("links length not multiple of 36"))?;
            if links.is_empty() {
                return Err(DecodeError::invalid("empty links array"));
            }
            if links.len() < 2 {
                return Err(DecodeError::invalid("links block has fewer than 2 links"));
            }
            Self::new(links, metadata.leaf_type(), metadata.descent_depth())
                .map_err(DecodeError::from_construction)
        } else {
            Self::parse_embedded(bytes)
        }
    }

    fn from_trusted(bytes: SizeMaxSlice<'a>, metadata: Option<u16>, _nesting_depth: u8) -> Self {
        let (descent_depth, leaf_type) = match metadata
            .map(LinksMetadata::from_raw)
            .transpose()
            .expect("invalid metadata")
        {
            Some(metadata) => (metadata.descent_depth(), Some(metadata.leaf_type())),
            None => (DESCENT_DEPTH_MAX, None),
        };
        let links =
            <[Link]>::ref_from_bytes(bytes.as_slice()).expect("not a multiple of LINK_SIZE");
        Self {
            links,
            leaf_type,
            descent_depth,
        }
    }
}

impl ArrayToBytes for Links<'_> {
    fn entry_type(&self) -> EntryType {
        EntryType::LINKS
    }

    fn validate_block(&self) -> Result<(), ConstructionError> {
        if self.links.len() < 2 {
            return Err(ConstructionError::invalid(
                "links block has fewer than 2 links",
            ));
        }
        Ok(())
    }

    fn encode_into(&self, out: &mut [u8]) -> Result<usize, EncodeError> {
        validate_limits(self.links)?;
        let size = self.byte_size();
        if out.len() < size {
            return Err(EncodeError::BufferTooSmall);
        }
        for (chunk, link) in out[..size].chunks_exact_mut(LINK_SIZE).zip(self.links) {
            chunk.copy_from_slice(link.as_bytes());
        }
        Ok(size)
    }

    fn build_metadata(&self) -> Result<u16, AuxValueMissing> {
        let leaf_type = self.leaf_type.ok_or(AuxValueMissing)?;
        Ok(LinksMetadata::new(leaf_type, self.descent_depth).into_raw())
    }

    fn byte_size(&self) -> usize {
        self.len() * LINK_SIZE
    }
}

fn validate_limits(links: &[Link]) -> Result<(), ConstructionError> {
    if links.iter().any(|link| link.limit() == 0) {
        return Err(ConstructionError::invalid("link limit is zero"));
    }
    let mut previous = 0;
    for link in links {
        let limit = link.limit();
        if limit <= previous {
            return Err(ConstructionError::invalid(
                "link limits not strictly increasing",
            ));
        }
        previous = limit;
    }
    Ok(())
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

    fn links_payload(links: &[(&Digest, u32)]) -> Vec<u8> {
        let mut payload = Vec::new();
        for (digest, limit) in links {
            payload.extend_from_slice(digest.as_bytes());
            payload.extend_from_slice(&limit.to_le_bytes());
        }
        payload
    }

    fn parse_embedded_payload(payload: &[u8]) -> Result<Links<'_>, DecodeError> {
        Links::parse_embedded(SizeMaxSlice::new(payload).expect("payload fits"))
    }

    fn make_links_block(links: &[(&Digest, u32)], leaf_type: EntryType, descent: u8) -> Vec<u8> {
        let metadata = ((leaf_type.raw() as u16) << 13) | ((descent as u16) << 10);
        make_block(EntryType::LINKS, metadata, &links_payload(links))
    }

    fn encode_links_block(
        links: &[Link],
        leaf_type: EntryType,
        descent: u8,
        out: &mut [u8],
    ) -> Result<usize, EncodeError> {
        let links = Links::new(links, leaf_type, descent)?;
        encode_block(&links, out)
    }

    #[test]
    fn digests_verify_links() {
        // SHA-256 of the empty input, from FIPS 180-4 examples.
        let empty = digest_of(&[]);
        assert_eq!(
            empty,
            [
                0xe3, 0xb0, 0xc4, 0x42, 0x98, 0xfc, 0x1c, 0x14, 0x9a, 0xfb, 0xf4, 0xc8, 0x99, 0x6f,
                0xb9, 0x24, 0x27, 0xae, 0x41, 0xe4, 0x64, 0x9b, 0x93, 0x4c, 0xa4, 0x95, 0x99, 0x1b,
                0x78, 0x52, 0xb8, 0x55,
            ]
        );
        let link = Link::new(empty, 1);
        assert!(link.verify(&[]));
        assert!(!link.verify(&[0]));
        assert_ne!(digest_of(&[1]), digest_of(&[2]));
        assert_eq!(link.limit(), 1);
    }

    #[test]
    fn links_embedded_validation_errors() {
        assert_eq!(
            parse_embedded_payload(&[]).unwrap_err(),
            DecodeError::invalid("empty links array")
        );
        assert_eq!(
            parse_embedded_payload(&[0; 37]).unwrap_err(),
            DecodeError::invalid("links length not multiple of 36")
        );

        let zero = Digest::default();
        assert_eq!(
            parse_embedded_payload(&links_payload(&[(&zero, 0)])).unwrap_err(),
            DecodeError::invalid("link limit is zero")
        );
        assert_eq!(
            parse_embedded_payload(&links_payload(&[(&zero, 5), (&zero, 5)])).unwrap_err(),
            DecodeError::invalid("link limits not strictly increasing")
        );
        assert_eq!(
            parse_embedded_payload(&links_payload(&[(&zero, 5), (&zero, 4)])).unwrap_err(),
            DecodeError::invalid("link limits not strictly increasing")
        );
    }

    #[test]
    fn links_block_validation_errors() {
        let digest = Digest::default();

        assert_eq!(
            Block::parse(&make_links_block(&[], EntryType::DATA, 0)).unwrap_err(),
            DecodeError::invalid("empty links array")
        );
        assert_eq!(
            Block::parse(&make_links_block(&[(&digest, 1)], EntryType::DATA, 0)).unwrap_err(),
            DecodeError::invalid("links block has fewer than 2 links")
        );
        assert_eq!(
            Block::parse(&make_links_block(
                &[(&digest, 1), (&digest, 2)],
                EntryType::LINKS,
                0
            ))
            .unwrap_err(),
            DecodeError::invalid("invalid leaf type")
        );
        assert_eq!(
            Block::parse(&make_links_block(
                &[(&digest, 1), (&digest, 2)],
                EntryType::RESERVED(4),
                0
            ))
            .unwrap_err(),
            DecodeError::invalid("invalid leaf type")
        );
        assert_eq!(
            Block::parse(&make_links_block(
                &[(&digest, 1), (&digest, 2)],
                EntryType::DATA,
                DESCENT_DEPTH_MAX
            ))
            .unwrap_err(),
            DecodeError::invalid("stored descent depth exceeded")
        );

        let payload = links_payload(&[(&digest, 1), (&digest, 2)]);
        let mut reserved_metadata =
            make_links_block(&[(&digest, 1), (&digest, 2)], EntryType::DATA, 0);
        reserved_metadata[2] = 0x01;
        assert_eq!(
            Block::parse(&reserved_metadata).unwrap_err(),
            DecodeError::reserved("links reserved metadata")
        );
        assert_eq!(
            make_block(EntryType::LINKS, 0x6000, &payload[..37]).len(),
            41
        );
        assert_eq!(
            Block::parse(&make_block(EntryType::LINKS, 0x6000, &payload[..37])).unwrap_err(),
            DecodeError::invalid("links length not multiple of 36")
        );
    }

    #[test]
    fn links_block_valid_and_accessors() {
        let digest = [7; 32];
        let bytes = make_links_block(&[(&digest, 2), (&digest, 5)], EntryType::TABLE, 3);
        let block = Block::parse(&bytes).unwrap();
        let links = block.array().as_links().unwrap();
        assert_eq!(links.len(), 2);
        assert!(!links.is_empty());
        assert_eq!(links.leaf_type(), Some(EntryType::TABLE));
        assert_eq!(links.descent_depth(), 3);
        assert_eq!(links.element_count(), 5);
        assert_eq!(links.get(0).unwrap().digest(), digest);
        assert_eq!(links.get(0).unwrap().limit(), 2);
        assert_eq!(links.get(1).unwrap().limit(), 5);
        assert_eq!(links.get(2), None);
        let encoded = links_payload(&[(&digest, 2)]);
        assert_eq!(links.get(0).unwrap().as_bytes(), &encoded[..36]);
        let limits: Vec<_> = links.as_slice().iter().map(|link| link.limit()).collect();
        assert_eq!(limits, vec![2, 5]);
        assert!(links.with_leaf_type(EntryType::TABLE).is_ok());
        assert_eq!(
            links.with_leaf_type(EntryType::DATA).unwrap_err(),
            ConstructionError::invalid("leaf type mismatch")
        );
    }

    #[test]
    fn links_element_count_uses_last_limit() {
        let digest = Digest::default();
        let bytes = make_links_block(&[(&digest, 1), (&digest, 7)], EntryType::DATA, 0);
        let block = Block::parse(&bytes).unwrap();
        assert_eq!(block.element_count(), 7);
        assert_eq!(block.array().element_count(), 7);
        assert_eq!(block.array().byte_size(), 72);
        assert_eq!(block.array().entry_type(), EntryType::LINKS);
    }

    #[test]
    fn encoder_links_roundtrip() {
        let first = [1; 32];
        let second = [2; 32];
        let values = [Link::new(first, 2), Link::new(second, 5)];

        let mut out = [0u8; 8192];
        let len = encode_links_block(&values, EntryType::TABLE, 3, &mut out).unwrap();
        assert_eq!(len, 4 + 2 * 36);

        let block = Block::parse(&out[..len]).unwrap();
        let links = block.array().as_links().unwrap();
        assert_eq!(links.leaf_type(), Some(EntryType::TABLE));
        assert_eq!(links.descent_depth(), 3);
        assert_eq!(links.len(), 2);
        assert_eq!(links.element_count(), 5);
        assert_eq!(links.get(0).unwrap().digest(), first);
        assert_eq!(links.get(1).unwrap().digest(), second);
        assert_eq!(links.get(0).unwrap().limit(), 2);
        assert_eq!(links.get(1).unwrap().limit(), 5);
        assert_eq!(values[0].as_bytes(), links.get(0).unwrap().as_bytes());

        let mut payload = [0u8; 72];
        let written = links.encode_into(&mut payload).unwrap();
        assert_eq!(written, 72);
        let embedded = parse_embedded_payload(&payload[..written]).unwrap();
        assert_eq!(embedded.len(), 2);
        assert_eq!(embedded.element_count(), 5);

        assert_eq!(
            Links::new(&[], EntryType::DATA, 0).unwrap_err(),
            ConstructionError::invalid("empty links array")
        );
        assert_eq!(
            encode_links_block(&[], EntryType::DATA, 0, &mut out).unwrap_err(),
            EncodeError::invalid("empty links array")
        );
        assert_eq!(
            encode_links_block(&values[..1], EntryType::DATA, 0, &mut out).unwrap_err(),
            EncodeError::invalid("links block has fewer than 2 links")
        );
        assert_eq!(
            encode_links_block(
                &[Link::new(first, 0), Link::new(second, 1)],
                EntryType::DATA,
                0,
                &mut out
            )
            .unwrap_err(),
            EncodeError::invalid("link limit is zero")
        );
        assert_eq!(
            encode_links_block(
                &[Link::new(first, 2), Link::new(second, 2)],
                EntryType::DATA,
                0,
                &mut out
            )
            .unwrap_err(),
            EncodeError::invalid("link limits not strictly increasing")
        );
        assert_eq!(
            encode_links_block(&values, EntryType::LINKS, 0, &mut out).unwrap_err(),
            EncodeError::invalid("invalid leaf type")
        );
        assert_eq!(
            encode_links_block(&values, EntryType::DATA, DESCENT_DEPTH_MAX, &mut out).unwrap_err(),
            EncodeError::invalid("stored descent depth exceeded")
        );
        assert_eq!(
            Links::new(&values, EntryType::DATA, 0)
                .unwrap()
                .encode_into(&mut [0u8; 36])
                .unwrap_err(),
            EncodeError::BufferTooSmall
        );
    }
}
