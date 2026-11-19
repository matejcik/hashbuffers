#include "hashbuf_build.h"
#include "hashbuf_read.h"

#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int tests_run = 0;
static int tests_failed = 0;

/* Every test runs once per base offset 0..3, so no test relies on the
 * buffer's address. BUF declares a buffer of n bytes starting at g_off. */
static size_t g_off = 0;
#define BUF(name, n)                                                           \
    uint8_t name##_store[(n) + 3];                                             \
    uint8_t *const name = name##_store + g_off

#define CHECK(cond)                                                            \
    do {                                                                       \
        tests_run++;                                                           \
        if (!(cond)) {                                                         \
            printf("FAIL %s:%d (off %zu): %s\n", __FILE__, __LINE__, g_off,    \
                   #cond);                                                     \
            tests_failed++;                                                    \
        }                                                                      \
    } while (0)

#define CHECK_EQ_INT(a, b)                                                     \
    do {                                                                       \
        long long _a = (long long)(a);                                         \
        long long _b = (long long)(b);                                         \
        tests_run++;                                                           \
        if (_a != _b) {                                                        \
            printf("FAIL %s:%d (off %zu): %s == %s (%lld != %lld)\n",          \
                   __FILE__, __LINE__, g_off, #a, #b, _a, _b);                 \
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
    hashbuf_block block;
    hashbuf_status status = hashbuf_block_open(bytes, len, &block);
    if (status != HASHBUF_OK) {
        return status;
    }
    return hashbuf_block_decode(&block, out);
}

static void put_header(uint8_t *raw, hashbuf_type type, uint16_t size,
                       uint16_t metadata) {
    hb_wr_u16(raw, hashbuf_entry_encode((hashbuf_entry){type, size}));
    hb_wr_u16(raw + 2, metadata);
}

static void put_entry(uint8_t *table, size_t index, hashbuf_type type,
                      uint16_t value) {
    hb_wr_u16(table + 2 * index, hashbuf_entry_encode((hashbuf_entry){type, value}));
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
    CHECK(!hashbuf_type_is_valid_block(HASHBUF_TYPE_NULL));
    CHECK(!hashbuf_type_is_valid_block(HASHBUF_TYPE_RESERVED_3));
    CHECK(!hashbuf_type_is_valid_block(HASHBUF_TYPE_RESERVED_5));
    CHECK(!hashbuf_type_is_valid_block(HASHBUF_TYPE_RESERVED_6));
    CHECK(!hashbuf_type_is_valid_block(HASHBUF_TYPE_RESERVED_7));
    CHECK(hashbuf_type_is_valid_block(HASHBUF_TYPE_DATA));
    CHECK(hashbuf_type_is_valid_block(HASHBUF_TYPE_TABLE));
    CHECK(hashbuf_type_is_valid_block(HASHBUF_TYPE_LINKS));
    CHECK(hashbuf_type_is_valid_entry(HASHBUF_TYPE_NULL));
    CHECK(!hashbuf_type_is_valid_entry(HASHBUF_TYPE_RESERVED_6));
    CHECK(hashbuf_type_is_valid_leaf(HASHBUF_TYPE_TABLE));
    CHECK(hashbuf_type_is_valid_leaf(HASHBUF_TYPE_DATA));
    CHECK(!hashbuf_type_is_valid_leaf(HASHBUF_TYPE_LINKS));
    CHECK(!hashbuf_type_is_valid_leaf(HASHBUF_TYPE_RESERVED_5));
}

static void test_compact(void) {
    BUF(buf, 8);
    size_t n;
    uint32_t u32;
    int32_t i32;
    uint64_t u64;
    int64_t i64;
    int16_t i16;
    int8_t i8;
    uint8_t u8;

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

    n = hb_compact_put_u64(UINT64_MAX, buf);
    CHECK_EQ_INT(n, 8);
    CHECK_EQ_INT(hb_compact_u64(buf, n, &u64), HASHBUF_OK);
    CHECK(u64 == UINT64_MAX);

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
    CHECK_EQ_INT(hb_compact_i32(NULL, 1, &i32), HASHBUF_ERR_BAD_ARGUMENT);
    CHECK_EQ_INT(hb_compact_i32(buf, 1, NULL), HASHBUF_ERR_BAD_ARGUMENT);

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

    n = hb_compact_put_i8(-128, buf);
    CHECK_EQ_INT(n, 1);
    CHECK_EQ_INT(hb_compact_i8(buf, n, &i8), HASHBUF_OK);
    CHECK_EQ_INT(i8, -128);
    CHECK_EQ_INT(hb_compact_u8(buf, n, &u8), HASHBUF_OK);
    CHECK_EQ_INT(u8, 0x80);
    CHECK_EQ_INT(hb_compact_i8(buf, 2, &i8), HASHBUF_ERR_BAD_SIZE);

    n = hb_compact_put_i64(INT64_MIN, buf);
    CHECK_EQ_INT(n, 8);
    CHECK_EQ_INT(hb_compact_i64(buf, n, &i64), HASHBUF_OK);
    CHECK_EQ_INT(i64, INT64_MIN);

    n = hb_compact_put_i64(-1, buf);
    CHECK_EQ_INT(n, 1);
    CHECK_EQ_INT(hb_compact_i64(buf, n, &i64), HASHBUF_OK);
    CHECK_EQ_INT(i64, -1);
}

static void test_loads(void) {
    BUF(buf, 16);
    size_t at;

    /* Every primitive at every offset within a word. */
    for (at = 0; at < 4; at++) {
        uint8_t *p = buf + at;
        memcpy(p, "\x01\x02\x03\x04\x05\x06\x07\x08", 8);
        CHECK_EQ_INT(hb_rd_u16(p), 0x0201);
        CHECK_EQ_INT(hb_rd_i16(p), 0x0201);
        CHECK_EQ_INT(hb_rd_u32(p), 0x04030201u);
        CHECK_EQ_INT(hb_rd_i32(p), 0x04030201);
        CHECK(hb_rd_u64(p) == 0x0807060504030201ull);
        CHECK_EQ_INT(hb_rd_i64(p), 0x0807060504030201ll);

        memcpy(p, "\xff\xff\xff\xff\xff\xff\xff\xff", 8);
        CHECK_EQ_INT(hb_rd_i16(p), -1);
        CHECK_EQ_INT(hb_rd_i32(p), -1);
        CHECK_EQ_INT(hb_rd_i64(p), -1);

        memcpy(p, "\x00\x00\x80\x3F", 4);
        CHECK(hb_rd_f32(p) == 1.0f);
        memcpy(p, "\x00\x00\x00\x00\x00\x00\xf0\x3f", 8);
        CHECK(hb_rd_f64(p) == 1.0);

        hb_wr_u16(p, 0xBEEF);
        CHECK_EQ_INT(p[0], 0xEF);
        CHECK_EQ_INT(p[1], 0xBE);
        hb_wr_u32(p, 0xDEADBEEFu);
        CHECK(memcmp(p, "\xef\xbe\xad\xde", 4) == 0);
        hb_wr_u64(p, 0x0102030405060708ull);
        CHECK(memcmp(p, "\x08\x07\x06\x05\x04\x03\x02\x01", 8) == 0);
        CHECK(hb_rd_u64(p) == 0x0102030405060708ull);
    }
}

static void test_data_block(void) {
    uint8_t payload[12] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12};
    BUF(raw, 64);
    BUF(moved, 64);
    size_t raw_size = 0;
    hashbuf_array decoded;
    hashbuf_block block;

    CHECK(hashbuf_data_block_encode(4, payload, 12, raw, 64, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(raw_size, 16);
    CHECK(memcmp(raw, "\x0c\x80\x04\x00", 4) == 0);
    CHECK_EQ_INT(hashbuf_block_open(raw, raw_size, &block), HASHBUF_OK);
    CHECK_EQ_INT(hashbuf_block_type(&block), HASHBUF_TYPE_DATA);
    CHECK_EQ_INT(hashbuf_block_payload_size(&block), 12);
    CHECK_EQ_INT(hashbuf_data_stride(block.metadata), 4);
    CHECK(hashbuf_block_payload(&block) == raw + 4);
    CHECK_EQ_INT(hashbuf_block_decode(&block, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(decoded.type, HASHBUF_TYPE_DATA);
    CHECK_EQ_INT(decoded.data.type, HASHBUF_TYPE_DATA);
    CHECK_EQ_INT(hashbuf_data_count(&decoded.data), 3);
    CHECK_EQ_INT(hb_rd_u32(decoded.data.data + 8), 0x0c0b0a09u);

    /* Stride is any divisor now: 6-byte and 3-byte elements are legal. */
    raw[2] = 6;
    raw[3] = 0;
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(hashbuf_data_count(&decoded.data), 2);
    raw[2] = 5;
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_BAD_STRIDE);
    raw[2] = 0;
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_BAD_STRIDE);

    CHECK(hashbuf_data_block_encode(3, payload, 12, raw, 64, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(hashbuf_data_count(&decoded.data), 4);

    CHECK(hashbuf_data_block_encode(0, payload, 12, raw, 64, &raw_size) ==
          HASHBUF_ERR_BAD_STRIDE);
    CHECK(hashbuf_data_block_encode(5, payload, 12, raw, 64, &raw_size) ==
          HASHBUF_ERR_BAD_STRIDE);
    CHECK(hashbuf_data_block_encode(HASHBUF_SIZE_MAX + 1, payload, 12, raw, 64,
                                    &raw_size) == HASHBUF_ERR_BAD_STRIDE);
    CHECK(hashbuf_data_block_encode(4, NULL, 12, raw, 64, &raw_size) ==
          HASHBUF_ERR_BAD_ARGUMENT);
    CHECK(hashbuf_data_block_encode(4, payload, 12, raw, 15, &raw_size) ==
          HASHBUF_ERR_NO_SPACE);

    /* The same block one byte further along decodes the same. */
    CHECK(hashbuf_data_block_encode(4, payload, 12, raw, 64, &raw_size) ==
          HASHBUF_OK);
    memcpy(moved + 1, raw, raw_size);
    CHECK_EQ_INT(open_decode(moved + 1, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(hb_rd_u32(decoded.data.data + 4), 0x08070605u);
}

static void test_block_bounds(void) {
    uint8_t payload[4] = {1, 2, 3, 4};
    BUF(raw, 64);
    size_t raw_size = 0;
    hashbuf_block block;
    hashbuf_array decoded;
    unsigned t;

    CHECK(hashbuf_data_block_encode(4, payload, 4, raw, 64, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(raw_size, 8);

    CHECK(hashbuf_block_open(raw, 3, &block) == HASHBUF_ERR_TRUNCATED);
    CHECK(hashbuf_block_open(raw, raw_size + 1, &block) == HASHBUF_ERR_BAD_SIZE);
    CHECK(hashbuf_block_open(raw, 8193, &block) == HASHBUF_ERR_TOO_LARGE);
    CHECK(hashbuf_block_open(NULL, 8, &block) == HASHBUF_ERR_BAD_ARGUMENT);
    CHECK(hashbuf_block_open(raw, 8, NULL) == HASHBUF_ERR_BAD_ARGUMENT);

    put_header(raw, HASHBUF_TYPE_NULL, 0, 0);
    CHECK(hashbuf_block_open(raw, 4, &block) == HASHBUF_ERR_BAD_TYPE);
    /* 5 and 6 were DATA2 and DATA4 in the aligned format. */
    for (t = HASHBUF_TYPE_RESERVED_5; t <= HASHBUF_TYPE_RESERVED_7; t++) {
        put_header(raw, (hashbuf_type)t, 0, 0);
        CHECK(hashbuf_block_open(raw, 4, &block) == HASHBUF_ERR_BAD_TYPE);
    }
    put_header(raw, HASHBUF_TYPE_RESERVED_3, 0, 0);
    CHECK(hashbuf_block_open(raw, 4, &block) == HASHBUF_ERR_BAD_TYPE);

    put_header(raw, HASHBUF_TYPE_DATA, 4, 0x2000);
    memset(raw + 4, 0, 4);
    CHECK(hashbuf_block_open(raw, 8, &block) == HASHBUF_OK);
    CHECK(hashbuf_block_decode(&block, &decoded) == HASHBUF_ERR_BAD_STRIDE);

    put_header(raw, HASHBUF_TYPE_DATA, HASHBUF_SIZE_MAX + 1, 1);
    CHECK(hashbuf_block_open(raw, HASHBUF_BLOCK_MAX, &block) ==
          HASHBUF_ERR_BAD_SIZE);

    /* Decoding a block as the wrong type. */
    put_header(raw, HASHBUF_TYPE_DATA, 4, 1);
    CHECK(hashbuf_block_open(raw, 8, &block) == HASHBUF_OK);
    {
        hashbuf_table table;
        hashbuf_links links;
        hashbuf_data data;
        CHECK(hashbuf_block_decode_table(&block, &table) == HASHBUF_ERR_BAD_TYPE);
        CHECK(hashbuf_block_decode_links(&block, &links) == HASHBUF_ERR_BAD_TYPE);
        CHECK(hashbuf_block_decode_data(&block, &data) == HASHBUF_OK);
        CHECK(hashbuf_block_decode_data(NULL, &data) == HASHBUF_ERR_BAD_ARGUMENT);
    }
}

static size_t build_chain(uint8_t *out, size_t cap, unsigned levels) {
    if (levels == 1) {
        hashbuf_table_item item;
        size_t n = 0;
        item.type = HASHBUF_TYPE_DATA;
        item.data = (const uint8_t *)"x";
        item.size = 1;
        CHECK(hashbuf_table_array_encode(&item, 1, out, cap, &n) == HASHBUF_OK);
        return n;
    } else {
        uint8_t inner[8192];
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
    uint8_t nested[64];
    size_t nested_size;
    BUF(raw, 256);
    size_t raw_size = 0;
    uint8_t data4[4] = {0xAA, 0xBB, 0xCC, 0xDD};
    uint8_t data1[3] = {0x11, 0x22, 0x33};
    uint8_t compact[2] = {0x7F, 0xFF};
    hashbuf_table_item items[4];
    hashbuf_table_item nested_items[1];
    hashbuf_array decoded;
    hashbuf_array slot;
    hashbuf_data field;
    int32_t compact_value = 0;

    nested_items[0].type = HASHBUF_TYPE_DATA;
    nested_items[0].data = (const uint8_t *)"\x34\x12\x78\x56";
    nested_items[0].size = 4;
    CHECK(hashbuf_table_array_encode(nested_items, 1, nested, sizeof nested,
                                     &nested_size) == HASHBUF_OK);
    CHECK_EQ_INT(nested_size, 6);

    items[0].type = HASHBUF_TYPE_DATA;
    items[0].data = data4;
    items[0].size = 4;
    items[1].type = HASHBUF_TYPE_NULL;
    items[1].data = NULL;
    items[1].size = 0;
    items[2].type = HASHBUF_TYPE_DATA;
    items[2].data = data1;
    items[2].size = 3;
    items[3].type = HASHBUF_TYPE_TABLE;
    items[3].data = nested;
    items[3].size = nested_size;

    CHECK(hashbuf_table_block_encode(items, 4, 0x1234, raw, 256, &raw_size) ==
          HASHBUF_OK);
    /* No padding: the nested table starts at odd offset 15. The aligned
     * format would pad it to 16. */
    CHECK_EQ_INT(raw_size, 25);
    CHECK(memcmp(raw,
                 "\x15\x20\x34\x12"                 /* TABLE, 21 bytes */
                 "\x08\x80\x0c\x00\x0c\x80\x0f\x20" /* entries */
                 "\xaa\xbb\xcc\xdd"                 /* [8,12)  */
                 "\x11\x22\x33"                     /* [12,15) */
                 "\x02\x80\x34\x12\x78\x56",        /* [15,21) */
                 25) == 0);

    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(decoded.type, HASHBUF_TYPE_TABLE);
    CHECK_EQ_INT(decoded.table.struct_id, 0x1234);
    CHECK_EQ_INT(decoded.table.entry_count, 4);
    CHECK_EQ_INT(decoded.table.nesting_depth, HASHBUF_NESTING_DEPTH_MAX);
    CHECK_EQ_INT(hashbuf_table_entry(&decoded.table, 3).type,
                 HASHBUF_TYPE_TABLE);
    CHECK_EQ_INT(hashbuf_table_entry(&decoded.table, 3).value, 15);

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 0, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_DATA);
    CHECK_EQ_INT(slot.data.size, 4);
    CHECK_EQ_INT(slot.data.stride, 0);
    CHECK_EQ_INT(slot.data.data[0], 0xAA);
    CHECK_EQ_INT(slot.data.data[3], 0xDD);
    CHECK_EQ_INT(hashbuf_table_get_data(&decoded.table, 0, 4, &field),
                 HASHBUF_OK);
    CHECK_EQ_INT(field.stride, 4);
    CHECK_EQ_INT(hb_rd_u32(field.data), 0xddccbbaau);
    CHECK_EQ_INT(hashbuf_table_get_data(&decoded.table, 0, 3, &field),
                 HASHBUF_ERR_BAD_STRIDE);

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 1, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_NULL);
    CHECK_EQ_INT(hashbuf_table_get_data(&decoded.table, 1, 1, &field),
                 HASHBUF_OK);
    CHECK_EQ_INT(field.type, HASHBUF_TYPE_NULL);

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 2, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_DATA);
    CHECK_EQ_INT(slot.data.size, 3);
    CHECK_EQ_INT(slot.data.data[2], 0x33);

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 3, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_TABLE);
    CHECK_EQ_INT(slot.table.entry_count, 1);
    CHECK_EQ_INT(slot.table.struct_id, HASHBUF_STRUCT_ID_UNSPECIFIED);
    CHECK_EQ_INT(slot.table.nesting_depth, HASHBUF_NESTING_DEPTH_MAX - 1);
    {
        hashbuf_table nested_table = slot.table;
        hashbuf_data inner;
        CHECK_EQ_INT(hashbuf_table_get(&nested_table, 0, &slot), HASHBUF_OK);
        CHECK_EQ_INT(slot.type, HASHBUF_TYPE_DATA);
        CHECK_EQ_INT(hashbuf_table_get_data(&nested_table, 0, 2, &inner),
                     HASHBUF_OK);
        CHECK_EQ_INT(hashbuf_data_count(&inner), 2);
        CHECK_EQ_INT(hb_rd_u16(inner.data), 0x1234);
        CHECK_EQ_INT(hb_rd_u16(inner.data + 2), 0x5678);
    }
    {
        hashbuf_table sub;
        hashbuf_links links;
        CHECK_EQ_INT(hashbuf_table_get_table(&decoded.table, 3, 42, &sub),
                     HASHBUF_OK);
        CHECK_EQ_INT(sub.struct_id, 42);
        CHECK_EQ_INT(hashbuf_table_get_table(&decoded.table, 0, 42, &sub),
                     HASHBUF_ERR_BAD_TYPE);
        CHECK_EQ_INT(hashbuf_table_get_table(&decoded.table, 1, 42, &sub),
                     HASHBUF_OK);
        CHECK_EQ_INT(sub.type, HASHBUF_TYPE_NULL);
        CHECK_EQ_INT(hashbuf_table_get_data(&decoded.table, 3, 1, &field),
                     HASHBUF_ERR_BAD_TYPE);
        CHECK_EQ_INT(hashbuf_table_get_links(&decoded.table, 3,
                                             HASHBUF_TYPE_DATA, &links),
                     HASHBUF_ERR_BAD_TYPE);
        CHECK_EQ_INT(hashbuf_table_get_links(&decoded.table, 1,
                                             HASHBUF_TYPE_DATA, &links),
                     HASHBUF_OK);
        CHECK_EQ_INT(links.type, HASHBUF_TYPE_NULL);
    }

    CHECK_EQ_INT(hashbuf_table_get(&decoded.table, 99, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_NULL);

    items[2].data = compact;
    items[2].size = 2;
    CHECK(hashbuf_table_block_encode(items, 4, 0x1234, raw, 256, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(hashbuf_table_get_data(&decoded.table, 2, 1, &field),
                 HASHBUF_OK);
    CHECK_EQ_INT(hb_compact_i32(field.data, field.size, &compact_value),
                 HASHBUF_OK);
    CHECK_EQ_INT(compact_value, -129);

    /* Builder argument errors. */
    items[1].size = 1;
    CHECK(hashbuf_table_block_encode(items, 4, 0, raw, 256, &raw_size) ==
          HASHBUF_ERR_BAD_TABLE);
    items[1].size = 0;
    items[1].type = HASHBUF_TYPE_RESERVED_5;
    CHECK(hashbuf_table_block_encode(items, 4, 0, raw, 256, &raw_size) ==
          HASHBUF_ERR_BAD_TYPE);
    items[1].type = HASHBUF_TYPE_NULL;
    CHECK(hashbuf_table_block_encode(items, 4, 0xff00, raw, 256, &raw_size) ==
          HASHBUF_ERR_BAD_TABLE);
    CHECK(hashbuf_table_block_encode(items, 4, 0, raw, 20, &raw_size) ==
          HASHBUF_ERR_NO_SPACE);
}

static void test_table_empty(void) {
    BUF(raw, 16);
    size_t raw_size = 0;
    hashbuf_array decoded;

    CHECK(hashbuf_table_block_encode(NULL, 0, 0xFFFF, raw, 16, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(raw_size, 4);
    CHECK(open_decode(raw, raw_size, &decoded) == HASHBUF_OK);
    CHECK_EQ_INT(decoded.table.entry_count, 0);
    CHECK(decoded.table.entries == NULL);
}

static void test_table_nesting_limit(void) {
    uint8_t array[8192];
    size_t array_size;
    BUF(raw, 8192);
    size_t raw_size = 0;
    hashbuf_array decoded;
    hashbuf_table_item item;

    array_size = build_chain(array, sizeof array, 16);
    /* 2 bytes per level plus the leaf's 2 + 1, with no padding. */
    CHECK_EQ_INT(array_size, 2 * 15 + 3);
    item.type = HASHBUF_TYPE_TABLE;
    item.data = array;
    item.size = array_size;
    CHECK(hashbuf_table_block_encode(&item, 1, 0, raw, 8192, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);

    array_size = build_chain(array, sizeof array, 17);
    item.data = array;
    item.size = array_size;
    CHECK(hashbuf_table_block_encode(&item, 1, 0, raw, 8192, &raw_size) ==
          HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_NESTING_DEPTH);
}

static void test_table_bad_offsets(void) {
    BUF(raw, 32);
    hashbuf_array decoded;

    /* Second entry's offset goes backwards. */
    put_header(raw, HASHBUF_TYPE_TABLE, 4, 0);
    memcpy(raw + 4, "\x04\x00\x01\x00", 4);
    CHECK_EQ_INT(open_decode(raw, 8, &decoded), HASHBUF_ERR_BAD_TABLE);

    /* heap_start 0. */
    memcpy(raw + 4, "\x00\x00\x00\x00", 4);
    CHECK_EQ_INT(open_decode(raw, 8, &decoded), HASHBUF_ERR_BAD_TABLE);

    /* Odd heap_start. */
    memcpy(raw + 4, "\x03\x80\x00\x00", 4);
    CHECK_EQ_INT(open_decode(raw, 8, &decoded), HASHBUF_ERR_BAD_TABLE);

    /* heap_start past the table. */
    memcpy(raw + 4, "\x06\x80\x00\x00", 4);
    CHECK_EQ_INT(open_decode(raw, 8, &decoded), HASHBUF_ERR_BAD_TABLE);

    /* Non-empty NULL span. */
    memcpy(raw + 4, "\x02\x00\x00\x00", 4);
    CHECK_EQ_INT(open_decode(raw, 8, &decoded), HASHBUF_ERR_BAD_TABLE);

    /* Former DATA4 tag is reserved now. */
    put_header(raw, HASHBUF_TYPE_TABLE, 2, 0);
    memcpy(raw + 4, "\x02\xC0", 2);
    CHECK_EQ_INT(open_decode(raw, 6, &decoded), HASHBUF_ERR_BAD_TYPE);

    /* One-byte table. */
    put_header(raw, HASHBUF_TYPE_TABLE, 1, 0);
    CHECK_EQ_INT(open_decode(raw, 5, &decoded), HASHBUF_ERR_BAD_TABLE);

    /* Reserved struct_id. */
    put_header(raw, HASHBUF_TYPE_TABLE, 0, 0xff00);
    CHECK_EQ_INT(open_decode(raw, 4, &decoded), HASHBUF_ERR_BAD_TABLE);

    /* Embedded LINKS with a ragged size. */
    put_header(raw, HASHBUF_TYPE_TABLE, 6, 0);
    put_entry(raw + 4, 0, HASHBUF_TYPE_LINKS, 2);
    CHECK_EQ_INT(open_decode(raw, 10, &decoded), HASHBUF_ERR_BAD_LINKS);
}

static void test_links(void) {
    hashbuf_link links[3];
    BUF(raw, 256);
    BUF(moved, 256);
    size_t raw_size = 0;
    hashbuf_array decoded;
    size_t i;

    for (i = 0; i < 3; i++) {
        memset(links[i].digest, (int)(i + 1), 32);
        links[i].limit = (uint32_t)(i + 1) * 10;
    }
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA, 0, links, 3, raw, 256,
                                     &raw_size) == HASHBUF_OK);
    CHECK_EQ_INT(raw_size, 4 + 3 * 36);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(decoded.type, HASHBUF_TYPE_LINKS);
    CHECK_EQ_INT(decoded.links.leaf_type, HASHBUF_TYPE_DATA);
    CHECK_EQ_INT(decoded.links.descent_depth, 0);
    CHECK_EQ_INT(decoded.links.link_count, 3);
    CHECK_EQ_INT(hashbuf_links_limit(&decoded.links, 2), 30);
    CHECK(memcmp(hashbuf_links_digest(&decoded.links, 1), links[1].digest, 32) ==
          0);

    /* Moved to an odd address, the same view comes out. */
    memcpy(moved + 3, raw, raw_size);
    CHECK_EQ_INT(open_decode(moved + 3, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(hashbuf_links_limit(&decoded.links, 1), 20);

    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_TABLE, 4, links, 3, raw, 256,
                                     &raw_size) == HASHBUF_OK);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(decoded.links.leaf_type, HASHBUF_TYPE_TABLE);
    CHECK_EQ_INT(decoded.links.descent_depth, 4);

    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA, 0, links, 1, raw, 256,
                                     &raw_size) == HASHBUF_ERR_BAD_LINKS);
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_LINKS, 0, links, 3, raw, 256,
                                     &raw_size) == HASHBUF_ERR_BAD_LEAF_TYPE);
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_RESERVED_6, 0, links, 3, raw,
                                     256, &raw_size) ==
          HASHBUF_ERR_BAD_LEAF_TYPE);
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA, 5, links, 3, raw, 256,
                                     &raw_size) == HASHBUF_ERR_BAD_DESCENT_DEPTH);
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA, 0, links, 3, raw, 100,
                                     &raw_size) == HASHBUF_ERR_NO_SPACE);

    links[1].limit = 10;
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA, 0, links, 3, raw, 256,
                                     &raw_size) == HASHBUF_ERR_BAD_LINKS);

    links[1].limit = 20;
    links[2].limit = 0;
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA, 0, links, 3, raw, 256,
                                     &raw_size) == HASHBUF_ERR_BAD_LINKS);

    links[2].limit = 30;
    CHECK(hashbuf_links_block_encode(HASHBUF_TYPE_DATA, 0, links, 3, raw, 256,
                                     &raw_size) == HASHBUF_OK);

    /* Reader-side checks on hand-edited bytes. */
    raw[2] = 0x01; /* reserved metadata bits */
    raw[3] = 0x00;
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_BAD_LINKS);

    put_header(raw, HASHBUF_TYPE_LINKS, 3 * 36, (uint16_t)(HASHBUF_TYPE_DATA << 13) | (5u << 10));
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded),
                 HASHBUF_ERR_BAD_DESCENT_DEPTH);
    put_header(raw, HASHBUF_TYPE_LINKS, 3 * 36, (uint16_t)(HASHBUF_TYPE_LINKS << 13));
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_BAD_LEAF_TYPE);

    put_header(raw, HASHBUF_TYPE_LINKS, 3 * 36, (uint16_t)(HASHBUF_TYPE_DATA << 13));
    hb_wr_u32(raw + 4 + 2 * 36 + 32, 20); /* limit equal to previous */
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_BAD_LINKS);

    put_header(raw, HASHBUF_TYPE_LINKS, 36, (uint16_t)(HASHBUF_TYPE_DATA << 13));
    CHECK_EQ_INT(open_decode(raw, 40, &decoded), HASHBUF_ERR_BAD_LINKS);

    put_header(raw, HASHBUF_TYPE_LINKS, 37, (uint16_t)(HASHBUF_TYPE_DATA << 13));
    CHECK_EQ_INT(open_decode(raw, 41, &decoded), HASHBUF_ERR_BAD_LINKS);
}

static void test_embedded_links(void) {
    uint8_t link_bytes[36];
    BUF(raw, 128);
    size_t raw_size = 0;
    hashbuf_table_item item;
    hashbuf_array decoded;
    hashbuf_table parent;
    hashbuf_links view;

    memset(link_bytes, 0xab, 32);
    hb_wr_u32(link_bytes + 32, 7);

    item.type = HASHBUF_TYPE_LINKS;
    item.data = link_bytes;
    item.size = 36;
    CHECK(hashbuf_table_block_encode(&item, 1, 1, raw, 128, &raw_size) ==
          HASHBUF_OK);
    /* Header + one entry + link, starting right at offset 2: no padding. */
    CHECK_EQ_INT(raw_size, 4 + 2 + 36);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_OK);
    parent = decoded.table;
    CHECK_EQ_INT(hashbuf_table_get(&parent, 0, &decoded), HASHBUF_OK);
    CHECK_EQ_INT(decoded.type, HASHBUF_TYPE_LINKS);
    CHECK_EQ_INT(decoded.links.link_count, 1);
    CHECK(decoded.links.links == raw + 6);
    CHECK_EQ_INT(hashbuf_links_limit(&decoded.links, 0), 7);
    CHECK_EQ_INT(decoded.links.leaf_type, HASHBUF_TYPE_NULL);
    CHECK_EQ_INT(decoded.links.descent_depth, HASHBUF_DESCENT_DEPTH_MAX);
    CHECK_EQ_INT(
        hashbuf_table_get_links(&parent, 0, HASHBUF_TYPE_DATA, &view),
        HASHBUF_OK);
    CHECK_EQ_INT(view.leaf_type, HASHBUF_TYPE_DATA);
    CHECK_EQ_INT(hashbuf_links_limit(&view, 0), 7);
    CHECK_EQ_INT(hashbuf_links_digest(&view, 0)[31], 0xab);
    CHECK_EQ_INT(
        hashbuf_table_get_links(&parent, 0, HASHBUF_TYPE_LINKS, &view),
        HASHBUF_ERR_BAD_LEAF_TYPE);

    /* A zero limit is rejected when the parent table is validated. */
    hb_wr_u32(raw + 6 + 32, 0);
    CHECK_EQ_INT(open_decode(raw, raw_size, &decoded), HASHBUF_ERR_BAD_LINKS);
}

static void test_open_trusted(void) {
    uint8_t data[4] = {0xaa, 0xbb, 0xcc, 0xdd};
    BUF(raw, 8);
    uint8_t links_bytes[36];
    hashbuf_data checked;
    hashbuf_data fast;
    hashbuf_table table;
    hashbuf_links links;
    hashbuf_array slot;

    CHECK_EQ_INT(hashbuf_data_open(data, 4, 4, &checked), HASHBUF_OK);
    hashbuf_data_open_trusted(data, 4, 4, &fast);
    CHECK_EQ_INT(fast.type, checked.type);
    CHECK(fast.data == checked.data);
    CHECK_EQ_INT(fast.size, checked.size);
    CHECK_EQ_INT(fast.stride, checked.stride);

    CHECK_EQ_INT(hashbuf_data_open(data, 4, 0, &checked), HASHBUF_ERR_BAD_STRIDE);
    CHECK_EQ_INT(hashbuf_data_open(data, 4, 4, NULL), HASHBUF_ERR_BAD_ARGUMENT);
    CHECK_EQ_INT(hashbuf_data_open(NULL, 4, 4, &checked),
                 HASHBUF_ERR_BAD_ARGUMENT);
    CHECK_EQ_INT(hashbuf_data_open(data, HASHBUF_SIZE_MAX + 1, 1, &checked),
                 HASHBUF_ERR_BAD_SIZE);
    hashbuf_data_open_trusted(data, 4, 0, &fast);
    CHECK_EQ_INT(fast.stride, 0);
    CHECK_EQ_INT(fast.size, 4);
    CHECK(fast.data == data);

    EXPECT_PANIC(hashbuf_data_open_trusted(data, 4, 3, &fast));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_STRIDE);
    EXPECT_PANIC(hashbuf_data_open_trusted(NULL, 4, 1, &fast));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_ARGUMENT);
    EXPECT_PANIC(hashbuf_data_open_trusted(data, 4, 4, NULL));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_ARGUMENT);

    memset(raw, 0, 8);
    put_entry(raw, 0, HASHBUF_TYPE_TABLE, 2);
    put_entry(raw, 2, HASHBUF_TYPE_NULL, 0x100);
    CHECK_EQ_INT(hashbuf_table_open(raw, 8, 1, 0, &table), HASHBUF_ERR_BAD_TABLE);
    CHECK_EQ_INT(hashbuf_table_open(raw, 8, HASHBUF_NESTING_DEPTH_MAX + 1, 0,
                                    &table),
                 HASHBUF_ERR_BAD_ARGUMENT);
    CHECK_EQ_INT(hashbuf_table_open(raw, HASHBUF_SIZE_MAX + 1, 1, 0, &table),
                 HASHBUF_ERR_BAD_SIZE);
    hashbuf_table_open_trusted(raw, 8, 1, 7, &table);
    CHECK_EQ_INT(table.entry_count, 1);
    CHECK_EQ_INT(table.struct_id, 7);
    CHECK_EQ_INT(table.nesting_depth, 1);
    EXPECT_PANIC(hashbuf_table_get(&table, 0, &slot));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_TABLE);

    /* A TABLE entry inside a depth-0 table. */
    put_entry(raw, 1, HASHBUF_TYPE_NULL, 0);
    put_entry(raw, 2, HASHBUF_TYPE_NULL, 0);
    put_entry(raw, 0, HASHBUF_TYPE_TABLE, 2);
    hashbuf_table_open_trusted(raw, 2, 0, 0, &table);
    CHECK_EQ_INT(hashbuf_table_get(&table, 0, &slot), HASHBUF_ERR_NESTING_DEPTH);
    CHECK_EQ_INT(hashbuf_table_open(raw, 2, 0, 0, &table),
                 HASHBUF_ERR_NESTING_DEPTH);

    put_entry(raw, 0, HASHBUF_TYPE_DATA, 4);
    put_entry(raw, 1, HASHBUF_TYPE_DATA, 100);
    CHECK_EQ_INT(hashbuf_table_open(raw, 4, 1, 0, &table), HASHBUF_ERR_BAD_TABLE);
    hashbuf_table_open_trusted(raw, 4, 1, 0, &table);
    CHECK_EQ_INT(table.entry_count, 2);
    EXPECT_PANIC(hashbuf_table_get(&table, 0, &slot));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_TABLE);

    table.entry_count = 100;
    EXPECT_PANIC(hashbuf_table_get(&table, 0, &slot));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_TABLE);

    EXPECT_PANIC(hashbuf_table_open_trusted(raw, 1, 1, 0, &table));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_TABLE);

    hashbuf_table_open_trusted(NULL, 0, 0, 1, &table);
    CHECK_EQ_INT(table.entry_count, 0);
    CHECK(table.entries == NULL);
    CHECK_EQ_INT(hashbuf_table_get(&table, 0, &slot), HASHBUF_OK);
    CHECK_EQ_INT(slot.type, HASHBUF_TYPE_NULL);
    CHECK_EQ_INT(hashbuf_table_get(NULL, 0, &slot), HASHBUF_ERR_BAD_ARGUMENT);

    memset(links_bytes, 0, sizeof links_bytes);
    CHECK_EQ_INT(hashbuf_links_open(links_bytes, 36, HASHBUF_TYPE_DATA, 0, false,
                                    &links),
                 HASHBUF_ERR_BAD_LINKS);
    hb_wr_u32(links_bytes + 32, 1);
    CHECK_EQ_INT(hashbuf_links_open(links_bytes, 36, HASHBUF_TYPE_DATA, 0, false,
                                    &links),
                 HASHBUF_OK);
    CHECK_EQ_INT(hashbuf_links_open(links_bytes, 36, HASHBUF_TYPE_DATA, 0, true,
                                    &links),
                 HASHBUF_ERR_BAD_LINKS);
    CHECK_EQ_INT(hashbuf_links_open(links_bytes, 36, HASHBUF_TYPE_DATA,
                                    HASHBUF_DESCENT_DEPTH_MAX, false, &links),
                 HASHBUF_OK);
    CHECK_EQ_INT(hashbuf_links_open(links_bytes, 36, HASHBUF_TYPE_DATA,
                                    HASHBUF_DESCENT_DEPTH_MAX, true, &links),
                 HASHBUF_ERR_BAD_DESCENT_DEPTH);
    hb_wr_u32(links_bytes + 32, 0);
    hashbuf_links_open_trusted(links_bytes, 36, HASHBUF_TYPE_DATA, 0, &links);
    CHECK_EQ_INT(links.link_count, 1);
    CHECK_EQ_INT(hashbuf_links_limit(&links, 0), 0);
    CHECK_EQ_INT(links.leaf_type, HASHBUF_TYPE_DATA);
    EXPECT_PANIC(
        hashbuf_links_open_trusted(links_bytes, 8, HASHBUF_TYPE_DATA, 0, &links));
    CHECK_EQ_INT(hb_panic_status, HASHBUF_ERR_BAD_LINKS);
}

int main(void) {
    test_entry();
    for (g_off = 0; g_off < 4; g_off++) {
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
    }

    printf("%d/%d checks passed\n", tests_run - tests_failed, tests_run);
    return tests_failed == 0 ? 0 : 1;
}
