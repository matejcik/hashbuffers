//! The KDL front end: parse the schema language into the wire IR.
//!
//! The schema language is KDL v2 with a few conventions on top:
//!
//! * `hashbuffers-schema "0.1"` declares the version.
//! * `enum Name repr [open] { @N MEMBER ... }`
//! * `struct Name [@id] { @N name type [optional] [inline] [default=...] ... }`
//! * `union Name [@id] { @N name type ... }`
//! * `type Name Type` declares a non-recursive alias, expanded at parse time.
//! * `reserved 2 3 4` and `reserved 6 to 10` mark unused struct indices.
//!
//! Type expressions are single KDL identifiers: `u16<10>`, `utf8<..>`,
//! `map<string,Foo>`, `Foo<4>`. Whitespace is not allowed inside them.
//!
//! The parser produces the compact [`WireSchema`] and hands it to
//! [`crate::wire::resolve`], which is shared with the JSON front end.

use std::collections::BTreeMap;

use kdl::{KdlDocument, KdlEntry, KdlNode, KdlValue};

use crate::error::{Error, Result};
use crate::ir::{
    Default, Enum, EnumMember, FieldDef, Primitive, Range, Schema, StructDef, UnionDef, VariantDef,
};
use crate::wire::{self, WireCompound, WireSchema, WireType};

/// Parse a KDL schema document into the resolved IR.
///
/// Aliases are expanded and enum defaults normalized; the version is left
/// to [`crate::check`].
pub fn parse(source: &str) -> Result<Schema> {
    let wire = parse_inner(source, true)?;
    wire::resolve(&wire)
}

/// Parse the KDL syntax without expanding aliases or resolving names.
///
/// Used by conformance tests that only care about the grammar.
pub fn parse_syntax(source: &str) -> Result<WireSchema> {
    parse_inner(source, false)
}

fn parse_inner(source: &str, expand: bool) -> Result<WireSchema> {
    let document = KdlDocument::parse(source).map_err(|err| {
        let diagnostic = err.diagnostics.first();
        let message = diagnostic
            .and_then(|d| d.message.clone())
            .unwrap_or_else(|| "KDL parse error".to_string());
        let offset = diagnostic.map(|d| d.span.offset()).unwrap_or(0);
        Error::at(message, source, offset)
    })?;
    Parser { source }.document(&document, expand)
}

struct Parser<'a> {
    source: &'a str,
}

impl Parser<'_> {
    fn document(&self, document: &KdlDocument, expand: bool) -> Result<WireSchema> {
        let mut schema = WireSchema::default();
        let mut aliases: BTreeMap<String, WireType> = BTreeMap::new();
        let mut names: BTreeMap<String, (usize, usize)> = BTreeMap::new();

        for node in document.nodes() {
            let span = node.span().offset();
            let name = node.name().value();
            match name {
                "hashbuffers-schema" => {
                    schema.version = self.arg_string(node, 0, "schema version")?.to_string();
                }
                "enum" => {
                    let (name, def) = self.enum_def(node)?;
                    self.insert_name(&mut names, &name, span)?;
                    schema.enums.insert(name, def);
                }
                "struct" => {
                    let (name, def) = self.struct_def(node)?;
                    self.insert_name(&mut names, &name, span)?;
                    schema.structs.insert(name, def);
                }
                "union" => {
                    let (name, def) = self.union_def(node)?;
                    self.insert_name(&mut names, &name, span)?;
                    schema.unions.insert(name, def);
                }
                "type" => {
                    let (name, ty) = self.alias_def(node)?;
                    self.insert_name(&mut names, &name, span)?;
                    aliases.insert(name, ty);
                }
                other => {
                    return Err(Error::at(
                        format!("unknown top-level node `{other}`"),
                        self.source,
                        span,
                    ));
                }
            }
        }

        if expand {
            self.expand_aliases(&mut schema, &aliases)?;
        }
        Ok(schema)
    }

    // -- top-level definitions --------------------------------------------

    fn enum_def(&self, node: &KdlNode) -> Result<(String, Enum)> {
        let name = self.arg_string(node, 0, "enum name")?.to_string();
        let repr_name = self.arg_string(node, 1, "enum representation")?;
        let repr = Primitive::parse(repr_name).ok_or_else(|| {
            Error::at(
                format!("unknown enum representation `{repr_name}`"),
                self.source,
                node.span().offset(),
            )
        })?;
        if !repr.is_integer() {
            return Err(Error::at(
                format!("enum representation must be an integer type, got `{repr_name}`"),
                self.source,
                node.span().offset(),
            ));
        }
        let open = self
            .args(node)
            .get(2)
            .is_some_and(|value| matches!(value, KdlValue::String(s) if s == "open"));

        let children = node
            .children()
            .ok_or_else(|| Error::at("enum has no members", self.source, node.span().offset()))?;
        let mut members = Vec::new();
        for child in children.nodes() {
            let index = self.index(child.name().value(), child.span().offset())?;
            let member_name = self
                .args(child)
                .first()
                .and_then(|value| value.as_string())
                .ok_or_else(|| {
                    Error::at(
                        "enum member needs a name",
                        self.source,
                        child.span().offset(),
                    )
                })?
                .to_string();
            members.push(EnumMember {
                name: member_name,
                value: i64::from(index),
            });
        }
        Ok((
            name,
            Enum {
                repr,
                open,
                members,
            },
        ))
    }

    fn struct_def(&self, node: &KdlNode) -> Result<(String, StructDef<WireType>)> {
        let name = self.arg_string(node, 0, "struct name")?.to_string();
        let struct_id = self.struct_id(node)?;
        let children = node
            .children()
            .ok_or_else(|| Error::at("struct has no fields", self.source, node.span().offset()))?;

        let mut fields = Vec::new();
        let mut reserved = Vec::new();
        for child in children.nodes() {
            if child.name().value() == "reserved" {
                reserved.extend(self.reserved(child)?);
            } else {
                fields.push(self.field(child)?);
            }
        }
        reserved.sort_unstable();
        reserved.dedup();
        Ok((
            name,
            StructDef {
                struct_id,
                fields,
                reserved,
            },
        ))
    }

    fn field(&self, node: &KdlNode) -> Result<FieldDef<WireType>> {
        let offset = node.span().offset();
        let index = self.index(node.name().value(), offset)?;
        let name = self.arg_string(node, 0, "field name")?.to_string();
        let type_expr = self.arg_string(node, 1, "field type")?;
        let ty = self.type_expr(type_expr, offset)?;

        let mut required = true;
        let mut inline = false;
        for value in self.args(node).into_iter().skip(2) {
            match value.as_string() {
                Some("optional") => required = false,
                Some("inline") => inline = true,
                _ => {
                    return Err(Error::at(
                        format!("unknown field modifier `{value}`"),
                        self.source,
                        offset,
                    ));
                }
            }
        }

        let mut default = None;
        for entry in node.entries() {
            let Some(key) = entry.name() else { continue };
            if key.value() != "default" {
                return Err(Error::at(
                    format!("unknown field property `{}`", key.value()),
                    self.source,
                    entry.span().offset(),
                ));
            }
            default = Some(self.default_value(entry.value(), entry.span().offset())?);
            required = false;
        }

        Ok(FieldDef {
            index,
            name,
            ty,
            required,
            inline,
            default,
        })
    }

    fn union_def(&self, node: &KdlNode) -> Result<(String, UnionDef<WireType>)> {
        let name = self.arg_string(node, 0, "union name")?.to_string();
        let struct_id = self.struct_id(node)?;
        let children = node
            .children()
            .ok_or_else(|| Error::at("union has no variants", self.source, node.span().offset()))?;

        let mut variants = Vec::new();
        for child in children.nodes() {
            let offset = child.span().offset();
            let index = self.index(child.name().value(), offset)?;
            let variant_name = self.arg_string(child, 0, "variant name")?.to_string();
            let type_expr = self.arg_string(child, 1, "variant type")?;
            variants.push(VariantDef {
                index,
                name: variant_name,
                ty: self.type_expr(type_expr, offset)?,
            });
        }
        Ok((
            name,
            UnionDef {
                struct_id,
                variants,
            },
        ))
    }

    fn alias_def(&self, node: &KdlNode) -> Result<(String, WireType)> {
        let offset = node.span().offset();
        let name = self.arg_string(node, 0, "alias name")?.to_string();
        let type_expr = self.arg_string(node, 1, "alias type")?;
        Ok((name, self.type_expr(type_expr, offset)?))
    }

    fn reserved(&self, node: &KdlNode) -> Result<Vec<u32>> {
        let mut indices = Vec::new();
        let args = self.args(node);
        let mut i = 0;
        while i < args.len() {
            let offset = node.span().offset();
            if let Some(value) = args[i].as_integer() {
                indices.push(u32::try_from(value).map_err(|_| {
                    Error::at(
                        format!("reserved index {value} is out of range"),
                        self.source,
                        offset,
                    )
                })?);
                i += 1;
            } else if args[i].as_string() == Some("to") {
                let start = args
                    .get(i.wrapping_sub(1))
                    .and_then(|v| v.as_integer())
                    .ok_or_else(|| Error::at("range needs a start index", self.source, offset))?;
                let end = args
                    .get(i + 1)
                    .and_then(|v| v.as_integer())
                    .ok_or_else(|| Error::at("range needs an end index", self.source, offset))?;
                if start > end {
                    return Err(Error::at(
                        format!("reserved range {start} to {end} is empty"),
                        self.source,
                        offset,
                    ));
                }
                for value in start..=end {
                    indices.push(u32::try_from(value).map_err(|_| {
                        Error::at(
                            format!("reserved index {value} is out of range"),
                            self.source,
                            offset,
                        )
                    })?);
                }
                i += 2;
            } else {
                return Err(Error::at(
                    format!("unexpected reserved entry `{}`", args[i]),
                    self.source,
                    offset,
                ));
            }
        }
        Ok(indices)
    }

    // -- type expressions ------------------------------------------------

    /// Parse a type expression into the compact wire form.
    ///
    /// `utf8<..>` stays the bare name `"utf8"`; other `utf8` ranges are the
    /// object form. `string` stays the bare name and is dealiased later, by
    /// [`wire::resolve`]. Ranges read right-to-left, so `u16<10><..><4>`
    /// desugars into nested lists, outermost range last.
    fn type_expr(&self, expr: &str, offset: usize) -> Result<WireType> {
        let expr = expr.trim();
        if expr.is_empty() {
            return Err(Error::at("empty type expression", self.source, offset));
        }

        if expr.starts_with("map<") {
            let (inside, after) = split_angle(expr, 3)
                .ok_or_else(|| Error::at("unclosed `map<`", self.source, offset))?;
            let (key, value) = split_comma(inside).ok_or_else(|| {
                Error::at("map needs a key and a value type", self.source, offset)
            })?;
            let mut ty = WireType::Compound(WireCompound::Map {
                key: Box::new(self.type_expr(key, offset)?),
                value: Box::new(self.type_expr(value, offset)?),
            });
            let mut rest = after;
            while !rest.is_empty() {
                let (range, next) = self.range_suffix(rest, offset)?;
                ty = ty.list(range);
                rest = next;
            }
            return Ok(ty);
        }

        let (base, rest) = match expr.find('<') {
            Some(i) => (&expr[..i], &expr[i..]),
            None => (expr, ""),
        };

        if base == "utf8" {
            let (range, mut rest) = if rest.is_empty() {
                (Range::Variable, rest)
            } else {
                self.range_suffix(rest, offset)?
            };
            let mut ty = match range {
                Range::Variable => WireType::named("utf8"),
                range => WireType::Compound(WireCompound::Utf8 { range }),
            };
            while !rest.is_empty() {
                let (range, next) = self.range_suffix(rest, offset)?;
                ty = ty.list(range);
                rest = next;
            }
            return Ok(ty);
        }

        let mut ty = if base == "string"
            || base == "bool"
            || Primitive::parse(base).is_some()
            || is_identifier(base)
        {
            WireType::named(base)
        } else {
            return Err(Error::at(
                format!("invalid type name `{base}`"),
                self.source,
                offset,
            ));
        };

        let mut rest = rest;
        while !rest.is_empty() {
            let (range, next) = self.range_suffix(rest, offset)?;
            ty = ty.list(range);
            rest = next;
        }
        Ok(ty)
    }

    fn range_suffix<'s>(&self, rest: &'s str, offset: usize) -> Result<(Range, &'s str)> {
        let rest = rest
            .strip_prefix('<')
            .ok_or_else(|| Error::at("expected `<`", self.source, offset))?;
        let end = rest
            .find('>')
            .ok_or_else(|| Error::at("unclosed `<`", self.source, offset))?;
        let body = &rest[..end];
        let rest = &rest[end + 1..];
        let range = if body == ".." {
            Range::Variable
        } else if let Some(max) = body.strip_prefix("..") {
            Range::Max(self.number(max, offset)?)
        } else {
            Range::Fixed(self.number(body, offset)?)
        };
        Ok((range, rest))
    }

    // -- helpers ---------------------------------------------------------

    fn default_value(&self, value: &KdlValue, offset: usize) -> Result<Default> {
        Ok(match value {
            KdlValue::Integer(value) => {
                let value = i64::try_from(*value).map_err(|_| {
                    Error::at("default integer is out of range", self.source, offset)
                })?;
                Default::Integer(value)
            }
            KdlValue::Float(value) => Default::Float(*value),
            KdlValue::Bool(value) => Default::Bool(*value),
            KdlValue::String(value) if value == "empty" => Default::Empty,
            KdlValue::String(value) => Default::String(value.clone()),
            KdlValue::Null => {
                return Err(Error::at("null default", self.source, offset));
            }
        })
    }

    fn struct_id(&self, node: &KdlNode) -> Result<Option<u16>> {
        let args = self.args(node);
        let Some(value) = args.get(1) else {
            return Ok(None);
        };
        let value = value.as_string().ok_or_else(|| {
            Error::at("struct id must be `@N`", self.source, node.span().offset())
        })?;
        let digits = value.strip_prefix('@').ok_or_else(|| {
            Error::at("struct id must be `@N`", self.source, node.span().offset())
        })?;
        Ok(Some(digits.parse::<u16>().map_err(|_| {
            Error::at(
                "struct id must be a `u16`",
                self.source,
                node.span().offset(),
            )
        })?))
    }

    fn index(&self, name: &str, offset: usize) -> Result<u32> {
        let digits = name
            .strip_prefix('@')
            .ok_or_else(|| Error::at("index must be `@N`", self.source, offset))?;
        digits
            .parse::<u32>()
            .map_err(|_| Error::at("index must be `@N`", self.source, offset))
    }

    fn number(&self, text: &str, offset: usize) -> Result<u64> {
        text.parse::<u64>().map_err(|_| {
            Error::at(
                format!("invalid element count `{text}`"),
                self.source,
                offset,
            )
        })
    }

    fn arg_string<'a>(&self, node: &'a KdlNode, index: usize, what: &str) -> Result<&'a str> {
        let args = self.args(node);
        args.get(index)
            .and_then(|value| value.as_string())
            .ok_or_else(|| Error::at(format!("missing {what}"), self.source, node.span().offset()))
    }

    fn args<'a>(&self, node: &'a KdlNode) -> Vec<&'a KdlValue> {
        node.entries()
            .iter()
            .filter(|entry| entry.name().is_none())
            .map(KdlEntry::value)
            .collect()
    }

    fn insert_name(
        &self,
        names: &mut BTreeMap<String, (usize, usize)>,
        name: &str,
        offset: usize,
    ) -> Result<()> {
        if let Some((first_line, _)) = names.get(name) {
            let (line, _) = crate::error::line_col(self.source, offset);
            return Err(Error::new(format!(
                "duplicate type name `{name}` (first defined on line {first_line}, again on line {line})"
            )));
        }
        let (line, column) = crate::error::line_col(self.source, offset);
        names.insert(name.to_string(), (line, column));
        Ok(())
    }

    // -- aliases ---------------------------------------------------------

    fn expand_aliases(
        &self,
        schema: &mut WireSchema,
        aliases: &BTreeMap<String, WireType>,
    ) -> Result<()> {
        let mut resolved: BTreeMap<String, WireType> = BTreeMap::new();
        for name in aliases.keys() {
            self.resolve_alias(name, aliases, &mut resolved, &mut Vec::new())?;
        }
        for def in schema.structs.values_mut() {
            for field in &mut def.fields {
                substitute(&mut field.ty, &resolved);
            }
        }
        for def in schema.unions.values_mut() {
            for variant in &mut def.variants {
                substitute(&mut variant.ty, &resolved);
            }
        }
        Ok(())
    }

    fn resolve_alias(
        &self,
        name: &str,
        aliases: &BTreeMap<String, WireType>,
        resolved: &mut BTreeMap<String, WireType>,
        stack: &mut Vec<String>,
    ) -> Result<WireType> {
        if let Some(ty) = resolved.get(name) {
            return Ok(ty.clone());
        }
        if stack.iter().any(|entry| entry == name) {
            return Err(Error::new(format!(
                "type alias `{name}` is recursive: {}",
                stack.join(" -> ")
            )));
        }
        let Some(ty) = aliases.get(name) else {
            return Ok(WireType::named(name));
        };
        stack.push(name.to_string());
        let ty = substitute_alias(self, ty, aliases, resolved, stack)?;
        stack.pop();
        resolved.insert(name.to_string(), ty.clone());
        Ok(ty)
    }
}

fn substitute_alias(
    parser: &Parser<'_>,
    ty: &WireType,
    aliases: &BTreeMap<String, WireType>,
    resolved: &mut BTreeMap<String, WireType>,
    stack: &mut Vec<String>,
) -> Result<WireType> {
    Ok(match ty {
        WireType::Named(name) if aliases.contains_key(name) => {
            parser.resolve_alias(name, aliases, resolved, stack)?
        }
        WireType::Compound(WireCompound::List { element, range }) => {
            WireType::Compound(WireCompound::List {
                element: Box::new(substitute_alias(parser, element, aliases, resolved, stack)?),
                range: *range,
            })
        }
        WireType::Compound(WireCompound::Map { key, value }) => {
            WireType::Compound(WireCompound::Map {
                key: Box::new(substitute_alias(parser, key, aliases, resolved, stack)?),
                value: Box::new(substitute_alias(parser, value, aliases, resolved, stack)?),
            })
        }
        other => other.clone(),
    })
}

/// Replace references to resolved aliases in place.
fn substitute(ty: &mut WireType, resolved: &BTreeMap<String, WireType>) {
    match ty {
        WireType::Named(name) => {
            if let Some(target) = resolved.get(name) {
                *ty = target.clone();
            }
        }
        WireType::Compound(WireCompound::List { element, .. }) => substitute(element, resolved),
        WireType::Compound(WireCompound::Map { key, value }) => {
            substitute(key, resolved);
            substitute(value, resolved);
        }
        WireType::Compound(WireCompound::Utf8 { .. }) => {}
    }
}

/// Find the matching `>` for the `<` at byte index `open`.
fn split_angle(text: &str, open: usize) -> Option<(&str, &str)> {
    let mut depth = 0usize;
    for (i, ch) in text.char_indices().skip_while(|(i, _)| *i < open) {
        match ch {
            '<' => depth += 1,
            '>' => {
                depth -= 1;
                if depth == 0 {
                    return Some((&text[open + 1..i], &text[i + 1..]));
                }
            }
            _ => {}
        }
    }
    None
}

/// Split at the first top-level comma.
fn split_comma(text: &str) -> Option<(&str, &str)> {
    let mut depth = 0usize;
    for (i, ch) in text.char_indices() {
        match ch {
            '<' => depth += 1,
            '>' => depth = depth.saturating_sub(1),
            ',' if depth == 0 => return Some((&text[..i], &text[i + 1..])),
            _ => {}
        }
    }
    None
}

/// Whether `name` is a plain KDL identifier, i.e. a plausible type name.
fn is_identifier(name: &str) -> bool {
    !name.is_empty()
        && name
            .chars()
            .all(|ch| !ch.is_whitespace() && !"<>,\"/\\(){}[]#;=".contains(ch))
}
