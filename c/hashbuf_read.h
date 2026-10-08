#pragma once

#include "hashbuf_types.h"

#ifdef __cplusplus
extern "C" {
#endif

/* bytes must be 4-aligned and exactly one block. On success *out aliases bytes. */
hashbuf_status hashbuf_block_open(const void *bytes, size_t len,
                                  const hashbuf_block **out);

hashbuf_status hashbuf_data_open(const uint8_t *bytes, uint16_t size,
                                 hashbuf_type type, uint16_t stride,
                                 hashbuf_data *out);
hashbuf_status hashbuf_table_open(const uint8_t *bytes, uint16_t size,
                                  uint8_t nesting_depth, uint16_t struct_id,
                                  hashbuf_table *out);
/* as_block: at least 2 links, descent_depth <= DESCENT_DEPTH_MAX - 1.
 * embedded: at least 1 link, descent_depth <= DESCENT_DEPTH_MAX. */
hashbuf_status hashbuf_links_open(const uint8_t *bytes, uint16_t size,
                                  hashbuf_type leaf_type, uint8_t descent_depth,
                                  bool as_block, hashbuf_links *out);

hashbuf_status hashbuf_block_decode(const hashbuf_block *block,
                                    hashbuf_array *out);
hashbuf_status hashbuf_block_decode_data(const hashbuf_block *block,
                                         hashbuf_data *out);
hashbuf_status hashbuf_block_decode_table(const hashbuf_block *block,
                                          hashbuf_table *out);
hashbuf_status hashbuf_block_decode_links(const hashbuf_block *block,
                                          hashbuf_links *out);

/* Index past entry_count, and a NULL entry, yield type NULL.
 * A DATA arm has stride 0. A LINKS arm has leaf_type NULL and
 * descent_depth DESCENT_DEPTH_MAX. A nested TABLE has struct_id unspecified. */
hashbuf_status hashbuf_table_get(const hashbuf_table *table, uint16_t index,
                                 hashbuf_array *out);

hashbuf_status hashbuf_table_get_data(const hashbuf_table *table, uint16_t index,
                                      uint16_t stride, hashbuf_data *out);
hashbuf_status hashbuf_table_get_table(const hashbuf_table *table,
                                       uint16_t index, uint16_t struct_id,
                                       hashbuf_table *out);
hashbuf_status hashbuf_table_get_links(const hashbuf_table *table,
                                       uint16_t index, hashbuf_type leaf_type,
                                       hashbuf_links *out);

#ifdef __cplusplus
}
#endif
