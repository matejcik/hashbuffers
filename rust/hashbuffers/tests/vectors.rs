//! Integration tests over the shared JSON vector corpora.
//!
//! The vectors live in `vectors_json/` at the repository root. They are the
//! same files the Python implementation and the C codec use.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use hashbuffers::codec::block::encode_block;
use hashbuffers::codec::links::Digest;
use hashbuffers::codec::table::StructId;
use hashbuffers::codec::{
    Array, ArrayToBytes, Block, EntryType, FollowError, Links, TableEncoder, DESCENT_DEPTH_MAX,
    SIZE_MAX,
};
use serde::Deserialize;
use sha2::Digest as _;

#[derive(Debug, Deserialize)]
#[allow(dead_code)]
struct Vector {
    name: String,
    description: String,
    level: String,
    root_digest: String,
    store: BTreeMap<String, String>,
    #[serde(default)]
    error: Option<String>,
    #[serde(default)]
    graph_error: Option<String>,
    #[serde(default)]
    unique_blocks: usize,
}

fn load(name: &str) -> Vec<Vector> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../vectors_json")
        .join(name);
    let json = std::fs::read_to_string(&path)
        .unwrap_or_else(|err| panic!("cannot read {}: {err}", path.display()));
    serde_json::from_str(&json).unwrap_or_else(|err| panic!("bad {name}: {err}"))
}

fn root_bytes(vector: &Vector) -> Vec<u8> {
    hex::decode(
        vector
            .store
            .get(&vector.root_digest)
            .unwrap_or_else(|| panic!("{}: no root block", vector.name)),
    )
    .unwrap()
}

struct VectorStore {
    blocks: BTreeMap<Digest, Vec<u8>>,
}

impl VectorStore {
    fn new(vector: &Vector) -> Self {
        let mut blocks = BTreeMap::new();
        for (digest_hex, block_hex) in &vector.store {
            let digest: Digest = hex::decode(digest_hex).unwrap().try_into().unwrap();
            let bytes = hex::decode(block_hex).unwrap();
            assert_eq!(
                hex::encode(sha2::Sha256::digest(&bytes)),
                *digest_hex,
                "{}: block {digest_hex} does not hash to its key",
                vector.name
            );
            blocks.insert(digest, bytes);
        }
        Self { blocks }
    }
}

impl VectorStore {
    fn fetch(&self, digest: &Digest) -> Option<&[u8]> {
        self.blocks.get(digest).map(Vec::as_slice)
    }
}

/// Fetches one link and checks the untrusted block against this array.
fn follow_link<'a>(
    links: &Links<'_>,
    index: usize,
    store: &'a VectorStore,
) -> Result<Block<'a>, FollowError> {
    let link = links.get(index).ok_or(FollowError::IndexOutOfRange)?;
    let bytes = store.fetch(&link.digest()).ok_or(FollowError::Missing)?;
    if sha2::Sha256::digest(bytes).as_slice() != link.digest().as_slice() {
        return Err(FollowError::DigestMismatch);
    }
    let block = Block::parse(bytes).map_err(FollowError::Decode)?;
    let block_type = block.entry_type();
    match links.leaf_type() {
        Some(leaf) if block_type == EntryType::LINKS || block_type == leaf => {}
        Some(_) => return Err(FollowError::Mismatch("block type is not the leaf type")),
        None if block_type == EntryType::LINKS || block_type.is_leaf() => {}
        None => return Err(FollowError::Mismatch("block type is not the leaf type")),
    }
    let previous = if index == 0 {
        0
    } else {
        links.get(index - 1).unwrap().limit()
    };
    if block.element_count() != link.limit() - previous {
        return Err(FollowError::Mismatch("element count mismatch"));
    }
    if block_type == EntryType::LINKS {
        let child = block.array().as_links().expect("links block");
        if let Some(leaf) = links.leaf_type() {
            if child.leaf_type() != Some(leaf) {
                return Err(FollowError::Mismatch("leaf type mismatch"));
            }
        }
        if child.descent_depth() >= links.descent_depth() {
            return Err(FollowError::Mismatch(
                "descent depth not strictly decreasing",
            ));
        }
    }
    Ok(block)
}

/// Depth-first search for the first traversal error. The graph vectors place
/// the defect on the first hop, but following recursively keeps the helper
/// honest.
fn first_follow_error(
    links: &Links<'_>,
    store: &VectorStore,
    remaining_depth: u8,
) -> Option<FollowError> {
    if remaining_depth == 0 {
        return None;
    }
    for index in 0..links.len() {
        match follow_link(links, index, store) {
            Err(error) => return Some(error),
            Ok(block) => {
                if let Some(child) = block.array().as_links() {
                    if let Some(error) = first_follow_error(&child, store, remaining_depth - 1) {
                        return Some(error);
                    }
                }
            }
        }
    }
    None
}

fn child_digests(block: &Block<'_>) -> Vec<Digest> {
    let mut digests = Vec::new();
    match block.array() {
        Array::Links(links) => {
            digests.extend(links.as_slice().iter().map(|link| link.digest()));
        }
        Array::Table(table) => {
            for slot in table.iter() {
                if let Some(Array::Links(links)) = slot.array() {
                    digests.extend(links.as_slice().iter().map(|link| link.digest()));
                }
            }
        }
        Array::Data(_) => {}
    }
    digests
}

/// Visits every reachable block once, memoized by digest.
fn memoized_walk(store: &VectorStore, root: Digest) -> BTreeSet<Digest> {
    let mut seen = BTreeSet::new();
    let mut queue = vec![root];
    while let Some(digest) = queue.pop() {
        if seen.contains(&digest) {
            continue;
        }
        let bytes = store
            .fetch(&digest)
            .unwrap_or_else(|| panic!("missing block {}", hex::encode(digest)));
        let block = Block::parse(bytes)
            .unwrap_or_else(|err| panic!("block {} is invalid: {err}", hex::encode(digest)));
        queue.extend(child_digests(&block));
        seen.insert(digest);
    }
    seen
}

#[test]
fn positive_codec_blocks_parse_and_roundtrip() {
    let vectors = load("positive-codec.json");
    assert_eq!(vectors.len(), 20);

    for vector in &vectors {
        assert_eq!(vector.level, "codec", "{}", vector.name);
        let store = VectorStore::new(vector);

        // Every block in the store must decode on its own.
        for (digest, bytes) in &store.blocks {
            let block = Block::parse(bytes).unwrap_or_else(|err| {
                panic!(
                    "{}: block {} rejected: {err}",
                    vector.name,
                    hex::encode(digest)
                )
            });
            let mut out = [0u8; 8192];
            let len = block.encode_into(&mut out).unwrap();
            assert_eq!(
                &out[..len],
                bytes.as_slice(),
                "{}: encoding changed a block",
                vector.name
            );
            let reparsed = Block::parse(&out[..len]).unwrap();
            assert_eq!(reparsed.header(), block.header());
        }

        let root = root_bytes(vector);
        let root = Block::parse(&root)
            .unwrap_or_else(|err| panic!("{}: root rejected: {err}", vector.name));

        // Spot-check wire semantics that a parse-only test would not catch.
        match vector.name.as_str() {
            "little_endian_link_limit" => {
                let table = root.array().as_table().unwrap();
                let links = table.slot(0).unwrap().array().unwrap().as_links().unwrap();
                assert_eq!(links.get(0).unwrap().limit(), 256);
                assert_eq!(links.leaf_type(), None);
            }
            "data_block_stride3" => {
                let data = root.array().as_data().unwrap();
                assert_eq!(data.stride(), Some(3));
                assert_eq!(data.len(), 2);
            }
            "struct_id_root_block" => {
                assert_eq!(
                    root.array().as_table().unwrap().struct_id(),
                    StructId::Specified(0x1234)
                );
            }
            "links_227" => {
                assert_eq!(root.array().as_links().unwrap().len(), 227);
            }
            "links_228_tree" => {
                let links = root.array().as_links().unwrap();
                assert_eq!(links.len(), 2);
                for link in links.as_slice() {
                    let child = Block::parse(store.fetch(&link.digest()).unwrap()).unwrap();
                    assert_eq!(child.array().as_links().unwrap().len(), 114);
                }
            }
            "data_size_max" => {
                assert_eq!(root.array().as_data().unwrap().bytes().len(), SIZE_MAX);
            }
            "table_size_max" => {
                assert_eq!(root.array().as_table().unwrap().bytes().len(), SIZE_MAX);
            }
            "all_null_table" => {
                let table = root.array().as_table().unwrap();
                assert_eq!(table.len(), 4);
                assert!(table.iter().all(|slot| slot.is_null()));
            }
            "trailing_null_table" => {
                let table = root.array().as_table().unwrap();
                assert_eq!(table.len(), 2);
                assert!(!table.slot(0).unwrap().is_null());
                assert!(table.slot(1).unwrap().is_null());
            }
            _ => {}
        }
    }
}

#[test]
fn negative_codec_in_block_errors() {
    let vectors = load("negative-codec.json");
    let mut checked = 0;

    for vector in &vectors {
        if vector.graph_error.is_some() {
            continue;
        }
        let expected = vector
            .error
            .as_deref()
            .unwrap_or_else(|| panic!("{}: no expected error", vector.name));
        let error = Block::parse(&root_bytes(vector))
            .err()
            .unwrap_or_else(|| panic!("{}: block was accepted", vector.name));
        assert_eq!(error.as_str(), expected, "{}: wrong error", vector.name);
        checked += 1;
    }
    assert!(checked > 0);
}

#[test]
fn negative_codec_graph_errors() {
    let vectors = load("negative-codec.json");
    let mut checked = 0;

    for vector in &vectors {
        let Some(expected) = vector.graph_error.as_deref() else {
            continue;
        };
        let store = VectorStore::new(vector);
        let root_bytes = root_bytes(vector);
        let root = Block::parse(&root_bytes)
            .unwrap_or_else(|err| panic!("{}: root rejected: {err}", vector.name));
        let links = root
            .array()
            .as_links()
            .unwrap_or_else(|| panic!("{}: graph root is not LINKS", vector.name));
        let error = first_follow_error(&links, &store, DESCENT_DEPTH_MAX.saturating_add(1))
            .unwrap_or_else(|| panic!("{}: traversal succeeded", vector.name));
        assert_eq!(
            error.as_str(),
            expected,
            "{}: wrong graph error",
            vector.name
        );
        checked += 1;
    }
    assert_eq!(checked, 3);
}

#[test]
fn bombs_are_valid_blocks_and_graphs_are_walkable() {
    let vectors = load("bombs.json");
    assert_eq!(vectors.len(), 6);

    for vector in &vectors {
        let store = VectorStore::new(vector);
        assert_eq!(
            store.blocks.len(),
            vector.unique_blocks,
            "{}: unique_blocks mismatch",
            vector.name
        );

        // Every block is valid even when the graph as a whole is not.
        for (digest, bytes) in &store.blocks {
            Block::parse(bytes).unwrap_or_else(|err| {
                panic!(
                    "{}: block {} rejected: {err}",
                    vector.name,
                    hex::encode(digest)
                )
            });
        }

        let root_digest: Digest = hex::decode(&vector.root_digest)
            .unwrap()
            .try_into()
            .unwrap();
        let seen = memoized_walk(&store, root_digest);
        assert_eq!(seen.len(), vector.unique_blocks, "{}", vector.name);
        assert_eq!(
            seen,
            store.blocks.keys().cloned().collect(),
            "{}: unreachable blocks",
            vector.name
        );

        // Traversal failures are only defined for LINKS roots.
        let root_bytes = store.fetch(&root_digest).unwrap();
        let root = Block::parse(root_bytes).unwrap();
        let Some(links) = root.array().as_links() else {
            continue;
        };
        let error = first_follow_error(&links, &store, DESCENT_DEPTH_MAX.saturating_add(1));
        match vector.graph_error.as_deref() {
            Some(expected) => {
                let error = error.unwrap_or_else(|| panic!("{}: traversal succeeded", vector.name));
                assert_eq!(
                    error.as_str(),
                    expected,
                    "{}: wrong graph error",
                    vector.name
                );
            }
            None => assert!(
                error.is_none(),
                "{}: traversal failed: {}",
                vector.name,
                error.unwrap()
            ),
        }
    }
}

#[test]
fn positive_codec_roots_reencode_identically() {
    let vectors = load("positive-codec.json");
    for vector in &vectors {
        let original = root_bytes(vector);
        let block = Block::parse(&original)
            .unwrap_or_else(|err| panic!("{}: root rejected: {err}", vector.name));

        let encoded = match block.array() {
            Array::Data(data) => {
                let mut out = vec![0u8; 8192];
                let len = encode_block(&data, &mut out).unwrap();
                out.truncate(len);
                out
            }
            Array::Links(links) => {
                let mut out = vec![0u8; 8192];
                let len = encode_block(&links, &mut out).unwrap();
                out.truncate(len);
                out
            }
            Array::Table(table) => {
                let children: Vec<_> = table.iter().map(|slot| slot.array()).collect();
                let items: Vec<Option<&dyn ArrayToBytes>> = children
                    .iter()
                    .map(|child| {
                        child.as_ref().map(|array| -> &dyn ArrayToBytes {
                            match array {
                                Array::Data(data) => data,
                                Array::Links(links) => links,
                                Array::Table(nested) => nested,
                            }
                        })
                    })
                    .collect();
                let encoder = TableEncoder::new(table.struct_id(), &items);
                let mut out = vec![0u8; 8192];
                let len = encode_block(&encoder, &mut out).unwrap();
                out.truncate(len);
                out
            }
        };

        assert_eq!(
            encoded, original,
            "{} did not re-encode identically",
            vector.name
        );
    }
}
