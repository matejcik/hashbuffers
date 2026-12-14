//! What the Rust backend refuses to generate.
//!
//! Every feature the schema layer does not implement must be a hard error that
//! names it, never code that compiles but behaves incorrectly. The golden
//! vectors cover the same features from the emission side;
//! `codegen/tests/codegen.rs` pins the messages for the ones that have a
//! vector.

use hashbuffers_build::{emit, parse_kdl, Target};

fn schema(source: &str) -> hashbuffers_build::Schema {
    parse_kdl(&format!("hashbuffers-schema \"0.1\"\n{source}"))
        .unwrap_or_else(|err| panic!("{source} does not parse: {err}"))
}

#[test]
fn out_of_scope_features_are_rejected() {
    let cases = [
        ("struct A { @0 x f32 }", "floating-point types"),
        ("struct A { @0 x f64 }", "floating-point types"),
        ("struct A { @0 x u8<..><..> }", "multi-dimensional lists"),
        ("struct A { @0 x u32<4><4> }", "multi-dimensional lists"),
        ("struct A { @0 x map<u8,u8> }", "maps"),
        ("union U { @0 x u8 }", "tagged unions"),
        ("struct A { @0 self A optional }", "recursive structs"),
        (
            "struct A { @0 b B }\nstruct B { @0 a A optional }",
            "recursive structs",
        ),
    ];
    for (source, expected) in cases {
        let err = emit(&schema(source), Target::Rust)
            .err()
            .unwrap_or_else(|| panic!("{source} must be rejected"));
        assert!(
            err.to_string().contains(expected),
            "{source}: expected `{expected}`, got {err}"
        );
        assert!(
            err.to_string().contains("rust backend does not support"),
            "{source}: the message must name the backend: {err}"
        );
    }
}

#[test]
fn every_getter_shape_is_emitted() {
    // The work order's getter table: a member that may be outlinked returns
    // `Resolvable`, one that may not returns the value itself.
    let expected = [
        "pub fn req_u8(&self) -> u8 {",
        "pub fn req_struct(&self) -> schema::Resolvable<'a, Inner<'static>> {",
        "pub fn req_str(&self) -> schema::Resolvable<'a, schema::Utf8<0, { schema::UNBOUNDED }>> {",
        "pub fn req_structs(&self) -> schema::Resolvable<'a, schema::StructListOf<Inner<'static>, 0, { schema::UNBOUNDED }>> {",
        "pub fn req_nums(&self) -> schema::Resolvable<'a, schema::ScalarListOf<u16, 0, { schema::UNBOUNDED }>> {",
        "pub fn small_nums(&self) -> schema::ScalarList<'a, u16> {",
        "pub fn fixed_str(&self) -> &'a str {",
        "pub fn opt_u8(&self) -> Option<u8> {",
        "pub fn opt_structs(&self) -> Option<schema::Resolvable<'a, schema::StructListOf<Inner<'static>, 0, 64>>> {",
        "pub fn opt_str(&self) -> Option<schema::Resolvable<'a, schema::Utf8<0, { schema::UNBOUNDED }>>> {",
        "pub fn def_u8(&self) -> u8 {",
        "pub fn def_enum(&self) -> Color {",
        "pub fn def_bool(&self) -> bool {",
        "pub fn def_str(&self) -> schema::Resolvable<'a, schema::Utf8<0, { schema::UNBOUNDED }>> {",
        "pub fn def_status(&self) -> schema::Open<Status> {",
        "pub fn def_enum_value(&self) -> Color {",
        "pub fn empty_small(&self) -> schema::ScalarList<'a, u8> {",
        "pub fn empty_big(&self) -> schema::Resolvable<'a, schema::ScalarListOf<u32, 0, { schema::UNBOUNDED }>> {",
        "pub fn empty_names(&self) -> schema::Resolvable<'a, schema::StrListOf<0, 8, 0, { schema::UNBOUNDED }>> {",
        "pub fn empty_subs(&self) -> schema::Resolvable<'a, schema::StructListOf<Inner<'static>, 0, 4>> {",
        "pub fn inline_struct(&self) -> Inner<'a> {",
        "pub fn inline_str(&self) -> &'a str {",
        "pub fn status(&self) -> schema::Open<Status> {",
        "pub fn color(&self) -> Color {",
        "pub fn names(&self) -> schema::Resolvable<'a, schema::StrListOf<0, 8, 0, { schema::UNBOUNDED }>> {",
        "pub fn short_names(&self) -> schema::Resolvable<'a, schema::EmbeddedStrListOf<0, 4, 10, 10>> {",
    ];
    for signature in expected {
        assert!(
            hashbuffers_schema_tests::GETTER_SHAPES_SOURCE.contains(signature),
            "missing getter: {signature}"
        );
    }

    // Both enum defaults are emitted as member references, and the open enum's
    // default is a `Known` value so it type-checks.
    let source = hashbuffers_schema_tests::GETTER_SHAPES_SOURCE;
    assert!(source.contains("schema::Open::Known(Status::OK)"));
    assert!(source.contains("Color::BLUE"));
}

#[test]
fn defaults_the_backend_cannot_emit_are_rejected() {
    // A string default must satisfy the member's own range. (A numeric enum
    // default that names no member is already rejected by the shared static
    // checks, so it cannot reach the backend.)
    let cases = [
        ("struct S { @0 s utf8<3> default=\"x\" }", "outside"),
        ("struct S { @0 s utf8<1> default=\"\" }", "outside"),
        ("struct S { @0 s utf8<..2> default=\"abc\" }", "outside"),
    ];
    for (source, expected) in cases {
        let err = emit(&schema(source), Target::Rust)
            .err()
            .unwrap_or_else(|| panic!("{source} must be rejected"));
        assert!(
            err.to_string().contains(expected),
            "{source}: expected `{expected}`, got {err}"
        );
    }

    // In-range string defaults and member-naming enum defaults are fine.
    for source in [
        "struct S { @0 s utf8<3> default=\"abc\" }",
        "enum C u8 { @0 A; @1 B }\nstruct S { @0 c C default=1 }",
        "enum C u8 open { @0 A; @1 B }\nstruct S { @0 c C default=1 }",
    ] {
        emit(&schema(source), Target::Rust)
            .unwrap_or_else(|err| panic!("{source} must be supported: {err}"));
    }
}

#[test]
fn supported_shapes_are_not_rejected() {
    // A list of strings is the one two-dimensional type that is in scope, and an
    // open enum with a default must emit usable code.
    let cases = [
        "struct A { @0 x utf8<..><..4> }",
        "enum S u8 open { @0 A; @1 B }\nstruct R { @0 s S default=A }",
        "enum S u16 { @0 A; @1 B }\nstruct R { @0 s S default=B }",
        "struct A { @0 x u16<..4> default=empty }",
        "struct A { @0 x u8<10> }",
        "struct B { @0 v u8 }\nstruct A { @0 b B inline }",
    ];
    for source in cases {
        emit(&schema(source), Target::Rust)
            .unwrap_or_else(|err| panic!("{source} must be supported: {err}"));
    }
}
