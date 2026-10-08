#pragma once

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
#define HASHBUF_LINKS_PER_BLOCK (HASHBUF_SIZE_MAX / HASHBUF_LINK_SIZE)
#define HASHBUF_STRUCT_ID_UNSPECIFIED 0xFFFFu

#define HASHBUF_VALUE_BITS 13u
#define HASHBUF_VALUE_MASK 0x1FFFu

#if !defined(__BYTE_ORDER__) || !defined(__ORDER_LITTLE_ENDIAN__)
#error "hashbuf requires a compiler that defines __BYTE_ORDER__"
#endif
#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "hashbuf requires a little-endian target"
#endif

typedef enum {
    HASHBUF_TYPE_NULL = 0x0,
    HASHBUF_TYPE_TABLE = 0x1,
    HASHBUF_TYPE_LINKS = 0x2,
    HASHBUF_TYPE_RESERVED_A = 0x3,
    HASHBUF_TYPE_DATA1 = 0x4,
    HASHBUF_TYPE_DATA2 = 0x5,
    HASHBUF_TYPE_DATA4 = 0x6,
    HASHBUF_TYPE_RESERVED_B = 0x7,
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
} hashbuf_status;

#define HB_INLINE static inline __attribute__((always_inline))

/* uint8_t aliases any object. Wider loads need may_alias so a cast from the
 * byte buffer is a defined load. u64/i64/f64 are aligned to 4 on the wire. */
typedef uint16_t __attribute__((may_alias)) hb_u16;
typedef uint32_t __attribute__((may_alias)) hb_u32;
typedef int16_t __attribute__((may_alias)) hb_i16;
typedef int32_t __attribute__((may_alias)) hb_i32;
typedef float __attribute__((may_alias)) hb_f32;
typedef uint64_t __attribute__((may_alias, aligned(4))) hb_u64;
typedef int64_t __attribute__((may_alias, aligned(4))) hb_i64;
typedef double __attribute__((may_alias, aligned(4))) hb_f64;

_Static_assert(__alignof__(hb_u16) == 2, "u16 alignment");
_Static_assert(__alignof__(hb_u32) == 4, "u32 alignment");
_Static_assert(__alignof__(hb_u64) == 4, "u64 wire alignment");
_Static_assert(__alignof__(hb_f64) == 4, "f64 wire alignment");

typedef struct hashbuf_entry {
    hashbuf_type type;
    uint16_t value;
} hashbuf_entry;

/* Wire image of one block. Payload length is entry.value. The struct is the
 * bytes: do not copy it. data is 4-aligned because the block is. */
typedef struct __attribute__((aligned(4), may_alias)) hashbuf_block {
    hb_u16 entry;
    hb_u16 metadata;
    uint8_t data[];
} hashbuf_block;

_Static_assert(sizeof(hashbuf_block) == HASHBUF_HEADER_SIZE, "header is 4 bytes");
_Static_assert(__alignof__(hashbuf_block) == 4, "block alignment");

/* Wire image of one link. limit is a native load on a little-endian target. */
typedef struct __attribute__((aligned(4), may_alias)) hb_link {
    uint8_t digest[32];
    hb_u32 limit;
} hb_link;

_Static_assert(sizeof(hb_link) == HASHBUF_LINK_SIZE, "link is 36 bytes");
_Static_assert(__alignof__(hb_link) == 4, "link alignment");

/* Host-side link, for builders. Not an overlay. */
typedef struct hashbuf_link {
    uint8_t digest[32];
    uint32_t limit;
} hashbuf_link;

/* type is the first field of every array struct, and the first member of
 * hashbuf_array, so array.type is the live arm. NULL has no arm.
 * Embedded DATA from hashbuf_table_get leaves stride 0: the bytes do not
 * carry it. A block decode fills stride from the header.
 * Table offsets are relative to (const uint8_t *)entries. size is the byte
 * length of the table; the last entry ends there. */
typedef struct hashbuf_data {
    hashbuf_type type;
    const uint8_t *data;
    uint16_t size;
    uint16_t stride;
} hashbuf_data;

typedef struct hashbuf_table {
    hashbuf_type type;
    const hb_u16 *entries;
    uint16_t size;
    uint16_t entry_count;
    uint8_t nesting_depth;
    uint16_t struct_id;
} hashbuf_table;

typedef struct hashbuf_links {
    hashbuf_type type;
    const hb_link *links;
    uint16_t link_count;
    hashbuf_type leaf_type;
    uint8_t descent_depth;
} hashbuf_links;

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
    }
    return "unknown error";
}

static inline bool hb_aligned(const void *p, size_t align) {
    return p != NULL && ((uintptr_t)p & (align - 1)) == 0;
}

static inline size_t hashbuf_align_up(size_t value, size_t align) {
    return (value + align - 1) & ~(align - 1);
}

static inline unsigned hashbuf_type_align(hashbuf_type type) {
    switch (type) {
    case HASHBUF_TYPE_DATA2:
        return 2;
    case HASHBUF_TYPE_TABLE:
    case HASHBUF_TYPE_LINKS:
    case HASHBUF_TYPE_DATA4:
        return 4;
    default:
        return 1;
    }
}

static inline bool hashbuf_type_is_data(hashbuf_type type) {
    return type == HASHBUF_TYPE_DATA1 || type == HASHBUF_TYPE_DATA2 ||
           type == HASHBUF_TYPE_DATA4;
}

static inline bool hashbuf_type_is_valid_entry(hashbuf_type type) {
    return type == HASHBUF_TYPE_NULL || type == HASHBUF_TYPE_TABLE ||
           type == HASHBUF_TYPE_LINKS || hashbuf_type_is_data(type);
}

static inline bool hashbuf_type_is_valid_block(hashbuf_type type) {
    return type == HASHBUF_TYPE_TABLE || type == HASHBUF_TYPE_LINKS ||
           hashbuf_type_is_data(type);
}

static inline bool hashbuf_type_is_valid_leaf(hashbuf_type type) {
    return type == HASHBUF_TYPE_TABLE || hashbuf_type_is_data(type);
}

static inline hashbuf_type hashbuf_data_type_for_align(unsigned align) {
    switch (align) {
    case 1:
        return HASHBUF_TYPE_DATA1;
    case 2:
        return HASHBUF_TYPE_DATA2;
    case 4:
        return HASHBUF_TYPE_DATA4;
    default:
        return HASHBUF_TYPE_NULL;
    }
}

static inline bool hashbuf_struct_id_reserved(uint16_t struct_id) {
    return struct_id >= 0xff00u && struct_id != HASHBUF_STRUCT_ID_UNSPECIFIED;
}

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

static inline hashbuf_type hashbuf_block_type(const hashbuf_block *block) {
    return hashbuf_entry_decode(block->entry).type;
}

static inline uint16_t hashbuf_block_payload_size(const hashbuf_block *block) {
    return hashbuf_entry_decode(block->entry).value;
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

HB_INLINE uint16_t hb_rd_u16(const hb_u16 *p) { return *p; }
HB_INLINE uint32_t hb_rd_u32(const hb_u32 *p) { return *p; }
HB_INLINE uint64_t hb_rd_u64(const hb_u64 *p) { return *p; }
HB_INLINE int16_t hb_rd_i16(const hb_u16 *p) { return (int16_t)*p; }
HB_INLINE int32_t hb_rd_i32(const hb_u32 *p) { return (int32_t)*p; }
HB_INLINE int64_t hb_rd_i64(const hb_u64 *p) { return (int64_t)*p; }
HB_INLINE float hb_rd_f32(const hb_f32 *p) { return *p; }
HB_INLINE double hb_rd_f64(const hb_f64 *p) { return *p; }

HB_INLINE void hb_wr_u16(hb_u16 *p, uint16_t v) { *p = v; }
HB_INLINE void hb_wr_u32(hb_u32 *p, uint32_t v) { *p = v; }
HB_INLINE void hb_wr_u64(hb_u64 *p, uint64_t v) { *p = v; }

/* Compact integers are DATA1 spans of 0..width bytes at alignment 1.
 * n == 0 is zero. A longer span than the type is rejected. Extra high bytes
 * that still fit the width are accepted. */
#define HB_COMPACT_LOAD_U(bits)                                                \
    HB_INLINE hashbuf_status hb_compact_u##bits(const uint8_t *p, size_t n,   \
                                                uint##bits##_t *out) {         \
        uint##bits##_t v = 0;                                                  \
        if (out == NULL || (n != 0 && p == NULL)) {                            \
            return HASHBUF_ERR_BAD_ARGUMENT;                                   \
        }                                                                      \
        if (n > sizeof v) {                                                    \
            return HASHBUF_ERR_BAD_SIZE;                                       \
        }                                                                      \
        if (n != 0) {                                                          \
            memcpy(&v, p, n);                                                  \
        }                                                                      \
        *out = v;                                                              \
        return HASHBUF_OK;                                                     \
    }

#define HB_COMPACT_LOAD_I(bits)                                                \
    HB_INLINE hashbuf_status hb_compact_i##bits(const uint8_t *p, size_t n,   \
                                                int##bits##_t *out) {          \
        int##bits##_t v = 0;                                                   \
        if (out == NULL || (n != 0 && p == NULL)) {                            \
            return HASHBUF_ERR_BAD_ARGUMENT;                                   \
        }                                                                      \
        if (n > sizeof v) {                                                    \
            return HASHBUF_ERR_BAD_SIZE;                                       \
        }                                                                      \
        if (n != 0 && (p[n - 1] & 0x80) != 0) {                                \
            v = (int##bits##_t)-1;                                             \
        }                                                                      \
        if (n != 0) {                                                          \
            memcpy(&v, p, n);                                                  \
        }                                                                      \
        *out = v;                                                              \
        return HASHBUF_OK;                                                     \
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
    HB_INLINE size_t hb_compact_put_u##bits(uint##bits##_t v,                  \
                                            uint8_t out[bits / 8]) {           \
        uint64_t wide = v;                                                     \
        size_t n = 0;                                                          \
        if (wide == 0) {                                                       \
            return 0;                                                          \
        }                                                                      \
        while (wide != 0) {                                                    \
            out[n++] = (uint8_t)wide;                                          \
            wide >>= 8;                                                        \
        }                                                                      \
        return n;                                                              \
    }

#define HB_COMPACT_PUT_I(bits)                                                 \
    HB_INLINE size_t hb_compact_put_i##bits(int##bits##_t value,               \
                                            uint8_t out[bits / 8]) {           \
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
