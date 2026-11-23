#include "hashbuf_sbr.h"

#include <string.h>

/* ---- helpers ---- */

static void hb_require(hashbuf_status status) {
    if (status != HASHBUF_OK) {
        hashbuf_panic(status);
    }
}

bool hb_sbr_utf8_valid(const uint8_t *p, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = p[i];
        size_t extra;
        uint32_t cp;
        uint32_t min;
        size_t k;

        if (c < 0x80) {
            i++;
            continue;
        }
        if (c >= 0xC2 && c <= 0xDF) {
            extra = 1;
            cp = c & 0x1Fu;
            min = 0x80;
        } else if (c >= 0xE0 && c <= 0xEF) {
            extra = 2;
            cp = c & 0x0Fu;
            min = 0x800;
        } else if (c >= 0xF0 && c <= 0xF4) {
            extra = 3;
            cp = c & 0x07u;
            min = 0x10000;
        } else {
            return false;
        }
        if (n - i - 1 < extra) {
            return false;
        }
        for (k = 1; k <= extra; k++) {
            if ((p[i + k] & 0xC0u) != 0x80u) {
                return false;
            }
            cp = (cp << 6) | (p[i + k] & 0x3Fu);
        }
        if (cp < min || cp > 0x10FFFFu || (cp >= 0xD800u && cp <= 0xDFFFu)) {
            return false;
        }
        i += extra + 1;
    }
    return true;
}

static uint64_t hb_load_uint(const uint8_t *p, size_t n) {
    uint64_t w = 0;
    size_t i;
    for (i = 0; i < n; i++) {
        w |= (uint64_t)p[i] << (8 * i);
    }
    return w;
}

static int64_t hb_load_sint(const uint8_t *p, size_t n) {
    uint64_t w = hb_load_uint(p, n);
    if (n != 0 && n < 8 && (p[n - 1] & 0x80u) != 0) {
        w |= ~(uint64_t)0 << (8 * n);
    }
    {
        int64_t v;
        memcpy(&v, &w, sizeof v);
        return v;
    }
}

static bool hb_enum_known(const hb_sbr_type *t, uint64_t v) {
    uint16_t i;
    for (i = 0; i < t->enum_count; i++) {
        if (t->enum_values[i] == v) {
            return true;
        }
    }
    return false;
}

/* Enums are unsigned, so the compact value is a plain zero-extended load. */
static hashbuf_status hb_check_enum(const hb_sbr_type *t, const uint8_t *p,
                                    size_t n) {
    if (t->open || hb_enum_known(t, hb_load_uint(p, n))) {
        return HASHBUF_OK;
    }
    return HASHBUF_ERR_BAD_ENUM;
}

/* ---- validation ---- */

static hashbuf_status hb_check_value(const hb_sbr_type *t,
                                     const hashbuf_array *a);
static hashbuf_status hb_check_fixed(const hb_sbr_type *t, const uint8_t *p,
                                     size_t size);

static hashbuf_status hb_check_no_links(const hashbuf_table *table) {
    uint16_t i;
    for (i = 0; i < table->entry_count; i++) {
        if (hashbuf_table_entry(table, i).type == HASHBUF_TYPE_LINKS) {
            return HASHBUF_ERR_LINK_UNSUPPORTED;
        }
    }
    return HASHBUF_OK;
}

/* A non-container value held in p[0..n): scalars, bytes, UTF-8. Members use
 * the compact integer form (n up to the width); list elements always have
 * n == width, which passes the same checks. */
static hashbuf_status hb_check_data(const hb_sbr_type *t, const uint8_t *p,
                                    size_t n) {
    switch ((hb_sbr_kind)t->kind) {
    case HB_SBR_UINT:
    case HB_SBR_SINT:
        return n <= t->width ? HASHBUF_OK : HASHBUF_ERR_SCHEMA_MISMATCH;
    case HB_SBR_FLOAT:
        return n == t->width ? HASHBUF_OK : HASHBUF_ERR_SCHEMA_MISMATCH;
    case HB_SBR_BOOL:
        if (n > 1) {
            return HASHBUF_ERR_SCHEMA_MISMATCH;
        }
        return (n == 0 || p[0] <= 1) ? HASHBUF_OK : HASHBUF_ERR_BAD_ENUM;
    case HB_SBR_ENUM:
        if (n > t->width) {
            return HASHBUF_ERR_SCHEMA_MISMATCH;
        }
        return hb_check_enum(t, p, n);
    case HB_SBR_BYTES:
    case HB_SBR_UTF8:
        if (n < t->min_count || n > t->max_count) {
            return HASHBUF_ERR_SCHEMA_MISMATCH;
        }
        if (t->kind == HB_SBR_UTF8 && !hb_sbr_utf8_valid(p, n)) {
            return HASHBUF_ERR_BAD_UTF8;
        }
        return HASHBUF_OK;
    default:
        return HASHBUF_ERR_SCHEMA_MISMATCH;
    }
}

/* A value stored as a DATA element: size is exactly t->fixed_size. */
static hashbuf_status hb_check_fixed(const hb_sbr_type *t, const uint8_t *p,
                                     size_t size) {
    const hb_sbr_type *e = t->elem;
    uint32_t i;
    hashbuf_status st;

    if (t->kind != HB_SBR_LIST) {
        return hb_check_data(t, p, size);
    }
    for (i = 0; i < t->min_count; i++) {
        st = hb_check_fixed(e, p + (size_t)i * e->fixed_size, e->fixed_size);
        if (st != HASHBUF_OK) {
            return st;
        }
    }
    return HASHBUF_OK;
}

static hashbuf_status hb_check_list(const hb_sbr_type *t,
                                    const hashbuf_array *a) {
    const hb_sbr_type *e = t->elem;
    hashbuf_status st;
    uint32_t count;
    uint32_t i;

    if (a->type == HASHBUF_TYPE_DATA) {
        /* Flat form: fixed-size elements packed back to back. */
        if (e->fixed_size == 0 || a->data.size % e->fixed_size != 0) {
            return HASHBUF_ERR_SCHEMA_MISMATCH;
        }
        count = a->data.size / e->fixed_size;
        if (count < t->min_count || count > t->max_count) {
            return HASHBUF_ERR_SCHEMA_MISMATCH;
        }
        for (i = 0; i < count; i++) {
            st = hb_check_fixed(e, a->data.data + (size_t)i * e->fixed_size,
                                e->fixed_size);
            if (st != HASHBUF_OK) {
                return st;
            }
        }
        return HASHBUF_OK;
    }
    if (a->type != HASHBUF_TYPE_TABLE) {
        return a->type == HASHBUF_TYPE_LINKS ? HASHBUF_ERR_LINK_UNSUPPORTED
                                             : HASHBUF_ERR_SCHEMA_MISMATCH;
    }
    /* TABLE form: one non-NULL entry per element. Scalar elements cannot be
     * boxed this way (they must be one DATA array). A fixed-size element
     * (a list or string) is then a DATA entry of exactly its size, which
     * hb_check_value verifies as a flat list or string. */
    if (e->kind <= HB_SBR_ENUM) {
        return HASHBUF_ERR_SCHEMA_MISMATCH;
    }
    st = hb_check_no_links(&a->table);
    if (st != HASHBUF_OK) {
        return st;
    }
    count = a->table.entry_count;
    if (count < t->min_count || count > t->max_count) {
        return HASHBUF_ERR_SCHEMA_MISMATCH;
    }
    for (i = 0; i < count; i++) {
        hashbuf_array sub;
        st = hashbuf_table_get(&a->table, (uint16_t)i, &sub);
        if (st != HASHBUF_OK) {
            return st;
        }
        if (sub.type == HASHBUF_TYPE_NULL) {
            return HASHBUF_ERR_SCHEMA_MISMATCH;
        }
        st = hb_check_value(e, &sub);
        if (st != HASHBUF_OK) {
            return st;
        }
    }
    return HASHBUF_OK;
}

static hashbuf_status hb_check_struct(const hb_sbr_struct *s,
                                      const hashbuf_table *table);
static hashbuf_status hb_check_union(const hb_sbr_union *u,
                                     const hashbuf_table *table);

/* One member or table entry. */
static hashbuf_status hb_check_value(const hb_sbr_type *t,
                                     const hashbuf_array *a) {
    if (a->type == HASHBUF_TYPE_LINKS) {
        return HASHBUF_ERR_LINK_UNSUPPORTED;
    }
    switch ((hb_sbr_kind)t->kind) {
    case HB_SBR_LIST:
        return hb_check_list(t, a);
    case HB_SBR_STRUCT:
        return a->type == HASHBUF_TYPE_TABLE ? hb_check_struct(t->st, &a->table)
                                             : HASHBUF_ERR_SCHEMA_MISMATCH;
    case HB_SBR_UNION:
        return a->type == HASHBUF_TYPE_TABLE ? hb_check_union(t->un, &a->table)
                                             : HASHBUF_ERR_SCHEMA_MISMATCH;
    default:
        if (a->type != HASHBUF_TYPE_DATA) {
            return HASHBUF_ERR_SCHEMA_MISMATCH;
        }
        return hb_check_data(t, a->data.data, a->data.size);
    }
}

static hashbuf_status hb_check_struct(const hb_sbr_struct *s,
                                      const hashbuf_table *table) {
    uint16_t i;
    hashbuf_status st = hb_check_no_links(table);
    if (st != HASHBUF_OK) {
        return st;
    }
    for (i = 0; i < s->member_count; i++) {
        const hb_sbr_member *m = &s->members[i];
        hashbuf_array a;
        st = hashbuf_table_get(table, m->index, &a);
        if (st != HASHBUF_OK) {
            return st;
        }
        if (a.type == HASHBUF_TYPE_NULL) {
            if (m->required) {
                return HASHBUF_ERR_MISSING_REQUIRED;
            }
            continue;
        }
        st = hb_check_value(m->type, &a);
        if (st != HASHBUF_OK) {
            return st;
        }
    }
    return HASHBUF_OK;
}

static hashbuf_status hb_check_union(const hb_sbr_union *u,
                                     const hashbuf_table *table) {
    hashbuf_array tag;
    hashbuf_array payload;
    hashbuf_status st = hb_check_no_links(table);
    uint32_t value;
    uint16_t i;

    if (st != HASHBUF_OK) {
        return st;
    }
    st = hashbuf_table_get(table, 0, &tag);
    if (st != HASHBUF_OK) {
        return st;
    }
    if (tag.type == HASHBUF_TYPE_NULL) {
        return HASHBUF_ERR_MISSING_REQUIRED;
    }
    if (tag.type != HASHBUF_TYPE_DATA || tag.data.size > 4) {
        return HASHBUF_ERR_SCHEMA_MISMATCH;
    }
    value = (uint32_t)hb_load_uint(tag.data.data, tag.data.size);
    for (i = 0; i < u->variant_count; i++) {
        if (u->variants[i].tag == value) {
            break;
        }
    }
    if (i == u->variant_count) {
        return HASHBUF_ERR_BAD_VARIANT;
    }
    st = hashbuf_table_get(table, 1, &payload);
    if (st != HASHBUF_OK) {
        return st;
    }
    if (payload.type == HASHBUF_TYPE_NULL) {
        return HASHBUF_ERR_MISSING_REQUIRED;
    }
    return hb_check_value(u->variants[i].type, &payload);
}

hashbuf_status hb_sbr_open_block(const hb_sbr_struct *st,
                                 const hashbuf_block *block,
                                 hashbuf_table *out) {
    hashbuf_table table;
    hashbuf_status status;

    if (st == NULL || block == NULL || out == NULL) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    status = hashbuf_block_decode_table(block, &table);
    if (status != HASHBUF_OK) {
        return status;
    }
    if (st->struct_id != HASHBUF_STRUCT_ID_UNSPECIFIED &&
        table.struct_id != st->struct_id) {
        return HASHBUF_ERR_BAD_STRUCT_ID;
    }
    status = hb_check_struct(st, &table);
    if (status != HASHBUF_OK) {
        return status;
    }
    *out = table;
    return HASHBUF_OK;
}

hashbuf_status hb_sbr_open(const hb_sbr_struct *st, const void *bytes,
                           size_t len, hashbuf_table *out) {
    hashbuf_block block;
    hashbuf_status status = hashbuf_block_open(bytes, len, &block);
    if (status != HASHBUF_OK) {
        return status;
    }
    return hb_sbr_open_block(st, &block, out);
}

hashbuf_status hb_sbr_root_struct_id(const void *bytes, size_t len,
                                     uint16_t *struct_id) {
    hashbuf_block block;
    hashbuf_table table;
    hashbuf_status status;

    if (struct_id == NULL) {
        return HASHBUF_ERR_BAD_ARGUMENT;
    }
    status = hashbuf_block_open(bytes, len, &block);
    if (status != HASHBUF_OK) {
        return status;
    }
    status = hashbuf_block_decode_table(&block, &table);
    if (status != HASHBUF_OK) {
        return status;
    }
    *struct_id = table.struct_id;
    return HASHBUF_OK;
}

/* ---- accessors ---- */

static bool hb_get_data(const hashbuf_table *t, uint16_t index,
                        hashbuf_span *out) {
    hb_require(hashbuf_table_span(t, index, out));
    if (out->entry.type == HASHBUF_TYPE_NULL) {
        return false;
    }
    if (out->entry.type != HASHBUF_TYPE_DATA) {
        hashbuf_panic(HASHBUF_ERR_SCHEMA_MISMATCH);
    }
    return true;
}

bool hb_sbr_get_u64(const hashbuf_table *t, uint16_t index, uint64_t *out) {
    hashbuf_span d;
    if (!hb_get_data(t, index, &d)) {
        return false;
    }
    *out = hb_load_uint(d.data, d.size);
    return true;
}

bool hb_sbr_get_i64(const hashbuf_table *t, uint16_t index, int64_t *out) {
    hashbuf_span d;
    if (!hb_get_data(t, index, &d)) {
        return false;
    }
    *out = hb_load_sint(d.data, d.size);
    return true;
}

bool hb_sbr_get_f32(const hashbuf_table *t, uint16_t index, float *out) {
    hashbuf_span d;
    if (!hb_get_data(t, index, &d)) {
        return false;
    }
    *out = hb_rd_f32(d.data);
    return true;
}

bool hb_sbr_get_f64(const hashbuf_table *t, uint16_t index, double *out) {
    hashbuf_span d;
    if (!hb_get_data(t, index, &d)) {
        return false;
    }
    *out = hb_rd_f64(d.data);
    return true;
}

bool hb_sbr_get_bytes(const hashbuf_table *t, uint16_t index, hb_slice *out) {
    hashbuf_span d;
    if (!hb_get_data(t, index, &d)) {
        return false;
    }
    out->ptr = d.data;
    out->len = d.size;
    return true;
}

bool hb_sbr_get_table(const hashbuf_table *t, uint16_t index,
                      hashbuf_table *out) {
    hashbuf_array a;
    hb_require(hashbuf_table_get(t, index, &a));
    if (a.type == HASHBUF_TYPE_NULL) {
        return false;
    }
    if (a.type != HASHBUF_TYPE_TABLE) {
        hashbuf_panic(HASHBUF_ERR_SCHEMA_MISMATCH);
    }
    *out = a.table;
    return true;
}

/* The array has been validated against list_type. */
static void hb_list_from_array(const hb_sbr_type *list_type,
                               const hashbuf_array *a, hb_sbr_list *out) {
    memset(out, 0, sizeof *out);
    out->type = list_type;
    if (a->type == HASHBUF_TYPE_DATA) {
        out->is_table = false;
        out->data = a->data.data;
        out->count = list_type->elem->fixed_size == 0
                         ? 0
                         : a->data.size / list_type->elem->fixed_size;
    } else if (a->type == HASHBUF_TYPE_TABLE) {
        out->is_table = true;
        out->table = a->table;
        out->count = a->table.entry_count;
    } else {
        hashbuf_panic(HASHBUF_ERR_SCHEMA_MISMATCH);
    }
}

bool hb_sbr_get_list(const hashbuf_table *t, uint16_t index,
                     const hb_sbr_type *list_type, hb_sbr_list *out) {
    hashbuf_array a;
    hb_require(hashbuf_table_get(t, index, &a));
    if (a.type == HASHBUF_TYPE_NULL) {
        return false;
    }
    hb_list_from_array(list_type, &a, out);
    return true;
}

void hb_sbr_list_empty(const hb_sbr_type *list_type, hb_sbr_list *out) {
    memset(out, 0, sizeof *out);
    out->type = list_type;
    out->count = 0;
}

static void hb_list_bounds(const hb_sbr_list *l, uint32_t i) {
    if (i >= l->count) {
        hashbuf_panic(HASHBUF_ERR_BAD_ARGUMENT);
    }
}

static const uint8_t *hb_list_elem_ptr(const hb_sbr_list *l, uint32_t i) {
    return l->data + (size_t)i * l->type->elem->fixed_size;
}

uint64_t hb_sbr_list_uint(const hb_sbr_list *l, uint32_t i) {
    hb_list_bounds(l, i);
    return hb_load_uint(hb_list_elem_ptr(l, i), l->type->elem->fixed_size);
}

int64_t hb_sbr_list_sint(const hb_sbr_list *l, uint32_t i) {
    hb_list_bounds(l, i);
    return hb_load_sint(hb_list_elem_ptr(l, i), l->type->elem->fixed_size);
}

float hb_sbr_list_f32(const hb_sbr_list *l, uint32_t i) {
    hb_list_bounds(l, i);
    return hb_rd_f32(hb_list_elem_ptr(l, i));
}

double hb_sbr_list_f64(const hb_sbr_list *l, uint32_t i) {
    hb_list_bounds(l, i);
    return hb_rd_f64(hb_list_elem_ptr(l, i));
}

/* Entry i of a TABLE-backed list. */
static void hb_list_entry(const hb_sbr_list *l, uint32_t i,
                          hashbuf_array *out) {
    hb_require(hashbuf_table_get(&l->table, (uint16_t)i, out));
}

hb_slice hb_sbr_list_bytes(const hb_sbr_list *l, uint32_t i) {
    hb_slice s;
    hb_list_bounds(l, i);
    if (!l->is_table) {
        s.ptr = hb_list_elem_ptr(l, i);
        s.len = l->type->elem->fixed_size;
    } else {
        hashbuf_array a;
        hb_list_entry(l, i, &a);
        if (a.type != HASHBUF_TYPE_DATA) {
            hashbuf_panic(HASHBUF_ERR_SCHEMA_MISMATCH);
        }
        s.ptr = a.data.data;
        s.len = a.data.size;
    }
    return s;
}

void hb_sbr_list_list(const hb_sbr_list *l, uint32_t i, hb_sbr_list *out) {
    const hb_sbr_type *e = l->type->elem;
    hb_list_bounds(l, i);
    if (!l->is_table) {
        /* Flat form: the inner list is a window into the same bytes. */
        memset(out, 0, sizeof *out);
        out->type = e;
        out->data = hb_list_elem_ptr(l, i);
        out->count = e->min_count;
    } else {
        hashbuf_array a;
        hb_list_entry(l, i, &a);
        hb_list_from_array(e, &a, out);
    }
}

void hb_sbr_list_table(const hb_sbr_list *l, uint32_t i, hashbuf_table *out) {
    hashbuf_array a;
    hb_list_bounds(l, i);
    if (!l->is_table) {
        hashbuf_panic(HASHBUF_ERR_SCHEMA_MISMATCH);
    }
    hb_list_entry(l, i, &a);
    if (a.type != HASHBUF_TYPE_TABLE) {
        hashbuf_panic(HASHBUF_ERR_SCHEMA_MISMATCH);
    }
    *out = a.table;
}
