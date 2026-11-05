//! The compact, stringly-typed JSON IR.
//!
//! This is the JSON representation, kept separate from the resolved internal IR
//! in [`crate::ir`]. A wire type is either a bare name or an object with a
//! `kind`:
//!
//! ```json
//! "u16"
//! "bool"
//! "utf8"
//! "Foo"
//! { "kind": "utf8", "range": { "kind": "fixed", "value": 100 } }
//! { "kind": "list", "element": "u16", "range": { "kind": "fixed", "value": 10 } }
//! { "kind": "map", "key": "string", "value": "Foo" }
//! ```
//!
//! Names are resolved against the schema's known enums, structs, and unions by
//! [`resolve`], which is run once when parsing either front end.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::error::{Error, Result};
use crate::ir::{
    Def, Default, FieldDef, Primitive, Range, Schema, SchemaDef, StructDef, Type, UnionDef,
    VariantDef,
};

/// The JSON form of a schema.
pub type WireSchema = SchemaDef<WireType>;

/// The JSON form of a type expression.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum WireType {
    /// A bare name: a primitive, a pseudo-primitive (`bool`, `utf8`,
    /// `string`), or a struct, union, or enum defined in this schema.
    Named(String),
    /// The object form, for types with structure or an explicit range.
    Compound(WireCompound),
}

/// The object form of a [`WireType`], tagged with `kind`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum WireCompound {
    /// `utf8<100>`, `utf8<..100>`: the pseudo-primitive with a range.
    Utf8 { range: Range },
    /// `T<range>`: a list with an element type and a range.
    List {
        element: Box<WireType>,
        range: Range,
    },
    /// `map<K,V>`.
    Map {
        key: Box<WireType>,
        value: Box<WireType>,
    },
}

impl WireType {
    /// A bare name.
    pub fn named(name: impl Into<String>) -> Self {
        Self::Named(name.into())
    }

    /// Wrap this type in a list with the given range.
    pub fn list(self, range: Range) -> Self {
        Self::Compound(WireCompound::List {
            element: Box::new(self),
            range,
        })
    }
}

/// Resolve every type expression against the schema's known definitions.
///
/// This is where the compact wire form becomes the internal AST: names become
/// [`Type::Primitive`], [`Type::Utf8`], [`Type::Enum`], [`Type::Struct`], or
/// [`Type::Union`], and `string` is dealiased to `utf8<..256>`.
pub fn resolve(wire: &WireSchema) -> Result<Schema> {
    let mut schema = Schema {
        version: wire.version.clone(),
        enums: wire.enums.clone(),
        structs: BTreeMap::new(),
        unions: BTreeMap::new(),
    };

    for (name, def) in &wire.structs {
        let fields = def
            .fields
            .iter()
            .map(|field| {
                Ok(FieldDef {
                    index: field.index,
                    name: field.name.clone(),
                    ty: resolve_type(wire, &field.ty)?,
                    required: field.required,
                    inline: field.inline,
                    default: field.default.clone(),
                })
            })
            .collect::<Result<Vec<_>>>()?;
        schema.structs.insert(
            name.clone(),
            StructDef {
                struct_id: def.struct_id,
                fields,
                reserved: def.reserved.clone(),
            },
        );
    }

    for (name, def) in &wire.unions {
        let variants = def
            .variants
            .iter()
            .map(|variant| {
                Ok(VariantDef {
                    index: variant.index,
                    name: variant.name.clone(),
                    ty: resolve_type(wire, &variant.ty)?,
                })
            })
            .collect::<Result<Vec<_>>>()?;
        schema.unions.insert(
            name.clone(),
            UnionDef {
                struct_id: def.struct_id,
                variants,
            },
        );
    }

    normalize_defaults(&mut schema);
    Ok(schema)
}

/// Normalize enum defaults: `default=RED` arrives as a string, but a string
/// default on an enum field is a member reference.
fn normalize_defaults(schema: &mut Schema) {
    let mut updates: Vec<(String, usize, Default)> = Vec::new();
    for (struct_name, def) in &schema.structs {
        for (index, field) in def.fields.iter().enumerate() {
            let (Type::Enum(name), Some(Default::String(member))) = (&field.ty, &field.default)
            else {
                continue;
            };
            let Some(def) = schema.enums.get(name) else {
                continue;
            };
            if def.member(member).is_some() {
                updates.push((struct_name.clone(), index, Default::Enum(member.clone())));
            }
        }
    }
    for (struct_name, index, default) in updates {
        schema.structs.get_mut(&struct_name).unwrap().fields[index].default = Some(default);
    }
}

fn resolve_type(wire: &WireSchema, ty: &WireType) -> Result<Type> {
    Ok(match ty {
        WireType::Named(name) => match Primitive::parse(name) {
            Some(primitive) => Type::Primitive(primitive),
            None if name == "utf8" => Type::Utf8(Range::Variable),
            None if name == "string" => Type::Utf8(Range::Max(256)),
            None => match wire.def(name) {
                Some(Def::Enum(_)) => Type::Enum(name.clone()),
                Some(Def::Struct(_)) => Type::Struct(name.clone()),
                Some(Def::Union(_)) => Type::Union(name.clone()),
                None => {
                    return Err(Error::new(format!("unknown type `{name}`")));
                }
            },
        },
        WireType::Compound(WireCompound::Utf8 { range }) => Type::Utf8(*range),
        WireType::Compound(WireCompound::List { element, range }) => Type::List {
            element: Box::new(resolve_type(wire, element)?),
            range: *range,
        },
        WireType::Compound(WireCompound::Map { key, value }) => Type::Map {
            key: Box::new(resolve_type(wire, key)?),
            value: Box::new(resolve_type(wire, value)?),
        },
    })
}

/// Convert the internal IR back to its compact JSON form.
pub fn to_wire(schema: &Schema) -> WireSchema {
    WireSchema {
        version: schema.version.clone(),
        enums: schema.enums.clone(),
        structs: schema
            .structs
            .iter()
            .map(|(name, def)| {
                let fields = def
                    .fields
                    .iter()
                    .map(|field| FieldDef {
                        index: field.index,
                        name: field.name.clone(),
                        ty: type_to_wire(&field.ty),
                        required: field.required,
                        inline: field.inline,
                        default: field.default.clone(),
                    })
                    .collect();
                let def = StructDef {
                    struct_id: def.struct_id,
                    fields,
                    reserved: def.reserved.clone(),
                };
                (name.clone(), def)
            })
            .collect(),
        unions: schema
            .unions
            .iter()
            .map(|(name, def)| {
                let variants = def
                    .variants
                    .iter()
                    .map(|variant| VariantDef {
                        index: variant.index,
                        name: variant.name.clone(),
                        ty: type_to_wire(&variant.ty),
                    })
                    .collect();
                let def = UnionDef {
                    struct_id: def.struct_id,
                    variants,
                };
                (name.clone(), def)
            })
            .collect(),
    }
}

fn type_to_wire(ty: &Type) -> WireType {
    match ty {
        Type::Primitive(primitive) => WireType::named(primitive.name()),
        Type::Utf8(Range::Variable) => WireType::named("utf8"),
        Type::Utf8(Range::Max(256)) => WireType::named("string"),
        Type::Utf8(range) => WireType::Compound(WireCompound::Utf8 { range: *range }),
        Type::Enum(name) | Type::Struct(name) | Type::Union(name) => WireType::named(name.clone()),
        Type::List { element, range } => WireType::Compound(WireCompound::List {
            element: Box::new(type_to_wire(element)),
            range: *range,
        }),
        Type::Map { key, value } => WireType::Compound(WireCompound::Map {
            key: Box::new(type_to_wire(key)),
            value: Box::new(type_to_wire(value)),
        }),
    }
}
