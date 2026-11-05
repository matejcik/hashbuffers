//! The internal schema IR.
//!
//! This is the resolved AST every backend consumes. It is a faithful model of
//! the schema language in `wire-format-schema.md`, with source-level
//! conveniences resolved away before it exists:
//!
//! * `type Foo Bar` aliases are expanded at parse time (they cannot be
//!   recursive), so the IR never contains an alias node.
//! * `string` is the built-in alias for `utf8<..256>`, so it never appears.
//! * Nested list ranges (`u16<10><..><4>`) are desugared into nested
//!   [`Type::List`] nodes, outermost range last.
//!
//! The JSON form is deliberately *not* this shape: it stays compact and
//! stringly typed. [`crate::wire`] defines that form and the conversion
//! against the schema's known enums, structs, and unions.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

/// The schema language version this crate implements.
pub const SCHEMA_VERSION: &str = "0.1";

/// A parsed and validated schema.
///
/// This is [`SchemaDef`] with resolved types. The wire form is
/// [`crate::wire::WireSchema`].
pub type Schema = SchemaDef<Type>;

/// A schema, generic over the representation of a type expression.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SchemaDef<T> {
    /// Schema language version, from `hashbuffers-schema "0.1"`.
    pub version: String,
    /// Named enums.
    #[serde(default = "BTreeMap::new", skip_serializing_if = "BTreeMap::is_empty")]
    pub enums: BTreeMap<String, Enum>,
    /// Named structs.
    #[serde(default = "BTreeMap::new", skip_serializing_if = "BTreeMap::is_empty")]
    pub structs: BTreeMap<String, StructDef<T>>,
    /// Named tagged unions.
    #[serde(default = "BTreeMap::new", skip_serializing_if = "BTreeMap::is_empty")]
    pub unions: BTreeMap<String, UnionDef<T>>,
}

impl<T> std::default::Default for SchemaDef<T> {
    fn default() -> Self {
        Self {
            version: SCHEMA_VERSION.to_string(),
            enums: BTreeMap::new(),
            structs: BTreeMap::new(),
            unions: BTreeMap::new(),
        }
    }
}

/// A named type definition.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Def<'a, T> {
    Enum(&'a Enum),
    Struct(&'a StructDef<T>),
    Union(&'a UnionDef<T>),
}

impl<T> SchemaDef<T> {
    /// Look up a named type definition.
    pub fn def(&self, name: &str) -> Option<Def<'_, T>> {
        if let Some(def) = self.enums.get(name) {
            return Some(Def::Enum(def));
        }
        if let Some(def) = self.structs.get(name) {
            return Some(Def::Struct(def));
        }
        if let Some(def) = self.unions.get(name) {
            return Some(Def::Union(def));
        }
        None
    }

    /// Whether `name` is a defined enum, struct, or union.
    pub fn is_named_type(&self, name: &str) -> bool {
        self.def(name).is_some()
    }
}

/// An integer, floating-point, or boolean primitive.
///
/// `bool` is the spec's built-in enum; the IR folds it in with the primitives
/// because its wire handling is primitive-like (one byte, no range).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Primitive {
    U8,
    U16,
    U32,
    U64,
    I8,
    I16,
    I32,
    I64,
    F32,
    F64,
    Bool,
}

impl Primitive {
    /// Parse a primitive by its schema-language name.
    pub fn parse(name: &str) -> Option<Self> {
        Some(match name {
            "u8" => Self::U8,
            "u16" => Self::U16,
            "u32" => Self::U32,
            "u64" => Self::U64,
            "i8" => Self::I8,
            "i16" => Self::I16,
            "i32" => Self::I32,
            "i64" => Self::I64,
            "f32" => Self::F32,
            "f64" => Self::F64,
            "bool" => Self::Bool,
            _ => return None,
        })
    }

    /// Schema-language name, e.g. `"u16"`.
    pub fn name(self) -> &'static str {
        match self {
            Self::U8 => "u8",
            Self::U16 => "u16",
            Self::U32 => "u32",
            Self::U64 => "u64",
            Self::I8 => "i8",
            Self::I16 => "i16",
            Self::I32 => "i32",
            Self::I64 => "i64",
            Self::F32 => "f32",
            Self::F64 => "f64",
            Self::Bool => "bool",
        }
    }

    /// Width in bytes.
    pub fn size(self) -> u64 {
        match self {
            Self::U8 | Self::I8 | Self::Bool => 1,
            Self::U16 | Self::I16 => 2,
            Self::U32 | Self::I32 | Self::F32 => 4,
            Self::U64 | Self::I64 | Self::F64 => 8,
        }
    }

    /// Alignment on the wire: `min(size, 4)`, except floats, which are 4.
    pub fn alignment(self) -> u64 {
        if self.is_float() {
            4
        } else {
            self.size().min(4)
        }
    }

    pub fn is_integer(self) -> bool {
        !self.is_float() && self != Self::Bool
    }

    pub fn is_float(self) -> bool {
        matches!(self, Self::F32 | Self::F64)
    }

    pub fn is_signed(self) -> bool {
        matches!(self, Self::I8 | Self::I16 | Self::I32 | Self::I64)
    }

    /// Minimum value representable by this type.
    pub fn min_value(self) -> i128 {
        if self.is_float() || self == Self::Bool {
            0
        } else if self.is_signed() {
            -(1i128 << (self.size() * 8 - 1))
        } else {
            0
        }
    }

    /// Maximum value representable by this type.
    pub fn max_value(self) -> i128 {
        if self.is_float() {
            0
        } else if self == Self::Bool {
            1
        } else if self.is_signed() {
            (1i128 << (self.size() * 8 - 1)) - 1
        } else {
            (1i128 << (self.size() * 8)) - 1
        }
    }
}

/// An element count range: `<..>`, `<N>`, or `<..N>`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", content = "value", rename_all = "snake_case")]
pub enum Range {
    /// `<..>`: any number of elements.
    Variable,
    /// `<N>`: exactly `N` elements.
    Fixed(u64),
    /// `<..N>`: at most `N` elements.
    Max(u64),
}

impl Range {
    /// Whether the count is fixed.
    pub fn is_fixed(self) -> bool {
        matches!(self, Self::Fixed(_))
    }

    /// The minimum number of elements.
    pub fn min_count(self) -> u64 {
        match self {
            Self::Fixed(n) => n,
            _ => 0,
        }
    }

    /// The maximum number of elements, if bounded.
    pub fn max_count(self) -> Option<u64> {
        match self {
            Self::Fixed(n) => Some(n),
            Self::Max(n) => Some(n),
            Self::Variable => None,
        }
    }

    /// Schema-language spelling, e.g. `".."`, `"10"`, or `"..10"`.
    pub fn display(self) -> String {
        match self {
            Self::Variable => "..".to_string(),
            Self::Fixed(n) => n.to_string(),
            Self::Max(n) => format!("..{n}"),
        }
    }
}

/// A resolved schema type expression.
///
/// `utf8` is the pseudo-primitive for UTF-8 byte strings; its range is the
/// string length. `string` is its built-in `utf8<..256>` alias and never
/// appears here.
#[derive(Debug, Clone, PartialEq)]
pub enum Type {
    /// `u8`, `i16`, `f64`, `bool`, ...
    Primitive(Primitive),
    /// `utf8<..>`, `utf8<100>`, `utf8<..100>`
    Utf8(Range),
    /// A defined enum.
    Enum(String),
    /// A defined struct.
    Struct(String),
    /// A defined tagged union.
    Union(String),
    /// `T<range>`: a list with an element type and a range.
    List { element: Box<Type>, range: Range },
    /// `map<K,V>`.
    Map { key: Box<Type>, value: Box<Type> },
}

impl Type {
    /// A primitive type.
    pub fn primitive(primitive: Primitive) -> Self {
        Self::Primitive(primitive)
    }

    /// Wrap this type in a list with the given range.
    pub fn list(self, range: Range) -> Self {
        Self::List {
            element: Box::new(self),
            range,
        }
    }

    /// A map from `key` to `value`.
    pub fn map(key: Type, value: Type) -> Self {
        Self::Map {
            key: Box::new(key),
            value: Box::new(value),
        }
    }

    /// The element type and range, if this is a list.
    pub fn list_parts(&self) -> Option<(&Type, Range)> {
        match self {
            Self::List { element, range } => Some((element, *range)),
            _ => None,
        }
    }
}

/// A default value for a struct member.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Default {
    Integer(i64),
    Float(f64),
    Bool(bool),
    /// A string default.
    String(String),
    /// An enum member default, by member name.
    Enum(String),
    /// The empty list, `default=empty`.
    Empty,
}

/// One struct member.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FieldDef<T> {
    /// Member index; need not be consecutive.
    pub index: u32,
    /// Member name.
    pub name: String,
    /// Member type.
    #[serde(rename = "type")]
    pub ty: T,
    /// Required members must be present in the encoding.
    pub required: bool,
    /// `inline` members are never outlinked.
    pub inline: bool,
    /// Default value, if any. Implies `required == false`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub default: Option<Default>,
}

/// One struct member with a resolved type.
pub type Field = FieldDef<Type>;

/// A struct definition.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StructDef<T> {
    /// Optional `struct_id`, shared with unions.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub struct_id: Option<u16>,
    pub fields: Vec<FieldDef<T>>,
    /// Indices declared with `reserved`, expanded and sorted.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub reserved: Vec<u32>,
}

/// A struct definition with resolved types.
pub type Struct = StructDef<Type>;

impl<T> StructDef<T> {
    /// The largest index used by a field or reserved entry.
    pub fn max_index(&self) -> Option<u32> {
        let fields = self.fields.iter().map(|f| f.index);
        let reserved = self.reserved.iter().copied();
        fields.chain(reserved).max()
    }
}

/// One enum member.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EnumMember {
    pub name: String,
    pub value: i64,
}

/// An enum definition.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Enum {
    /// Integer representation, e.g. [`Primitive::U8`].
    pub repr: Primitive,
    /// Open enums accept and return unknown values as integers.
    pub open: bool,
    pub members: Vec<EnumMember>,
}

impl Enum {
    /// Look up a member by name.
    pub fn member(&self, name: &str) -> Option<&EnumMember> {
        self.members.iter().find(|m| m.name == name)
    }
}

/// One tagged-union variant.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct VariantDef<T> {
    /// Variant tag, a `u32`.
    pub index: u32,
    /// Variant name, used for codegen only.
    pub name: String,
    /// Variant payload type.
    #[serde(rename = "type")]
    pub ty: T,
}

/// One tagged-union variant with a resolved type.
pub type Variant = VariantDef<Type>;

/// A tagged-union definition.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnionDef<T> {
    /// Optional `struct_id`, shared with structs.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub struct_id: Option<u16>,
    pub variants: Vec<VariantDef<T>>,
}

/// A tagged-union definition with resolved types.
pub type Union = UnionDef<Type>;
