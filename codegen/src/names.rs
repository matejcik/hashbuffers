//! Per-target identifier handling: reserved words and case conventions.

const RUST_KEYWORDS: &[&str] = &[
    "as", "async", "await", "become", "box", "break", "const", "continue", "crate", "do", "dyn",
    "else", "enum", "extern", "false", "final", "fn", "for", "if", "impl", "in", "let", "loop",
    "macro", "match", "mod", "move", "mut", "override", "priv", "pub", "ref", "return", "self",
    "static", "struct", "super", "trait", "true", "try", "type", "typeof", "unsafe", "unsized",
    "use", "virtual", "where", "while", "yield",
];

const PYTHON_KEYWORDS: &[&str] = &[
    "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class", "continue",
    "def", "del", "elif", "else", "except", "finally", "for", "from", "global", "if", "import",
    "in", "is", "lambda", "nonlocal", "not", "or", "pass", "raise", "return", "try", "while",
    "with", "yield",
];

/// A Rust field or parameter name.
pub fn rust_field(name: &str) -> String {
    if name == "self" || name == "Self" {
        return format!("{name}_");
    }
    if RUST_KEYWORDS.contains(&name) {
        return format!("r#{name}");
    }
    name.to_string()
}

/// A Rust type name.
pub fn rust_type(name: &str) -> String {
    if name == "Self" || RUST_KEYWORDS.contains(&name) {
        return format!("{name}_");
    }
    name.to_string()
}

/// A Rust enum variant name.
pub fn rust_variant(name: &str) -> String {
    rust_type(name)
}

/// A Python attribute name.
pub fn python_field(name: &str) -> String {
    if PYTHON_KEYWORDS.contains(&name) {
        return format!("{name}_");
    }
    name.to_string()
}

/// A Python class name.
pub fn python_type(name: &str) -> String {
    if PYTHON_KEYWORDS.contains(&name) {
        return format!("{name}_");
    }
    name.to_string()
}

const C_KEYWORDS: &[&str] = &[
    "auto", "break", "case", "char", "const", "continue", "default", "do", "double", "else",
    "enum", "extern", "float", "for", "goto", "if", "inline", "int", "long", "register",
    "restrict", "return", "short", "signed", "sizeof", "static", "struct", "switch", "typedef",
    "union", "unsigned", "void", "volatile", "while", "bool", "true", "false", "NULL",
];

/// A C identifier: keywords get a trailing underscore.
pub fn c_ident(name: &str) -> String {
    if C_KEYWORDS.contains(&name) {
        return format!("{name}_");
    }
    name.to_string()
}
