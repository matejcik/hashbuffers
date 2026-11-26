#![no_main]

use std::collections::BTreeMap;

use hashbuffers::codec::{
    block_digest, Array, Block, BlockStore, Digest, EntryType, Links, BLOCK_MAX, HEADER_SIZE,
};
use libfuzzer_sys::fuzz_target;

/// Maximum number of `follow` calls during one fuzz iteration. Legal link
/// trees can have 227^5 leaves; the cap keeps a single input cheap.
const FOLLOW_BUDGET: usize = 10_000;

struct Store {
    blocks: BTreeMap<Digest, Vec<u8>>,
}

impl BlockStore for Store {
    fn fetch(&self, digest: &Digest) -> Option<&[u8]> {
        self.blocks.get(digest).map(Vec::as_slice)
    }
}

/// Parses the language-neutral graph corpus:
///
/// ```text
/// repeat {
///     u16_le length
///     length bytes of block
/// }
/// ```
///
/// The first block is the root. Digests are not stored; the reader computes
/// them, exactly as an untrusted block store would.
fn parse_graph(data: &[u8]) -> Option<(Digest, Vec<u8>, Store)> {
    let mut blocks = BTreeMap::new();
    let mut root = None;
    let mut rest = data;

    while !rest.is_empty() {
        if rest.len() < 2 {
            return None;
        }
        let len = usize::from(u16::from_le_bytes([rest[0], rest[1]]));
        rest = &rest[2..];
        if !(HEADER_SIZE..=BLOCK_MAX).contains(&len) || rest.len() < len {
            return None;
        }
        let bytes = &rest[..len];
        rest = &rest[len..];
        root.get_or_insert_with(|| bytes.to_vec());
        // Only valid blocks participate, but every well-formed block is still
        // indexed by its actual digest.
        if Block::parse(bytes).is_ok() {
            blocks.insert(block_digest(bytes), bytes.to_vec());
        }
    }

    let root_bytes = root?;
    let root_digest = block_digest(&root_bytes);
    Some((root_digest, root_bytes, Store { blocks }))
}

fn walk<'s>(links: &Links<'_>, store: &'s Store, budget: &mut usize) {
    for index in 0..links.len() {
        if *budget == 0 {
            return;
        }
        *budget -= 1;
        let Ok(block) = links.follow(index, store) else {
            continue;
        };
        if let Array::Links(child) = block.array() {
            // `follow` already enforced a strictly decreasing descent budget.
            walk(&child, store, budget);
        }
    }
}

fuzz_target!(|data: &[u8]| {
    let Some((_root_digest, root_bytes, store)) = parse_graph(data) else {
        return;
    };
    let Ok(root) = Block::parse(&root_bytes) else {
        return;
    };

    let mut budget = FOLLOW_BUDGET;
    match root.array() {
        Array::Links(links) => walk(&links, &store, &mut budget),
        Array::Table(table) => {
            // Embedded LINKS arrays have no leaf type on the wire. Pick both
            // legal choices; the fetched data is untrusted either way.
            for slot in table.iter() {
                let Ok(Some(Array::Links(links))) = slot.array() else {
                    continue;
                };
                for leaf_type in [EntryType::TABLE, EntryType::DATA] {
                    let leaf_links = links.with_leaf_type(leaf_type).unwrap();
                    walk(&leaf_links, &store, &mut budget);
                }
            }
        }
        Array::Data(_) => {}
    }
});
