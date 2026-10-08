#ifndef HASHBUF_BUILD_H
#define HASHBUF_BUILD_H

#include "hashbuf_types.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct hashbuf_table_item {
    hashbuf_type type;
    const uint8_t *data;
    size_t size;
} hashbuf_table_item;

/* out must be 4-aligned. *out_size is optional. */
hashbuf_status hashbuf_data_block_encode(unsigned align, uint16_t stride,
                                         const uint8_t *data, size_t size,
                                         uint8_t *out, size_t out_cap,
                                         size_t *out_size);
hashbuf_status hashbuf_links_block_encode(hashbuf_type leaf_type,
                                          uint8_t descent_depth,
                                          const hashbuf_link *links,
                                          size_t count, uint8_t *out,
                                          size_t out_cap, size_t *out_size);

/* Encodes a table array, without a block header. out must be 4-aligned
 * when the array is non-empty. */
hashbuf_status hashbuf_table_array_encode(const hashbuf_table_item *items,
                                          size_t count, uint8_t *out,
                                          size_t out_cap, size_t *out_size);
hashbuf_status hashbuf_table_block_encode(const hashbuf_table_item *items,
                                          size_t count, uint16_t struct_id,
                                          uint8_t *out, size_t out_cap,
                                          size_t *out_size);

#ifdef __cplusplus
}
#endif

#endif
