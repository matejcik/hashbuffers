# C reader and builder

Two layers, both for a **single block**: no block store, no link following, no
array splitting.

| Layer | Files | What it does |
|---|---|---|
| Codec | `hashbuf_types.h`, `hashbuf_read.[ch]`, `hashbuf_build.[ch]` | Open and validate one block or embedded array; encode a data, links, or table block |
| Single-block schema reader (SBR) | `hashbuf_sbr.[ch]` + generated header | Typed, schema-checked reads of a value that fits in one block |

The codec follows the spec's unaligned format: entry offsets are plain start
offsets, there is no padding, and any non-zero stride is legal. Blocks, tables
and links are views read through byte-assembled `hb_rd_*` loads, so nothing
casts the buffer to a wider type and there is no host byte-order requirement.
GCC and Clang fuse the loads into single instructions on Cortex-M33.

## Single-block schema reader

`hashbuffers-codegen --emit c-sbr [--prefix P_] schema.kdl` writes one header of
`static const` descriptors and `static inline` accessors over `hashbuf_sbr.h`.

```c
t_Msg msg;
HB_TRY(t_Msg_open(bytes, len, &msg));   /* codec + schema checks, whole value */
uint32_t id = t_Msg_id(&msg);           /* infallible from here on */
hb_slice name = t_Msg_name(&msg);       /* {ptr, len} into the buffer */
hb_sbr_list nums; t_Msg_nums(&msg, &nums);
for (uint32_t i = 0; i < hb_sbr_list_count(&nums); i++)
    use(hb_sbr_list_uint(&nums, i));
```

- **Any `LINKS` entry fails** with `HASHBUF_ERR_LINK_UNSUPPORTED`, at any depth,
  including in members the schema does not know. A valid but non-canonical
  message that outlinks something is therefore rejected, and data over
  `SIZE_MAX` cannot be read at all. This is a deliberate profile, not a full
  reader.
- **Open validates the whole value.** With no links the block is the value, so
  spec validation per block is full validation: required members, strides and
  counts, sealed enums, `bool` range, UTF-8, union tags, and `struct_id`.
- **After open, accessors do not fail.** A list index out of range calls
  `hashbuf_panic`, as the `_trusted` openers do.
- The schema's `struct_id` must match the block's when it assigns one. A
  `<prefix>find_struct(id)` maps a root block's id to its descriptor.

| Member | Generated |
|---|---|
| required scalar, or one with a default | `T x(const S *)` |
| optional scalar | `bool x(const S *, T *out)` |
| struct | `void x(const S *, T *out)`; optional: `bool` |
| string, `u8<..>` | `hb_slice x(const S *)`; optional: `bool x(const S *, hb_slice *)` |
| any list | `void x(const S *, hb_sbr_list *out)`; optional: `bool` |
| union | `U_tag(u)`, `U_TAG_<variant>`, and `bool U_as_<variant>(u, T *out)` |

Lists nest. A list's elements are read by `hb_sbr_list_uint/sint/f32/f64`,
`_bytes`, `_list`, or `_table` (with the generated `S_from_list` for structs).
A list of fixed-size lists accepts both wire forms: flattened `DATA`, and a
`TABLE` of `DATA` rows.

Not supported: recursive structs and unions, and maps. The generator rejects
them.

## Build

```sh
make test       # test_hashbuf (every test at base offsets 0..3) and test_sbr
make sanitize   # same, under ASan/UBSan
make arm        # cross-compile both readers for Cortex-M33 and print the size
make regen      # regenerate test_sbr_schema.h from test_sbr.kdl
```

Hosts supply `void hashbuf_panic(hashbuf_status)`, which must not return.
