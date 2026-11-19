#include "hashbuf_read.h"

#include <string.h>

static void hb_require(hashbuf_status status) {
  if (status != HASHBUF_OK) {
    hashbuf_panic(status);
  }
}

static hashbuf_status hb_data_bounds(const uint8_t *data, size_t size,
                                     hashbuf_type type, uint16_t stride) {
  unsigned align;

  if (!hashbuf_type_is_data(type)) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  align = hashbuf_type_align(type);
  if (stride != 0 && (stride % align != 0 || size % stride != 0)) {
    return HASHBUF_ERR_BAD_STRIDE;
  }
  if (size != 0 && !hb_aligned(data, align)) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  return HASHBUF_OK;
}

static hashbuf_status hb_validate_data(const uint8_t *data, size_t size,
                                       hashbuf_type type, uint16_t stride) {
  unsigned align;

  if (!hashbuf_type_is_data(type)) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  align = hashbuf_type_align(type);
  if (stride == 0 || stride > HASHBUF_SIZE_MAX || stride % align != 0) {
    return HASHBUF_ERR_BAD_STRIDE;
  }
  if (size % stride != 0) {
    return HASHBUF_ERR_BAD_STRIDE;
  }
  if (size > HASHBUF_SIZE_MAX) {
    return HASHBUF_ERR_BAD_SIZE;
  }
  if (size != 0 && !hb_aligned(data, align)) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  return HASHBUF_OK;
}

static hashbuf_status hb_links_bounds(const uint8_t *data, size_t size) {
  if (size % HASHBUF_LINK_SIZE != 0) {
    return HASHBUF_ERR_BAD_LINKS;
  }
  if (size != 0 && !hb_aligned(data, 4)) {
    return HASHBUF_ERR_BAD_LINKS;
  }
  return HASHBUF_OK;
}

static hashbuf_status hb_validate_links(const uint8_t *data, size_t size,
                                        size_t min_links) {
  hashbuf_status status = hb_links_bounds(data, size);
  size_t count;
  const hb_link *links;
  uint32_t prev = 0;

  if (status != HASHBUF_OK) {
    return status;
  }
  count = size / HASHBUF_LINK_SIZE;
  if (count < min_links) {
    return HASHBUF_ERR_BAD_LINKS;
  }
  links = (const hb_link *)data;
  for (size_t i = 0; i < count; i++) {
    uint32_t limit = links[i].limit;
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
  if (size < 2 || !hb_aligned(data, 4)) {
    return HASHBUF_ERR_BAD_TABLE;
  }
  heap_start = hashbuf_entry_decode(((const hb_u16 *)data)[0]).value;
  if (heap_start < 2 || heap_start > size || (heap_start % 2) != 0) {
    return HASHBUF_ERR_BAD_TABLE;
  }
  return HASHBUF_OK;
}

static hashbuf_status hb_validate_table(const uint8_t *data, size_t size,
                                        unsigned nesting_depth) {
  hashbuf_status status = hb_table_bounds(data, size);
  const hb_u16 *entries;
  uint16_t heap_start;
  size_t count;

  if (status != HASHBUF_OK) {
    return status;
  }
  if (size == 0) {
    return HASHBUF_OK;
  }

  entries = (const hb_u16 *)data;
  heap_start = hashbuf_entry_decode(entries[0]).value;
  count = heap_start / 2;

  for (size_t i = 0; i < count; i++) {
    hashbuf_entry this_entry = hashbuf_entry_decode(entries[i]);
    if (!hashbuf_type_is_valid_entry(this_entry.type)) {
      return HASHBUF_ERR_BAD_TYPE;
    }

    hashbuf_entry next_entry;
    if (i + 1 < count) {
      next_entry = hashbuf_entry_decode(entries[i + 1]);
    } else {
      next_entry = (hashbuf_entry){
          .type = HASHBUF_TYPE_NULL,
          .value = size,
      };
    }
    unsigned align = hashbuf_type_align(this_entry.type);
    size_t start = hashbuf_align_up(this_entry.value, align);
    size_t end = next_entry.value;

    if (start > end || end > size) {
      return HASHBUF_ERR_BAD_TABLE;
    }

    if (this_entry.type == HASHBUF_TYPE_NULL) {
      if (start != end) {
        return HASHBUF_ERR_BAD_TABLE;
      }
      continue;
    }

    const uint8_t *const span = data + start;
    size_t span_size = end - start;

    switch (this_entry.type) {
    case HASHBUF_TYPE_DATA1:
    case HASHBUF_TYPE_DATA2:
    case HASHBUF_TYPE_DATA4:
      if (span_size % align != 0) {
        return HASHBUF_ERR_BAD_TABLE;
      }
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
                         hashbuf_type type, uint16_t stride) {
  out->type = type;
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
  out->entries = (const hb_u16 *)bytes;
  out->entry_count =
      (uint16_t)(hashbuf_entry_decode(out->entries[0]).value / 2);
}

static void hb_links_fill(hashbuf_links *out, const uint8_t *bytes,
                          uint16_t size, hashbuf_type leaf_type,
                          uint8_t descent_depth) {
  out->type = HASHBUF_TYPE_LINKS;
  out->links = size == 0 ? NULL : (const hb_link *)bytes;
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
  const uint8_t *base;
  hashbuf_entry entry;
  size_t start;
  size_t end;

  if (table == NULL || table->type != HASHBUF_TYPE_TABLE) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (table->entry_count != 0 &&
      (table->entries == NULL || !hb_aligned(table->entries, 4) ||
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

  base = (const uint8_t *)table->entries;
  entry = hashbuf_entry_decode(table->entries[index]);
  start = hashbuf_align_up(entry.value, hashbuf_type_align(entry.type));
  end = (index + 1u < table->entry_count)
            ? hashbuf_entry_decode(table->entries[index + 1u]).value
            : table->size;

  if (start > end || end > table->size) {
    hashbuf_panic(HASHBUF_ERR_BAD_TABLE);
  }

  span->entry = entry;
  span->data = base + start;
  span->size = (uint16_t)(end - start);
  return HASHBUF_OK;
}

static void hb_absent(hashbuf_type *type) { *type = HASHBUF_TYPE_NULL; }

hashbuf_status hashbuf_block_open(const void *bytes, size_t len,
                                  const hashbuf_block **out) {
  const hashbuf_block *block;
  hashbuf_entry entry;

  if (out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  if (len < HASHBUF_HEADER_SIZE) {
    return HASHBUF_ERR_TRUNCATED;
  }
  if (len > HASHBUF_BLOCK_MAX) {
    return HASHBUF_ERR_TOO_LARGE;
  }
  if (!hb_aligned(bytes, 4)) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }

  block = (const hashbuf_block *)bytes;
  entry = hashbuf_entry_decode(block->entry);
  if (!hashbuf_type_is_valid_block(entry.type)) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if (entry.value > HASHBUF_SIZE_MAX) {
    return HASHBUF_ERR_BAD_SIZE;
  }
  if (len != HASHBUF_HEADER_SIZE + entry.value) {
    return HASHBUF_ERR_BAD_SIZE;
  }
  *out = block;
  return HASHBUF_OK;
}

hashbuf_status hashbuf_data_open(const uint8_t *bytes, uint16_t size,
                                 hashbuf_type type, uint16_t stride,
                                 hashbuf_data *out) {
  hashbuf_status status;

  if (out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  status = hb_validate_data(bytes, size, type, stride);
  if (status != HASHBUF_OK) {
    return status;
  }
  hb_data_fill(out, bytes, size, type, stride);
  return HASHBUF_OK;
}

void hashbuf_data_open_trusted(const uint8_t *bytes, uint16_t size,
                               hashbuf_type type, uint16_t stride,
                               hashbuf_data *out) {
  if (out == NULL) {
    hashbuf_panic(HASHBUF_ERR_BAD_ARGUMENT);
  }
  hb_require(hb_data_bounds(bytes, size, type, stride));
  hb_data_fill(out, bytes, size, type, stride);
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
  hashbuf_entry entry;

  if (block == NULL || out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  entry = hashbuf_entry_decode(block->entry);
  if (!hashbuf_type_is_data(entry.type)) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if ((block->metadata >> HASHBUF_VALUE_BITS) != 0) {
    return HASHBUF_ERR_BAD_STRIDE;
  }
  return hashbuf_data_open(block->data, entry.value, entry.type,
                           hashbuf_data_stride(block->metadata), out);
}

hashbuf_status hashbuf_block_decode_table(const hashbuf_block *block,
                                          hashbuf_table *out) {
  hashbuf_entry entry;

  if (block == NULL || out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  entry = hashbuf_entry_decode(block->entry);
  if (entry.type != HASHBUF_TYPE_TABLE) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if (hashbuf_struct_id_reserved(block->metadata)) {
    return HASHBUF_ERR_BAD_TABLE;
  }
  return hashbuf_table_open(block->data, entry.value, HASHBUF_NESTING_DEPTH_MAX,
                            block->metadata, out);
}

hashbuf_status hashbuf_block_decode_links(const hashbuf_block *block,
                                          hashbuf_links *out) {
  hashbuf_entry entry;
  hashbuf_type leaf_type;
  uint8_t descent;

  if (block == NULL || out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  entry = hashbuf_entry_decode(block->entry);
  if (entry.type != HASHBUF_TYPE_LINKS) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  if ((block->metadata & 0x3ffu) != 0) {
    return HASHBUF_ERR_BAD_LINKS;
  }
  leaf_type = hashbuf_links_leaf_type(block->metadata);
  descent = hashbuf_links_descent_depth(block->metadata);
  return hashbuf_links_open(block->data, entry.value, leaf_type, descent, true,
                            out);
}

hashbuf_status hashbuf_block_decode(const hashbuf_block *block,
                                    hashbuf_array *out) {
  hashbuf_type type;

  if (block == NULL || out == NULL) {
    return HASHBUF_ERR_BAD_ARGUMENT;
  }
  type = hashbuf_block_type(block);
  switch (type) {
  case HASHBUF_TYPE_DATA1:
  case HASHBUF_TYPE_DATA2:
  case HASHBUF_TYPE_DATA4:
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
    hb_absent(&out->type);
    return HASHBUF_OK;
  case HASHBUF_TYPE_DATA1:
  case HASHBUF_TYPE_DATA2:
  case HASHBUF_TYPE_DATA4:
    hashbuf_data_open_trusted(span.data, span.size, span.entry.type, 0,
                              &out->data);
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
  if (!hashbuf_type_is_data(span.entry.type)) {
    return HASHBUF_ERR_BAD_TYPE;
  }
  /* Stride is not on the wire, so this is the validating open. */
  return hashbuf_data_open(span.data, span.size, span.entry.type, stride, out);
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
