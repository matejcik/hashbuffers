#pragma once

/* Hashbuffers C reader. No value on the wire has an alignment requirement, so nothing
 * here casts the byte buffer to a wider type: every multi-byte load is
 * assembled from bytes. Compilers fuse those into single loads on targets
 * that allow unaligned access (Cortex-M3/M4/M33, x86, aarch64). */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HASHBUF_SIZE_MAX 8188u
#define HASHBUF_ELEMENTS_MAX 0xFFFFFFFFu
#define HASHBUF_NESTING_DEPTH_MAX 16u
#define HASHBUF_DESCENT_DEPTH_MAX 5u
#define HASHBUF_BLOCK_MAX 8192u
#define HASHBUF_HEADER_SIZE 4u
#define HASHBUF_LINK_SIZE 36u
#define HASHBUF_DIGEST_SIZE 32u
#define HASHBUF_LINKS_PER_BLOCK (HASHBUF_SIZE_MAX / HASHBUF_LINK_SIZE)
#define HASHBUF_STRUCT_ID_UNSPECIFIED 0xFFFFu

#define HASHBUF_VALUE_BITS 13u
#define HASHBUF_VALUE_MASK 0x1FFFu

typedef enum {
    HASHBUF_TYPE_NULL = 0x0,
    HASHBUF_TYPE_TABLE = 0x1,
    HASHBUF_TYPE_LINKS = 0x2,
    HASHBUF_TYPE_DATA = 0x3,
    HASHBUF_TYPE_RESERVED_4 = 0x4,
    HASHBUF_TYPE_RESERVED_5 = 0x5,
    HASHBUF_TYPE_RESERVED_6 = 0x6,
    HASHBUF_TYPE_RESERVED_7 = 0x7,
} hashbuf_type;

typedef enum {
    HASHBUF_OK = 0,
    HASHBUF_ERR_TRUNCATED,
    HASHBUF_ERR_TOO_LARGE,
    HASHBUF_ERR_BAD_TYPE,
    HASHBUF_ERR_BAD_SIZE,
    HASHBUF_ERR_BAD_STRIDE,
    HASHBUF_ERR_BAD_TABLE,
    HASHBUF_ERR_NESTING_DEPTH,
    HASHBUF_ERR_BAD_LINKS,
    HASHBUF_ERR_BAD_DESCENT_DEPTH,
    HASHBUF_ERR_BAD_LEAF_TYPE,
    HASHBUF_ERR_BAD_ARGUMENT,
    HASHBUF_ERR_NO_SPACE,
    /* Schema layer (hashbuf_sbr.h). */
    HASHBUF_ERR_LINK_UNSUPPORTED,
    HASHBUF_ERR_MISSING_REQUIRED,
    HASHBUF_ERR_SCHEMA_MISMATCH,
    HASHBUF_ERR_BAD_ENUM,
    HASHBUF_ERR_BAD_UTF8,
    HASHBUF_ERR_BAD_STRUCT_ID,
    HASHBUF_ERR_BAD_VARIANT,
} hashbuf_status;

/* ---- little-endian loads and stores at any address ---- */

static inline uint16_t hb_rd_u16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}
static inline uint32_t hb_rd_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}
static inline uint64_t hb_rd_u64(const uint8_t *p) {
    return (uint64_t)hb_rd_u32(p) | ((uint64_t)hb_rd_u32(p + 4) << 32);
}
/* Signed and float loads reinterpret the unsigned bits with memcpy, which is
 * defined for any value. Floats assume IEEE 754 with integer byte order. */
static inline int16_t hb_rd_i16(const uint8_t *p) {
    uint16_t u = hb_rd_u16(p);
    int16_t v;
    memcpy(&v, &u, sizeof v);
    return v;
}
static inline int32_t hb_rd_i32(const uint8_t *p) {
    uint32_t u = hb_rd_u32(p);
    int32_t v;
    memcpy(&v, &u, sizeof v);
    return v;
}
static inline int64_t hb_rd_i64(const uint8_t *p) {
    uint64_t u = hb_rd_u64(p);
    int64_t v;
    memcpy(&v, &u, sizeof v);
    return v;
}
static inline float hb_rd_f32(const uint8_t *p) {
    uint32_t u = hb_rd_u32(p);
    float v;
    memcpy(&v, &u, sizeof v);
    return v;
}
static inline double hb_rd_f64(const uint8_t *p) {
    uint64_t u = hb_rd_u64(p);
    double v;
    memcpy(&v, &u, sizeof v);
    return v;
}

static inline void hb_wr_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}
static inline void hb_wr_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}
static inline void hb_wr_u64(uint8_t *p, uint64_t v) {
    hb_wr_u32(p, (uint32_t)v);
    hb_wr_u32(p + 4, (uint32_t)(v >> 32));
}

/* ---- entries ---- */

typedef struct hashbuf_entry {
    hashbuf_type type;
    uint16_t value;
} hashbuf_entry;

static inline hashbuf_entry hashbuf_entry_decode(uint16_t raw) {
    hashbuf_entry entry;
    entry.type = (hashbuf_type)((raw >> HASHBUF_VALUE_BITS) & 7u);
    entry.value = (uint16_t)(raw & HASHBUF_VALUE_MASK);
    return entry;
}

static inline uint16_t hashbuf_entry_encode(hashbuf_entry entry) {
    return (uint16_t)(((uint16_t)entry.type << HASHBUF_VALUE_BITS) |
                      (entry.value & HASHBUF_VALUE_MASK));
}

static inline hashbuf_entry hashbuf_entry_read(const uint8_t *p) {
    return hashbuf_entry_decode(hb_rd_u16(p));
}

/* ---- views ----
 * Views point into the caller's buffer and hold decoded header fields. They
 * are ordinary structs: copy them freely. The buffer may be at any address. */

typedef struct hashbuf_block {
    const uint8_t *bytes; /* header start; payload at bytes + HEADER_SIZE */
    hashbuf_entry entry;
    uint16_t metadata;
} hashbuf_block;

/* Host-side link, for builders. */
typedef struct hashbuf_link {
    uint8_t digest[HASHBUF_DIGEST_SIZE];
    uint32_t limit;
} hashbuf_link;

/* type is the first field of every array struct, and the first member of
 * hashbuf_array, so array.type is the live arm. NULL has no arm.
 * Embedded DATA from hashbuf_table_get leaves stride 0: the bytes do not
 * carry it. A block decode fills stride from the header.
 * Table offsets are relative to entries. size is the byte length of the
 * table; the last entry ends there. */
typedef struct hashbuf_data {
    hashbuf_type type;
    const uint8_t *data;
    uint16_t size;
    uint16_t stride;
} hashbuf_data;

typedef struct hashbuf_table {
    hashbuf_type type;
    const uint8_t *entries;
    uint16_t size;
    uint16_t entry_count;
    uint8_t nesting_depth;
    uint16_t struct_id;
} hashbuf_table;

typedef struct hashbuf_links {
    hashbuf_type type;
    const uint8_t *links;
    uint16_t link_count;
    hashbuf_type leaf_type;
    uint8_t descent_depth;
} hashbuf_links;

/* The raw bytes of one table entry: its decoded entry, and the span it covers.
 * data is NULL for an index past entry_count. */
typedef struct hashbuf_span {
    hashbuf_entry entry;
    const uint8_t *data;
    uint16_t size;
} hashbuf_span;

typedef union hashbuf_array {
    hashbuf_type type;
    hashbuf_data data;
    hashbuf_table table;
    hashbuf_links links;
} hashbuf_array;

static inline const char *hashbuf_strerror(hashbuf_status status) {
    switch (status) {
    case HASHBUF_OK:
        return "ok";
    case HASHBUF_ERR_TRUNCATED:
        return "truncated data";
    case HASHBUF_ERR_TOO_LARGE:
        return "block too large";
    case HASHBUF_ERR_BAD_TYPE:
        return "invalid or reserved type";
    case HASHBUF_ERR_BAD_SIZE:
        return "invalid size";
    case HASHBUF_ERR_BAD_STRIDE:
        return "invalid stride";
    case HASHBUF_ERR_BAD_TABLE:
        return "invalid table";
    case HASHBUF_ERR_NESTING_DEPTH:
        return "table nested too deeply";
    case HASHBUF_ERR_BAD_LINKS:
        return "invalid links array";
    case HASHBUF_ERR_BAD_DESCENT_DEPTH:
        return "invalid descent depth";
    case HASHBUF_ERR_BAD_LEAF_TYPE:
        return "invalid or mismatched leaf type";
    case HASHBUF_ERR_BAD_ARGUMENT:
        return "invalid argument";
    case HASHBUF_ERR_NO_SPACE:
        return "output buffer too small";
    case HASHBUF_ERR_LINK_UNSUPPORTED:
        return "links are not supported by the single-block reader";
    case HASHBUF_ERR_MISSING_REQUIRED:
        return "required member is missing";
    case HASHBUF_ERR_SCHEMA_MISMATCH:
        return "value does not match the schema";
    case HASHBUF_ERR_BAD_ENUM:
        return "value is not a member of a sealed enum";
    case HASHBUF_ERR_BAD_UTF8:
        return "invalid UTF-8";
    case HASHBUF_ERR_BAD_STRUCT_ID:
        return "struct_id does not match the schema";
    case HASHBUF_ERR_BAD_VARIANT:
        return "unknown union variant";
    }
    return "unknown error";
}

static inline bool hashbuf_type_is_valid_entry(hashbuf_type type) {
    return type == HASHBUF_TYPE_NULL || type == HASHBUF_TYPE_TABLE ||
           type == HASHBUF_TYPE_LINKS || type == HASHBUF_TYPE_DATA;
}

static inline bool hashbuf_type_is_valid_block(hashbuf_type type) {
    return type == HASHBUF_TYPE_TABLE || type == HASHBUF_TYPE_LINKS ||
           type == HASHBUF_TYPE_DATA;
}

static inline bool hashbuf_type_is_valid_leaf(hashbuf_type type) {
    return type == HASHBUF_TYPE_TABLE || type == HASHBUF_TYPE_DATA;
}

static inline bool hashbuf_struct_id_reserved(uint16_t struct_id) {
    return struct_id >= 0xff00u && struct_id != HASHBUF_STRUCT_ID_UNSPECIFIED;
}

static inline hashbuf_type hashbuf_block_type(const hashbuf_block *block) {
    return block->entry.type;
}

static inline uint16_t hashbuf_block_payload_size(const hashbuf_block *block) {
    return block->entry.value;
}

static inline const uint8_t *hashbuf_block_payload(const hashbuf_block *block) {
    return block->bytes + HASHBUF_HEADER_SIZE;
}

static inline uint16_t hashbuf_data_stride(uint16_t metadata) {
    return (uint16_t)(metadata & HASHBUF_VALUE_MASK);
}

static inline uint16_t hashbuf_table_struct_id(uint16_t metadata) {
    return metadata;
}

static inline hashbuf_type hashbuf_links_leaf_type(uint16_t metadata) {
    return (hashbuf_type)((metadata >> HASHBUF_VALUE_BITS) & 7u);
}

static inline uint8_t hashbuf_links_descent_depth(uint16_t metadata) {
    return (uint8_t)((metadata >> 10) & 7u);
}

static inline uint32_t hashbuf_data_count(const hashbuf_data *data) {
    if (data->stride == 0) {
        return 0;
    }
    return (uint32_t)data->size / data->stride;
}

/* Unchecked accessors. index must be below entry_count / link_count. */
static inline hashbuf_entry hashbuf_table_entry(const hashbuf_table *table,
                                                uint16_t index) {
    return hashbuf_entry_read(table->entries + 2u * index);
}

static inline const uint8_t *hashbuf_links_digest(const hashbuf_links *links,
                                                  uint16_t index) {
    return links->links + (size_t)index * HASHBUF_LINK_SIZE;
}

static inline uint32_t hashbuf_links_limit(const hashbuf_links *links,
                                           uint16_t index) {
    return hb_rd_u32(links->links + (size_t)index * HASHBUF_LINK_SIZE +
                     HASHBUF_DIGEST_SIZE);
}

/* ---- compact integers ----
 * DATA spans of 0..width bytes. n == 0 is zero. A longer span than the type
 * is rejected. Extra high bytes that still fit the width are accepted.
 * Assembled from bytes, so the result does not depend on host byte order. */

static inline hashbuf_status hb_compact_load(const uint8_t *p, size_t n,
                                             size_t width, bool is_signed,
                                             uint64_t *out) {
    uint64_t w = 0;
    size_t i;
    if (n != 0 && p == NULL) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    if (n > width) {
        return HASHBUF_ERR_BAD_SIZE;
    }
    for (i = 0; i < n; i++) {
        w |= (uint64_t)p[i] << (8 * i);
    }
    if (is_signed && n != 0 && n < 8 && (p[n - 1] & 0x80) != 0) {
        w |= ~(uint64_t)0 << (8 * n);
    }
    *out = w;
    return HASHBUF_OK;
}

#define HB_COMPACT_LOAD_U(bits)                                                \
    static inline hashbuf_status hb_compact_u##bits(                           \
        const uint8_t *p, size_t n, uint##bits##_t *out) {                     \
        uint64_t w;                                                            \
        hashbuf_status st;                                                     \
        if (out == NULL) {                                                     \
            return HASHBUF_ERR_BAD_ARGUMENT;                                   \
        }                                                                      \
        st = hb_compact_load(p, n, bits / 8, false, &w);                       \
        if (st == HASHBUF_OK) {                                                \
            *out = (uint##bits##_t)w;                                          \
        }                                                                      \
        return st;                                                             \
    }

#define HB_COMPACT_LOAD_I(bits)                                                \
    static inline hashbuf_status hb_compact_i##bits(                           \
        const uint8_t *p, size_t n, int##bits##_t *out) {                      \
        uint64_t w;                                                            \
        uint##bits##_t u;                                                      \
        hashbuf_status st;                                                     \
        if (out == NULL) {                                                     \
            return HASHBUF_ERR_BAD_ARGUMENT;                                   \
        }                                                                      \
        st = hb_compact_load(p, n, bits / 8, true, &w);                        \
        if (st == HASHBUF_OK) {                                                \
            u = (uint##bits##_t)w;                                             \
            memcpy(out, &u, sizeof u);                                         \
        }                                                                      \
        return st;                                                             \
    }

HB_COMPACT_LOAD_U(8)
HB_COMPACT_LOAD_U(16)
HB_COMPACT_LOAD_U(32)
HB_COMPACT_LOAD_U(64)
HB_COMPACT_LOAD_I(8)
HB_COMPACT_LOAD_I(16)
HB_COMPACT_LOAD_I(32)
HB_COMPACT_LOAD_I(64)

#undef HB_COMPACT_LOAD_U
#undef HB_COMPACT_LOAD_I

#define HB_COMPACT_PUT_U(bits)                                                 \
    static inline size_t hb_compact_put_u##bits(uint##bits##_t v,              \
                                                uint8_t out[bits / 8]) {       \
        uint64_t wide = v;                                                     \
        size_t n = 0;                                                          \
        while (wide != 0) {                                                    \
            out[n++] = (uint8_t)wide;                                          \
            wide >>= 8;                                                        \
        }                                                                      \
        return n;                                                              \
    }

#define HB_COMPACT_PUT_I(bits)                                                 \
    static inline size_t hb_compact_put_i##bits(int##bits##_t value,           \
                                                uint8_t out[bits / 8]) {       \
        uint##bits##_t u;                                                      \
        size_t n;                                                              \
        size_t i;                                                              \
        if (value == 0) {                                                      \
            return 0;                                                          \
        }                                                                      \
        u = (uint##bits##_t)value;                                             \
        for (n = 1; n < (bits / 8); n++) {                                     \
            int64_t half = (int64_t)1 << (8 * n - 1);                          \
            if ((int64_t)value >= -half && (int64_t)value <= half - 1) {       \
                break;                                                         \
            }                                                                  \
        }                                                                      \
        for (i = 0; i < n; i++) {                                              \
            out[i] = (uint8_t)(u >> (8 * i));                                  \
        }                                                                      \
        return n;                                                              \
    }

HB_COMPACT_PUT_U(8)
HB_COMPACT_PUT_U(16)
HB_COMPACT_PUT_U(32)
HB_COMPACT_PUT_U(64)
HB_COMPACT_PUT_I(8)
HB_COMPACT_PUT_I(16)
HB_COMPACT_PUT_I(32)
HB_COMPACT_PUT_I(64)

#undef HB_COMPACT_PUT_U
#undef HB_COMPACT_PUT_I

#ifdef __cplusplus
}
#endif
