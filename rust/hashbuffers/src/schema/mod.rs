//! The schema layer: typed views over the schema-less codec.
//!
//! The [`crate::codec`] module validates a block and hands back raw arrays.
//! This module adds the schema's static knowledge: which member index holds
//! which type, how many elements it may contain, which `struct_id` a table must
//! carry, and how to decode compact integers.
//!
//! # Validate once, then read
//!
//! A struct view is created by its `open`, which runs every check the schema
//! requires for the values embedded in that block — recursively, through
//! embedded sub-structs and list elements. After `open` returns `Ok`, every
//! getter is infallible: it cannot fail, because what it reads was validated.
//! This mirrors the C reader's `hb_sbr_open` design.
//!
//! Validation never follows links. The spec treats following a link as a
//! separate step, so the linked block is validated when the caller resolves it.
//!
//! # Links belong to the caller
//!
//! There is no block store and no callback: the runtime never fetches anything.
//! A member that the schema allows to outlink decodes to [`Resolvable`], which
//! is either the embedded value, an [`Outlink`] the caller resolves after
//! fetching the block, or (for a link tree) the raw `LINKS` array.
//!
//! # Families
//!
//! [`SchemaType`] is implemented for *families*: a marker type with no lifetime
//! that names a schema type family, with an associated [`SchemaType::View`]
//! that borrows from the block. Generated structs implement it for
//! `Foo<'static>`. The runtime provides:
//!
//! | Family | View |
//! |---|---|
//! | [`ScalarOf<T>`] | `T` |
//! | [`ScalarListOf<T, MIN, MAX>`] | [`ScalarList<T>`] |
//! | [`Utf8<MIN, MAX>`] | `&str` |
//! | [`StrListOf<MIN, MAX, EMIN, EMAX>`] | [`StrList`] |
//! | [`EmbeddedStrListOf<MIN, MAX, EMIN, EMAX>`] | [`StrListEmbedded`] |
//! | [`StructListOf<S, MIN, MAX>`] | [`StructList<S>`] |
//!
//! # Errors
//!
//! [`Error`] and [`ResolveError`] are `Copy` and carry `&'static str` reasons,
//! because the crate cannot allocate. Per-member errors name the member index.

pub mod encode;
pub mod error;
pub mod list;
pub mod member;
pub mod range;
pub mod resolve;
pub mod scalar;
pub mod string;

#[cfg(test)]
mod fixtures;

pub use encode::{
    encode_root, encode_table, list_nesting_depth, struct_id_metadata, table_byte_size, BytesEnc,
    CompactInt, Encode, ScalarListEnc, StrListEnc, TableListEnc,
};
pub use error::{Error, ResolveError};
pub use list::{ScalarList, StrList, StrListEmbedded, StructList, StructListOf};
pub use member::{check_struct_id, decode_table};
pub use range::{Range, UNBOUNDED};
pub use resolve::{Outlink, Resolvable, SchemaType, COUNT_MISMATCH, LINK_TREES, WRONG_BLOCK_TYPE};
pub use scalar::{Open, Scalar, ScalarListOf, ScalarOf};
pub use string::{EmbeddedStrListOf, StrListOf, Utf8};

/// Largest encoded size, in bytes, that a member can have and still be required
/// to stay embedded when the schema does not mark it `inline`.
///
/// This is the codec spec's outlinking threshold. A member whose maximum
/// encoded size is known and at most this value is never outlinked, so its
/// getter returns the view directly instead of a [`Resolvable`].
pub const OUTLINK_THRESHOLD: u32 = 36;
