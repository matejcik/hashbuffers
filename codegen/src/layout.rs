//! Static layout facts the checks and emitters need.
//!
//! This is deliberately *not* the runtime's fitting algorithm. Generated code is
//! dumb: it declares types and accessors and calls the runtime, which owns all
//! wire behaviour. The codegen only needs enough of the layout to reject invalid
//! schemas and to pick the right accessor shape per type.

use crate::ir::{Field, Range, Schema, Type};

/// Maximum byte size of a single array, from the codec spec.
pub const SIZE_MAX: u64 = 8188;
/// Maximum embedded `TABLE` nesting depth, from the codec spec.
pub const NESTING_DEPTH_MAX: u64 = 16;
/// Members larger than this can be outlinked.
pub const OUTLINK_THRESHOLD: u64 = 36;

/// Fixed encoded size of a type in bytes, or `None` if data-dependent.
pub fn fixed_size(ty: &Type, schema: &Schema) -> Option<u64> {
    fixed_size_inner(ty, schema, &mut Vec::new())
}

fn fixed_size_inner(ty: &Type, schema: &Schema, visiting: &mut Vec<String>) -> Option<u64> {
    match ty {
        Type::Primitive(primitive) => Some(primitive.size()),
        Type::Utf8(Range::Fixed(n)) => Some(*n),
        Type::Utf8(_) => None,
        Type::Enum(name) => Some(schema.enums[name].repr.size()),
        Type::Struct(name) => {
            if visiting.iter().any(|v| v == name) {
                return None;
            }
            visiting.push(name.clone());
            let result = struct_fixed_size(&schema.structs[name], schema, visiting);
            visiting.pop();
            result
        }
        Type::Union(_) => None,
        Type::List { element, range } => {
            let Range::Fixed(n) = range else {
                return None;
            };
            let element_size = fixed_size_inner(element, schema, visiting)?;
            element_size.checked_mul(*n)
        }
        Type::Map { .. } => None,
    }
}

fn struct_fixed_size(
    def: &crate::ir::Struct,
    schema: &Schema,
    visiting: &mut Vec<String>,
) -> Option<u64> {
    let mut total: u64 = 0;
    for field in &def.fields {
        total = total.checked_add(fixed_size_inner(&field.ty, schema, visiting)?)?;
    }
    Some(total)
}

/// Alignment of a type on the wire.
pub fn alignment(ty: &Type, schema: &Schema) -> u64 {
    match ty {
        Type::Primitive(primitive) => primitive.alignment(),
        Type::Utf8(_) => 1,
        Type::Enum(name) => schema.enums[name].repr.alignment(),
        Type::Struct(_) | Type::Union(_) => 4,
        Type::List { element, .. } => {
            if is_data_element(element, schema) {
                alignment(element, schema)
            } else {
                4
            }
        }
        Type::Map { .. } => 4,
    }
}

/// Whether a list of this element type is encoded as a `DATA` array.
///
/// That requires a fixed element size that is a multiple of the element
/// alignment, so that stride equals size and no padding is needed.
pub fn is_data_element(ty: &Type, schema: &Schema) -> bool {
    match fixed_size(ty, schema) {
        Some(size) => size % alignment(ty, schema) == 0,
        None => false,
    }
}

/// Whether a struct member must stay embedded in the struct's `TABLE`.
///
/// `inline` members always do; members of 36 bytes or less are too small to
/// outlink. Everything else can be outlinked.
pub fn must_embed(field: &Field, schema: &Schema) -> bool {
    field.inline || fixed_size(&field.ty, schema).is_some_and(|size| size <= OUTLINK_THRESHOLD)
}

/// A lower bound on the encoded size of a struct member: its fixed size when it
/// must stay embedded, zero when it can be outlinked.
pub fn min_encoded_size(field: &Field, schema: &Schema) -> u64 {
    if must_embed(field, schema) {
        fixed_size(&field.ty, schema).unwrap_or(0)
    } else {
        0
    }
}

/// A lower bound on the embedded `TABLE` nesting depth of a type.
///
/// Recursive types that must stay embedded report a depth above
/// [`NESTING_DEPTH_MAX`], so the check rejects them. The estimate is
/// conservative: it can only under-count, never over-count.
pub fn min_depth(ty: &Type, schema: &Schema) -> u64 {
    min_depth_inner(ty, schema, &mut Vec::new())
}

fn min_depth_inner(ty: &Type, schema: &Schema, visiting: &mut Vec<String>) -> u64 {
    match ty {
        Type::Struct(name) => {
            if visiting.iter().any(|v| v == name) {
                return NESTING_DEPTH_MAX + 1;
            }
            visiting.push(name.clone());
            let mut depth = 1;
            for field in &schema.structs[name].fields {
                if must_embed(field, schema) {
                    depth = depth.max(1 + min_depth_inner(&field.ty, schema, visiting));
                }
            }
            visiting.pop();
            depth
        }
        Type::List { element, .. } => {
            if is_data_element(element, schema) {
                0
            } else {
                1 + min_depth_inner(element, schema, visiting)
            }
        }
        _ => 0,
    }
}
