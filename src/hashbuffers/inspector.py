"""Block inspector for the hashbuffers wire format.

Decodes one block — a 4-byte header plus an array payload — and prints its
structure. Parsing is fault-tolerant: a bad block still yields the header and
whatever structure could be read, with validation errors reported separately.
"""

from __future__ import annotations

import json
import typing as t
from dataclasses import dataclass

from . import codec as ec

# A valid table nests at most NESTING_DEPTH_MAX levels. The cap stops a
# malformed block from causing unbounded recursion.
DEFAULT_MAX_DEPTH = ec.NESTING_DEPTH_MAX

_BLOCK_TYPES = frozenset(
    {
        ec.EntryType.DATA1,
        ec.EntryType.DATA2,
        ec.EntryType.DATA4,
        ec.EntryType.TABLE,
        ec.EntryType.LINKS,
    }
)


@dataclass
class InspectionResult:
    """Result of inspecting a block, including any errors encountered."""

    block_type: str | None = None
    size: int | None = None
    error: str | None = None
    details: dict[str, t.Any] | None = None

    def to_dict(self) -> dict[str, t.Any]:
        d: dict[str, t.Any] = {}
        if self.block_type is not None:
            d["block_type"] = self.block_type
        if self.size is not None:
            d["size"] = self.size
        if self.details:
            d.update(self.details)
        if self.error:
            d["error"] = self.error
        return d

    def to_text(self, indent: int = 0) -> str:
        prefix = "  " * indent
        lines: list[str] = []

        header = f"{self.block_type or '???'} block"
        if self.size is not None:
            header += f" (content {self.size} bytes)"
        lines.append(prefix + header)

        if self.details:
            lines.extend(_format_details(self.details, indent + 1))

        if self.error:
            lines.append(prefix + f"  ERROR: {self.error}")

        return "\n".join(lines)


def _format_details(details: dict[str, t.Any], indent: int) -> list[str]:
    prefix = "  " * indent
    lines: list[str] = []
    for key, value in details.items():
        if key == "slots":
            lines.append(prefix + f"slots ({len(value)}):")
            for i, slot in enumerate(value):
                lines.append(prefix + f"  [{i}] {_slot_text(slot)}")
                nested = slot.get("nested")
                if nested is not None:
                    lines.extend(_format_nested(nested, indent + 2))
        elif key == "links":
            lines.append(prefix + f"links ({len(value)}):")
            for i, link in enumerate(value):
                lines.append(prefix + f"  [{i}] {link}")
        elif key == "data":
            lines.append(prefix + f"data: {value}")
        elif key == "raw":
            lines.append(prefix + f"raw: {value}")
        else:
            lines.append(prefix + f"{key}: {value}")
    return lines


def _format_nested(nested: dict[str, t.Any], indent: int) -> list[str]:
    prefix = "  " * indent
    lines = [prefix + f"{nested['type']}:"]
    body = {k: v for k, v in nested.items() if k != "type"}
    lines.extend(_format_details(body, indent + 1))
    return lines


def _slot_text(slot: dict[str, t.Any]) -> str:
    kind = slot["type"]
    if kind == "NULL":
        return "NULL"
    text = f"{kind} value={slot['value']} length={slot['length']}"
    if "align" in slot:
        text += f" align={slot['align']}"
    if "stride" in slot:
        text += f" stride={slot['stride']}"
    if "data" in slot:
        text += f" data={slot['data']}"
    if "error" in slot:
        text += f" ERROR: {slot['error']}"
    if "note" in slot:
        text += f" [{slot['note']}]"
    return text


def _hex(data: bytes, max_bytes: int = 64) -> str:
    if len(data) <= max_bytes:
        return data.hex()
    return data[:max_bytes].hex() + f"... ({len(data)} bytes total)"


def _link_lines(links: t.Sequence[ec.Link]) -> list[str]:
    return [f"digest={link.digest.hex()} limit={link.limit}" for link in links]


def _links_details(links: ec.Links) -> dict[str, t.Any]:
    details: dict[str, t.Any] = {
        "descent_depth": links.descent_depth,
        "elem_count": links.element_count(),
        "links": _link_lines(links.links),
    }
    if links.leaf_type is not None:
        details["leaf_type"] = links.leaf_type.name
    return details


def _slot_info(slot: ec.Slot, max_depth: int, depth: int) -> dict[str, t.Any]:
    info: dict[str, t.Any] = {
        "type": slot.entry.type.name,
        "value": slot.entry.value,
        "length": len(slot.body_bytes),
    }
    try:
        array = slot.decode()
    except Exception as e:
        info["error"] = str(e)
        return info
    if array is None:
        return info
    if depth >= max_depth and isinstance(array, (ec.Table, ec.Links)):
        info["note"] = f"max depth {max_depth} reached, not descended"
        return info
    if isinstance(array, ec.Table):
        info["nested"] = {
            "type": "TABLE",
            "depth": array.depth,
            "slots": [_slot_info(child, max_depth, depth + 1) for child in array.slots],
        }
    elif isinstance(array, ec.Links):
        info["nested"] = {"type": "LINKS", **_links_details(array)}
    elif isinstance(array, ec.Data):
        info["align"] = array.align
        info["stride"] = array.stride
        info["data"] = _hex(bytes(array.data))
    return info


def _details_from_block(
    block: ec.Block, max_depth: int, depth: int
) -> dict[str, t.Any]:
    body = block.body
    if isinstance(body, ec.Data):
        try:
            elem_count = body.element_count()
        except Exception:
            # A zero stride divides by zero; validation reports it separately.
            elem_count = None
        return {
            "align": body.align,
            "stride": body.stride,
            "elem_count": elem_count,
            "data": _hex(bytes(body.data)),
        }
    if isinstance(body, ec.Table):
        return {
            "struct_id": body.struct_id,
            "depth": body.depth,
            "slots": [_slot_info(slot, max_depth, depth) for slot in body.slots],
        }
    if isinstance(body, ec.Links):
        return _links_details(body)
    return {"raw": _hex(block.encode())}


def _raw_details(header: ec.BlockHeader, data: bytes) -> dict[str, t.Any]:
    return {
        "aux": header.metadata,
        "raw": _hex(data[4:]),
    }


def inspect_block(
    data: bytes, *, max_depth: int = DEFAULT_MAX_DEPTH, _depth: int = 0
) -> InspectionResult:
    """Inspect a block, decoding as much as possible even if invalid.

    `max_depth` bounds how many levels of embedded tables and link arrays are
    described. `_depth` is the internal recursion counter.
    """
    result = InspectionResult()

    if len(data) < 4:
        result.error = f"Too short ({len(data)} bytes), need at least 4 for header"
        return result

    try:
        header = ec.BlockHeader.decode(data[:4])
    except Exception as e:
        result.error = f"Failed to parse header: {e}"
        return result

    result.block_type = header.entry.type.name
    result.size = header.data_size
    content_end = 4 + header.data_size

    if len(data) < content_end:
        result.error = (
            f"Truncated: declared content size {header.data_size}, "
            f"got {max(0, len(data) - 4)} bytes"
        )
        result.details = _raw_details(header, data)
        return result

    if content_end > ec.BLOCK_MAX:
        result.error = f"Block size {content_end} exceeds {ec.BLOCK_MAX}"
        result.details = _raw_details(header, data[:content_end])
        return result

    if header.entry.type not in _BLOCK_TYPES:
        result.error = f"Not a block type: {header.entry.type.name}"
        result.details = _raw_details(header, data[:content_end])
        return result

    block_cls = ec.Block._SUBCLASSES[header.entry.type]
    try:
        block = block_cls._decode_without_validation(header, data[4:content_end])
    except Exception as e:
        result.error = str(e)
        result.details = _raw_details(header, data[:content_end])
        return result

    result.details = _details_from_block(block, max_depth, _depth)
    try:
        block.validate()
    except Exception as e:
        result.error = str(e)

    if len(data) > content_end:
        result.details["trailing"] = len(data) - content_end

    return result


def inspect_and_format(
    data: bytes, *, as_json: bool = False, max_depth: int = DEFAULT_MAX_DEPTH
) -> str:
    """Inspect a block and return formatted output."""
    result = inspect_block(data, max_depth=max_depth)
    if as_json:
        return json.dumps(result.to_dict(), indent=2)
    return result.to_text()
