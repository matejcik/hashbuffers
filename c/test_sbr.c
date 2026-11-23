#include "hashbuf_build.h"
#include "hashbuf_sbr.h"
#include "test_sbr_schema.h"

#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int tests_run = 0;
static int tests_failed = 0;
static size_t g_off = 0;

#define CHECK(cond)                                                            \
    do {                                                                       \
        tests_run++;                                                           \
        if (!(cond)) {                                                         \
            printf("FAIL %s:%d (off %zu): %s\n", __FILE__, __LINE__, g_off,    \
                   #cond);                                                     \
            tests_failed++;                                                    \
        }                                                                      \
    } while (0)

#define CHECK_ST(expr, want)                                                   \
    do {                                                                       \
        hashbuf_status _s = (expr);                                            \
        tests_run++;                                                           \
        if (_s != (want)) {                                                    \
            printf("FAIL %s:%d (off %zu): %s -> %s, want %s\n", __FILE__,      \
                   __LINE__, g_off, #expr, hashbuf_strerror(_s),               \
                   hashbuf_strerror(want));                                    \
            tests_failed++;                                                    \
        }                                                                      \
    } while (0)

static jmp_buf panic_env;
static int panic_hits;

void hashbuf_panic(hashbuf_status status) {
    (void)status;
    panic_hits++;
    longjmp(panic_env, 1);
    abort();
}

#define EXPECT_PANIC(...)                                                      \
    do {                                                                       \
        volatile int _p = 0;                                                   \
        panic_hits = 0;                                                        \
        if (setjmp(panic_env) == 0) {                                          \
            __VA_ARGS__;                                                       \
        } else {                                                               \
            _p = 1;                                                            \
        }                                                                      \
        CHECK(_p);                                                             \
    } while (0)

/* ---- encoding helpers ---- */

#define MAXB 1024
typedef struct blob {
    uint8_t b[MAXB];
    size_t n;
} blob;

typedef hashbuf_table_item item;

static item D(const void *p, size_t n) {
    item it = {HASHBUF_TYPE_DATA, (const uint8_t *)p, n};
    return it;
}
static item TB(const blob *t) {
    item it = {HASHBUF_TYPE_TABLE, t->b, t->n};
    return it;
}
static item NUL(void) {
    item it = {HASHBUF_TYPE_NULL, NULL, 0};
    return it;
}
static item LNK(const void *p, size_t n) {
    item it = {HASHBUF_TYPE_LINKS, (const uint8_t *)p, n};
    return it;
}
#define DS(s) D(s, sizeof(s) - 1)

static void arr(blob *out, const item *its, size_t n) {
    CHECK_ST(hashbuf_table_array_encode(its, n, out->b, MAXB, &out->n),
             HASHBUF_OK);
}

/* A block at base offset g_off in a padded buffer. */
typedef struct placed {
    uint8_t store[MAXB + 8];
    uint8_t *p;
    size_t n;
} placed;

static void place(placed *pl, const item *its, size_t n, uint16_t struct_id) {
    uint8_t tmp[MAXB];
    size_t sz;
    CHECK_ST(hashbuf_table_block_encode(its, n, struct_id, tmp, MAXB, &sz),
             HASHBUF_OK);
    pl->p = pl->store + g_off;
    memcpy(pl->p, tmp, sz);
    pl->n = sz;
}

/* ---- the base message ---- */

enum { NFIELDS = 20 };
static item base[NFIELDS];
static blob point_b, nums_b, grid_flat_b, words_b, points_b, matrix_b, inner_b;
static blob pt0, pt1, w0, w1, m0, m1;

static void setup_base(void) {
    static const uint8_t id[] = {0x2C, 0x01};      /* 300 */
    static const uint8_t delta[] = {0xFE};         /* -2 */
    static const uint8_t ratio[] = {0, 0, 0xC0, 0x3F}; /* 1.5f */
    static const uint8_t big[] = {8, 7, 6, 5, 4, 3, 2, 1};
    static const uint8_t flag[] = {1};
    static const uint8_t color[] = {1};
    static const uint8_t px[] = {0x03}, py[] = {0xFF}; /* x=3, y=-1 */
    static const uint8_t nums[] = {1, 0, 2, 0, 3, 0};
    static const uint8_t grid[] = {1, 0, 2, 0, 3, 0, 4, 0};
    item p[2], it[2];

    p[0] = D(px, 1);
    p[1] = D(py, 1);
    arr(&point_b, p, 2);
    arr(&pt0, p, 2);
    {
        static const uint8_t px2[] = {9}, py2[] = {8};
        p[0] = D(px2, 1);
        p[1] = D(py2, 1);
        arr(&pt1, p, 2);
    }
    it[0] = TB(&pt0);
    it[1] = TB(&pt1);
    arr(&points_b, it, 2);
    it[0] = DS("ab");
    it[1] = DS("\xC3\xA9"); /* e acute */
    arr(&words_b, it, 2);
    (void)w0;
    (void)w1;
    it[0] = DS("\x01\x02\x03");
    it[1] = DS("");
    arr(&matrix_b, it, 2);
    (void)m0;
    (void)m1;
    (void)nums_b;
    (void)grid_flat_b;
    (void)inner_b;

    base[0] = D(id, 2);
    base[1] = DS("bob");
    base[2] = D(color, 1);
    base[3] = D(delta, 1);
    base[4] = D(ratio, 4);
    base[5] = D(big, 8);
    base[6] = D(flag, 1);
    base[7] = TB(&point_b);
    base[8] = NUL();           /* opt */
    base[9] = NUL();           /* note: default */
    base[10] = D(nums, 6);
    base[11] = DS("wxyz");
    base[12] = D(grid, 8);
    base[13] = TB(&words_b);
    base[14] = TB(&points_b);
    base[15] = NUL();          /* tags: default empty */
    base[16] = TB(&matrix_b);
    base[17] = NUL();          /* level */
    base[18] = NUL();          /* dbl: default */
    base[19] = NUL();          /* count: default */
}

static hashbuf_status open_msg(const item *its, t_Msg *out, placed *pl) {
    place(pl, its, NFIELDS, 7);
    return t_Msg_open(pl->p, pl->n, out);
}

static hashbuf_status open_variant(const item *over, size_t index) {
    item its[NFIELDS];
    placed pl;
    t_Msg m;
    memcpy(its, base, sizeof its);
    its[index] = *over;
    return open_msg(its, &m, &pl);
}

/* ---- tests ---- */

static void test_read_all(void) {
    placed pl;
    t_Msg m;
    t_Point pt;
    hb_slice s;
    hb_sbr_list l, row;
    uint8_t opt;
    t_Level lv;

    CHECK_ST(open_msg(base, &m, &pl), HASHBUF_OK);
    CHECK(t_Msg_id(&m) == 300);
    s = t_Msg_name(&m);
    CHECK(s.len == 3 && memcmp(s.ptr, "bob", 3) == 0);
    CHECK(t_Msg_color(&m) == t_Color_GREEN);
    CHECK(t_Msg_delta(&m) == -2);
    CHECK(t_Msg_ratio(&m) == 1.5f);
    CHECK(t_Msg_big(&m) == 0x0102030405060708ULL);
    CHECK(t_Msg_flag(&m) == true);
    t_Msg_point(&m, &pt);
    CHECK(t_Point_x(&pt) == 3 && t_Point_y(&pt) == -1);
    CHECK(!t_Msg_opt(&m, &opt));
    CHECK(!t_Msg_level(&m, &lv));
    s = t_Msg_note(&m);
    CHECK(s.len == 2 && memcmp(s.ptr, "hi", 2) == 0);
    CHECK(t_Msg_dbl(&m) == 2.5);
    CHECK(t_Msg_count(&m) == -5);
    s = t_Msg_digest(&m);
    CHECK(s.len == 4 && memcmp(s.ptr, "wxyz", 4) == 0);

    t_Msg_nums(&m, &l);
    CHECK(hb_sbr_list_count(&l) == 3);
    CHECK(hb_sbr_list_uint(&l, 0) == 1 && hb_sbr_list_uint(&l, 2) == 3);

    t_Msg_grid(&m, &l); /* flat DATA, 2 rows of 2 */
    CHECK(hb_sbr_list_count(&l) == 2);
    hb_sbr_list_list(&l, 1, &row);
    CHECK(hb_sbr_list_count(&row) == 2);
    CHECK(hb_sbr_list_uint(&row, 0) == 3 && hb_sbr_list_uint(&row, 1) == 4);

    t_Msg_words(&m, &l);
    CHECK(hb_sbr_list_count(&l) == 2);
    s = hb_sbr_list_bytes(&l, 1);
    CHECK(s.len == 2 && s.ptr[0] == 0xC3);

    t_Msg_points(&m, &l);
    CHECK(hb_sbr_list_count(&l) == 2);
    t_Point_from_list(&l, 1, &pt);
    CHECK(t_Point_x(&pt) == 9 && t_Point_y(&pt) == 8);

    t_Msg_tags(&m, &l);
    CHECK(hb_sbr_list_count(&l) == 0);

    t_Msg_matrix(&m, &l); /* list of byte strings */
    CHECK(hb_sbr_list_count(&l) == 2);
    s = hb_sbr_list_bytes(&l, 0);
    CHECK(s.len == 3 && s.ptr[2] == 3);
    s = hb_sbr_list_bytes(&l, 1);
    CHECK(s.len == 0);

    t_Msg_nums(&m, &l);
    EXPECT_PANIC((void)hb_sbr_list_uint(&l, 3));
}

static void test_present_optionals(void) {
    static const uint8_t opt[] = {7}, level[] = {0x05, 0x00};
    static const uint8_t note[] = "custom";
    static const uint8_t dbl[] = {0, 0, 0, 0, 0, 0, 0xF0, 0x3F}; /* 1.0 */
    static const uint8_t count[] = {0xFF, 0xFF};                  /* -1 */
    item its[NFIELDS];
    placed pl;
    t_Msg m;
    uint8_t o = 0;
    t_Level lv = 0;
    hb_slice s;

    memcpy(its, base, sizeof its);
    its[8] = D(opt, 1);
    its[17] = D(level, 2); /* 5 is not in the open enum, still accepted */
    its[9] = D(note, 6);
    its[18] = D(dbl, 8);
    its[19] = D(count, 2);
    CHECK_ST(open_msg(its, &m, &pl), HASHBUF_OK);
    CHECK(t_Msg_opt(&m, &o) && o == 7);
    CHECK(t_Msg_level(&m, &lv) && lv == 5);
    s = t_Msg_note(&m);
    CHECK(s.len == 6 && memcmp(s.ptr, "custom", 6) == 0);
    CHECK(t_Msg_dbl(&m) == 1.0);
    CHECK(t_Msg_count(&m) == -1);
}

static void test_open_errors(void) {
    uint8_t link[36] = {0};
    static const uint8_t two[] = {2};
    static const uint8_t one_byte[] = {1};
    static const uint8_t color_bad[] = {5};
    static const uint8_t wide[] = {1, 2, 3, 4, 5};
    item bad;
    item its[NFIELDS];
    placed pl;
    t_Msg m;
    blob t;
    item pts[3];

    link[32] = 1;

    /* Required member NULL. */
    CHECK_ST(open_variant(&(item){HASHBUF_TYPE_NULL, NULL, 0}, 0),
             HASHBUF_ERR_MISSING_REQUIRED);

    /* A link anywhere. */
    bad = LNK(link, 36);
    CHECK_ST(open_variant(&bad, 1), HASHBUF_ERR_LINK_UNSUPPORTED);
    CHECK_ST(open_variant(&bad, 8), HASHBUF_ERR_LINK_UNSUPPORTED); /* optional */
    CHECK_ST(open_variant(&bad, 10), HASHBUF_ERR_LINK_UNSUPPORTED);
    /* A link in a member the schema does not know. */
    memcpy(its, base, sizeof its);
    its[19] = LNK(link, 36);
    CHECK_ST(open_msg(its, &m, &pl), HASHBUF_ERR_LINK_UNSUPPORTED);
    /* A link nested in a list's table. */
    pts[0] = LNK(link, 36);
    arr(&t, pts, 1);
    bad = TB(&t);
    CHECK_ST(open_variant(&bad, 14), HASHBUF_ERR_LINK_UNSUPPORTED);

    /* Types and sizes. */
    bad = TB(&point_b);
    CHECK_ST(open_variant(&bad, 0), HASHBUF_ERR_SCHEMA_MISMATCH);
    bad = D(wide, 5);
    CHECK_ST(open_variant(&bad, 0), HASHBUF_ERR_SCHEMA_MISMATCH); /* u32 id */
    bad = D(one_byte, 1);
    CHECK_ST(open_variant(&bad, 4), HASHBUF_ERR_SCHEMA_MISMATCH); /* f32 size */
    CHECK_ST(open_variant(&bad, 7), HASHBUF_ERR_SCHEMA_MISMATCH); /* data, not table */

    /* Sealed enum, bool. */
    bad = D(color_bad, 1);
    CHECK_ST(open_variant(&bad, 2), HASHBUF_ERR_BAD_ENUM);
    bad = D(two, 1);
    CHECK_ST(open_variant(&bad, 6), HASHBUF_ERR_BAD_ENUM);

    /* UTF-8, string bound, fixed bytes. */
    bad = DS("\xC0\xAF");
    CHECK_ST(open_variant(&bad, 1), HASHBUF_ERR_BAD_UTF8);
    bad = DS("\xED\xA0\x80"); /* surrogate */
    CHECK_ST(open_variant(&bad, 1), HASHBUF_ERR_BAD_UTF8);
    bad = DS("abc");
    CHECK_ST(open_variant(&bad, 11), HASHBUF_ERR_SCHEMA_MISMATCH); /* u8<4> */

    /* List element checks. */
    bad = D(wide, 5);
    CHECK_ST(open_variant(&bad, 10), HASHBUF_ERR_SCHEMA_MISMATCH); /* odd u16 */
    CHECK_ST(open_variant(&bad, 12), HASHBUF_ERR_SCHEMA_MISMATCH); /* grid 5 bytes */
    {
        item w[1];
        w[0] = DS("\xFF");
        arr(&t, w, 1);
        bad = TB(&t);
        CHECK_ST(open_variant(&bad, 13), HASHBUF_ERR_BAD_UTF8);
        w[0] = NUL();
        arr(&t, w, 1);
        bad = TB(&t);
        CHECK_ST(open_variant(&bad, 13), HASHBUF_ERR_SCHEMA_MISMATCH); /* NULL element */
        bad = DS("ab");
        CHECK_ST(open_variant(&bad, 13), HASHBUF_ERR_SCHEMA_MISMATCH); /* DATA for list<string> */
    }

    /* struct_id. */
    memcpy(its, base, sizeof its);
    {
        uint8_t tmp[MAXB];
        size_t sz;
        t_Msg mm;
        CHECK_ST(hashbuf_table_block_encode(its, NFIELDS, 8, tmp, MAXB, &sz),
                 HASHBUF_OK);
        CHECK_ST(t_Msg_open(tmp, sz, &mm), HASHBUF_ERR_BAD_STRUCT_ID);
        CHECK_ST(hashbuf_table_block_encode(its, NFIELDS, 0xFFFF, tmp, MAXB,
                                            &sz),
                 HASHBUF_OK);
        CHECK_ST(t_Msg_open(tmp, sz, &mm), HASHBUF_ERR_BAD_STRUCT_ID);
    }

    /* Not a table block / bad block. */
    {
        uint8_t raw[4] = {0, 0x60, 0, 0}; /* empty DATA block */
        t_Msg mm;
        CHECK_ST(t_Msg_open(raw, 4, &mm), HASHBUF_ERR_BAD_TYPE);
        CHECK_ST(t_Msg_open(raw, 3, &mm), HASHBUF_ERR_TRUNCATED);
    }
}

static void test_table_form_lists(void) {
    /* grid as a TABLE of DATA rows; nums-like scalar lists must stay DATA. */
    static const uint8_t r0[] = {1, 0, 2, 0}, r1[] = {3, 0, 4, 0};
    item rows[2], its[NFIELDS];
    blob t;
    placed pl;
    t_Msg m;
    hb_sbr_list l, row;

    rows[0] = D(r0, 4);
    rows[1] = D(r1, 4);
    arr(&t, rows, 2);
    memcpy(its, base, sizeof its);
    its[12] = TB(&t);
    CHECK_ST(open_msg(its, &m, &pl), HASHBUF_OK);
    t_Msg_grid(&m, &l);
    CHECK(hb_sbr_list_count(&l) == 2);
    hb_sbr_list_list(&l, 0, &row);
    CHECK(hb_sbr_list_uint(&row, 1) == 2);
    hb_sbr_list_list(&l, 1, &row);
    CHECK(hb_sbr_list_uint(&row, 0) == 3);

    /* A row of the wrong size. */
    rows[1] = D(r1, 2);
    arr(&t, rows, 2);
    its[12] = TB(&t);
    CHECK_ST(open_msg(its, &m, &pl), HASHBUF_ERR_SCHEMA_MISMATCH);

    /* nums as a TABLE: not allowed. */
    rows[0] = D(r0, 4);
    arr(&t, rows, 1);
    memcpy(its, base, sizeof its);
    its[10] = TB(&t);
    CHECK_ST(open_msg(its, &m, &pl), HASHBUF_ERR_SCHEMA_MISMATCH);
}

static void test_unions(void) {
    static const uint8_t tag_pt[] = {0}, tag_rad[] = {1}, tag_label[] = {2};
    static const uint8_t tag_bad[] = {9};
    static const uint8_t rad[] = {0x10, 0x27}; /* 10000 */
    item its[2];
    item holder[1];
    blob u;
    blob h;
    placed pl;
    t_Holder ho;
    t_Shape sh;
    t_Point pt;
    uint32_t r;
    hb_slice s;

    /* radius */
    its[0] = D(tag_rad, 1);
    its[1] = D(rad, 2);
    arr(&u, its, 2);
    holder[0] = TB(&u);
    place(&pl, holder, 1, 0xFFFF);
    CHECK_ST(t_Holder_open(pl.p, pl.n, &ho), HASHBUF_OK);
    t_Holder_shape(&ho, &sh);
    CHECK(t_Shape_tag(&sh) == t_Shape_TAG_radius);
    CHECK(t_Shape_as_radius(&sh, &r) && r == 10000);
    CHECK(!t_Shape_as_pt(&sh, &pt));
    CHECK(!t_Shape_as_label(&sh, &s));

    /* pt */
    its[0] = D(tag_pt, 0 + 0);
    its[0].size = 0; /* tag 0 is the empty compact integer */
    its[1] = TB(&point_b);
    arr(&u, its, 2);
    holder[0] = TB(&u);
    place(&pl, holder, 1, 0xFFFF);
    CHECK_ST(t_Holder_open(pl.p, pl.n, &ho), HASHBUF_OK);
    t_Holder_shape(&ho, &sh);
    CHECK(t_Shape_as_pt(&sh, &pt) && t_Point_x(&pt) == 3);

    /* label */
    its[0] = D(tag_label, 1);
    its[1] = DS("hey");
    arr(&u, its, 2);
    holder[0] = TB(&u);
    place(&pl, holder, 1, 0xFFFF);
    CHECK_ST(t_Holder_open(pl.p, pl.n, &ho), HASHBUF_OK);
    t_Holder_shape(&ho, &sh);
    CHECK(t_Shape_as_label(&sh, &s) && s.len == 3);

    /* unknown tag, wrong payload type, missing payload, missing tag */
    its[0] = D(tag_bad, 1);
    its[1] = DS("x");
    arr(&u, its, 2);
    holder[0] = TB(&u);
    place(&pl, holder, 1, 0xFFFF);
    CHECK_ST(t_Holder_open(pl.p, pl.n, &ho), HASHBUF_ERR_BAD_VARIANT);

    its[0] = D(tag_rad, 1);
    its[1] = DS("xyzzy");
    arr(&u, its, 2);
    holder[0] = TB(&u);
    place(&pl, holder, 1, 0xFFFF);
    CHECK_ST(t_Holder_open(pl.p, pl.n, &ho), HASHBUF_ERR_SCHEMA_MISMATCH);

    arr(&u, its, 1);
    holder[0] = TB(&u);
    place(&pl, holder, 1, 0xFFFF);
    CHECK_ST(t_Holder_open(pl.p, pl.n, &ho), HASHBUF_ERR_MISSING_REQUIRED);

    its[0] = NUL();
    its[1] = DS("x");
    arr(&u, its, 2);
    holder[0] = TB(&u);
    place(&pl, holder, 1, 0xFFFF);
    CHECK_ST(t_Holder_open(pl.p, pl.n, &ho), HASHBUF_ERR_MISSING_REQUIRED);
    (void)h;
}

static void test_dispatch(void) {
    placed pl;
    t_Msg m;
    uint16_t id = 0;

    CHECK_ST(open_msg(base, &m, &pl), HASHBUF_OK);
    CHECK_ST(hb_sbr_root_struct_id(pl.p, pl.n, &id), HASHBUF_OK);
    CHECK(id == 7);
    CHECK(t_find_struct(7) != NULL);
    CHECK(t_find_struct(1) == NULL);
    CHECK_ST(hb_sbr_root_struct_id(pl.p, 2, &id), HASHBUF_ERR_TRUNCATED);
}

static void test_utf8(void) {
    CHECK(hb_sbr_utf8_valid((const uint8_t *)"", 0));
    CHECK(hb_sbr_utf8_valid((const uint8_t *)"abc", 3));
    CHECK(hb_sbr_utf8_valid((const uint8_t *)"\xC2\x80", 2));
    CHECK(hb_sbr_utf8_valid((const uint8_t *)"\xEF\xBF\xBF", 3));
    CHECK(hb_sbr_utf8_valid((const uint8_t *)"\xF4\x8F\xBF\xBF", 4));
    CHECK(!hb_sbr_utf8_valid((const uint8_t *)"\xF4\x90\x80\x80", 4)); /* > 10FFFF */
    CHECK(!hb_sbr_utf8_valid((const uint8_t *)"\xE0\x80\x80", 3));     /* overlong */
    CHECK(!hb_sbr_utf8_valid((const uint8_t *)"\xF0\x80\x80\x80", 4));
    CHECK(!hb_sbr_utf8_valid((const uint8_t *)"\xC3", 1));             /* truncated */
    CHECK(!hb_sbr_utf8_valid((const uint8_t *)"\x80", 1));             /* stray */
    CHECK(!hb_sbr_utf8_valid((const uint8_t *)"\xC3\x28", 2));
    CHECK(!hb_sbr_utf8_valid((const uint8_t *)"\xF8\x88\x80\x80\x80", 5));
}

int main(void) {
    for (g_off = 0; g_off < 4; g_off++) {
        setup_base();
        test_read_all();
        test_present_optionals();
        test_open_errors();
        test_table_form_lists();
        test_unions();
        test_dispatch();
        test_utf8();
    }
    printf("%d/%d checks passed\n", tests_run - tests_failed, tests_run);
    return tests_failed == 0 ? 0 : 1;
}
