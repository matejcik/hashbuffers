#include "hashbuf_build.h"

#include <string.h>

static hashbuf_status hb_need_out(const uint8_t *out, size_t out_cap,
                                  size_t total) {
    if (out_cap < total) {
        return HASHBUF_ERR_NO_SPACE;
    }
    if (total != 0 && out == NULL) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    return HASHBUF_OK;
}

static void hb_write_header(uint8_t *out, hashbuf_type type, size_t size,
                            uint16_t metadata) {
    hashbuf_entry entry;
    entry.type = type;
    entry.value = (uint16_t)size;
    hb_wr_u16(out, hashbuf_entry_encode(entry));
    hb_wr_u16(out + 2, metadata);
}

hashbuf_status hashbuf_data_block_encode(uint16_t stride, const uint8_t *data,
                                         size_t size, uint8_t *out,
                                         size_t out_cap, size_t *out_size) {
    hashbuf_status status;
    size_t total;

    if (stride == 0 || stride > HASHBUF_SIZE_MAX || size % stride != 0) {
        return HASHBUF_ERR_BAD_STRIDE;
    }
    if (size != 0 && data == NULL) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    if (size > HASHBUF_SIZE_MAX) {
        return HASHBUF_ERR_BAD_SIZE;
    }
    total = HASHBUF_HEADER_SIZE + size;
    status = hb_need_out(out, out_cap, total);
    if (status != HASHBUF_OK) {
        return status;
    }

    hb_write_header(out, HASHBUF_TYPE_DATA, size, stride);
    if (size != 0) {
        memcpy(out + HASHBUF_HEADER_SIZE, data, size);
    }
    if (out_size != NULL) {
        *out_size = total;
    }
    return HASHBUF_OK;
}

hashbuf_status hashbuf_links_block_encode(hashbuf_type leaf_type,
                                          uint8_t descent_depth,
                                          const hashbuf_link *links, size_t count,
                                          uint8_t *out, size_t out_cap,
                                          size_t *out_size) {
    size_t size;
    size_t total;
    size_t i;
    uint32_t prev;
    hashbuf_status status;

    if (!hashbuf_type_is_valid_leaf(leaf_type)) {
        return HASHBUF_ERR_BAD_LEAF_TYPE;
    }
    if (descent_depth > HASHBUF_DESCENT_DEPTH_MAX - 1) {
        return HASHBUF_ERR_BAD_DESCENT_DEPTH;
    }
    if (count < 2 || count > HASHBUF_LINKS_PER_BLOCK || links == NULL) {
        return HASHBUF_ERR_BAD_LINKS;
    }
    prev = 0;
    for (i = 0; i < count; i++) {
        if (links[i].limit <= prev) {
            return HASHBUF_ERR_BAD_LINKS;
        }
        prev = links[i].limit;
    }

    size = count * HASHBUF_LINK_SIZE;
    total = HASHBUF_HEADER_SIZE + size;
    status = hb_need_out(out, out_cap, total);
    if (status != HASHBUF_OK) {
        return status;
    }

    hb_write_header(out, HASHBUF_TYPE_LINKS, size,
                    (uint16_t)(((uint16_t)leaf_type << HASHBUF_VALUE_BITS) |
                               ((uint16_t)descent_depth << 10)));
    for (i = 0; i < count; i++) {
        uint8_t *dst = out + HASHBUF_HEADER_SIZE + i * HASHBUF_LINK_SIZE;
        memcpy(dst, links[i].digest, HASHBUF_DIGEST_SIZE);
        hb_wr_u32(dst + HASHBUF_DIGEST_SIZE, links[i].limit);
    }
    if (out_size != NULL) {
        *out_size = total;
    }
    return HASHBUF_OK;
}

hashbuf_status hashbuf_table_array_encode(const hashbuf_table_item *items,
                                          size_t count, uint8_t *out,
                                          size_t out_cap, size_t *out_size) {
    size_t heap_start = 2 * count;
    size_t total = heap_start;
    size_t cursor;
    size_t i;
    hashbuf_status status;

    if (count != 0 && items == NULL) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    if (heap_start > HASHBUF_SIZE_MAX) {
        return HASHBUF_ERR_BAD_TABLE;
    }

    for (i = 0; i < count; i++) {
        if (!hashbuf_type_is_valid_entry(items[i].type)) {
            return HASHBUF_ERR_BAD_TYPE;
        }
        if (items[i].type == HASHBUF_TYPE_NULL) {
            if (items[i].size != 0) {
                return HASHBUF_ERR_BAD_TABLE;
            }
        } else if (items[i].size != 0 && items[i].data == NULL) {
            return HASHBUF_ERR_BAD_ARGUMENT;
        }
        total += items[i].size;
        if (total > HASHBUF_SIZE_MAX) {
            return HASHBUF_ERR_BAD_TABLE;
        }
    }
    status = hb_need_out(out, out_cap, total);
    if (status != HASHBUF_OK) {
        return status;
    }

    cursor = heap_start;
    for (i = 0; i < count; i++) {
        hashbuf_entry entry;
        entry.type = items[i].type;
        entry.value = (uint16_t)cursor;
        hb_wr_u16(out + 2 * i, hashbuf_entry_encode(entry));
        if (items[i].size != 0) {
            memcpy(out + cursor, items[i].data, items[i].size);
        }
        cursor += items[i].size;
    }

    if (out_size != NULL) {
        *out_size = total;
    }
    return HASHBUF_OK;
}

hashbuf_status hashbuf_table_block_encode(const hashbuf_table_item *items,
                                          size_t count, uint16_t struct_id,
                                          uint8_t *out, size_t out_cap,
                                          size_t *out_size) {
    size_t array_size = 0;
    hashbuf_status status;

    if (hashbuf_struct_id_reserved(struct_id)) {
        return HASHBUF_ERR_BAD_TABLE;
    }
    if (out_cap < HASHBUF_HEADER_SIZE) {
        return HASHBUF_ERR_NO_SPACE;
    }
    if (out == NULL) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    status = hashbuf_table_array_encode(items, count, out + HASHBUF_HEADER_SIZE,
                                        out_cap - HASHBUF_HEADER_SIZE, &array_size);
    if (status != HASHBUF_OK) {
        return status;
    }

    hb_write_header(out, HASHBUF_TYPE_TABLE, array_size, struct_id);
    if (out_size != NULL) {
        *out_size = HASHBUF_HEADER_SIZE + array_size;
    }
    return HASHBUF_OK;
}
