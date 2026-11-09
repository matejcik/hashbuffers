# Block Inspector

A CLI tool for inspecting hashbuffers wire format blocks. It decodes one block —
a 4-byte header plus an array payload — and displays its structure in
human-readable or JSON form.

Accepts invalid/truncated blocks and decodes as much as possible, reporting errors
inline.

## Running

```bash
# As a module
uv run python -m hashbuffers [--json] <block> [<block> ...]

# As an entry point
uv run hashbuffers [--json] <block> [<block> ...]

# From stdin (auto-detects hex, base64, or raw binary)
echo '<hex>' | uv run hashbuffers [--json]
```

## Input formats

Blocks on the command line can be **hex-encoded** or **base64-encoded** (auto-detected).

On stdin, the tool tries text decoding (hex, then base64) first, and falls back to
treating the input as raw binary.

## Options

- `--json` — output as JSON instead of human-readable text.
- `--max-depth N` — how many levels of embedded TABLEs and LINKS arrays to descend
  into (default: `NESTING_DEPTH_MAX`, currently 16).

## Output

### Human-readable (default)

```
TABLE block (content 8 bytes)
  struct_id: 65535
  depth: 16
  slots (2):
    [0] TABLE value=4 length=3
      TABLE:
        depth: 15
        slots (1):
          [0] DATA1 value=2 length=1 align=1 stride=1 data=63
    [1] DATA1 value=7 length=1 align=1 stride=1 data=07
```

A TABLE's slots are shown with their entry type, stored `value`, body length, and
decoded metadata. Nested TABLEs and LINKS arrays are shown recursively below the
slot.

LINKS arrays show their leaf type, descent depth, element count, and links:

```
LINKS block (content 72 bytes)
  descent_depth: 4
  leaf_type: DATA1
  elem_count: 8192
  links (2):
    [0] digest=c682...b6c6 limit=4096
    [1] digest=c682...b6c6 limit=8192
```

DATA blocks show the metadata from the block header:

```
DATA block (content 8 bytes)
  align: 4
  stride: 4
  elem_count: 2
  data: 0100000002000000
```

### JSON (`--json`)

```json
{
  "block_type": "TABLE",
  "size": 8,
  "struct_id": 65535,
  "depth": 16,
  "slots": [
    {
      "type": "TABLE",
      "value": 4,
      "length": 3,
      "nested": {
        "type": "TABLE",
        "depth": 15,
        "slots": [
          {
            "type": "DATA1",
            "value": 2,
            "length": 1,
            "align": 1,
            "stride": 1,
            "data": "63"
          }
        ]
      }
    },
    {
      "type": "DATA1",
      "value": 7,
      "length": 1,
      "align": 1,
      "stride": 1,
      "data": "07"
    }
  ]
}
```

Errors appear as an `"error"` key in the JSON object.

## Slot types

The inspector displays TABLE slots according to their entry type:

| Type | Display |
|------|---------|
| `NULL` | `NULL` |
| `DATA1` / `DATA2` / `DATA4` | `DATA4 value=N length=N align=N stride=N data=...` |
| `TABLE` | `TABLE value=N length=N` (nested structure shown recursively below) |
| `LINKS` | `LINKS value=N length=N` (nested links shown recursively below) |

## Error tolerance

The inspector tries to show as much structure as possible even for invalid blocks:

- **Too short**: fewer than 4 bytes, `ERROR: Too short ...`.
- **Truncated blocks**: header info shown, then
  `ERROR: Truncated: declared content size N, got M bytes`, plus the raw payload.
- **Oversized blocks**: `ERROR: Block size N exceeds 8192`, plus the raw payload.
- **Not a block type**: e.g. a `NULL` block, `ERROR: Not a block type: NULL`.
- **Decode failures** (reserved metadata bits, malformed TABLE/LINKS): the header is
  shown with `aux` and `raw`, then `ERROR: ...`.
- **Validation failures**: the full structure is shown, then
  `ERROR: Validation: ...` at the end.
- **Trailing bytes**: shown as `trailing: N`.
- **Deep nesting**: descent stops at `max_depth` with a `max depth N reached` note.

## Extracting blocks from test vectors with jq

The `vectors_json/` directory contains test vectors. Use `jq` to extract hex-encoded
blocks:

```bash
# All blocks from all positive vectors
jq -r '.[].store | to_entries[].value' vectors_json/positive.json

# Root block of a specific test case
jq -r '.[] | select(.name == "nested_struct") | .store[.root_digest]' vectors_json/positive.json

# All blocks from a specific test case
jq -r '.[] | select(.name == "large_data_outlink") | .store | to_entries[].value' vectors_json/positive.json

# Pipe directly into the inspector
jq -r '.[] | select(.name == "nested_struct") | .store[.root_digest]' vectors_json/positive.json \
  | xargs uv run hashbuffers
```

## Implementation

- `src/hashbuffers/inspector.py` — inspection logic. Parses the block header,
  decodes the body with `_decode_without_validation()`, displays the structure, then
  runs `validate()` separately so invalid blocks still show their contents.
- `src/hashbuffers/__main__.py` — CLI argument parsing and input decoding.
- Entry point registered in `pyproject.toml` as `hashbuffers`.
