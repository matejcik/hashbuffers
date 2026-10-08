#include "hashbuf_build.h"

#include <string.h>

static hashbuf_status hb_need_out(uint8_t *out, size_t out_cap, size_t total,
                                  size_t align) {
    if (out_cap < total) {
        return HASHBUF_ERR_NO_SPACE;
    }
    if (total != 0 && !hb_aligned(out, align)) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    return HASHBUF_OK;
}

hashbuf_status hashbuf_data_block_encode(unsigned align, uint16_t stride,
                                         const uint8_t *data, size_t size,
                                         uint8_t *out, size_t out_cap,
                                         size_t *out_size) {
    hashbuf_type type = hashbuf_data_type_for_align(align);
    hashbuf_block *block;
    hashbuf_entry entry;
    hashbuf_status status;
    size_t total;

    if (type == HASHBUF_TYPE_NULL) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    if (stride == 0 || stride > HASHBUF_SIZE_MAX || stride % align != 0) {
        return HASHBUF_ERR_BAD_STRIDE;
    }
    if (size % stride != 0 || (size != 0 && data == NULL)) {
        return size % stride != 0 ? HASHBUF_ERR_BAD_STRIDE : HASHBUF_ERR_BAD_ARGUMENT;
    }
    if (size > HASHBUF_SIZE_MAX) {
        return HASHBUF_ERR_BAD_SIZE;
    }
    total = HASHBUF_HEADER_SIZE + size;
    status = hb_need_out(out, out_cap, total, 4);
    if (status != HASHBUF_OK) {
        return status;
    }

    block = (hashbuf_block *)out;
    entry.type = type;
    entry.value = (uint16_t)size;
    block->entry = hashbuf_entry_encode(entry);
    block->metadata = stride;
    if (size != 0) {
        memcpy(block->data, data, size);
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
    hashbuf_block *block;
    hashbuf_entry entry;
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
    if (size > HASHBUF_SIZE_MAX) {
        return HASHBUF_ERR_BAD_SIZE;
    }
    total = HASHBUF_HEADER_SIZE + size;
    status = hb_need_out(out, out_cap, total, 4);
    if (status != HASHBUF_OK) {
        return status;
    }

    block = (hashbuf_block *)out;
    entry.type = HASHBUF_TYPE_LINKS;
    entry.value = (uint16_t)size;
    block->entry = hashbuf_entry_encode(entry);
    block->metadata = (uint16_t)(((uint16_t)leaf_type << HASHBUF_VALUE_BITS) |
                                 ((uint16_t)descent_depth << 10));
    for (i = 0; i < count; i++) {
        hb_link *dst = (hb_link *)(block->data + i * HASHBUF_LINK_SIZE);
        memcpy(dst->digest, links[i].digest, 32);
        dst->limit = links[i].limit;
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
    size_t cursor = heap_start;
    size_t total;
    size_t i;
    size_t pos;
    hb_u16 *entries;
    hashbuf_status status;

    if (count != 0 && items == NULL) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    if (heap_start > HASHBUF_SIZE_MAX) {
        return HASHBUF_ERR_BAD_TABLE;
    }

    for (i = 0; i < count; i++) {
        unsigned align;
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
        align = hashbuf_type_align(items[i].type);
        if (hashbuf_type_is_data(items[i].type) && items[i].size % align != 0) {
            return HASHBUF_ERR_BAD_TABLE;
        }
        cursor = hashbuf_align_up(cursor, align) + items[i].size;
        if (cursor > HASHBUF_SIZE_MAX) {
            return HASHBUF_ERR_BAD_TABLE;
        }
    }
    total = cursor;
    status = hb_need_out(out, out_cap, total, 4);
    if (status != HASHBUF_OK) {
        return status;
    }
    if (total == 0) {
        if (out_size != NULL) {
            *out_size = 0;
        }
        return HASHBUF_OK;
    }

    entries = (hb_u16 *)out;
    cursor = heap_start;
    for (i = 0; i < count; i++) {
        unsigned align = hashbuf_type_align(items[i].type);
        hashbuf_entry entry;
        entry.type = items[i].type;
        entry.value = (uint16_t)cursor;
        entries[i] = hashbuf_entry_encode(entry);
        cursor = hashbuf_align_up(cursor, align) + items[i].size;
    }

    pos = heap_start;
    for (i = 0; i < count; i++) {
        unsigned align = hashbuf_type_align(items[i].type);
        size_t start = hashbuf_align_up(pos, align);
        while (pos < start) {
            out[pos++] = 0;
        }
        if (items[i].size != 0) {
            memcpy(out + pos, items[i].data, items[i].size);
        }
        pos += items[i].size;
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
    hashbuf_block *block;
    hashbuf_entry entry;

    if (hashbuf_struct_id_reserved(struct_id)) {
        return HASHBUF_ERR_BAD_TABLE;
    }
    if (out_cap < HASHBUF_HEADER_SIZE) {
        return HASHBUF_ERR_NO_SPACE;
    }
    if (!hb_aligned(out, 4)) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    status = hashbuf_table_array_encode(items, count, out + HASHBUF_HEADER_SIZE,
                                        out_cap - HASHBUF_HEADER_SIZE, &array_size);
    if (status != HASHBUF_OK) {
        return status;
    }
    if (array_size > HASHBUF_SIZE_MAX) {
        return HASHBUF_ERR_BAD_SIZE;
    }

    block = (hashbuf_block *)out;
    entry.type = HASHBUF_TYPE_TABLE;
    entry.value = (uint16_t)array_size;
    block->entry = hashbuf_entry_encode(entry);
    block->metadata = struct_id;
    if (out_size != NULL) {
        *out_size = HASHBUF_HEADER_SIZE + array_size;
    }
    return HASHBUF_OK;
}
