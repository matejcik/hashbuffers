//! Code generator for the hashbuffers wire format.
//!
//! Consumes the KDL schema language defined in `wire-format-schema.md` or the
//! JSON IR it serializes to, and emits Rust accessor types, Python DSL classes,
//! or the JSON IR itself. Call it from a `build.rs`:
//!
//! ```no_run
//! hashbuffers_build::compile("schema.kdl").unwrap();
//! ```
//!
//! then in your crate:
//!
//! ```ignore
//! mod schema {
//!     include!(concat!(env!("OUT_DIR"), "/hashbuffers_schema.rs"));
//! }
//! ```
//!
//! This is deliberately a *separate* crate from the runtime: it is a std,
//! build-time tool, while `hashbuffers` is `no_std`/`no_alloc`. Keeping them
//! apart is the same split as `prost`/`prost-build`.
//!
//! Generated code is dumb: it declares types and accessors and calls into the
//! runtime, which owns all wire behaviour. The codegen only parses the schema,
//! runs the spec's static checks, and picks the right accessor shape per target.

mod check;
mod emit;
pub mod error;
pub mod ir;
mod kdl;
pub mod layout;
mod names;
pub mod wire;

use std::path::Path;

pub use emit::Target;
pub use error::{Error, Result};
pub use ir::{
    Default, Enum, EnumMember, Field, FieldDef, Primitive, Range, Schema, Struct, StructDef, Type,
    Union, UnionDef, Variant, VariantDef,
};
pub use wire::{WireCompound, WireSchema, WireType};

/// Parse a KDL schema and run the static checks.
pub fn parse_kdl(source: &str) -> Result<Schema> {
    let schema = kdl::parse(source)?;
    check::check(&schema)?;
    Ok(schema)
}

/// Parse the KDL syntax without resolving aliases or running checks.
///
/// Useful for conformance tests that only care about the grammar.
pub fn parse_kdl_syntax(source: &str) -> Result<WireSchema> {
    kdl::parse_syntax(source)
}

/// Parse a JSON IR schema and run the static checks.
pub fn parse_json(source: &str) -> Result<Schema> {
    let wire: WireSchema = serde_json::from_str(source)?;
    let schema = wire::resolve(&wire)?;
    check::check(&schema)?;
    Ok(schema)
}

/// Parse a schema file, choosing KDL or JSON by extension.
pub fn parse_file(schema_path: impl AsRef<Path>) -> Result<Schema> {
    let schema_path = schema_path.as_ref();
    let source = std::fs::read_to_string(schema_path)?;
    match schema_path.extension().and_then(|ext| ext.to_str()) {
        Some("kdl") => parse_kdl(&source),
        Some("json") => parse_json(&source),
        _ => Err(Error::new(format!(
            "cannot tell KDL from JSON for `{}` (expected a .kdl or .json extension)",
            schema_path.display()
        ))),
    }
}

/// Emit `schema` for `target`.
pub fn emit(schema: &Schema, target: Target) -> Result<String> {
    emit::emit(schema, target)
}

/// Emit the C single-block reader header with `prefix` on every public name.
pub fn emit_c_sbr(schema: &Schema, prefix: &str) -> Result<String> {
    emit::c::emit_with_prefix(schema, prefix)
}

/// Read a schema and write generated Rust to
/// `$OUT_DIR/hashbuffers_schema.rs`. Intended for use from `build.rs`.
///
/// Both KDL and JSON inputs are accepted.
pub fn compile(schema_path: impl AsRef<Path>) -> Result<()> {
    let schema_path = schema_path.as_ref();
    println!("cargo:rerun-if-changed={}", schema_path.display());
    let schema = parse_file(schema_path)?;
    let code = emit(&schema, Target::Rust)?;
    let out_dir = std::env::var("OUT_DIR").map_err(|err| Error::new(err.to_string()))?;
    std::fs::write(Path::new(&out_dir).join("hashbuffers_schema.rs"), code)?;
    Ok(())
}

/// Read a schema and write generated code for `target` to `out`.
pub fn compile_to(
    schema_path: impl AsRef<Path>,
    target: Target,
    out: impl AsRef<Path>,
) -> Result<()> {
    let schema = parse_file(schema_path)?;
    let code = emit(&schema, target)?;
    std::fs::write(out, code)?;
    Ok(())
}
