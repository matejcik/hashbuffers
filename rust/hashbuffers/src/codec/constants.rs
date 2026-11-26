//! Size and depth limits from the wire format.

/// Maximum byte size of an array payload (8192 minus the 4-byte block header).
pub const SIZE_MAX: usize = 8188;

/// Maximum logical element count of an array.
pub const ELEMENTS_MAX: u32 = u32::MAX;

/// Maximum nesting depth of `TABLE` arrays inside a `TABLE` block.
pub const NESTING_DEPTH_MAX: u8 = 16;

/// Maximum depth of a `LINKS` tree.
pub const DESCENT_DEPTH_MAX: u8 = 5;

/// Maximum size of a whole block, including the header.
pub const BLOCK_MAX: usize = 8192;

/// Size of a block header in bytes.
pub const HEADER_SIZE: usize = 4;

/// Size of one link in bytes (32-byte digest plus 4-byte limit).
pub const LINK_SIZE: usize = 36;

/// `struct_id` value meaning "not specified".
pub const STRUCT_ID_UNSPECIFIED: u16 = 0xffff;

/// First `struct_id` reserved for the codec.
pub const STRUCT_ID_RESERVED_MIN: u16 = 0xff00;
