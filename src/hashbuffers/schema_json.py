"""JSON schema format for HashBuffers.

Provides dumping HashBuffer class hierarchies to JSON and loading
JSON schemas back into data_model type hierarchies.
"""

from __future__ import annotations

import json
import re
import typing as t
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
from functools import cached_property

from . import codec as ec
from .data_model.adapter import AdapterCodec, AdapterFieldType, FixedAdapterFieldType
from .data_model.array import (
    BytestringType,
    DataArrayType,
    FixedArrayType,
    TableArrayType,
)
from .data_model.common import FetchFn, FieldType, FixedFieldType
from .data_model.primitive import (
    F32,
    F64,
    I8,
    I16,
    I32,
    I64,
    U8,
    U16,
    U32,
    U64,
    PrimitiveFloat,
    PrimitiveInt,
)
from .data_model.struct import StructField, StructType
from .schema import (
    Array,
    Bool,
    Bytes,
    HashBuffer,
    String,
    _HashBufferFieldType,
)

SCHEMA_VERSION = 1

_BUILTIN_TO_STR: dict[FieldType, str] = {
    U8: "u8",
    U16: "u16",
    U32: "u32",
    U64: "u64",
    I8: "i8",
    I16: "i16",
    I32: "i32",
    I64: "i64",
    F32: "f32",
    F64: "f64",
    Bool: "bool",
    Bytes: "bytes",
    String: "str",
}

_STR_TO_BUILTIN: dict[str, FieldType] = {v: k for k, v in _BUILTIN_TO_STR.items()}

# Array elements are stored as the fixed form of a primitive (`FixedPrimitiveInt`
# / `FixedPrimitiveFloat`), not the `FieldType` singleton.
_FIXED_TO_STR: dict[FixedFieldType[t.Any], str] = {
    prim.as_fixed(): name
    for prim, name in _BUILTIN_TO_STR.items()
    if isinstance(prim, (PrimitiveInt, PrimitiveFloat))
}


def _primitive_name(ft: t.Any) -> str | None:
    name = _BUILTIN_TO_STR.get(ft)
    if name is not None:
        return name
    if isinstance(ft, FixedFieldType):
        return _FIXED_TO_STR.get(ft)
    return None


def _adapter_of(ft: t.Any) -> AdapterCodec[t.Any, t.Any] | None:
    if isinstance(ft, (AdapterFieldType, FixedAdapterFieldType)):
        return ft.adapter
    return None


# ---- Type string parsing ----

_RANGE_RE = re.compile(r"<([^>]*)>$")


def _parse_type_string(s: str) -> tuple[str, list[int | None]]:
    """Parse ``'u32<..><4>'`` into ``('u32', [None, 4])``.

    Dimensions are ordered left-to-right (innermost first), matching the schema
    language's right-to-left range evaluation. ``<..>`` is a variable-size list,
    ``<N>`` a fixed-size list, and ``<..N>`` (max-bound) is not supported.
    """
    dims: list[int | None] = []
    while True:
        m = _RANGE_RE.search(s)
        if m is None:
            break
        range_str = m.group(1)
        if range_str == "..":
            dims.append(None)
        elif range_str.startswith(".."):
            raise ValueError(f"Max-bound arrays are not supported: {range_str!r}")
        elif range_str:
            dims.append(int(range_str))
        else:
            raise ValueError(f"Invalid list range: {range_str!r}")
        s = s[: m.start()]
    dims.reverse()
    return s, dims


# ---- Dumper ----


class _SchemaWalker:
    def __init__(self) -> None:
        self.structs: dict[str, dict[str, t.Any]] = {}
        self.enums: dict[str, dict[str, t.Any]] = {}
        self._pending: list[type[HashBuffer]] = []

    def walk(self, root: type[HashBuffer]) -> dict[str, t.Any]:
        self._pending.append(root)
        while self._pending:
            cls = self._pending.pop()
            name = cls.__name__
            if name in self.structs:
                continue
            self.structs[name] = self._dump_struct(cls)

        result: dict[str, t.Any] = {
            "version": SCHEMA_VERSION,
            "root": root.__name__,
        }
        if self.enums:
            result["enums"] = self.enums
        result["structs"] = self.structs
        return result

    def _dump_struct(self, cls: type[HashBuffer]) -> dict[str, t.Any]:
        fields: list[dict[str, t.Any]] = []
        for name, fld in cls._hb_fields.items():
            ft = fld.field_type
            field_dict: dict[str, t.Any] = {
                "index": fld.index,
                "name": name,
                "type": self._format_type(ft),
            }
            if not fld.required:
                field_dict["required"] = False
            if fld.inline:
                field_dict["inline"] = True
            fields.append(field_dict)
        result: dict[str, t.Any] = {"fields": fields}
        if cls.STRUCT_ID is not None:
            result["struct_id"] = cls.STRUCT_ID
        return result

    def _format_type(self, ft: t.Any) -> str:
        adapter = _adapter_of(ft)
        if adapter is not None:
            decode_fn = adapter.decode
            if decode_fn is bool:
                return "bool"
            if isinstance(decode_fn, type) and issubclass(decode_fn, IntEnum):
                self._register_enum(decode_fn, ft.inner)
                return decode_fn.__name__

        if ft is String:
            return "str"
        if isinstance(ft, BytestringType):
            return "bytes"

        name = _primitive_name(ft)
        if name is not None:
            return name

        # Struct reference
        if isinstance(ft, _HashBufferFieldType):
            if ft.hb_type.__name__ not in self.structs:
                self._pending.append(ft.hb_type)
            return ft.hb_type.__name__

        # Fixed-size array (also the element type of a counted DataArrayType)
        if isinstance(ft, FixedArrayType):
            return f"{self._format_type(ft.element_type)}<{ft.count}>"

        if isinstance(ft, DataArrayType):
            elem = self._format_type(ft.fixed_field_type)
            if ft.count is not None:
                return f"{elem}<{ft.count}>"
            return f"{elem}<..>"

        # Struct, bytes, and string arrays are tables of variable-size elements.
        if isinstance(ft, TableArrayType):
            elem = self._format_type(ft.field_type)
            if ft.count is not None:
                return f"{elem}<{ft.count}>"
            return f"{elem}<..>"

        raise TypeError(f"Cannot format field type: {ft!r}")

    def _register_enum(self, enum_cls: type[IntEnum], inner: t.Any) -> None:
        name = enum_cls.__name__
        if name in self.enums:
            return
        repr_str = _primitive_name(inner) or "u8"
        self.enums[name] = {
            "repr": repr_str,
            "members": {m.name: m.value for m in enum_cls},
        }


def dump_schema(root: type[HashBuffer]) -> dict[str, t.Any]:
    """Dump a HashBuffer class hierarchy to a JSON-serializable dict."""
    return _SchemaWalker().walk(root)


def dump_schema_json(root: type[HashBuffer], **kwargs: t.Any) -> str:
    """Dump a HashBuffer class hierarchy to a JSON string."""
    return json.dumps(dump_schema(root), **kwargs)


# ---- Loader ----


@dataclass(frozen=True)
class FieldConstraints:
    max_size: int | None = None


@dataclass(frozen=True)
class Struct:
    type: StructType
    field_constraints: dict[str, FieldConstraints]


@dataclass(frozen=True)
class JsonEnum:
    repr: FieldType[int]
    members: dict[str, int]

    def decode(self, value: int) -> str:
        return next(name for name, v in self.members.items() if v == value)

    def encode(self, value: str) -> int:
        return self.members[value]

    @cached_property
    def field_type(self) -> FieldType[str]:
        adapter = AdapterCodec(self.encode, self.decode)
        return AdapterFieldType(self.repr, adapter)


@dataclass
class LoadedSchema:
    """Result of loading a JSON schema."""

    root_name: str
    structs: dict[str, Struct]
    enums: dict[str, JsonEnum]

    @property
    def root(self) -> Struct:
        return self.structs[self.root_name]

    def decode_root(
        self, data: bytes, store: ec.BlockStore | FetchFn
    ) -> Mapping[str, t.Any]:
        block = ec.Block.decode(data)
        if not isinstance(block.body, ec.Table):
            raise ValueError(f"Expected TABLE block, got {type(block.body)}")
        fetch = store.fetch if isinstance(store, ec.BlockStore) else store
        return self.root.type.decode(block.body, fetch)


def _collect_struct_refs(type_str: str, enum_names: set[str]) -> set[str]:
    base, _dims = _parse_type_string(type_str)
    if base in _STR_TO_BUILTIN:
        return set()
    if base in enum_names:
        return set()
    return {base}


def _topo_sort(structs: dict[str, t.Any], enum_names: set[str]) -> list[str]:
    deps: dict[str, set[str]] = {}
    for name, struct_def in structs.items():
        refs: set[str] = set()
        for fld in struct_def["fields"]:
            refs |= _collect_struct_refs(fld["type"], enum_names)
        for ref in refs:
            if ref not in structs:
                raise ValueError(f"Unknown type: {ref!r}")
        deps[name] = refs

    order: list[str] = []
    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(name: str) -> None:
        if name in visited:
            return
        if name in visiting:
            raise ValueError(f"Circular struct dependency involving '{name}'")
        visiting.add(name)
        for dep in deps.get(name, set()):
            visit(dep)
        visiting.remove(name)
        visited.add(name)
        order.append(name)

    for name in structs:
        visit(name)
    return order


def _resolve_base_type(
    name: str,
    structs: dict[str, Struct],
    enums: dict[str, JsonEnum],
) -> FieldType[t.Any]:
    if name in _STR_TO_BUILTIN:
        return _STR_TO_BUILTIN[name]
    if name in enums:
        return enums[name].field_type
    if name in structs:
        return structs[name].type
    raise ValueError(f"Unknown type: {name!r}")


def _build_field_type(
    type_str: str,
    structs: dict[str, Struct],
    enums: dict[str, JsonEnum],
) -> FieldType[t.Any]:
    base_name, dims = _parse_type_string(type_str)
    current: FieldType[t.Any] = _resolve_base_type(base_name, structs, enums)
    for dim in dims:
        current = Array(current, count=dim)
    return current


def _count_array_levels(type_str: str) -> int:
    _base, dims = _parse_type_string(type_str)
    return len(dims)


def load_schema(data: dict[str, t.Any]) -> LoadedSchema:
    """Load a JSON schema dict into a LoadedSchema."""
    version = data.get("version")
    if version != SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported schema version: {version} (expected {SCHEMA_VERSION})"
        )

    root_name = data["root"]
    enum_defs: dict[str, t.Any] = data.get("enums", {})
    struct_defs: dict[str, t.Any] = data["structs"]

    if root_name not in struct_defs:
        raise ValueError(f"Root struct {root_name!r} not found in structs")

    # 1. Build enums
    enums: dict[str, JsonEnum] = {}
    for name, edef in enum_defs.items():
        members = edef["members"]
        repr_str = edef.get("repr", "u8")
        repr_type = _STR_TO_BUILTIN.get(repr_str)
        if repr_type is None:
            raise ValueError(f"Unknown enum repr type: {repr_str!r}")
        if not isinstance(repr_type, PrimitiveInt):
            raise ValueError(f"Enum repr type must be an integer type: {repr_type!r}")
        if repr_type.signed:
            raise ValueError(f"Enum repr type must be unsigned: {repr_str!r}")
        enums[name] = JsonEnum(repr_type, members)

    # 2. Topological sort
    enum_names = set(enum_defs.keys())
    order = _topo_sort(struct_defs, enum_names)

    # 3. Build struct types
    structs: dict[str, Struct] = {}

    for struct_name in order:
        sdef = struct_defs[struct_name]
        struct_fields: list[StructField[t.Any]] = []
        field_constraints: dict[str, FieldConstraints] = {}
        for fdef in sdef["fields"]:
            type_str: str = fdef["type"]
            ft = _build_field_type(type_str, structs, enums)
            required: bool = fdef.get("required", True)

            max_size = fdef.get("max_size")
            if max_size is not None:
                n_levels = _count_array_levels(type_str)
                if n_levels == 0:
                    raise ValueError(
                        f"max_size on non-array field '{struct_name}.{fdef['name']}'"
                    )
                if n_levels > 1:
                    raise ValueError(
                        f"max_size on multi-level array "
                        f"'{struct_name}.{fdef['name']}' "
                        f"(type '{type_str}'): use type aliases "
                        f"for per-level constraints"
                    )

            field_constraints[fdef["name"]] = FieldConstraints(max_size=max_size)
            struct_fields.append(
                StructField(
                    index=fdef["index"],
                    name=fdef["name"],
                    type=ft,
                    required=required,
                    inline=fdef.get("inline", False),
                )
            )
        structs[struct_name] = Struct(
            StructType(struct_fields, struct_id=sdef.get("struct_id")),
            field_constraints,
        )

    return LoadedSchema(root_name=root_name, structs=structs, enums=enums)


def load_schema_json(json_str: str) -> LoadedSchema:
    """Load a JSON schema string into a LoadedSchema."""
    return load_schema(json.loads(json_str))
