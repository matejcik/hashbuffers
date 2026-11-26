//! Integration tests for the codegen crate.

use std::fs;
use std::path::{Path, PathBuf};

use hashbuffers_build::{Schema, Target, emit, parse_json, parse_kdl, parse_kdl_syntax};

/// The directory of golden schema vectors.
fn vectors_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/vectors")
}

/// Run every vector in `tests/vectors/`.
///
/// Each vector is a directory with a `schema.kdl` and, for every target, either
/// a `schema.<ext>` golden output or a `schema.<target>.error` expected error.
/// Every vector must also agree with its own JSON form.
///
/// Set `UPDATE_VECTORS=1` to regenerate the golden files.
#[test]
fn vectors() {
    let update = std::env::var_os("UPDATE_VECTORS").is_some();
    let dir = vectors_dir();
    let mut vectors: Vec<PathBuf> = fs::read_dir(&dir)
        .unwrap_or_else(|err| panic!("cannot read {}: {err}", dir.display()))
        .map(|entry| entry.unwrap().path())
        .filter(|path| path.is_dir())
        .collect();
    vectors.sort();
    assert_eq!(
        vectors.len(),
        10,
        "expected 10 vectors in {}",
        dir.display()
    );

    for path in &vectors {
        let name = path.file_name().unwrap().to_str().unwrap();
        let source = fs::read_to_string(path.join("schema.kdl"))
            .unwrap_or_else(|err| panic!("{name}: cannot read schema.kdl: {err}"));
        let schema = parse_kdl(&source).unwrap_or_else(|err| panic!("{name}: {err}"));

        // The KDL schema and its JSON form must agree.
        let json = emit(&schema, Target::Json).unwrap();
        let from_json = parse_json(&json).unwrap_or_else(|err| panic!("{name}: JSON: {err}"));
        assert_eq!(schema, from_json, "{name}: KDL and JSON disagree");

        for target in [Target::Json, Target::Rust, Target::Python, Target::CSbr] {
            check_target(path, name, &schema, target, update);
        }
    }
}

/// Compare one target's output for one vector against its golden file.
fn check_target(dir: &Path, name: &str, schema: &Schema, target: Target, update: bool) {
    let golden = dir.join(format!("schema.{}", target.extension()));
    let expected_error = dir.join(format!("schema.{}.error", target.name()));

    match emit(schema, target) {
        Ok(code) => {
            if update {
                fs::write(&golden, &code).unwrap();
                if expected_error.exists() {
                    fs::remove_file(&expected_error).unwrap();
                }
                return;
            }
            assert!(
                !expected_error.exists(),
                "{name}: {} now succeeds, remove {}",
                target.name(),
                expected_error.display()
            );
            let expected = read(&golden);
            assert_eq!(
                code,
                expected,
                "{name}: {} output changed (UPDATE_VECTORS=1 to regenerate)",
                target.name()
            );
        }
        Err(err) => {
            if update {
                fs::write(&expected_error, format!("{err}\n")).unwrap();
                if golden.exists() {
                    fs::remove_file(&golden).unwrap();
                }
                return;
            }
            assert!(
                !golden.exists(),
                "{name}: {} now fails, remove {}",
                target.name(),
                golden.display()
            );
            let expected = read(&expected_error);
            assert!(
                err.to_string().contains(expected.trim()),
                "{name}: expected {} to fail with {:?}, got {err}",
                target.name(),
                expected.trim()
            );
        }
    }
}

fn read(path: &Path) -> String {
    fs::read_to_string(path).unwrap_or_else(|err| {
        panic!(
            "cannot read {}: {err} (UPDATE_VECTORS=1 to generate)",
            path.display()
        )
    })
}

#[test]
fn rejects_bad_version() {
    let err = parse_kdl("hashbuffers-schema \"9.9\"\nstruct A { @0 x u8 }").unwrap_err();
    assert!(
        err.to_string().contains("unsupported schema version"),
        "{err}"
    );
}

#[test]
fn rejects_duplicate_index() {
    let err = parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 x u8; @0 y u8 }").unwrap_err();
    assert!(err.to_string().contains("uses index 0 for both"), "{err}");
}

#[test]
fn rejects_reserved_overlap() {
    let err =
        parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 x u8; reserved 0 }").unwrap_err();
    assert!(err.to_string().contains("reserves index 0"), "{err}");
}

#[test]
fn rejects_unknown_type() {
    let err = parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 x Missing }").unwrap_err();
    assert!(err.to_string().contains("unknown type `Missing`"), "{err}");
}

#[test]
fn rejects_bad_default() {
    let err =
        parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 x u8 default=\"nope\" }").unwrap_err();
    assert!(err.to_string().contains("does not match its type"), "{err}");
}

#[test]
fn rejects_fixed_empty_list() {
    let err = parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 x u8<0> }").unwrap_err();
    assert!(err.to_string().contains("zero elements"), "{err}");
}

#[test]
fn rejects_float_map_key() {
    let err = parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 x map<f32,u8> }").unwrap_err();
    assert!(err.to_string().contains("invalid map key"), "{err}");
}

#[test]
fn rejects_alias_cycle() {
    let err = parse_kdl("hashbuffers-schema \"0.1\"\ntype A B\ntype B A").unwrap_err();
    assert!(err.to_string().contains("recursive"), "{err}");
}

#[test]
fn rejects_duplicate_type_name() {
    let err = parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 x u8 }\nenum A u8 { @0 X }")
        .unwrap_err();
    assert!(err.to_string().contains("duplicate type name `A`"), "{err}");
}

#[test]
fn parses_spec_examples() {
    let spec = include_str!("../../wire-format-schema.md");
    let mut blocks = 0;
    for (i, block) in spec.split("```kdl").skip(1).enumerate() {
        let Some(block) = block.split("```").next() else {
            continue;
        };
        parse_kdl_syntax(block)
            .unwrap_or_else(|err| panic!("spec block {i} does not parse: {err}\n{block}"));
        blocks += 1;
    }
    assert_eq!(blocks, 17, "expected 17 KDL blocks in the spec");
}

#[test]
fn parses_example_schema() {
    let kdl = parse_kdl(include_str!("../../example/schema.kdl")).expect("example kdl parses");
    let json = parse_json(include_str!("../../example/schema.json")).expect("example json parses");
    assert_eq!(kdl, json);
}

#[test]
fn c_sbr_rejects_recursion() {
    let schema = parse_kdl(
        "hashbuffers-schema \"0.1\"\nstruct A { @0 b B }\nstruct B { @0 a A optional }",
    )
    .unwrap();
    let err = emit(&schema, Target::CSbr).unwrap_err();
    assert!(err.to_string().contains("recursive type"), "{err}");
}

#[test]
fn c_sbr_rejects_maps() {
    let schema = parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 m map<u8,u8> }").unwrap();
    let err = emit(&schema, Target::CSbr).unwrap_err();
    assert!(err.to_string().contains("maps"), "{err}");
}

#[test]
fn c_sbr_prefix_and_keywords() {
    let schema =
        parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 int u8; @1 s string default=\"a\\\"b\" }")
            .unwrap();
    let code = hashbuffers_build::emit_c_sbr(&schema, "x_").unwrap();
    assert!(code.contains("x_A_int_("), "{code}");
    assert!(code.contains("x_A_open("), "{code}");
    assert!(code.contains("\"a\\\"b\""), "{code}");
}

#[test]
fn c_sbr_rejects_colliding_member() {
    let schema = parse_kdl("hashbuffers-schema \"0.1\"\nstruct A { @0 open u8 }").unwrap();
    let err = emit(&schema, Target::CSbr).unwrap_err();
    assert!(err.to_string().contains("collides"), "{err}");
}

#[test]
fn rejects_signed_enum() {
    let err = parse_kdl("hashbuffers-schema \"0.1\"\nenum E i8 { @0 A }\nstruct S { @0 e E }")
        .unwrap_err();
    assert!(err.to_string().contains("must be unsigned"), "{err}");
}
