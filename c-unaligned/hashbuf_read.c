#include "hashbuf_read.h"

#include <string.h>

static void hb_require(hashbuf_status status) {
  if (status != HASHBUF_OK) {
    hashbuf_panic(status);
  }
}

static hashbuf_status hb_data_bounds(const uint8_t *data, size_t size,
                                     uint16_t stride) {
  if (size != 0 && data == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (stride != 0 && size % stride != 0) {
    return HASHBUF_ERR_BAD_STRIDE;
  }
  return HASHBUF_OK;
}

static hashbuf_status hb_validate_data(const uint8_t *data, size_t size,
                                       uint16_t stride) {
  if (stride == 0 || stride > HASHBUF_SIZE_MAX || size % stride != 0) {
    return HASHBUF_ERR_BAD_STRIDE;
  }
  if (size > HASHBUF_SIZE_MAX) {
    return HASHBUF_ERR_BAD_SIZE;
  }
  if (size != 0 && data == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  return HASHBUF_OK;
}

static hashbuf_status hb_links_bounds(const uint8_t *data, size_t size) {
  if (size % HASHBUF_LINK_SIZE != 0) {
    return HASHBUF_ERR_BAD_LINKS;
  }
  if (size != 0 && data == NULL) {
    return HASHBUF_ERR_BAD_LINKS;
  }
  return HASHBUF_OK;
}

static hashbuf_status hb_validate_links(const uint8_t *data, size_t size,
                                        size_t min_links) {
  hashbuf_status status = hb_links_bounds(data, size);
  size_t count;
  uint32_t prev = 0;

  if (status != HASHBUF_OK) {
    return status;
  }
  count = size / HASHBUF_LINK_SIZE;
  if (count < min_links) {
    return HASHBUF_ERR_BAD_LINKS;
  }
  for (size_t i = 0; i < count; i++) {
    uint32_t limit =
        hb_rd_u32(data + i * HASHBUF_LINK_SIZE + HASHBUF_DIGEST_SIZE);
    if (limit <= prev) {
      return HASHBUF_ERR_BAD_LINKS;
    }
    prev = limit;
  }
  return HASHBUF_OK;
}

static hashbuf_status hb_table_bounds(const uint8_t *data, size_t size) {
  uint16_t heap_start;

  if (size == 0) {
    return HASHBUF_OK;
  }
  if (size < 2 || data == NULL) {
    return HASHBUF_ERR_BAD_TABLE;
  }
  heap_start = hashbuf_entry_read(data).value;
  if (heap_start < 2 || heap_start > size || (heap_start % 2) != 0) {
    return HASHBUF_ERR_BAD_TABLE;
  }
  return HASHBUF_OK;
}

static hashbuf_status hb_validate_table(const uint8_t *data, size_t size,
                                        unsigned nesting_depth) {
  hashbuf_status status = hb_table_bounds(data, size);
  size_t count;

  if (status != HASHBUF_OK) {
    return status;
  }
  if (size == 0) {
    return HASHBUF_OK;
  }

  count = hashbuf_entry_read(data).value / 2;

  for (size_t i = 0; i < count; i++) {
    hashbuf_entry this_entry = hashbuf_entry_read(data + 2 * i);
    if (!hashbuf_type_is_valid_entry(this_entry.type)) {
      return HASHBUF_ERR_BAD_TYPE;
    }

    size_t start = this_entry.value;
    size_t end =
        (i + 1 < count) ? hashbuf_entry_read(data + 2 * (i + 1)).value : size;

    if (start > end || end > size) {
      return HASHBUF_ERR_BAD_TABLE;
    }

    const uint8_t *const span = data + start;
    size_t span_size = end - start;

    switch (this_entry.type) {
    case HASHBUF_TYPE_NULL:
      if (span_size != 0) {
        return HASHBUF_ERR_BAD_TABLE;
      }
      break;
    case HASHBUF_TYPE_DATA:
      /* Stride is schema-only for embedded DATA; nothing to check here. */
      break;
    case HASHBUF_TYPE_TABLE:
      if (nesting_depth == 0) {
        return HASHBUF_ERR_NESTING_DEPTH;
      }
      status = hb_validate_table(span, span_size, nesting_depth - 1);
      if (status != HASHBUF_OK) {
        return status;
      }
      break;
    case HASHBUF_TYPE_LINKS:
      status = hb_validate_links(span, span_size, 1);
      if (status != HASHBUF_OK) {
        return status;
      }
      break;
    default:
      return HASHBUF_ERR_BAD_TYPE;
    }
  }
  return HASHBUF_OK;
}

static void hb_data_fill(hashbuf_data *out, const uint8_t *bytes, uint16_t size,
                         uint16_t stride) {
  out->type = HASHBUF_TYPE_DATA;
  out->data = size == 0 ? NULL : bytes;
  out->size = size;
  out->stride = stride;
}

static void hb_table_fill(hashbuf_table *out, const uint8_t *bytes,
                          uint16_t size, uint8_t nesting_depth,
                          uint16_t struct_id) {
  out->type = HASHBUF_TYPE_TABLE;
  out->size = size;
  out->nesting_depth = nesting_depth;
  out->struct_id = struct_id;
  if (size == 0) {
    out->entries = NULL;
    out->entry_count = 0;
    return;
  }
  out->entries = bytes;
  out->entry_count = (uint16_t)(hashbuf_entry_read(bytes).value / 2);
}

static void hb_links_fill(hashbuf_links *out, const uint8_t *bytes,
                          uint16_t size, hashbuf_type leaf_type,
                          uint8_t descent_depth) {
  out->type = HASHBUF_TYPE_LINKS;
  out->links = size == 0 ? NULL : bytes;
  out->link_count = (uint16_t)(size / HASHBUF_LINK_SIZE);
  out->leaf_type = leaf_type;
  out->descent_depth = descent_depth;
}

typedef struct hb_span {
  hashbuf_entry entry;
  const uint8_t *data;
  uint16_t size;
} hb_span;

static hashbuf_status hb_table_span(const hashbuf_table *table, uint16_t index,
                                    hb_span *span) {
  hashbuf_entry entry;
  size_t start;
  size_t end;

  if (table == NULL || table->type != HASHBUF_TYPE_TABLE) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (table->entry_count != 0 &&
      (table->entries == NULL ||
       (size_t)table->entry_count * 2u > table->size)) {
    hashbuf_panic(HASHBUF_ERR_BAD_TABLE);
  }
  if (index >= table->entry_count) {
    span->entry.type = HASHBUF_TYPE_NULL;
    span->entry.value = 0;
    span->data = NULL;
    span->size = 0;
    return HASHBUF_OK;
  }

  entry = hashbuf_table_entry(table, index);
  start = entry.value;
  end = (index + 1u < table->entry_count)
            ? hashbuf_table_entry(table, (uint16_t)(index + 1u)).value
            : table->size;

  if (start > end || end > table->size) {
    hashbuf_panic(HASHBUF_ERR_BAD_TABLE);
  }

  span->entry = entry;
  span->data = table->entries + start;
  span->size = (uint16_t)(end - start);
  return HASHBUF_OK;
}

hashbuf_status hashbuf_block_open(const void *bytes, size_t len,
                                  hashbuf_block *out) {
  const uint8_t *p = (const uint8_t *)bytes;
  hashbuf_entry entry;

  if (out == NULL || bytes == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (len < HASHBUF_HEADER_SIZE) {
    return HASHBUF_ERR_TRUNCATED;
  }
  if (len > HASHBUF_BLOCK_MAX) {
    return HASHBUF_ERR_TOO_LARGE;
  }

  entry = hashbuf_entry_read(p);
  if (!hashbuf_type_is_valid_block(entry.type)) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if (entry.value > HASHBUF_SIZE_MAX) {
    return HASHBUF_ERR_BAD_SIZE;
  }
  if (len != HASHBUF_HEADER_SIZE + entry.value) {
    return HASHBUF_ERR_BAD_SIZE;
  }
  out->bytes = p;
  out->entry = entry;
  out->metadata = hb_rd_u16(p + 2);
  return HASHBUF_OK;
}

hashbuf_status hashbuf_data_open(const uint8_t *bytes, uint16_t size,
                                 uint16_t stride, hashbuf_data *out) {
  hashbuf_status status;

  if (out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  status = hb_validate_data(bytes, size, stride);
  if (status != HASHBUF_OK) {
    return status;
  }
  hb_data_fill(out, bytes, size, stride);
  return HASHBUF_OK;
}

void hashbuf_data_open_trusted(const uint8_t *bytes, uint16_t size,
                               uint16_t stride, hashbuf_data *out) {
  if (out == NULL) {
    hashbuf_panic(HASHBUF_ERR_BAD_ARGUMENT);
  }
  hb_require(hb_data_bounds(bytes, size, stride));
  hb_data_fill(out, bytes, size, stride);
}

hashbuf_status hashbuf_table_open(const uint8_t *bytes, uint16_t size,
                                  uint8_t nesting_depth, uint16_t struct_id,
                                  hashbuf_table *out) {
  hashbuf_status status;

  if (out == NULL || nesting_depth > HASHBUF_NESTING_DEPTH_MAX) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (size > HASHBUF_SIZE_MAX) {
    return HASHBUF_ERR_BAD_SIZE;
  }
  status = hb_validate_table(bytes, size, nesting_depth);
  if (status != HASHBUF_OK) {
    return status;
  }
  hb_table_fill(out, bytes, size, nesting_depth, struct_id);
  return HASHBUF_OK;
}

void hashbuf_table_open_trusted(const uint8_t *bytes, uint16_t size,
                                uint8_t nesting_depth, uint16_t struct_id,
                                hashbuf_table *out) {
  if (out == NULL) {
    hashbuf_panic(HASHBUF_ERR_BAD_ARGUMENT);
  }
  hb_require(hb_table_bounds(bytes, size));
  hb_table_fill(out, bytes, size, nesting_depth, struct_id);
}

hashbuf_status hashbuf_links_open(const uint8_t *bytes, uint16_t size,
                                  hashbuf_type leaf_type, uint8_t descent_depth,
                                  bool as_block, hashbuf_links *out) {
  hashbuf_status status;
  size_t min_links;
  uint8_t depth_max;

  if (out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (!hashbuf_type_is_valid_leaf(leaf_type)) {
    return HASHBUF_ERR_BAD_LEAF_TYPE;
  }
  depth_max = as_block ? (uint8_t)(HASHBUF_DESCENT_DEPTH_MAX - 1)
                       : HASHBUF_DESCENT_DEPTH_MAX;
  if (descent_depth > depth_max) {
    return HASHBUF_ERR_BAD_DESCENT_DEPTH;
  }
  if (size > HASHBUF_SIZE_MAX) {
    return HASHBUF_ERR_BAD_SIZE;
  }
  min_links = as_block ? 2 : 1;
  status = hb_validate_links(bytes, size, min_links);
  if (status != HASHBUF_OK) {
    return status;
  }

  hb_links_fill(out, bytes, size, leaf_type, descent_depth);
  return HASHBUF_OK;
}

void hashbuf_links_open_trusted(const uint8_t *bytes, uint16_t size,
                                hashbuf_type leaf_type, uint8_t descent_depth,
                                hashbuf_links *out) {
  if (out == NULL) {
    hashbuf_panic(HASHBUF_ERR_BAD_ARGUMENT);
  }
  hb_require(hb_links_bounds(bytes, size));
  hb_links_fill(out, bytes, size, leaf_type, descent_depth);
}

hashbuf_status hashbuf_block_decode_data(const hashbuf_block *block,
                                         hashbuf_data *out) {
  if (block == NULL || out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (block->entry.type != HASHBUF_TYPE_DATA) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if ((block->metadata >> HASHBUF_VALUE_BITS) != 0) {
    return HASHBUF_ERR_BAD_STRIDE;
  }
  return hashbuf_data_open(hashbuf_block_payload(block), block->entry.value,
                           hashbuf_data_stride(block->metadata), out);
}

hashbuf_status hashbuf_block_decode_table(const hashbuf_block *block,
                                          hashbuf_table *out) {
  if (block == NULL || out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (block->entry.type != HASHBUF_TYPE_TABLE) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if (hashbuf_struct_id_reserved(block->metadata)) {
    return HASHBUF_ERR_BAD_TABLE;
  }
  return hashbuf_table_open(hashbuf_block_payload(block), block->entry.value,
                            HASHBUF_NESTING_DEPTH_MAX, block->metadata, out);
}

hashbuf_status hashbuf_block_decode_links(const hashbuf_block *block,
                                          hashbuf_links *out) {
  if (block == NULL || out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (block->entry.type != HASHBUF_TYPE_LINKS) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if ((block->metadata & 0x3ffu) != 0) {
    return HASHBUF_ERR_BAD_LINKS;
  }
  return hashbuf_links_open(hashbuf_block_payload(block), block->entry.value,
                            hashbuf_links_leaf_type(block->metadata),
                            hashbuf_links_descent_depth(block->metadata), true,
                            out);
}

hashbuf_status hashbuf_block_decode(const hashbuf_block *block,
                                    hashbuf_array *out) {
  if (block == NULL || out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  switch (block->entry.type) {
  case HASHBUF_TYPE_DATA:
    return hashbuf_block_decode_data(block, &out->data);
  case HASHBUF_TYPE_TABLE:
    return hashbuf_block_decode_table(block, &out->table);
  case HASHBUF_TYPE_LINKS:
    return hashbuf_block_decode_links(block, &out->links);
  default:
    return HASHBUF_ERR_BAD_TYPE;
  }
}

hashbuf_status hashbuf_table_get(const hashbuf_table *table, uint16_t index,
                                 hashbuf_array *out) {
  hb_span span;
  hashbuf_status status;
  uint8_t nesting_depth;

  if (out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  status = hb_table_span(table, index, &span);
  if (status != HASHBUF_OK) {
    return status;
  }
  /* out may alias table, so keep this before clearing out. */
  nesting_depth = table->nesting_depth;

  memset(out, 0, sizeof *out);
  switch (span.entry.type) {
  case HASHBUF_TYPE_NULL:
    out->type = HASHBUF_TYPE_NULL;
    return HASHBUF_OK;
  case HASHBUF_TYPE_DATA:
    hashbuf_data_open_trusted(span.data, span.size, 0, &out->data);
    return HASHBUF_OK;
  case HASHBUF_TYPE_TABLE:
    if (nesting_depth == 0) {
      return HASHBUF_ERR_NESTING_DEPTH;
    }
    hashbuf_table_open_trusted(span.data, span.size,
                               (uint8_t)(nesting_depth - 1),
                               HASHBUF_STRUCT_ID_UNSPECIFIED, &out->table);
    return HASHBUF_OK;
  case HASHBUF_TYPE_LINKS:
    hashbuf_links_open_trusted(span.data, span.size, HASHBUF_TYPE_NULL,
                               HASHBUF_DESCENT_DEPTH_MAX, &out->links);
    return HASHBUF_OK;
  default:
    return HASHBUF_ERR_BAD_TYPE;
  }
}

hashbuf_status hashbuf_table_get_data(const hashbuf_table *table,
                                      uint16_t index, uint16_t stride,
                                      hashbuf_data *out) {
  hb_span span;
  hashbuf_status status;

  if (out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  status = hb_table_span(table, index, &span);
  if (status != HASHBUF_OK) {
    return status;
  }
  if (span.entry.type == HASHBUF_TYPE_NULL) {
    memset(out, 0, sizeof *out);
    out->type = HASHBUF_TYPE_NULL;
    return HASHBUF_OK;
  }
  if (span.entry.type != HASHBUF_TYPE_DATA) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  /* Stride is not on the wire, so this is the validating open. */
  return hashbuf_data_open(span.data, span.size, stride, out);
}

hashbuf_status hashbuf_table_get_table(const hashbuf_table *table,
                                       uint16_t index, uint16_t struct_id,
                                       hashbuf_table *out) {
  hb_span span;
  hashbuf_status status;

  if (out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  status = hb_table_span(table, index, &span);
  if (status != HASHBUF_OK) {
    return status;
  }
  if (span.entry.type == HASHBUF_TYPE_NULL) {
    memset(out, 0, sizeof *out);
    out->type = HASHBUF_TYPE_NULL;
    return HASHBUF_OK;
  }
  if (span.entry.type != HASHBUF_TYPE_TABLE) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if (table->nesting_depth == 0) {
    return HASHBUF_ERR_NESTING_DEPTH;
  }
  hashbuf_table_open_trusted(span.data, span.size,
                             (uint8_t)(table->nesting_depth - 1), struct_id,
                             out);
  return HASHBUF_OK;
}

hashbuf_status hashbuf_table_get_links(const hashbuf_table *table,
                                       uint16_t index, hashbuf_type leaf_type,
                                       hashbuf_links *out) {
  hb_span span;
  hashbuf_status status;

  if (out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (!hashbuf_type_is_valid_leaf(leaf_type)) {
    return HASHBUF_ERR_BAD_LEAF_TYPE;
  }
  status = hb_table_span(table, index, &span);
  if (status != HASHBUF_OK) {
    return status;
  }
  if (span.entry.type == HASHBUF_TYPE_NULL) {
    memset(out, 0, sizeof *out);
    out->type = HASHBUF_TYPE_NULL;
    return HASHBUF_OK;
  }
  if (span.entry.type != HASHBUF_TYPE_LINKS) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if (span.size == 0) {
    return HASHBUF_ERR_BAD_LINKS;
  }
  hashbuf_links_open_trusted(span.data, span.size, leaf_type,
                             HASHBUF_DESCENT_DEPTH_MAX, out);
  return HASHBUF_OK;
}
