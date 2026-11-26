//! Output backends. Each one is a pure `IR -> text` function.

pub mod c;
pub mod json;
pub mod python;
pub mod rust;

use crate::error::Result;
use crate::ir::Schema;

/// A code generation target.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Target {
    Json,
    Rust,
    Python,
    /// C single-block reader: one self-contained header.
    CSbr,
}

impl Target {
    /// Parse a target name, e.g. `"rust"`.
    pub fn parse(name: &str) -> Option<Self> {
        Some(match name {
            "json" => Self::Json,
            "rust" | "rs" => Self::Rust,
            "python" | "py" => Self::Python,
            "c-sbr" => Self::CSbr,
            _ => return None,
        })
    }

    /// Canonical target name.
    pub fn name(self) -> &'static str {
        match self {
            Self::Json => "json",
            Self::Rust => "rust",
            Self::Python => "python",
            Self::CSbr => "c-sbr",
        }
    }

    /// File extension for the emitted text.
    pub fn extension(self) -> &'static str {
        match self {
            Self::Json => "json",
            Self::Rust => "rs",
            Self::Python => "py",
            Self::CSbr => "h",
        }
    }
}

/// Emit `schema` for `target`.
pub fn emit(schema: &Schema, target: Target) -> Result<String> {
    match target {
        Target::Json => json::emit(schema),
        Target::Rust => rust::emit(schema),
        Target::Python => python::emit(schema),
        Target::CSbr => c::emit(schema),
    }
}
