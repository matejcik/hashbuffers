#pragma once

/* Single-block schema reader (SBR).
 *
 * Reads a schema-typed value that fits entirely in one block. Any LINKS entry
 * is rejected, so there is no block store, no fetching, and no digest work.
 * Spec validation is per block, and with no links the block is the whole value:
 * hb_sbr_open() checks the codec rules and every schema rule, recursively
 * through embedded structs, unions and lists. After it succeeds, every accessor
 * is infallible. The only remaining precondition is an in-range list index,
 * and breaking it calls hashbuf_panic.
 *
 * Schema descriptors are emitted by `hashbuffers-codegen --emit c-sbr`.
 * Generated code is thin: it declares descriptors and typed wrappers over the
 * functions below. */

#include "hashbuf_read.h"

#ifdef __cplusplus
extern "C" {
#endif

#define HB_SBR_UNBOUNDED 0xFFFFFFFFu

typedef enum {
    HB_SBR_UINT,
    HB_SBR_SINT,
    HB_SBR_FLOAT,
    HB_SBR_BOOL,
    HB_SBR_ENUM,
    HB_SBR_BYTES, /* u8<range>: any bytes */
    HB_SBR_UTF8,  /* utf8<range>: well-formed UTF-8 */
    HB_SBR_LIST,
    HB_SBR_STRUCT,
    HB_SBR_UNION,
} hb_sbr_kind;

struct hb_sbr_struct;
struct hb_sbr_union;

typedef struct hb_sbr_type {
    uint8_t kind;
    /* UINT, SINT, FLOAT, BOOL, ENUM: byte width of the value. */
    uint8_t width;
    /* ENUM: open enums accept unknown values. */
    uint8_t open;
    /* Byte size of a value stored as a DATA element: scalars, fixed-count
     * bytes/utf8, and fixed-count lists of those (at most SIZE_MAX).
     * 0 for everything else, which lives in a TABLE. */
    uint16_t fixed_size;
    /* BYTES, UTF8: byte count. LIST: element count. */
    uint32_t min_count;
    uint32_t max_count;
    /* LIST: element type. */
    const struct hb_sbr_type *elem;
    /* STRUCT, UNION. */
    const struct hb_sbr_struct *st;
    const struct hb_sbr_union *un;
    /* ENUM: known values. Enums are unsigned (u8..u64). */
    const uint64_t *enum_values;
    uint16_t enum_count;
} hb_sbr_type;

typedef struct hb_sbr_member {
    uint16_t index;
    uint8_t required;
    const hb_sbr_type *type;
} hb_sbr_member;

typedef struct hb_sbr_struct {
    uint16_t struct_id; /* HASHBUF_STRUCT_ID_UNSPECIFIED if the schema has none */
    uint16_t member_count;
    const hb_sbr_member *members;
} hb_sbr_struct;

typedef struct hb_sbr_variant {
    uint32_t tag;
    const hb_sbr_type *type;
} hb_sbr_variant;

typedef struct hb_sbr_union {
    uint16_t struct_id;
    uint16_t variant_count;
    const hb_sbr_variant *variants;
} hb_sbr_union;

/* ---- open ---- */

/* Validates the root block against the schema. *out is written only on
 * success. When the schema assigns a struct_id, the block must carry it. */
hashbuf_status hb_sbr_open_block(const hb_sbr_struct *st,
                                 const hashbuf_block *block,
                                 hashbuf_table *out);

/* hashbuf_block_open + hb_sbr_open_block. bytes may be at any address. */
hashbuf_status hb_sbr_open(const hb_sbr_struct *st, const void *bytes,
                           size_t len, hashbuf_table *out);

/* Reads a block's struct_id without validating the rest. Used to find which
 * schema type a root block is. Fails unless the block is a valid TABLE block. */
hashbuf_status hb_sbr_root_struct_id(const void *bytes, size_t len,
                                     uint16_t *struct_id);

/* ---- accessors ----
 * Valid only on values that hb_sbr_open accepted. "get" functions return
 * true when the member is present and write *out; when absent they return
 * false and leave *out untouched, so a caller can pre-load a default. */

typedef struct hb_slice {
    const uint8_t *ptr;
    uint16_t len;
} hb_slice;

typedef struct hb_sbr_list {
    const hb_sbr_type *type; /* the LIST type; type->elem is the element */
    uint32_t count;
    bool is_table;
    const uint8_t *data; /* DATA backing */
    hashbuf_table table; /* TABLE backing */
} hb_sbr_list;

/* Integers, enums and bools are compact; floats are fixed-width. */
bool hb_sbr_get_u64(const hashbuf_table *t, uint16_t index, uint64_t *out);
bool hb_sbr_get_i64(const hashbuf_table *t, uint16_t index, int64_t *out);
bool hb_sbr_get_f32(const hashbuf_table *t, uint16_t index, float *out);
bool hb_sbr_get_f64(const hashbuf_table *t, uint16_t index, double *out);
bool hb_sbr_get_bytes(const hashbuf_table *t, uint16_t index, hb_slice *out);
/* Struct or union member. */
bool hb_sbr_get_table(const hashbuf_table *t, uint16_t index,
                      hashbuf_table *out);
bool hb_sbr_get_list(const hashbuf_table *t, uint16_t index,
                     const hb_sbr_type *list_type, hb_sbr_list *out);

/* An empty list of the given type, for `default=empty`. */
void hb_sbr_list_empty(const hb_sbr_type *list_type, hb_sbr_list *out);

/* A union is a table whose entry 0 is the u32 tag and entry 1 the payload, so
 * the functions above read it with index 0 and 1. */

static inline uint32_t hb_sbr_list_count(const hb_sbr_list *l) {
    return l->count;
}

/* Elements. The element type determines which one applies. */
uint64_t hb_sbr_list_uint(const hb_sbr_list *l, uint32_t i); /* UINT BOOL ENUM */
int64_t hb_sbr_list_sint(const hb_sbr_list *l, uint32_t i);  /* SINT */
float hb_sbr_list_f32(const hb_sbr_list *l, uint32_t i);
double hb_sbr_list_f64(const hb_sbr_list *l, uint32_t i);
hb_slice hb_sbr_list_bytes(const hb_sbr_list *l, uint32_t i); /* BYTES UTF8 */
void hb_sbr_list_list(const hb_sbr_list *l, uint32_t i, hb_sbr_list *out);
void hb_sbr_list_table(const hb_sbr_list *l, uint32_t i,
                       hashbuf_table *out); /* STRUCT UNION */

/* UTF-8 well-formedness (no overlongs, surrogates, or values above 10FFFF). */
bool hb_sbr_utf8_valid(const uint8_t *p, size_t n);

#ifdef __cplusplus
}
#endif
