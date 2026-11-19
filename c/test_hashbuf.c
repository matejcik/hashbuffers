#include "hashbuf_build.h"
#include "hashbuf_read.h"

#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ALIGNED4 __attribute__((aligned(4)))

static int tests_run = 0;
static int tests_failed = 0;

#define CHECK(cond)                                                            \
    do {                                                                       \
        tests_run++;                                                           \
        if (!(cond)) {                                                         \
            printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);            \
            tests_failed++;                                                    \
        }                                                                      \
    } while (0)

#define CHECK_EQ_INT(a, b)                                                     \
    do {                                                                       \
        long long _a = (long long)(a);                                         \
        long long _b = (long long)(b);                                         \
        tests_run++;                                                           \
        if (_a != _b) {                                                        \
            printf("FAIL %s:%d: %s == %s (%lld != %lld)\n", __FILE__,         \
                   __LINE__, #a, #b, _a, _b);                                  \
            tests_failed++;                                                    \
        }                                                                      \
    } while (0)

static jmp_buf hb_panic_env;
static int hb_panic_hits;
static hashbuf_status hb_panic_status;

void hashbuf_panic(hashbuf_status status) {
    hb_panic_status = status;
    hb_panic_hits++;
    longjmp(hb_panic_env, 1);
    abort();
}

#define EXPECT_PANIC(...)                                                      \
    do {                                                                       \
        volatile int _panicked = 0;                                            \
        hb_panic_hits = 0;                                                     \
        if (setjmp(hb_panic_env) == 0) {                                       \
            __VA_ARGS__;                                                       \
        } else {                                                               \
            _panicked = 1;                                                     \
        }                                                                      \
        CHECK(_panicked);                                                      \
        CHECK(hb_panic_hits == 1);                                             \
    } while (0)

static hashbuf_status open_decode(const void *bytes, size_t len,
                                  hashbuf_array *out) {
    const hashbuf_block *block = NULL;
    hashbuf_status status = hashbuf_block_open(bytes, len, &block);
    if (status != HASHBUF_OK) {
        return status;
    }
    return hashbuf_block_decode(block, out);
}

static void test_entry(void) {
    hashbuf_entry entry;
    hashbuf_entry decoded;
    unsigned type;
    uint16_t value;

    for (type = 0; type < 8; type++) {
        for (value = 0; value <= HASHBUF_VALUE_MASK; value += 1009) {
            entry.type = (hashbuf_type)type;
            entry.value = value;
            decoded = hashbuf_entry_decode(hashbuf_entry_encode(entry));
            CHECK_EQ_INT(decoded.type, entry.type);
            CHECK_EQ_INT(decoded.value, entry.value);
        }
    }
    CHECK_EQ_INT(hashbuf_type_align(HASHBUF_TYPE_NULL), 1);
    CHECK_EQ_INT(hashbuf_type_align(HASHBUF_TYPE_DATA1), 1);
    CHECK_EQ_INT(hashbuf_type_align(HASHBUF_TYPE_DATA2), 2);
    CHECK_EQ_INT(hashbuf_type_align(HASHBUF_TYPE_DATA4), 4);
    CHECK_EQ_INT(hashbuf_type_align(HASHBUF_TYPE_TABLE), 4);
    CHECK_EQ_INT(hashbuf_type_align(HASHBUF_TYPE_LINKS), 4);
    CHECK(!hashbuf_type_is_valid_block(HASHBUF_TYPE_NULL));
    CHECK(!hashbuf_type_is_valid_block(HASHBUF_TYPE_RESERVED_A));
    CHECK(hashbuf_type_is_valid_block(HASHBUF_TYPE_DATA1));
    CHECK(hashbuf_type_is_valid_leaf(HASHBUF_TYPE_TABLE));
    CHECK(!hashbuf_type_is_valid_leaf(HASHBUF_TYPE_LINKS));
}

static void test_compact(void) {
    uint8_t buf[8];
    size_t n;
    uint32_t u32;
    int32_t i32;
    uint64_t u64;
    int64_t i64;
    int16_t i16;

    n = hb_compact_put_u32(0, buf);
    CHECK_EQ_INT(n, 0);
    CHECK_EQ_INT(hb_compact_u32(buf, n, &u32), HASHBUF_OK);
    CHECK_EQ_INT(u32, 0);

    n = hb_compact_put_u32(1, buf);
    CHECK_EQ_INT(n, 1);
    CHECK_EQ_INT(buf[0], 1);
    CHECK_EQ_INT(hb_compact_u32(buf, n, &u32), HASHBUF_OK);
    CHECK_EQ_INT(u32, 1);

    n = hb_compact_put_u32(256, buf);
    CHECK_EQ_INT(n, 2);
    CHECK_EQ_INT(buf[0], 0x00);
    CHECK_EQ_INT(buf[1], 0x01);

    n = hb_compact_put_u64(0x100000000ull, buf);
    CHECK_EQ_INT(n, 5);
    CHECK_EQ_INT(hb_compact_u64(buf, n, &u64), HASHBUF_OK);
    CHECK_EQ_INT(u64, 0x100000000ull);
    CHECK_EQ_INT(hb_compact_u32(buf, n, &u32), HASHBUF_ERR_BAD_SIZE);

    {
        uint16_t wide = 0;
        buf[0] = 0x01;
        buf[1] = 0x00;
        CHECK_EQ_INT(hb_compact_u16(buf, 2, &wide), HASHBUF_OK);
        CHECK_EQ_INT(wide, 1);
    }

    n = hb_compact_put_i32(0, buf);
    CHECK_EQ_INT(n, 0);
    CHECK_EQ_INT(hb_compact_i32(NULL, 0, &i32), HASHBUF_OK);
    CHECK_EQ_INT(i32, 0);

    n = hb_compact_put_i32(-1, buf);
    CHECK_EQ_INT(n, 1);
    CHECK_EQ_INT(buf[0], 0xFF);
    CHECK_EQ_INT(hb_compact_i32(buf, n, &i32), HASHBUF_OK);
    CHECK_EQ_INT(i32, -1);

    n = hb_compact_put_i32(128, buf);
    CHECK_EQ_INT(n, 2);
    CHECK_EQ_INT(buf[0], 0x80);
    CHECK_EQ_INT(buf[1], 0x00);

    n = hb_compact_put_i32(-129, buf);
    CHECK_EQ_INT(n, 2);
    CHECK_EQ_INT(buf[0], 0x7F);
    CHECK_EQ_INT(buf[1], 0xFF);
    CHECK_EQ_INT(hb_compact_i32(buf, n, &i32), HASHBUF_OK);
    CHECK_EQ_INT(i32, -129);

    n = hb_compact_put_i16(-129, buf);
    CHECK_EQ_INT(n, 2);
    CHECK_EQ_INT(hb_compact_i16(buf, n, &i16), HASHBUF_OK);
    CHECK_EQ_INT(i16, -129);

    n = hb_compact_put_i64(INT64_MIN, buf);
    CHECK_EQ_INT(n, 8);
    CHECK_EQ_INT(hb_compact_i64(buf, n, &i64), HASHBUF_OK);
    CHECK_EQ_INT(i64, INT64_MIN);
}

static void test_loads(void) {
    uint8_t buf[16] __attribute__((aligned(8))) = {
        0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00};
    const hb_u16 *u16 = (const hb_u16 *)buf;
    const hb_u32 *u32 = (const hb_u32 *)buf;
    const hb_u64 *u64 = (const hb_u64 *)(buf + 4);
    uint8_t f4[4] ALIGNED4 = {0x00, 0x00, 0x80, 0x3F};
    uint8_t f8[16] __attribute__((aligned(8))) = {0};

    CHECK_EQ_INT(hb_rd_u16(u16), 0x0201);
    CHECK_EQ_INT(hb_rd_i16(u16), 0x0201);
    CHECK_EQ_INT(hb_rd_u32(u32), 0x04030201u);
    CHECK_EQ_INT(hb_rd_i32(u32), 0x04030201);
    memcpy(buf + 4, "\x01\x02\x03\x04\x05\x06\x07\x08", 8);
    CHECK_EQ_INT(hb_rd_u64(u64), 0x0807060504030201ull);

    CHECK(hb_rd_f32((const hb_f32 *)f4) == 1.0f);
    memcpy(f8 + 4, "\x00\x00\x00\x00\x00\x00\xf0\x3f", 8);
    CHECK(hb_rd_f64((const hb_f64 *)(f8 + 4)) == 1.0);
}

static void test_data_block(void) {
    uint8_t payload[12] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12};
    uint8_t raw[64] ALIGNED4;
    size_t raw_size = 0;
    hashbuf_array decoded;
    const hashbuf_block *block = NULL;
    const hb_u32 *words;

    CHECK(hashbuf_data_block_encode(4, 4, payload, 12, raw, sizeof raw,
                                    &raw_size) == HASHBUF_OK);
    CHECK_EQ_INT(raw_size, 16);
    CHECK_EQ_INT(hashbuf_block_open(raw, raw_size, &block), HASHBUF_OK);
    CHECK_EQ_INT(hashbuf_block_type(block), HASHBUF_TYPE_DATA4);
    CHECK_EQ_INT(hashbuf_block_payload_size(block), 12);
    CHECK_EQ_INT(hashbuf_data_stride(block->metadata), 4);
    CHECK_EQ_INT(hashbuf_block_decode(block, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(decoded.type, HASHBUF_TYPE_DATA4);
    CHECK_EQ_INT(decoded.data.type, HASHBUF_TYPE_DATA4);
    CHECK_EQ_INT(hashbuf_data_count(&decoded.data), 3);
    words = (const hb_u32 *)decoded.data.data;
    CHECK_EQ_INT(words[2], 0x0c0b0a09u);

    CHECK(hashbuf_data_block_encode(4, 4, payload, 12, raw, sizeof raw,
                                    &raw_size) == HASHBUF_OK);
    raw[2] = 6;
    raw[3] = 0;
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_BAD_STRIDE);

    CHECK(hashbuf_data_block_encode(4, 0, payload, 12, raw, sizeof raw,
                                    &raw_size) == HASHBUF_ERR_BAD_STRIDE);
    CHECK(hashbuf_data_block_encode(4, 3, payload, 12, raw, sizeof raw,
                                    &raw_size) == HASHBUF_ERR_BAD_STRIDE);
    CHECK(hashbuf_data_block_encode(3, 3, payload, 12, raw, sizeof raw,
                                    &raw_size) == HASHBUF_ERR_BAD_ARGUMENT);
    CHECK(hashbuf_data_block_encode(4, 4, payload, 12, raw, 15, &raw_size) ==
          HASHBUF_ERR_NO_SPACE);
    CHECK(hashbuf_block_open(raw + 1, 8, &block) == HASHBUF_ERR_BAD_ARGUMENT);
}

static void test_block_bounds(void) {
    uint8_t payload[4] = {1, 2, 3, 4};
    uint8_t raw[64] ALIGNED4;
    size_t raw_size = 0;
    const hashbuf_block *block = NULL;
    hashbuf_array decoded;

    CHECK(hashbuf_data_block_encode(4, 4, payload, 4, raw, sizeof raw,
                                    &raw_size) == HASHBUF_OK);
    CHECK_EQ_INT(raw_size, 8);

    CHECK(hashbuf_block_open(raw, 3, &block) == HASHBUF_ERR_TRUNCATED);
    CHECK(hashbuf_block_open(raw, raw_size + 1, &block) == HASHBUF_ERR_BAD_SIZE);
    CHECK(hashbuf_block_open(raw, 8193, &block) == HASHBUF_ERR_TOO_LARGE);

    {
        hashbuf_block *mut = (hashbuf_block *)raw;
        hashbuf_entry entry;
        entry.type = HASHBUF_TYPE_NULL;
        entry.value = 0;
        mut->entry = hashbuf_entry_encode(entry);
        mut->metadata = 0;
        CHECK(hashbuf_block_open(raw, 4, &block) == HASHBUF_ERR_BAD_TYPE);
    }
    {
        hashbuf_block *mut = (hashbuf_block *)raw;
        hashbuf_entry entry;
        entry.type = HASHBUF_TYPE_RESERVED_A;
        entry.value = 0;
        mut->entry = hashbuf_entry_encode(entry);
        mut->metadata = 0;
        CHECK(hashbuf_block_open(raw, 4, &block) == HASHBUF_ERR_BAD_TYPE);
    }
    {
        hashbuf_block *mut = (hashbuf_block *)raw;
        hashbuf_entry entry;
        entry.type = HASHBUF_TYPE_DATA4;
        entry.value = 4;
        mut->entry = hashbuf_entry_encode(entry);
        mut->metadata = 0x2000;
        memset(mut->data, 0, 4);
        CHECK(hashbuf_block_open(raw, 8, &block) == HASHBUF_OK);
        CHECK(hashbuf_block_decode(block, &decoded) == HASHBUF_ERR_BAD_STRIDE);
    }
}

static size_t build_chain(uint8_t *out, size_t cap, unsigned levels) {
    if (levels == 1) {
        hashbuf_table_item item;
        size_t n = 0;
        item.type = HASHBUF_TYPE_DATA1;
        item.data = (const uint8_t *)"x";
        item.size = 1;
        CHECK(hashbuf_table_array_encode(&item, 1, out, cap, &n) == HASHBUF_OK);
        return n;
    } else {
        uint8_t inner[8192] ALIGNED4;
        size_t inner_size = build_chain(inner, sizeof inner, levels - 1);
        hashbuf_table_item item;
        size_t n = 0;
        item.type = HASHBUF_TYPE_TABLE;
        item.data = inner;
        item.size = inner_size;
        CHECK(hashbuf_table_array_encode(&item, 1, out, cap, &n) == HASHBUF_OK);
        return n;
    }
}

static void test_table(void) {
    uint8_t nested[64] ALIGNED4;
    size_t nested_size;
    uint8_t raw[256] ALIGNED4;
    size_t raw_size = 0;
    uint8_t data4[4] ALIGNED4 = {0xAA, 0xBB, 0xCC, 0xDD};
    uint8_t data1[3] = {0x11, 0x22, 0x33};
    uint8_t compact[2] = {0x7F, 0xFF};
    hashbuf_table_item items[4];
    hashbuf_table_item nested_items[1];
    hashbuf_array decoded;
    hashbuf_array slot;
    hashbuf_data field;
    int32_t compact_value = 0;

    nested_items[0].type = HASHBUF_TYPE_DATA2;
    nested_items[0].data = (const uint8_t *)"\x34\x12\x78\x56";
    nested_items[0].size = 4;
    CHECK(hashbuf_table_array_encode(nested_items, 1, nested, sizeof nested,
                                     &nested_size) == HASHBUF_OK);

    items[0].type = HASHBUF_TYPE_DATA4;
    items[0].data = data4;
    items[0].size = 4;
    items[1].type = HASHBUF_TYPE_NULL;
    items[1].data = NULL;
    items[1].size = 0;
    items[2].type = HASHBUF_TYPE_DATA1;
    items[2].data = data1;
    items[2].size = 3;
    items[3].type = HASHBUF_TYPE_TABLE;
    items[3].data = nested;
    items[3].size = nested_size;

    CHECK(hashbuf_table_block_encode(items, 4, 0x1234, raw, sizeof raw,
                                     &raw_size) == HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(decoded.type, HASHBUF_TYPE_TABLE);
    CHECK_EQ_INT(decoded.table.struct_id, 0x1234);
    CHECK_EQ_INT(decoded.table.entry_count, 4);
    CHECK_EQ_INT(decoded.table.nesting_depth, HASHBUF_NESTING_DEPTH_MAX);

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 0, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_DATA4);
    CHECK_EQ_INT(slot.data.size, 4);
    CHECK_EQ_INT(slot.data.stride, 0);
    CHECK_EQ_INT(slot.data.data[0], 0xAA);
    CHECK_EQ_INT(slot.data.data[3], 0xDD);
    CHECK_EQ_INT(hashbuf_table_get_data(&decoded.table, 0, 4, &field),
                 HASHBUF_OK);
    CHECK_EQ_INT(field.stride, 4);
    CHECK_EQ_INT(hb_rd_u32((const hb_u32 *)field.data), 0xddccbbaau);

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 1, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_NULL);

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 2, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_DATA1);
    CHECK_EQ_INT(slot.data.size, 3);
    CHECK_EQ_INT(slot.data.data[2], 0x33);

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 3, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_TABLE);
    CHECK_EQ_INT(slot.table.entry_count, 1);
    CHECK_EQ_INT(slot.table.struct_id, HASHBUF_STRUCT_ID_UNSPECIFIED);
    {
        hashbuf_table nested_table = slot.table;
        hashbuf_data inner;
        CHECK_EQ_INT(hashbuf_table_get(&nested_table, 0, &slot), HASHBUF_OK);
        CHECK_EQ_INT(slot.type, HASHBUF_TYPE_DATA2);
        CHECK_EQ_INT(hashbuf_table_get_data(&nested_table, 0, 2, &inner),
                     HASHBUF_OK);
        CHECK_EQ_INT(hb_rd_u16((const hb_u16 *)inner.data), 0x1234);
    }

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 99, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_NULL);

    items[2].data = compact;
    items[2].size = 2;
    CHECK(hashbuf_table_block_encode(items, 4, 0x1234, raw, sizeof raw,
                                     &raw_size) == HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(hashbuf_table_get_data(&decoded.table, 2, 1, &field),
                 HASHBUF_OK);
    CHECK_EQ_INT(hb_compact_i32(field.data, field.size, &compact_value),
                 HASHBUF_OK);
    CHECK_EQ_INT(compact_value, -129);
}

static void test_table_empty(void) {
    uint8_t raw[16] ALIGNED4;
    size_t raw_size = 0;
    hashbuf_array decoded;

    CHECK(hashbuf_table_block_encode(NULL, 0, 0xFFFF, raw, sizeof raw,
                                     &raw_size) == HASHBUF_OK);
    CHECK_EQ_INT(raw_size, 4);
    CHECK(open_decode(raw, raw_size, &decoded) == HASHBUF_OK);
    CHECK_EQ_INT(decoded.table.entry_count, 0);
    CHECK(decoded.table.entries == NULL);
}

static void test_table_nesting_limit(void) {
    uint8_t array[8192] ALIGNED4;
    size_t array_size;
    uint8_t raw[8192] ALIGNED4;
    size_t raw_size = 0;
    hashbuf_array decoded;
    hashbuf_table_item item;

    array_size = build_chain(array, sizeof array, 16);
    item.type = HASHBUF_TYPE_TABLE;
    item.data = array;
    item.size = array_size;
    CHECK(hashbuf_table_block_encode(&item, 1, 0, raw, sizeof raw, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);

    array_size = build_chain(array, sizeof array, 17);
    item.data = array;
    item.size = array_size;
    CHECK(hashbuf_table_block_encode(&item, 1, 0, raw, sizeof raw, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_NESTING_DEPTH);
}

static void test_table_bad_offsets(void) {
    uint8_t raw[32] ALIGNED4;
    uint8_t payload[4];
    hashbuf_block *block = (hashbuf_block *)raw;
    hashbuf_entry entry;
    hashbuf_array decoded;

    entry.type = HASHBUF_TYPE_TABLE;
    entry.value = 4;
    block->entry = hashbuf_entry_encode(entry);
    block->metadata = 0;
    payload[0] = 0x04;
    payload[1] = 0x00;
    payload[2] = 0x01;
    payload[3] = 0x00;
    memcpy(block->data, payload, 4);
    CHECK_EQ_INT(open_decode(raw, 8, &decoded), HASHBUF_ERR_BAD_TABLE);

    payload[0] = 0x00;
    payload[1] = 0x00;
    payload[2] = 0x00;
    payload[3] = 0x00;
    memcpy(block->data, payload, 4);
    CHECK_EQ_INT(open_decode(raw, 8, &decoded), HASHBUF_ERR_BAD_TABLE);

    entry.value = 2;
    block->entry = hashbuf_entry_encode(entry);
    payload[0] = 0x02;
    payload[1] = 0xC0;
    memcpy(block->data, payload, 2);
    CHECK_EQ_INT(open_decode(raw, 6, &decoded), HASHBUF_ERR_BAD_TABLE);

    entry.value = 0;
    block->entry = hashbuf_entry_encode(entry);
    block->metadata = 0xff00;
    CHECK_EQ_INT(open_decode(raw, 4, &decoded), HASHBUF_ERR_BAD_TABLE);
}

static void test_links(void) {
    hashbuf_link links[3];
    uint8_t raw[256] ALIGNED4;
    size_t raw_size = 0;
    hashbuf_array decoded;
    size_t i;

    for (i = 0; i < 3; i++) {
        memset(links[i].digest, (int)(i + 1), 32);
        links[i].limit = (uint32_t)(i + 1) * 10;
    }
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA4, 0, links, 3, raw,
                                     sizeof raw, &raw_size) == HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(decoded.type, HASHBUF_TYPE_LINKS);
    CHECK_EQ_INT(decoded.links.leaf_type, HASHBUF_TYPE_DATA4);
    CHECK_EQ_INT(decoded.links.descent_depth, 0);
    CHECK_EQ_INT(decoded.links.link_count, 3);
    CHECK_EQ_INT(decoded.links.links[2].limit, 30);
    CHECK(memcmp(decoded.links.links[1].digest, links[1].digest, 32) == 0);

    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA4, 0, links, 1, raw,
                                     sizeof raw, &raw_size) ==
          HASHBUF_ERR_BAD_LINKS);
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_LINKS, 0, links, 3, raw,
                                     sizeof raw,
                                     &raw_size) == HASHBUF_ERR_BAD_LEAF_TYPE);
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA4, 5, links, 3, raw,
                                     sizeof raw, &raw_size) ==
          HASHBUF_ERR_BAD_DESCENT_DEPTH);

    links[1].limit = 10;
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA4, 0, links, 3, raw,
                                     sizeof raw, &raw_size) ==
          HASHBUF_ERR_BAD_LINKS);

    links[1].limit = 20;
    links[2].limit = 0;
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA4, 0, links, 3, raw,
                                     sizeof raw, &raw_size) ==
          HASHBUF_ERR_BAD_LINKS);

    links[2].limit = 30;
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA4, 0, links, 3, raw,
                                     sizeof raw, &raw_size) == HASHBUF_OK);
    raw[2] = 0x01;
    raw[3] = 0x00;
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_BAD_LINKS);
}

static void test_embedded_links(void) {
    hashbuf_link link;
    uint8_t link_bytes[36] ALIGNED4;
    uint8_t raw[128] ALIGNED4;
    size_t raw_size = 0;
    hashbuf_table_item item;
    hashbuf_array decoded;
    hashbuf_table parent;
    hashbuf_links view;
    hb_link *wire;

    memset(&link, 0, sizeof link);
    link.limit = 7;
    memset(link.digest, 0xab, 32);
    wire = (hb_link *)link_bytes;
    memcpy(wire->digest, link.digest, 32);
    wire->limit = link.limit;

    item.type = HASHBUF_TYPE_LINKS;
    item.data = link_bytes;
    item.size = 36;
    CHECK(hashbuf_table_block_encode(&item, 1, 1, raw, sizeof raw, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    parent = decoded.table;
    CHECK_EQ_INT(hashbuf_table_get(&parent, 0, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(decoded.type, HASHBUF_TYPE_LINKS);
    CHECK_EQ_INT(decoded.links.link_count, 1);
    CHECK_EQ_INT(decoded.links.links[0].limit, 7);
    CHECK_EQ_INT(decoded.links.leaf_type, HASHBUF_TYPE_NULL);
    CHECK_EQ_INT(decoded.links.descent_depth, HASHBUF_DESCENT_DEPTH_MAX);
    CHECK_EQ_INT(
        hashbuf_table_get_links(&parent, 0, HASHBUF_TYPE_DATA4, &view),
        HASHBUF_OK);
    CHECK_EQ_INT(view.leaf_type, HASHBUF_TYPE_DATA4);
    CHECK_EQ_INT(view.links[0].limit, 7);
}

static void test_open_trusted(void) {
    uint8_t data[4] ALIGNED4 = {0xaa, 0xbb, 0xcc, 0xdd};
    uint8_t raw[8] ALIGNED4;
    uint8_t links_bytes[36] ALIGNED4;
    hashbuf_data checked;
    hashbuf_data fast;
    hashbuf_table table;
    hashbuf_links links;
    hashbuf_array slot;
    hb_u16 *entries;

    CHECK_EQ_INT(hashbuf_data_open(data, 4, HASHBUF_TYPE_DATA4, 4, &checked),
                 HASHBUF_OK);
    hashbuf_data_open_trusted(data, 4, HASHBUF_TYPE_DATA4, 4, &fast);
    CHECK_EQ_INT(fast.type, checked.type);
    CHECK(fast.data == checked.data);
    CHECK_EQ_INT(fast.size, checked.size);
    CHECK_EQ_INT(fast.stride, checked.stride);

    CHECK_EQ_INT(hashbuf_data_open(data, 4, HASHBUF_TYPE_DATA1, 0, &checked),
                 HASHBUF_ERR_BAD_STRIDE);
    hashbuf_data_open_trusted(data, 4, HASHBUF_TYPE_DATA1, 0, &fast);
    CHECK_EQ_INT(fast.stride, 0);
    CHECK_EQ_INT(fast.size, 4);
    CHECK(fast.data == data);

    EXPECT_PANIC(
        hashbuf_data_open_trusted(data, 4, HASHBUF_TYPE_DATA1, 3, &fast));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_STRIDE);
    EXPECT_PANIC(hashbuf_data_open_trusted(NULL, 4, HASHBUF_TYPE_DATA1, 1,
                                           &fast));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_ARGUMENT);
    EXPECT_PANIC(
        hashbuf_data_open_trusted(data, 4, HASHBUF_TYPE_DATA4, 4, NULL));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_ARGUMENT);

    memset(raw, 0, sizeof raw);
    entries = (hb_u16 *)raw;
    entries[0] =
        hashbuf_entry_encode((hashbuf_entry){HASHBUF_TYPE_TABLE, 2});
    entries[2] =
        hashbuf_entry_encode((hashbuf_entry){HASHBUF_TYPE_NULL, 0x100});
    CHECK_EQ_INT(hashbuf_table_open(raw, 8, 1, 0, &table),
                 HASHBUF_ERR_BAD_TABLE);
    hashbuf_table_open_trusted(raw, 8, 1, 7, &table);
    CHECK_EQ_INT(table.entry_count, 1);
    CHECK_EQ_INT(table.struct_id, 7);
    CHECK_EQ_INT(table.nesting_depth, 1);
    EXPECT_PANIC(hashbuf_table_get(&table, 0, &slot));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_TABLE);

    entries[0] =
        hashbuf_entry_encode((hashbuf_entry){HASHBUF_TYPE_DATA1, 4});
    entries[1] =
        hashbuf_entry_encode((hashbuf_entry){HASHBUF_TYPE_DATA1, 100});
    CHECK_EQ_INT(hashbuf_table_open(raw, 4, 1, 0, &table),
                 HASHBUF_ERR_BAD_TABLE);
    hashbuf_table_open_trusted(raw, 4, 1, 0, &table);
    CHECK_EQ_INT(table.entry_count, 2);
    EXPECT_PANIC(hashbuf_table_get(&table, 0, &slot));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_TABLE);

    table.entry_count = 100;
    EXPECT_PANIC(hashbuf_table_get(&table, 0, &slot));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_TABLE);

    hashbuf_table_open_trusted(NULL, 0, 0, 1, &table);
    CHECK_EQ_INT(table.entry_count, 0);
    CHECK(table.entries == NULL);

    memset(links_bytes, 0, sizeof links_bytes);
    CHECK_EQ_INT(hashbuf_links_open(links_bytes, 36, HASHBUF_TYPE_DATA4, 0,
                                    false, &links),
                 HASHBUF_ERR_BAD_LINKS);
    hashbuf_links_open_trusted(links_bytes, 36, HASHBUF_TYPE_DATA4, 0, &links);
    CHECK_EQ_INT(links.link_count, 1);
    CHECK_EQ_INT(links.links[0].limit, 0);
    CHECK_EQ_INT(links.leaf_type, HASHBUF_TYPE_DATA4);
    EXPECT_PANIC(hashbuf_links_open_trusted(links_bytes, 8, HASHBUF_TYPE_DATA4,
                                            0, &links));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_LINKS);
}

int main(void) {
    test_entry();
    test_compact();
    test_loads();
    test_data_block();
    test_block_bounds();
    test_table();
    test_table_empty();
    test_table_nesting_limit();
    test_table_bad_offsets();
    test_links();
    test_embedded_links();
    test_open_trusted();

    printf("%d/%d checks passed\n", tests_run - tests_failed, tests_run);
    return tests_failed == 0 ? 0 : 1;
}
