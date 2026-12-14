//! Helpers shared by the conformance test binaries.

#![allow(dead_code)]

use std::collections::BTreeMap;
use std::path::PathBuf;

use hashbuffers::schema;
use hashbuffers_schema_tests::SKIPPED;
use serde::Deserialize;

/// One vector from a corpus.
#[derive(Debug, Deserialize)]
pub struct Vector {
    pub name: String,
    pub root_digest: String,
    pub store: BTreeMap<String, String>,
    #[serde(default)]
    pub error: Option<String>,
    #[serde(default)]
    pub message: Option<serde_json::Value>,
}

/// The corpora: canonical positives, non-canonical positives, and negatives.
pub const POSITIVE: &str = "positive-schema.json";
pub const NONCANONICAL: &str = "noncanonical-schema.json";
pub const NEGATIVE: &str = "negative-schema.json";

pub fn corpus_path(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../vectors_json")
        .join(name)
}

pub fn load(name: &str) -> Vec<Vector> {
    let path = corpus_path(name);
    let source = std::fs::read_to_string(&path)
        .unwrap_or_else(|err| panic!("cannot read {}: {err}", path.display()));
    serde_json::from_str(&source)
        .unwrap_or_else(|err| panic!("cannot parse {}: {err}", path.display()))
}

pub fn decode_hex(hex: &str) -> Vec<u8> {
    hex::decode(hex).expect("vector hex")
}

pub fn is_skipped(name: &str) -> bool {
    SKIPPED.iter().any(|(skipped, _)| *skipped == name)
}

pub fn find(corpus: &str, name: &str) -> Vector {
    load(corpus)
        .into_iter()
        .find(|vector| vector.name == name)
        .unwrap_or_else(|| panic!("`{name}` is missing from {corpus}"))
}

pub fn digest_bytes(hex: &str) -> [u8; 32] {
    let bytes = decode_hex(hex);
    let mut digest = [0u8; 32];
    digest.copy_from_slice(&bytes);
    digest
}

/// The vector's block store, keyed by digest.
pub fn store_of(vector: &Vector) -> BTreeMap<[u8; 32], Vec<u8>> {
    vector
        .store
        .iter()
        .map(|(digest, block)| (digest_bytes(digest), decode_hex(block)))
        .collect()
}

pub fn root_block(vector: &Vector) -> Vec<u8> {
    let store = store_of(vector);
    store[&digest_bytes(&vector.root_digest)].clone()
}

/// A hex-encoded value at a path inside a vector message.
pub fn hex_field(message: &serde_json::Value, path: &[&str]) -> Vec<u8> {
    let mut value = message;
    for key in path {
        value = &value[*key];
    }
    decode_hex(value.as_str().expect("hex string"))
}

/// The rejected-error variant, as a stable tag for assertions.
pub fn tag(error: &schema::Error) -> &'static str {
    match error {
        schema::Error::Codec(_) => "codec",
        schema::Error::MissingRequired { .. } => "missing-required",
        schema::Error::WrongArrayType { .. } => "wrong-array-type",
        schema::Error::CountOutOfRange { .. } => "count-out-of-range",
        schema::Error::IntegerTooWide { .. } => "integer-too-wide",
        schema::Error::BadStride { .. } => "bad-stride",
        schema::Error::InvalidValue { .. } => "invalid-value",
        schema::Error::UnexpectedLink { .. } => "unexpected-link",
        schema::Error::StructIdMismatch => "struct-id-mismatch",
        schema::Error::Unsupported(_) => "unsupported",
    }
}
