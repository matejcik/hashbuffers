//! Output backends. Each one is a pure `IR -> text` function.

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
}

impl Target {
    /// Parse a target name, e.g. `"rust"`.
    pub fn parse(name: &str) -> Option<Self> {
        Some(match name {
            "json" => Self::Json,
            "rust" | "rs" => Self::Rust,
            "python" | "py" => Self::Python,
            _ => return None,
        })
    }

    /// Canonical target name.
    pub fn name(self) -> &'static str {
        match self {
            Self::Json => "json",
            Self::Rust => "rust",
            Self::Python => "python",
        }
    }

    /// File extension for the emitted text.
    pub fn extension(self) -> &'static str {
        match self {
            Self::Json => "json",
            Self::Rust => "rs",
            Self::Python => "py",
        }
    }
}

/// Emit `schema` for `target`.
pub fn emit(schema: &Schema, target: Target) -> Result<String> {
    match target {
        Target::Json => json::emit(schema),
        Target::Rust => rust::emit(schema),
        Target::Python => python::emit(schema),
    }
}
