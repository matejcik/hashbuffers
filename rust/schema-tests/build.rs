//! Build script for the schema conformance tests.
//!
//! Two jobs, both of which compile real generated code against the runtime:
//!
//! 1. Every Rust golden file in `codegen/tests/vectors/` becomes a module, so a
//!    golden vector that stops compiling fails this crate's build.
//! 2. Every schema vector in `vectors_json/` that the Rust backend supports is
//!    compiled into a module, with a dispatch function that opens a vector's
//!    root value.
//!
//! The vector corpora are written in the Python implementation's JSON dialect,
//! which differs from this crate's wire form: `version` is a number, `str` and
//! `bytes` are type names, `members` is a map, and per-field
//! `required`/`inline` flags are omitted when false. [`normalize`] rewrites a
//! vector schema into the dialect `hashbuffers_build::parse_json` accepts; the
//! files in `vectors_json/` are never modified.
//!
//! Vectors the backend rejects become entries of `SKIPPED` with the emitted
//! reason, so the skip list is reviewable in the generated source and in tests.

use std::fs;
use std::path::{Path, PathBuf};

use hashbuffers_build::{emit, Target};
use serde_json::{json, Map, Value};

fn main() {
    let manifest = Path::new(env!("CARGO_MANIFEST_DIR"));
    let out_dir = PathBuf::from(std::env::var("OUT_DIR").expect("OUT_DIR"));
    let vectors_dir = manifest.join("../../vectors_json");
    let goldens = manifest.join("../../codegen/tests/vectors");

    println!("cargo:rerun-if-changed={}", vectors_dir.display());
    println!("cargo:rerun-if-changed={}", goldens.display());

    fs::write(out_dir.join("goldens.rs"), emit_goldens(&goldens)).expect("write goldens.rs");

    // Every getter shape the backend can emit, compiled and signature-checked.
    let shapes = hashbuffers_build::parse_kdl(GETTER_SHAPES).expect("getter-shape schema parses");
    let code = emit(&shapes, Target::Rust).expect("the getter-shape schema is supported");
    fs::write(out_dir.join("getter_shapes.rs"), code).expect("write getter_shapes.rs");
    let (modules, skipped) = emit_vectors(&vectors_dir);
    fs::write(out_dir.join("vectors.rs"), modules).expect("write vectors.rs");
    println!(
        "cargo:warning=schema vectors compiled: {} in scope, {} skipped",
        in_scope_count(&vectors_dir),
        skipped
    );
}

/// The getter-shape schema: one member per shape the Rust backend can emit.
///
/// This covers the work order's getter table (required, optional and defaulted
/// members, outlinkable and embedded, `inline`, open and sealed enums, fixed
/// strings, and both string-list element shapes) without adding a codegen
/// golden vector. The generated module is compiled and its signatures are
/// asserted in `tests/codegen.rs`.
const GETTER_SHAPES: &str = r#"
hashbuffers-schema "0.1"

enum Color u8 {
    @0 RED
    @1 GREEN
    @2 BLUE
}

enum Status u16 open {
    @0 OK
    @1 FAIL
}

struct Inner {
    @0 value u8
}

struct Shapes @9 {
    // required, not outlinkable: a scalar
    @0 req_u8 u8
    // required, outlinkable: a struct
    @1 req_struct Inner
    // required, outlinkable: a variable-size string
    @2 req_str utf8<..>
    // required, outlinkable: a list of structs
    @3 req_structs Inner<..>
    // required, outlinkable: a variable-size list
    @4 req_nums u16<..>
    // required, not outlinkable: a fixed list of at most 36 bytes
    @5 small_nums u16<10>
    // required, not outlinkable: a fixed-size string
    @6 fixed_str utf8<8>

    // optional, not outlinkable
    @7 opt_u8 u8 optional
    // optional, outlinkable: a list of structs
    @8 opt_structs Inner<..64> optional
    // optional, outlinkable
    @9 opt_str utf8<..> optional

    // default value, not outlinkable
    @10 def_u8 u8 default=3
    // default value, not outlinkable
    @11 def_enum Color default=GREEN
    // default value, not outlinkable
    @12 def_bool bool default=#true
    // default value, outlinkable: a string whose maximum size is unknown
    @13 def_str utf8<..> default="hi"
    // default value on an open enum: the default is `Open::Known(..)`
    @14 def_status Status default=OK
    // default value given by enum value instead of name
    @15 def_enum_value Color default=2

    // default=empty, not outlinkable: the whole list is at most 4 bytes
    @16 empty_small u8<..4> default=empty
    // default=empty, outlinkable
    @17 empty_big u32<..> default=empty
    // default=empty, outlinkable: a list of strings
    @18 empty_names utf8<..><..8> default=empty
    // default=empty on a list of structs
    @19 empty_subs Inner<..4> default=empty

    // `inline` forces a struct member to stay embedded
    @20 inline_struct Inner inline
    // `inline` forces a string member to stay embedded
    @21 inline_str utf8<..> inline

    // an open enum decodes to `Open<Status>`
    @22 status Status
    // a sealed enum decodes to the enum type
    @23 color Color

    // a list of outlinkable strings
    @24 names utf8<..><..8>
    // a list of strings too small to outlink: items are `&str`
    @25 short_names utf8<10><..4>
}
"#;

/// One module per Rust golden file.
fn emit_goldens(dir: &Path) -> String {
    let mut out = String::new();
    let mut entries: Vec<PathBuf> = fs::read_dir(dir)
        .expect("read golden vectors")
        .map(|entry| entry.expect("dir entry").path())
        .filter(|path| path.is_dir())
        .collect();
    entries.sort();
    for path in entries {
        let golden = path.join("schema.rs");
        if !golden.exists() {
            continue;
        }
        let name = path
            .file_name()
            .and_then(|name| name.to_str())
            .expect("vector name")
            .to_string();
        out.push_str(&format!(
            "/// Accessors generated for the `{name}` codegen golden vector.\npub mod {name} {{\n    \
             include!(\"{path}\");\n}}\n\n",
            path = golden.display(),
        ));
    }
    out
}

/// Total number of vectors in the corpora, for the build-script warning.
fn in_scope_count(dir: &Path) -> usize {
    [
        "positive-schema.json",
        "negative-schema.json",
        "noncanonical-schema.json",
    ]
    .iter()
    .map(|corpus| {
        let source = fs::read_to_string(dir.join(corpus)).expect("read vector corpus");
        let vectors: Vec<Value> = serde_json::from_str(&source).expect("parse vector corpus");
        vectors.len()
    })
    .sum()
}

/// One module per in-scope vector, the `open_root` dispatch, and the skip list.
///
/// Returns the generated source and the number of skipped vectors.
fn emit_vectors(dir: &Path) -> (String, usize) {
    let mut modules = String::new();
    let mut arms = String::new();
    let mut skipped: Vec<(String, String)> = Vec::new();
    let mut noncanonical: Vec<String> = Vec::new();

    for corpus in [
        "positive-schema.json",
        "negative-schema.json",
        "noncanonical-schema.json",
    ] {
        let source = fs::read_to_string(dir.join(corpus)).expect("read vector corpus");
        let vectors: Vec<Value> = serde_json::from_str(&source).expect("parse vector corpus");
        for vector in &vectors {
            let name = vector["name"].as_str().expect("vector name").to_string();
            let root = vector["root"]
                .as_str()
                .or_else(|| {
                    // The wire form keeps the root inside the schema.
                    vector["schema"]["root"].as_str()
                })
                .expect("vector root")
                .to_string();
            let text = serde_json::to_string(&normalize(&vector["schema"])).expect("serialize");
            match hashbuffers_build::parse_json(&text)
                .and_then(|schema| emit(&schema, Target::Rust))
            {
                Ok(code) => {
                    if corpus == "noncanonical-schema.json" {
                        noncanonical.push(name.clone());
                    }
                    let module = module_name(&name);
                    modules.push_str(&format!(
                        "/// Accessors generated for the `{name}` vector.\npub mod {module} {{\n{code}}}\n\n"
                    ));
                    arms.push_str(&format!(
                        "        {name:?} => {{\n            self::{module}::{root}::decode(block)?;\n            Ok(())\n        }}\n"
                    ));
                }
                Err(err) => skipped.push((name, err.to_string())),
            }
        }
    }

    modules.push_str(
        "/// Vectors whose blocks are valid but non-canonical: decode-only.\n\
         ///\n\
         /// Readers must accept them; a conformant encoder emits different bytes.\n\
         pub const NONCANONICAL: &[&str] = &[\n",
    );
    for name in &noncanonical {
        modules.push_str(&format!("    {name:?},\n"));
    }
    modules.push_str("];\n\n");

    modules.push_str("/// Vectors the Rust backend rejects, with the reason it emits.\n");
    modules.push_str("pub const SKIPPED: &[(&str, &str)] = &[\n");
    for (name, reason) in &skipped {
        modules.push_str(&format!("    ({name:?}, {reason:?}),\n"));
    }
    modules.push_str("];\n\n");

    modules.push_str(
        "/// Opens and validates the root value of the named vector.\n\
         ///\n\
         /// # Panics\n\
         ///\n\
         /// Panics for a vector name that the backend rejects; see [`SKIPPED`].\n\
         pub fn open_root(vector: &str, block: &[u8]) -> Result<(), hashbuffers::schema::Error> {\n    \
         match vector {\n",
    );
    modules.push_str(&arms);
    modules.push_str("        other => panic!(\"vector `{other}` is not supported by the rust backend\"),\n    }\n}\n");
    (modules, skipped.len())
}

/// A Rust module name for a vector name.
fn module_name(name: &str) -> String {
    name.replace('-', "_")
}

/// Rewrite a Python-dialect vector schema into this crate's JSON wire form.
fn normalize(schema: &Value) -> Value {
    let Value::Object(schema) = schema else {
        panic!("vector schema is not an object");
    };
    let mut out = Map::new();
    out.insert("version".to_string(), json!("0.1"));

    if let Some(enums) = schema.get("enums").and_then(Value::as_object) {
        let mut normalized = Map::new();
        for (name, def) in enums {
            let mut def = def.clone();
            if let Some(members) = def.get("members").and_then(Value::as_object) {
                let mut list = Vec::new();
                for (member, value) in members {
                    list.push(json!({ "name": member, "value": value }));
                }
                def["members"] = Value::Array(list);
            }
            def.as_object_mut()
                .expect("enum object")
                .entry("open")
                .or_insert(json!(false));
            normalized.insert(name.clone(), def);
        }
        out.insert("enums".to_string(), Value::Object(normalized));
    }

    if let Some(structs) = schema.get("structs").and_then(Value::as_object) {
        let mut normalized = Map::new();
        for (name, def) in structs {
            let mut def = def.clone();
            if let Some(fields) = def.get("fields").and_then(Value::as_array) {
                let mut list = Vec::new();
                for field in fields {
                    let mut field = field.clone();
                    field["type"] = normalize_type(&field["type"]);
                    let object = field.as_object_mut().expect("field object");
                    object.entry("required").or_insert(json!(true));
                    object.entry("inline").or_insert(json!(false));
                    list.push(field);
                }
                def["fields"] = Value::Array(list);
            }
            normalized.insert(name.clone(), def);
        }
        out.insert("structs".to_string(), Value::Object(normalized));
    }

    if let Some(unions) = schema.get("unions") {
        out.insert("unions".to_string(), unions.clone());
    }
    Value::Object(out)
}

/// Rewrite one type expression into this crate's JSON wire form.
fn normalize_type(ty: &Value) -> Value {
    let Value::String(text) = ty else {
        return ty.clone();
    };
    // Split the trailing `<...>` ranges off the base name.
    let mut base = text.as_str();
    let mut ranges: Vec<&str> = Vec::new();
    while let Some(start) = base.rfind('<') {
        ranges.push(&base[start + 1..base.len() - 1]);
        base = &base[..start];
    }
    ranges.reverse();

    let mut current = match base {
        "str" => json!("utf8"),
        "bytes" => json!({ "kind": "list", "element": "u8", "range": range("..") }),
        other => json!(other),
    };
    for spec in ranges {
        current = json!({ "kind": "list", "element": current, "range": range(spec) });
    }
    current
}

/// Map a vector range spelling onto the wire form's range object.
fn range(spec: &str) -> Value {
    match spec {
        ".." => json!({ "kind": "variable" }),
        _ => json!({ "kind": "fixed", "value": spec.parse::<u64>().expect("list count") }),
    }
}
