//! Conformance tests over the shared JSON vector corpora.
//!
//! The corpora in `vectors_json/` are the same files the Python implementation
//! and the C codec are tested against. `build.rs` compiles every schema vector
//! the Rust backend supports into a module and generates
//! [`hashbuffers_schema_tests::open_root`], which validates a vector's root
//! value.
//!
//! Vectors the backend rejects are listed in
//! [`hashbuffers_schema_tests::SKIPPED`]; [`skip_list_is_reviewed`] pins that
//! list so a vector cannot silently drop out of scope.

mod common;

use common::{
    decode_hex, digest_bytes, find, hex_field, is_skipped, load, root_block, store_of, tag,
    NEGATIVE, NONCANONICAL, POSITIVE,
};
use hashbuffers::codec::links::digest_of;
use hashbuffers::schema::{self, Resolvable, ResolveError};
use hashbuffers_schema_tests::{open_root, SKIPPED};

#[test]
fn every_in_scope_positive_vector_opens() {
    let vectors = load(POSITIVE);
    assert_eq!(vectors.len(), 32, "positive-schema.json changed size");

    let mut checked = 0;
    for vector in &vectors {
        if is_skipped(&vector.name) {
            continue;
        }
        let block = decode_hex(
            vector
                .store
                .get(&vector.root_digest)
                .unwrap_or_else(|| panic!("{}: root block missing", vector.name)),
        );
        assert_eq!(
            digest_of(&block),
            decode_hex(&vector.root_digest).as_slice(),
            "{}: store does not match the root digest",
            vector.name
        );
        if let Err(err) = open_root(&vector.name, &block) {
            panic!("{}: open failed: {err}", vector.name);
        }
        checked += 1;
    }
    assert_eq!(
        checked,
        vectors.len() - SKIPPED.len(),
        "every in-scope positive vector must be checked"
    );
}

#[test]
fn non_canonical_vectors_decode() {
    // Valid encodings a conformant encoder would not produce: readers must
    // accept them and see the recorded message. Their bytes are not reproducible
    // by re-encoding, which is why they live in their own corpus.
    let vectors = load(NONCANONICAL);
    assert_eq!(vectors.len(), 2, "noncanonical-schema.json changed size");
    for vector in &vectors {
        assert!(
            !is_skipped(&vector.name),
            "{}: a reader-tolerance vector must be in scope",
            vector.name
        );
        let block = root_block(vector);
        assert_eq!(
            digest_of(&block),
            digest_bytes(&vector.root_digest).as_slice(),
            "{}: store does not match the root digest",
            vector.name
        );
        if let Err(err) = open_root(&vector.name, &block) {
            panic!("{}: open failed: {err}", vector.name);
        }
    }
    // The crate's build script lists the same vectors.
    let mut listed: Vec<&str> = hashbuffers_schema_tests::vectors::NONCANONICAL.to_vec();
    listed.sort_unstable();
    let mut expected: Vec<&str> = vectors.iter().map(|vector| vector.name.as_str()).collect();
    expected.sort_unstable();
    assert_eq!(listed, expected);
}

#[test]
fn every_in_scope_negative_vector_is_rejected() {
    let vectors = load(NEGATIVE);
    assert_eq!(vectors.len(), 9, "negative-schema.json changed size");

    for vector in &vectors {
        if is_skipped(&vector.name) || resolution_negative(&vector.name) {
            continue;
        }
        let block = decode_hex(
            vector
                .store
                .get(&vector.root_digest)
                .unwrap_or_else(|| panic!("{}: root block missing", vector.name)),
        );
        let error = match open_root(&vector.name, &block) {
            Ok(()) => panic!("{}: expected a schema error, got Ok", vector.name),
            Err(error) => error,
        };
        let expected = expected_error_tag(&vector.name);
        assert_eq!(
            tag(&error),
            expected,
            "{}: expected `{expected}` ({:?}), got {error}",
            vector.name,
            vector.error.as_deref().unwrap_or(""),
        );
    }
}

/// Negative vectors that `open` must accept and only a resolved link rejects.
///
/// The spec says following links is not part of validation, so a block whose
/// *linked* value breaks the schema is valid until the caller resolves it.
fn resolution_negative(name: &str) -> bool {
    matches!(name, "wrong_data_stride" | "outlink_count_mismatch")
}

/// The error variant each negative vector must produce.
///
/// The corpora's own `error` strings are the Python implementation's messages,
/// so the Rust equivalent is asserted as a variant tag instead.
fn expected_error_tag(name: &str) -> &'static str {
    match name {
        "required_field_null" | "required_field_missing" => "missing-required",
        "overlong_compact_u8" => "integer-too-wide",
        "embedded_data_not_multiple_of_stride" | "wrong_data_stride" => "bad-stride",
        "outlink_non_outlinkable" => "unexpected-link",
        "struct_id_mismatch" => "struct-id-mismatch",
        "outlink_count_mismatch" => "count-out-of-range",
        "table_array_null_element" => "invalid-value",
        other => panic!("negative vector `{other}` has no expected error"),
    }
}

#[test]
fn a_many_link_member_is_a_tree() {
    use hashbuffers_schema_tests::vectors::large_array_linktree::LargeArray;
    use hashbuffers_schema_tests::vectors::large_data_outlink::LargeData;

    // A `LINKS` array with more than one link is valid wire data, but the
    // runtime refuses to resolve it: link trees are out of scope.
    let vector = find(POSITIVE, "large_data_outlink");
    let root = root_block(&vector);
    let view = LargeData::decode(&root).expect("root opens");
    let tree = match view.data().expect("data is present") {
        Resolvable::Tree(links) => links,
        _ => panic!("a two-link array must decode as a tree"),
    };
    assert_eq!(tree.len(), 2);
    assert_eq!(tree.element_count(), 8192);
    let first = tree.get(0).expect("link");
    let second = tree.get(1).expect("link");
    assert_eq!(
        first.digest(),
        second.digest(),
        "equal chunks share a block"
    );
    assert_eq!((first.limit(), second.limit()), (4096, 8192));

    // The same shape reaches the runtime through a plain scalar list.
    let vector = find(POSITIVE, "large_array_linktree");
    let root = root_block(&vector);
    let view = LargeArray::decode(&root).expect("root opens");
    match view.values().expect("values are present") {
        Resolvable::Tree(links) => assert!(links.len() > 1),
        _ => panic!("expected a link tree"),
    }
}

#[test]
fn nested_struct_outlink_resolves_the_linked_member() {
    use hashbuffers_schema_tests::vectors::nested_struct_outlink::OutlinkNested;

    let vector = find(POSITIVE, "nested_struct_outlink");
    let message = vector.message.clone().expect("message");
    let store = store_of(&vector);
    let root = root_block(&vector);

    let view = OutlinkNested::decode(&root).expect("root opens");
    // `a` fit in the parent block, `b` was outlinked; both hold the same bytes.
    match view.a().expect("a is present") {
        Resolvable::Ready(inner) => match inner.data().expect("inner data") {
            Resolvable::Ready(data) => assert_eq!(
                data.as_bytes(),
                hex_field(&message, &["a", "data"]).as_slice()
            ),
            _ => panic!("the embedded value's bytes are embedded too"),
        },
        _ => panic!("`a` is embedded in the parent block"),
    }

    let link = match view.b().expect("b is present") {
        Resolvable::Link(link) => link,
        _ => panic!("`b` is outlinked"),
    };
    assert_eq!(link.limit(), 1);
    let inner = link.resolve(&store[&link.digest()]).expect("resolves");
    match inner.data().expect("inner data") {
        Resolvable::Ready(data) => assert_eq!(
            data.as_bytes(),
            hex_field(&message, &["b", "data"]).as_slice()
        ),
        _ => panic!("the linked value's bytes are embedded"),
    }
}

#[test]
fn a_tampered_store_byte_breaks_resolution() {
    use hashbuffers_schema_tests::vectors::nested_struct_outlink::OutlinkNested;

    let vector = find(POSITIVE, "nested_struct_outlink");
    let store = store_of(&vector);
    let root = root_block(&vector);
    let view = OutlinkNested::decode(&root).expect("root opens");
    let link = match view.b().expect("b is present") {
        Resolvable::Link(link) => link,
        _ => panic!("`b` is outlinked"),
    };

    let mut tampered = store[&link.digest()].clone();
    let last = tampered.len() - 1;
    tampered[last] ^= 0x01;
    assert_eq!(
        link.resolve(&tampered).map(|_| ()).err(),
        Some(ResolveError::DigestMismatch)
    );
}

#[test]
fn an_outlink_survives_reusing_the_parent_buffer() {
    use hashbuffers_schema_tests::vectors::nested_struct_outlink::OutlinkNested;

    let vector = find(POSITIVE, "nested_struct_outlink");
    let message = vector.message.clone().expect("message");
    let store = store_of(&vector);
    let mut buffer = root_block(&vector);

    // The link is copied out of the parent, so the parent's buffer can be
    // reused for the fetched child.
    let link = {
        let view = OutlinkNested::decode(&buffer).expect("root opens");
        match view.b().expect("b is present") {
            Resolvable::Link(link) => link,
            _ => panic!("`b` is outlinked"),
        }
    };
    let child = store[&link.digest()].clone();
    buffer.clear();
    buffer.extend_from_slice(&child);

    let view = link
        .resolve(&buffer)
        .expect("resolves in the reused buffer");
    match view.data().expect("inner data") {
        Resolvable::Ready(data) => assert_eq!(
            data.as_bytes(),
            hex_field(&message, &["b", "data"]).as_slice()
        ),
        _ => panic!("the linked value's bytes are embedded"),
    }
}

#[test]
fn resolution_stage_negatives_are_rejected_on_resolve() {
    // A linked `DATA` block whose stride is 8, where `u32` needs 4.
    let vector = find(NEGATIVE, "wrong_data_stride");
    let store = store_of(&vector);
    let root = root_block(&vector);
    let view = hashbuffers_schema_tests::vectors::wrong_data_stride::Root::decode(&root).unwrap();
    let link = match view.ids() {
        Resolvable::Link(link) => link,
        _ => panic!("expected a single-link outlink"),
    };
    assert_eq!(
        link.resolve(&store[&link.digest()]).err(),
        Some(ResolveError::Schema(schema::Error::BadStride { index: 0 }))
    );

    // A linked `DATA` block with two elements, where the link says one.
    let vector = find(NEGATIVE, "outlink_count_mismatch");
    let store = store_of(&vector);
    let root = root_block(&vector);
    let view =
        hashbuffers_schema_tests::vectors::outlink_count_mismatch::Root::decode(&root).unwrap();
    let link = match view.data() {
        Resolvable::Link(link) => link,
        _ => panic!("expected a single-link outlink"),
    };
    assert_eq!(
        link.resolve(&store[&link.digest()]).err(),
        Some(ResolveError::Mismatch(schema::COUNT_MISMATCH))
    );
}

#[test]
fn skip_list_is_reviewed() {
    // Every skip must name a feature from the work order's out-of-scope list.
    let expected: &[(&str, &str)] = &[
        ("all_primitives", "floating-point types"),
        ("bytes_array", "multi-dimensional lists"),
        ("mixed_bytestring_array", "multi-dimensional lists"),
        ("nested_array", "multi-dimensional lists"),
    ];
    assert_eq!(
        SKIPPED.len(),
        expected.len(),
        "skip list changed: {SKIPPED:?}"
    );
    for (name, feature) in expected {
        let (skipped, reason) = SKIPPED
            .iter()
            .find(|(skipped, _)| skipped == name)
            .unwrap_or_else(|| panic!("`{name}` is no longer skipped"));
        assert!(
            reason.contains(feature),
            "`{skipped}` is skipped for the wrong reason: {reason}"
        );
    }
}
