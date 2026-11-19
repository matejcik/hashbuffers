# c-unaligned: experimental unaligned wire variant

A port of `../c/` (single-block reader and builder) to a **hypothetical** wire
format variant without alignment. This is NOT the spec. It is here to compare
the two implementations. `wire-format-codec.md` still describes the aligned format.

## Wire differences from `wire-format-codec.md`

| | Aligned (spec) | Unaligned (this dir) |
|---|---|---|
| DATA type tags | `DATA1` `0b100`, `DATA2` `0b101`, `DATA4` `0b110` | `DATA` `0b100`; `0b101`, `0b110` reserved |
| Entry `value` | end of previous element; reader aligns up | start of this element (= end of previous) |
| Padding | between elements, zero in canonical form | none |
| `DATA` stride | non-zero, multiple of alignment, ≤ `SIZE_MAX` | non-zero, ≤ `SIZE_MAX` |
| Embedded `DATA` size | multiple of alignment | any |
| Block address | 4-aligned (reader rejects otherwise) | any (4-aligned still recommended for DMA/hash engines) |
| Header, table, link layout | unchanged | unchanged |

The other rules are unchanged: block header, entry encoding, `struct_id`,
`nesting_depth`, `LINKS` metadata, limits, minimum link counts, and the
`NULL`-span rule.

The table validity condition becomes the plain non-decreasing sequence
`{value[0], value[1], ..., value[N], byte_size}`.

## Implementation differences from `../c/`

- No struct overlays and no `may_alias`/`aligned` attributes. Every multi-byte
  load goes through `hb_rd_*`, which assembles the value from bytes. GCC and
  Clang fuse these into single `ldr`/`ldrh` instructions on Cortex-M33 (marked
  `@ unaligned` in the assembly). Because they are byte-assembled, the
  little-endian `#error` is gone.
- `hashbuf_block` is a view (`bytes`, decoded `entry`, `metadata`) that
  `hashbuf_block_open` fills, instead of a pointer cast onto the buffer.
- `hashbuf_table.entries` and `hashbuf_links.links` are `const uint8_t *`.
  Read them with `hashbuf_table_entry()`, `hashbuf_links_limit()` and
  `hashbuf_links_digest()`.
- `hashbuf_data_open[_trusted]` takes no `type` argument, and
  `hashbuf_data_block_encode` takes no `align`.
- Compact-integer loads are byte-assembled too. Their behaviour is unchanged.

## Build

```sh
make test       # build and run the test suite (every test at base offsets 0..3)
make sanitize   # same, under ASan/UBSan
make arm        # cross-compile the reader for Cortex-M33 and print its size
```
