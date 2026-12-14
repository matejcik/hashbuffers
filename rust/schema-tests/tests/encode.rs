//! Exact-byte re-encoding of the shared positive vectors.
//!
//! For every in-scope positive vector whose value fits in one block, these
//! tests decode the block, compare the decoded members with the vector's
//! `message`, then encode the same message with the generated value type
//! (`FooEnc`) and require the bytes to match the vector's root block exactly.
//!
//! Three groups are excluded from the exact-byte comparison, and each exclusion
//! is pinned by [`the_excluded_vectors_are_pinned`] so it cannot grow silently:
//!
//! * **Outlinks and link trees** (`large_data_outlink`, `large_array_linktree`,
//!   `nested_struct_outlink`): the encoder never outlinks, so these blocks are
//!   not encodings of their value under this model at all. `conformance.rs`
//!   covers them instead.
//! * **Non-canonical vectors** ([`NON_CANONICAL`]): their blocks are valid wire
//!   data that the spec requires readers to accept, but writers must produce
//!   the canonical form instead (schema § *Canonical encoding*: "Omit trailing
//!   `NULL` entries", and `struct_id`/member truncation rules). Re-encoding
//!   them byte-identically is impossible by construction, so those tests
//!   compare decoded values and assert that the canonical encoding differs in
//!   the documented direction.

mod common;

use common::{find, hex_field, root_block, POSITIVE};
use hashbuffers::schema::{encode_root, Encode, Resolvable, SchemaType};
use hashbuffers_schema_tests::vectors as v;
use serde_json::Value;

/// Encodes `value` as a root block.
fn encode(value: &impl Encode) -> Vec<u8> {
    let mut out = vec![0u8; 8192];
    let len = encode_root(value, &mut out).expect("encodes");
    out[..len].to_vec()
}

/// Encodes `value` and requires the bytes to match `name`'s root block.
///
/// Also checks that the encoder's nesting depth is the height the codec derives
/// from the produced block, so an undercount cannot silently pass the
/// `encode_root` depth check.
fn reencode(name: &str, value: &impl Encode) {
    let vector = find(POSITIVE, name);
    let root = root_block(&vector);
    let bytes = encode(value);
    assert_eq!(bytes, root, "`{name}` must re-encode to identical bytes");

    let block = hashbuffers::codec::Block::parse(&bytes).expect("valid block");
    let height = block
        .array()
        .as_table()
        .expect("a struct is a TABLE")
        .height();
    assert_eq!(
        value.nesting_depth(),
        height,
        "`{name}`: `nesting_depth` must match the encoded table height"
    );
}

/// Unwraps a value that is embedded in its parent block.
fn ready<'a, T: SchemaType>(value: Resolvable<'a, T>) -> T::View<'a> {
    match value {
        Resolvable::Ready(view) => view,
        _ => panic!("the value is embedded in the block"),
    }
}

/// Unwraps an optional member that is embedded in its parent block.
fn ready_opt<'a, T: SchemaType>(value: Option<Resolvable<'a, T>>) -> Option<T::View<'a>> {
    value.map(ready)
}

/// A JSON number as `u64`.
fn num(message: &Value, key: &str) -> u64 {
    message[key].as_u64().expect("unsigned member")
}

/// A JSON number as `i64`.
fn int(message: &Value, key: &str) -> i64 {
    message[key].as_i64().expect("signed member")
}

/// A JSON string member.
fn text<'a>(message: &'a Value, key: &str) -> &'a str {
    message[key].as_str().expect("string member")
}

/// A JSON boolean member.
fn flag(message: &Value, key: &str) -> bool {
    message[key].as_bool().expect("bool member")
}

/// A hex-encoded `bytes` member.
fn bytes(message: &Value, key: &str) -> Vec<u8> {
    hex_field(message, &[key])
}

/// A JSON array member.
fn list<'a>(message: &'a Value, key: &str) -> &'a Vec<Value> {
    message[key].as_array().expect("list member")
}

/// A JSON array of numbers as `u32`s.
fn u32s(message: &Value, key: &str) -> Vec<u32> {
    list(message, key)
        .iter()
        .map(|value| value.as_u64().expect("number") as u32)
        .collect()
}

#[test]
fn compact_u8_reencodes() {
    use v::compact_u8::{CompactU8, CompactU8Enc};
    let vector = find(POSITIVE, "compact_u8");
    let message = vector.message.clone().expect("message");
    let root = root_block(&vector);
    let view = CompactU8::decode(&root).expect("decodes");
    assert_eq!(view.x(), Some(num(&message, "x") as u8));
    reencode(
        "compact_u8",
        &CompactU8Enc {
            x: Some(num(&message, "x") as u8),
        },
    );
}

#[test]
fn signed_negative_reencodes() {
    use v::signed_negative::{SignedNeg, SignedNegEnc};
    let vector = find(POSITIVE, "signed_negative");
    let message = vector.message.clone().expect("message");
    let root = root_block(&vector);
    let view = SignedNeg::decode(&root).expect("decodes");
    assert_eq!(view.a(), Some(int(&message, "a") as i8));
    assert_eq!(view.b(), Some(int(&message, "b") as i16));
    assert_eq!(view.c(), Some(int(&message, "c") as i32));
    assert_eq!(view.d(), Some(int(&message, "d")));
    reencode(
        "signed_negative",
        &SignedNegEnc {
            a: Some(int(&message, "a") as i8),
            b: Some(int(&message, "b") as i16),
            c: Some(int(&message, "c") as i32),
            d: Some(int(&message, "d")),
        },
    );
}

#[test]
fn bool_field_reencodes() {
    use v::bool_field::{BoolStruct, BoolStructEnc};
    let vector = find(POSITIVE, "bool_field");
    let message = vector.message.clone().expect("message");
    let root = root_block(&vector);
    let view = BoolStruct::decode(&root).expect("decodes");
    assert_eq!(view.flag(), Some(flag(&message, "flag")));
    assert_eq!(view.other(), Some(flag(&message, "other")));
    reencode(
        "bool_field",
        &BoolStructEnc {
            flag: Some(flag(&message, "flag")),
            other: Some(flag(&message, "other")),
        },
    );
}

#[test]
fn string_field_reencodes() {
    use v::string_field::{StringStruct, StringStructEnc};
    let vector = find(POSITIVE, "string_field");
    let message = vector.message.clone().expect("message");
    let root = root_block(&vector);
    let view = StringStruct::decode(&root).expect("decodes");
    assert_eq!(ready_opt(view.name()), Some(text(&message, "name")));
    reencode(
        "string_field",
        &StringStructEnc {
            name: Some(text(&message, "name")),
        },
    );
}

#[test]
fn bytes_field_reencodes() {
    use v::bytes_field::{BytesStruct, BytesStructEnc};
    let vector = find(POSITIVE, "bytes_field");
    let message = vector.message.clone().expect("message");
    let data = bytes(&message, "data");
    let root = root_block(&vector);
    let view = BytesStruct::decode(&root).expect("decodes");
    assert_eq!(
        ready_opt(view.data()).map(|value| value.as_bytes()),
        Some(data.as_slice())
    );
    reencode("bytes_field", &BytesStructEnc { data: Some(&data) });
}

#[test]
fn enum_vectors_reencode() {
    use v::enum_default_repr::{Color, EnumDefault, EnumDefaultEnc};
    use v::enum_u16_repr::{EnumU16, EnumU16Enc, Priority};

    let vector = find(POSITIVE, "enum_default_repr");
    let message = vector.message.clone().expect("message");
    let color = match text(&message, "color") {
        "RED" => Color::RED,
        "GREEN" => Color::GREEN,
        "BLUE" => Color::BLUE,
        other => panic!("unknown member {other}"),
    };
    let root = root_block(&vector);
    let view = EnumDefault::decode(&root).expect("decodes");
    assert_eq!(view.color(), Some(color));
    reencode("enum_default_repr", &EnumDefaultEnc { color: Some(color) });

    let vector = find(POSITIVE, "enum_u16_repr");
    let message = vector.message.clone().expect("message");
    let priority = match text(&message, "priority") {
        "LOW" => Priority::LOW,
        "MEDIUM" => Priority::MEDIUM,
        "HIGH" => Priority::HIGH,
        other => panic!("unknown member {other}"),
    };
    let root = root_block(&vector);
    let view = EnumU16::decode(&root).expect("decodes");
    assert_eq!(view.priority(), Some(priority));
    reencode(
        "enum_u16_repr",
        &EnumU16Enc {
            priority: Some(priority),
        },
    );
}

#[test]
fn nested_struct_reencodes() {
    use v::nested_struct::{InnerEnc, Nested, NestedEnc};
    let vector = find(POSITIVE, "nested_struct");
    let message = vector.message.clone().expect("message");
    let value = num(&message["inner"], "value") as u8;
    let tag = num(&message, "tag") as u16;
    let root = root_block(&vector);
    let view = Nested::decode(&root).expect("decodes");
    assert_eq!(view.tag(), Some(tag));
    let inner = ready_opt(view.inner()).expect("present");
    assert_eq!(inner.value(), Some(value));
    reencode(
        "nested_struct",
        &NestedEnc {
            inner: Some(&InnerEnc { value: Some(value) }),
            tag: Some(tag),
        },
    );
}

#[test]
fn all_null_reencodes() {
    use v::all_null::{AllNull, AllNullEnc};
    let vector = find(POSITIVE, "all_null");
    let root = root_block(&vector);
    let view = AllNull::decode(&root).expect("decodes");
    assert_eq!(view.a(), None);
    assert!(view.b().is_none());
    assert!(view.c().is_none());
    reencode(
        "all_null",
        &AllNullEnc {
            a: None,
            b: None,
            c: None,
        },
    );
}

#[test]
fn required_fields_reencodes() {
    use v::required_fields::{Required, RequiredEnc};
    let vector = find(POSITIVE, "required_fields");
    let message = vector.message.clone().expect("message");
    let name = bytes(&message, "name");
    let value = num(&message, "value") as u32;
    let root = root_block(&vector);
    let view = Required::decode(&root).expect("decodes");
    assert_eq!(ready(view.name()).as_bytes(), name.as_slice());
    assert_eq!(view.value(), value);
    reencode("required_fields", &RequiredEnc { name: &name, value });
}

#[test]
fn fixed_array_reencodes() {
    use v::fixed_array::{FixedArr, FixedArrEnc};
    let vector = find(POSITIVE, "fixed_array");
    let message = vector.message.clone().expect("message");
    let vec = u32s(&message, "vec");
    let root = root_block(&vector);
    let view = FixedArr::decode(&root).expect("decodes");
    assert_eq!(
        view.vec().expect("present").iter().collect::<Vec<u32>>(),
        vec
    );
    reencode("fixed_array", &FixedArrEnc { vec: Some(&vec) });
}

#[test]
fn var_data_array_reencodes() {
    use v::var_data_array::{VarDataArr, VarDataArrEnc};
    let vector = find(POSITIVE, "var_data_array");
    let message = vector.message.clone().expect("message");
    let ids = u32s(&message, "ids");
    let root = root_block(&vector);
    let view = VarDataArr::decode(&root).expect("decodes");
    let decoded = ready_opt(view.ids()).expect("present");
    assert_eq!(decoded.iter().collect::<Vec<u32>>(), ids);
    reencode("var_data_array", &VarDataArrEnc { ids: Some(&ids) });
}

#[test]
fn string_array_reencodes() {
    use v::string_array::{StringArr, StringArrEnc};
    let vector = find(POSITIVE, "string_array");
    let message = vector.message.clone().expect("message");
    let names: Vec<&str> = list(&message, "names")
        .iter()
        .map(|value| value.as_str().expect("string"))
        .collect();
    let root = root_block(&vector);
    let view = StringArr::decode(&root).expect("decodes");
    let decoded: Vec<&str> = ready_opt(view.names())
        .expect("present")
        .iter()
        .map(ready)
        .collect();
    assert_eq!(decoded, names);
    reencode(
        "string_array",
        &StringArrEnc {
            names: Some(&names),
        },
    );
}

#[test]
fn struct_arrays_reencode() {
    use v::struct_array::{InnerEnc as InnerEncA, StructArr, StructArrEnc};
    use v::struct_array_with_count::{InnerEnc as InnerEncB, StructArrCount, StructArrCountEnc};

    let vector = find(POSITIVE, "struct_array");
    let message = vector.message.clone().expect("message");
    let items: Vec<InnerEncA> = list(&message, "items")
        .iter()
        .map(|item| InnerEncA {
            value: Some(item["value"].as_u64().expect("value") as u8),
        })
        .collect();
    let root = root_block(&vector);
    let view = StructArr::decode(&root).expect("decodes");
    let decoded: Vec<Option<u8>> = ready_opt(view.items())
        .expect("present")
        .iter()
        .map(|item| ready(item).value())
        .collect();
    assert_eq!(
        decoded,
        items.iter().map(|item| item.value).collect::<Vec<_>>()
    );
    reencode(
        "struct_array",
        &StructArrEnc {
            items: Some(&items),
        },
    );

    let vector = find(POSITIVE, "struct_array_with_count");
    let message = vector.message.clone().expect("message");
    let items: Vec<InnerEncB> = list(&message, "items")
        .iter()
        .map(|item| InnerEncB {
            value: Some(item["value"].as_u64().expect("value") as u8),
        })
        .collect();
    let root = root_block(&vector);
    let view = StructArrCount::decode(&root).expect("decodes");
    assert_eq!(ready_opt(view.items()).expect("present").len(), items.len());
    reencode(
        "struct_array_with_count",
        &StructArrCountEnc {
            items: Some(&items),
        },
    );
}

#[test]
fn sparse_indices_reencodes() {
    use v::sparse_indices::{Sparse, SparseEnc};
    let vector = find(POSITIVE, "sparse_indices");
    let message = vector.message.clone().expect("message");
    let root = root_block(&vector);
    let view = Sparse::decode(&root).expect("decodes");
    assert_eq!(view.first(), Some(num(&message, "first") as u8));
    assert_eq!(view.third(), Some(num(&message, "third") as u16));
    assert_eq!(view.fifth(), Some(num(&message, "fifth") as u32));
    reencode(
        "sparse_indices",
        &SparseEnc {
            first: Some(num(&message, "first") as u8),
            third: Some(num(&message, "third") as u16),
            fifth: Some(num(&message, "fifth") as u32),
        },
    );
}

#[test]
fn empty_array_reencodes() {
    use v::empty_array::{EmptyArr, EmptyArrEnc};
    let vector = find(POSITIVE, "empty_array");
    let root = root_block(&vector);
    let view = EmptyArr::decode(&root).expect("decodes");
    assert_eq!(ready_opt(view.ids()).expect("present").len(), 0);
    let ids: Vec<u32> = Vec::new();
    reencode("empty_array", &EmptyArrEnc { ids: Some(&ids) });
}

#[test]
fn compact_integers_reencodes() {
    use v::compact_integers::{CompactInts, CompactIntsEnc};
    let vector = find(POSITIVE, "compact_integers");
    let message = vector.message.clone().expect("message");
    let zero = num(&message, "zero") as u32;
    let one_byte = num(&message, "one_byte") as u32;
    let two_byte = num(&message, "two_byte") as u32;
    let full = num(&message, "full") as u16;
    let root = root_block(&vector);
    let view = CompactInts::decode(&root).expect("decodes");
    assert_eq!(view.zero(), Some(zero));
    assert_eq!(view.one_byte(), Some(one_byte));
    assert_eq!(view.two_byte(), Some(two_byte));
    assert_eq!(view.full(), Some(full));
    reencode(
        "compact_integers",
        &CompactIntsEnc {
            zero: Some(zero),
            one_byte: Some(one_byte),
            two_byte: Some(two_byte),
            full: Some(full),
        },
    );
}

#[test]
fn equal_offsets_empty_span_reencodes() {
    use v::equal_offsets_empty_span::{ZeroThenValue, ZeroThenValueEnc};
    let vector = find(POSITIVE, "equal_offsets_empty_span");
    let message = vector.message.clone().expect("message");
    let first = num(&message, "first") as u8;
    let second = num(&message, "second") as u8;
    let root = root_block(&vector);
    let view = ZeroThenValue::decode(&root).expect("decodes");
    assert_eq!(view.first(), Some(first));
    assert_eq!(view.second(), Some(second));
    reencode(
        "equal_offsets_empty_span",
        &ZeroThenValueEnc {
            first: Some(first),
            second: Some(second),
        },
    );
}

#[test]
fn canonical_trailing_null_reencodes() {
    use v::canonical_trailing_null::{CanonicalTrailing, CanonicalTrailingEnc};
    let vector = find(POSITIVE, "canonical_trailing_null");
    let message = vector.message.clone().expect("message");
    let a = num(&message, "a") as u8;
    let root = root_block(&vector);
    let view = CanonicalTrailing::decode(&root).expect("decodes");
    assert_eq!(view.a(), Some(a));
    assert_eq!(view.b(), None);
    reencode(
        "canonical_trailing_null",
        &CanonicalTrailingEnc {
            a: Some(a),
            b: None,
        },
    );
}

#[test]
fn enum_array_reencodes() {
    use v::enum_array::{Color, EnumArray, EnumArrayEnc};
    let vector = find(POSITIVE, "enum_array");
    let message = vector.message.clone().expect("message");
    let colors: Vec<Color> = list(&message, "colors")
        .iter()
        .map(|value| match value.as_str().expect("member") {
            "RED" => Color::RED,
            "GREEN" => Color::GREEN,
            "BLUE" => Color::BLUE,
            other => panic!("unknown member {other}"),
        })
        .collect();
    let root = root_block(&vector);
    let view = EnumArray::decode(&root).expect("decodes");
    let decoded: Vec<u64> = ready(view.colors())
        .iter()
        .map(hashbuffers::schema::Scalar::to_u64)
        .collect();
    assert_eq!(
        decoded,
        colors
            .iter()
            .map(|color| hashbuffers::schema::Scalar::to_u64(*color))
            .collect::<Vec<u64>>()
    );
    reencode("enum_array", &EnumArrayEnc { colors: &colors });
}

#[test]
fn fixed_array_required_reencodes() {
    use v::fixed_array_required::{FixedArrayRequired, FixedArrayRequiredEnc};
    let vector = find(POSITIVE, "fixed_array_required");
    let message = vector.message.clone().expect("message");
    let vec = u32s(&message, "vec");
    let root = root_block(&vector);
    let view = FixedArrayRequired::decode(&root).expect("decodes");
    assert_eq!(view.vec().iter().collect::<Vec<u32>>(), vec);
    reencode("fixed_array_required", &FixedArrayRequiredEnc { vec: &vec });
}

#[test]
fn struct_id_root_reencodes() {
    use v::struct_id_root::{StructIdRoot, StructIdRootEnc};
    let vector = find(POSITIVE, "struct_id_root");
    let message = vector.message.clone().expect("message");
    let value = num(&message, "value") as u8;
    let root = root_block(&vector);
    let view = StructIdRoot::decode(&root).expect("decodes");
    assert_eq!(view.value(), value);
    reencode("struct_id_root", &StructIdRootEnc { value });
}

#[test]
fn nested_struct_id_reencodes() {
    use v::nested_struct_id::{NestedIdInnerEnc, NestedIdOuter, NestedIdOuterEnc};
    let vector = find(POSITIVE, "nested_struct_id");
    let message = vector.message.clone().expect("message");
    let data = bytes(&message["inner"], "data");
    let root = root_block(&vector);
    let view = NestedIdOuter::decode(&root).expect("decodes");
    let inner = ready(view.inner());
    assert_eq!(ready(inner.data()).as_bytes(), data.as_slice());
    reencode(
        "nested_struct_id",
        &NestedIdOuterEnc {
            inner: NestedIdInnerEnc { data: &data },
        },
    );
}

#[test]
fn inline_member_reencodes() {
    use v::inline_member::{Inline, InlineEnc};
    let vector = find(POSITIVE, "inline_member");
    let message = vector.message.clone().expect("message");
    let data = bytes(&message, "data");
    let root = root_block(&vector);
    let view = Inline::decode(&root).expect("decodes");
    assert_eq!(
        view.data().expect("present").as_bytes(),
        data.as_slice(),
        "an `inline` member stays embedded"
    );
    reencode("inline_member", &InlineEnc { data: Some(&data) });
}

#[test]
fn the_excluded_vectors_are_pinned() {
    // Every in-scope vector of the canonical corpus is accounted for: 25 are
    // re-encoded byte-for-byte and 3 need outlinks or link trees. Blocks a
    // conformant encoder does not produce are in `noncanonical-schema.json`
    // instead, and are covered decode-only by `conformance.rs`.
    let in_scope: Vec<String> = common::load(POSITIVE)
        .into_iter()
        .filter(|vector| !common::is_skipped(&vector.name))
        .map(|vector| vector.name)
        .collect();
    assert_eq!(in_scope.len(), 28, "in-scope positive vectors changed");

    let outlinked = [
        "large_data_outlink",
        "large_array_linktree",
        "nested_struct_outlink",
    ];
    for name in outlinked {
        assert!(
            in_scope.iter().any(|vector| vector == name),
            "`{name}` is not an in-scope positive vector"
        );
    }
    assert_eq!(
        in_scope.len() - outlinked.len(),
        25,
        "every other in-scope vector is re-encoded"
    );
}
