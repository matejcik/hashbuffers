#![no_main]

use hashbuffers::codec::block::encode_block;
use hashbuffers::codec::{Array, ArrayToBytes, Block, EncodeError, TableEncoder, BLOCK_MAX};
use libfuzzer_sys::fuzz_target;

/// Rebuilds a parsed block through [`ArrayToBytes`].
///
/// Tables are rebuilt with [`TableEncoder`] so entry packing is exercised, not
/// only the byte-copy path of a parsed [`hashbuffers::codec::Table`].
fn encode_again(block: &Block<'_>, out: &mut [u8]) -> Result<usize, EncodeError> {
    match block.array() {
        Array::Data(data) => encode_block(&data, out),
        Array::Links(links) => encode_block(&links, out),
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
            encode_block(&encoder, out)
        }
    }
}

fuzz_target!(|data: &[u8]| {
    let Ok(block) = Block::parse(data) else {
        return;
    };

    // A parsed block is a view of the input, so re-encoding must reproduce it
    // exactly, both as a byte copy and through the array encoders.
    let mut out = [0u8; BLOCK_MAX];
    let len = block.encode_into(&mut out).expect("parsed block fits");
    assert_eq!(&out[..len], data);
    let reparsed = Block::parse(&out[..len]).expect("re-encoded block parses");
    assert_eq!(reparsed.header(), block.header());

    let mut encoded = [0u8; BLOCK_MAX];
    let encoded_len = encode_again(&block, &mut encoded).expect("parsed block re-encodes");
    assert_eq!(&encoded[..encoded_len], data);

    // Exercise every accessor reachable without a schema.
    match block.array() {
        Array::Data(data) => {
            for index in 0..data.len() {
                assert!(!data.get(index).expect("in range").is_empty());
            }
        }
        Array::Table(table) => {
            for slot in table.iter() {
                let _ = slot.array();
            }
        }
        Array::Links(links) => {
            for link in links.as_slice() {
                let _ = link.digest();
                let _ = link.limit();
            }
        }
    }
});
