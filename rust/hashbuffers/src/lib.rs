//! Hashbuffers wire format codec.
//!
//! This crate is `no_std` and allocation-free. A parsed [`codec::Block`] is a
//! zero-copy view over the received bytes: headers, table entries, and links
//! are read through [`zerocopy`] without alignment assumptions, as required by
//! the wire format.
//!
//! The codec here is schema-less. It validates and encodes everything that can
//! be handled without knowing the schema: block headers, table spans, link
//! arrays, data block strides, nesting depth, and link traversal. Encoders
//! write into caller-provided buffers and never allocate. Schema-derived values
//! (in particular the stride of a `DATA` array embedded in a `TABLE`) are
//! supplied by the caller.
//!
//! See `wire-format-codec.md` in the repository root for the specification.
//! See `wire-format-schema.md` for the schema language that
//! [`schema`] implements on top of the codec.

#![no_std]
#![forbid(unsafe_code)]

pub mod codec;
pub mod schema;
