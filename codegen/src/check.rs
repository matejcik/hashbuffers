//! Static checks the spec requires of every schema, independent of any target.
//!
//! These are intentionally a small shadow of the runtime, not a reimplementation
//! of the wire rules: the codegen only has to reject schemas that can never be
//! encoded and pick the right accessor shape. All fitting and encoding stays in
//! the runtime.

use std::collections::{BTreeMap, BTreeSet};

use crate::error::{Error, Result};
use crate::ir::{Default, Enum, Field, Primitive, Range, Schema, Struct, Type, Union};
use crate::layout::{self, NESTING_DEPTH_MAX, SIZE_MAX};

/// The largest possible member index, `(SIZE_MAX / 2) - 1`.
pub const MAX_INDEX: u32 = (SIZE_MAX as u32 / 2) - 1;
/// Struct ids at or above this are reserved by the codec.
pub const RESERVED_STRUCT_ID: u16 = 0xff00;

/// Check a resolved schema, returning the first problem found.
pub fn check(schema: &Schema) -> Result<()> {
    if schema.version != crate::ir::SCHEMA_VERSION {
        return Err(Error::new(format!(
            "unsupported schema version {:?}, expected {:?}",
            schema.version,
            crate::ir::SCHEMA_VERSION
        )));
    }

    let mut struct_ids: BTreeMap<u16, String> = BTreeMap::new();
    for (name, def) in &schema.structs {
        check_struct_id(&mut struct_ids, name, def.struct_id)?;
        check_struct(schema, name, def)?;
    }
    for (name, def) in &schema.unions {
        check_struct_id(&mut struct_ids, name, def.struct_id)?;
        check_union(schema, name, def)?;
    }
    for (name, def) in &schema.enums {
        check_enum(name, def)?;
    }

    for (name, def) in &schema.structs {
        let depth = layout::min_depth(&Type::Struct(name.clone()), schema);
        if depth > NESTING_DEPTH_MAX {
            return Err(Error::new(format!(
                "struct `{name}` is unconditionally too deep to encode \
                 (minimum nesting depth {depth}, maximum {NESTING_DEPTH_MAX})"
            )));
        }
        check_struct_size(name, def, schema)?;
    }
    Ok(())
}

fn check_struct_id(
    seen: &mut BTreeMap<u16, String>,
    name: &str,
    struct_id: Option<u16>,
) -> Result<()> {
    let Some(id) = struct_id else {
        return Ok(());
    };
    if id >= RESERVED_STRUCT_ID {
        return Err(Error::new(format!(
            "`{name}` uses reserved struct id {id} (must be below {RESERVED_STRUCT_ID})"
        )));
    }
    if let Some(other) = seen.insert(id, name.to_string()) {
        return Err(Error::new(format!(
            "struct id {id} is used by both `{other}` and `{name}`"
        )));
    }
    Ok(())
}

fn check_struct(schema: &Schema, name: &str, def: &Struct) -> Result<()> {
    let mut indices: BTreeMap<u32, &str> = BTreeMap::new();
    let mut names: BTreeMap<&str, u32> = BTreeMap::new();

    for field in &def.fields {
        if field.index > MAX_INDEX {
            return Err(Error::new(format!(
                "field `{name}.{}` has index {}, above the maximum {MAX_INDEX}",
                field.name, field.index
            )));
        }
        if let Some(other) = indices.insert(field.index, &field.name) {
            return Err(Error::new(format!(
                "struct `{name}` uses index {} for both `{other}` and `{}`",
                field.index, field.name
            )));
        }
        if let Some(other) = names.insert(&field.name, field.index) {
            return Err(Error::new(format!(
                "struct `{name}` has two members named `{}` (indices {other} and {})",
                field.name, field.index
            )));
        }
        check_type(schema, &field.ty, &format!("{name}.{}", field.name))?;
        check_default(schema, field, &format!("{name}.{}", field.name))?;
    }

    for index in &def.reserved {
        if indices.contains_key(index) {
            return Err(Error::new(format!(
                "struct `{name}` reserves index {index}, which is also used by `{}`",
                indices[index]
            )));
        }
    }
    let unique: BTreeSet<&u32> = def.reserved.iter().collect();
    if def.reserved.len() != unique.len() {
        return Err(Error::new(format!(
            "struct `{name}` lists the same reserved index twice"
        )));
    }
    Ok(())
}

fn check_union(schema: &Schema, name: &str, def: &Union) -> Result<()> {
    let mut indices: BTreeMap<u32, &str> = BTreeMap::new();
    let mut names: BTreeMap<&str, u32> = BTreeMap::new();

    for variant in &def.variants {
        if let Some(other) = indices.insert(variant.index, &variant.name) {
            return Err(Error::new(format!(
                "union `{name}` uses tag {} for both `{other}` and `{}`",
                variant.index, variant.name
            )));
        }
        if let Some(other) = names.insert(&variant.name, variant.index) {
            return Err(Error::new(format!(
                "union `{name}` has two variants named `{}` (tags {other} and {})",
                variant.name, variant.index
            )));
        }
        check_type(schema, &variant.ty, &format!("{name}.{}", variant.name))?;
    }
    Ok(())
}

fn check_enum(name: &str, def: &Enum) -> Result<()> {
    if def.repr.is_signed() {
        return Err(Error::new(format!(
            "enum `{name}` representation must be unsigned (u8, u16, u32, u64), got `{}`",
            def.repr.name()
        )));
    }
    let mut names: BTreeSet<&str> = BTreeSet::new();
    let mut values: BTreeSet<i64> = BTreeSet::new();
    for member in &def.members {
        if !names.insert(&member.name) {
            return Err(Error::new(format!(
                "enum `{name}` has two members named `{}`",
                member.name
            )));
        }
        if !values.insert(member.value) {
            return Err(Error::new(format!(
                "enum `{name}` has two members with value {}",
                member.value
            )));
        }
        let value = i128::from(member.value);
        if value < def.repr.min_value() || value > def.repr.max_value() {
            return Err(Error::new(format!(
                "enum `{name}` member `{}` value {} does not fit in `{}`",
                member.name,
                member.value,
                def.repr.name()
            )));
        }
    }
    Ok(())
}

fn check_type(schema: &Schema, ty: &Type, context: &str) -> Result<()> {
    match ty {
        Type::Primitive(_) | Type::Utf8(_) => Ok(()),
        Type::Enum(name) => {
            if schema.enums.contains_key(name) {
                Ok(())
            } else {
                Err(Error::new(format!(
                    "`{context}` refers to unknown enum `{name}`"
                )))
            }
        }
        Type::Struct(name) => {
            if schema.structs.contains_key(name) {
                Ok(())
            } else {
                Err(Error::new(format!(
                    "`{context}` refers to unknown struct `{name}`"
                )))
            }
        }
        Type::Union(name) => {
            if schema.unions.contains_key(name) {
                Ok(())
            } else {
                Err(Error::new(format!(
                    "`{context}` refers to unknown union `{name}`"
                )))
            }
        }
        Type::List { element, range } => {
            check_range(*range, context)?;
            check_type(schema, element, context)
        }
        Type::Map { key, value } => {
            check_map_key(schema, key, context)?;
            check_type(schema, value, context)
        }
    }
}

fn check_map_key(schema: &Schema, key: &Type, context: &str) -> Result<()> {
    let ok = match key {
        Type::Primitive(primitive) => primitive.is_integer() || *primitive == Primitive::Bool,
        Type::Enum(name) => schema.enums.contains_key(name),
        Type::Utf8(range) => range.max_count().is_some_and(|max| max <= 256),
        Type::List { element, range } => {
            matches!(**element, Type::Primitive(Primitive::U8))
                && range.max_count().is_some_and(|max| max <= 256)
        }
        Type::Struct(_) | Type::Union(_) | Type::Map { .. } => false,
    };
    if ok {
        Ok(())
    } else {
        Err(Error::new(format!(
            "`{context}` has an invalid map key type (must be an integer, enum, \
             boolean, or a byte list of at most 256 elements)"
        )))
    }
}

fn check_range(range: Range, context: &str) -> Result<()> {
    match range {
        Range::Fixed(0) => Err(Error::new(format!(
            "`{context}` has a fixed list or string of zero elements"
        ))),
        Range::Max(0) => Err(Error::new(format!(
            "`{context}` has a maximum of zero elements"
        ))),
        _ => Ok(()),
    }
}

fn check_default(schema: &Schema, field: &Field, context: &str) -> Result<()> {
    let Some(default) = &field.default else {
        return Ok(());
    };
    if field.required {
        return Err(Error::new(format!(
            "`{context}` has a default value but is not optional"
        )));
    }
    let ok = match (default, &field.ty) {
        (Default::Integer(value), Type::Primitive(primitive)) => {
            primitive.is_integer()
                && i128::from(*value) >= primitive.min_value()
                && i128::from(*value) <= primitive.max_value()
        }
        (Default::Integer(value), Type::Enum(name)) => schema.enums[name]
            .members
            .iter()
            .any(|member| member.value == *value),
        (Default::Float(_), Type::Primitive(primitive)) => primitive.is_float(),
        (Default::Bool(_), Type::Primitive(Primitive::Bool)) => true,
        (Default::String(_), Type::Utf8(_)) => true,
        (Default::Enum(member), Type::Enum(name)) => schema.enums[name].member(member).is_some(),
        (Default::String(member), Type::Enum(name)) => schema.enums[name].member(member).is_some(),
        (Default::Empty, Type::List { range, .. }) => !range.is_fixed(),
        _ => false,
    };
    if ok {
        Ok(())
    } else {
        Err(Error::new(format!(
            "`{context}` has a default value that does not match its type"
        )))
    }
}

/// A conservative static check for structs that can never fit in one block.
///
/// Every index from zero through the last used index costs a two-byte entry slot,
/// and members that cannot be outlinked add their fixed size. If that lower bound
/// already exceeds `SIZE_MAX`, the struct is unencodable.
fn check_struct_size(name: &str, def: &Struct, schema: &Schema) -> Result<()> {
    let Some(max_index) = def.max_index() else {
        return Ok(());
    };
    let mut size = 2 * (u64::from(max_index) + 1);
    for field in &def.fields {
        size += layout::min_encoded_size(field, schema);
    }
    if size > SIZE_MAX {
        return Err(Error::new(format!(
            "struct `{name}` needs at least {size} bytes, above the maximum {SIZE_MAX}"
        )));
    }
    Ok(())
}
