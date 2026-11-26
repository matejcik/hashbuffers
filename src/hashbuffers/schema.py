"""Schema DSL for defining HashBuffer data structures.

This module is intentionally thin: it composes `data_model` field types and adds
descriptor-backed HashBuffer classes. A one-link slot is an outlink, fetched on
attribute access. `Field(..., inline=True)` rejects that outlink and decodes a
link tree immediately.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass, field
from enum import IntEnum
from typing import dataclass_transform

import typing_extensions as tx

from . import codec as ec
from .data_model.adapter import AdapterCodec, AdapterFieldType
from .data_model.array import (
    BytestringType,
    DataArrayType,
    TableArrayType,
    Utf8Type,
)
from .data_model.common import FetchFn, FieldType
from .data_model.primitive import PrimitiveInt
from .data_model.struct import LazyStructMapping, StructField, StructType

# primitive type reexports
# isort: split
from .data_model.primitive import F32 as F32
from .data_model.primitive import F64 as F64
from .data_model.primitive import I8 as I8
from .data_model.primitive import I16 as I16
from .data_model.primitive import I32 as I32
from .data_model.primitive import I64 as I64
from .data_model.primitive import U8 as U8
from .data_model.primitive import U16 as U16
from .data_model.primitive import U32 as U32
from .data_model.primitive import U64 as U64

T = t.TypeVar("T")
U = t.TypeVar("U")
HB = t.TypeVar("HB", bound="HashBuffer")
E = t.TypeVar("E", bound=IntEnum)


class _HashBufferFieldType(AdapterFieldType[HB, t.Mapping[str, t.Any]]):
    def __init__(
        self,
        struct_fields: list[StructField[t.Any]],
        hb_type: type[HB],
    ) -> None:
        self.hb_type = hb_type
        self.struct_type = StructType(struct_fields, hb_type.STRUCT_ID)
        adapter = AdapterCodec(
            encode=self._adapter_encode,
            decode=self._adapter_decode,
        )
        super().__init__(self.struct_type, adapter)

    def _adapter_encode(self, value: HB) -> t.Mapping[str, t.Any]:
        return value._to_mapping()

    def _adapter_decode(self, mapping: t.Mapping[str, t.Any]) -> HB:
        return self.hb_type._from_mapping(mapping)


def _field_type_from_annotation(typ: t.Any) -> FieldType:
    if isinstance(typ, FieldType):
        return typ
    if isinstance(typ, type) and issubclass(typ, HashBuffer):
        return typ._hb_struct
    raise TypeError(f"Unsupported field type: {typ!r}")


def _adapt(
    inner: FieldType[U],
    *,
    encode: t.Callable[[T], U],
    decode: t.Callable[[U], T],
) -> FieldType[T]:
    adapter = AdapterCodec(encode, decode)
    return AdapterFieldType(inner, adapter)


def EnumType(enum_cls: type[E], repr: FieldType[int] = U8) -> FieldType[E]:
    # The schema spec requires an unsigned integer representation.
    if not isinstance(repr, PrimitiveInt) or repr.signed:
        raise TypeError(
            f"Enum representation must be an unsigned integer type (U8..U64), got {repr!r}"
        )
    return _adapt(repr, encode=lambda value: int(value), decode=enum_cls)


def _bool_decode(value: int) -> bool:
    if value not in (0, 1):
        raise ValueError(f"Invalid boolean value: {value}")
    return bool(value)


Bool: FieldType[bool] = _adapt(U8, encode=int, decode=_bool_decode)
Bytes: FieldType[bytes] = BytestringType()
String: FieldType[str] = Utf8Type()


@t.overload
def Array(element: FieldType[T], *, count: None = ...) -> FieldType[t.Sequence[T]]: ...
@t.overload
def Array(element: FieldType[T], *, count: int) -> FieldType[t.Sequence[T]]: ...
@t.overload
def Array(element: type[HB], *, count: None = ...) -> FieldType[t.Sequence[HB]]: ...
@t.overload
def Array(element: type[HB], *, count: int) -> FieldType[t.Sequence[HB]]: ...
def Array(element: t.Any, *, count: int | None = None) -> FieldType[t.Any]:
    element_type = _field_type_from_annotation(element)
    fixed_elem_type = element_type.as_fixed()
    if fixed_elem_type is not None:
        return DataArrayType(fixed_elem_type, count)
    else:
        return TableArrayType(element_type, count)


class Field(t.Generic[T]):
    """Descriptor declaring one HashBuffer field."""

    @t.overload
    def __new__(
        cls,
        index: int,
        type: FieldType[T],
        *,
        required: t.Literal[True] = True,
        inline: bool = ...,
    ) -> T: ...
    @t.overload
    def __new__(
        cls,
        index: int,
        type: FieldType[T],
        *,
        required: bool = ...,
        inline: bool = ...,
    ) -> T | None: ...
    @t.overload
    def __new__(
        cls,
        index: int,
        type: type[HB],
        *,
        required: t.Literal[True] = True,
        inline: bool = ...,
    ) -> HB: ...
    @t.overload
    def __new__(
        cls,
        index: int,
        type: type[HB],
        *,
        required: bool = ...,
        inline: bool = ...,
    ) -> HB | None: ...

    def __new__(cls, *args: t.Any, **kwargs: t.Any) -> t.Any:
        return super().__new__(cls)

    def __init__(
        self,
        index: int,
        type: t.Any,
        *,
        required: bool = True,
        inline: bool = False,
    ) -> None:
        self.index = index
        self.type = type
        self.required = required
        self.inline = inline
        self.name: str | None = None
        self._field_type: FieldType[T] | None = None

    def __set_name__(self, owner: type["HashBuffer"], name: str) -> None:
        self.name = name

    def bind(self) -> None:
        self._field_type = _field_type_from_annotation(self.type)

    @property
    def field_type(self) -> FieldType[T]:
        if self._field_type is None:
            raise RuntimeError("Field is not bound")
        return self._field_type

    def _normalize(self, value: T) -> T | None:
        if value is None:
            if self.required:
                raise ValueError(f"Required field '{self.name}' is missing")
            return None
        return value

    @t.overload
    def __get__(self, instance: HashBuffer, owner: type[HashBuffer]) -> T | None: ...
    @t.overload
    def __get__(self, instance: None, owner: type[HashBuffer]) -> t.Self: ...

    def __get__(
        self, instance: HashBuffer | None, owner: type[HashBuffer]
    ) -> T | None | t.Self:
        if instance is None:
            return self
        assert self.name is not None
        # Index, so a missing block raises KeyError. Mapping.get would swallow it.
        return instance._hb_state[self.name]

    def __set__(self, instance: HashBuffer, value: T) -> None:
        assert self.name is not None
        instance._hb_state[self.name] = self._normalize(value)


@dataclass_transform()
class HashBuffer:
    # Optional struct ID stored in the root TABLE block header. When None, the
    # codec's "not specified" value (0xffff) is used.
    STRUCT_ID: t.ClassVar[int | None] = None

    _hb_fields: t.ClassVar[dict[str, Field[t.Any]]] = {}
    _hb_struct: t.ClassVar[AdapterFieldType[t.Self, t.Mapping[str, t.Any]]]

    _hb_state: t.MutableMapping[str, t.Any]

    def __init_subclass__(cls, **kwargs: t.Any) -> None:
        super().__init_subclass__(**kwargs)

        fields: dict[str, Field[t.Any]] = {}
        seen_indices: dict[int, str] = {}
        struct_fields: list[StructField[t.Any]] = []

        for attr_name, attr_value in cls.__dict__.items():
            if not isinstance(attr_value, Field):
                continue
            attr_value.bind()
            if attr_value.index in seen_indices:
                raise ValueError(
                    f"Duplicate field index {attr_value.index}: "
                    f"fields '{seen_indices[attr_value.index]}' and '{attr_name}'"
                )
            seen_indices[attr_value.index] = attr_name
            fields[attr_name] = attr_value
            struct_fields.append(
                StructField(
                    index=attr_value.index,
                    name=attr_name,
                    type=attr_value.field_type,
                    required=attr_value.required,
                    inline=attr_value.inline,
                )
            )

        cls._hb_fields = fields
        cls._hb_struct = _HashBufferFieldType(
            struct_fields=struct_fields,
            hb_type=cls,
        )

    def __init__(self, **kwargs: t.Any) -> None:
        self._hb_state = {name: None for name in self._hb_fields}
        unknown = set(kwargs) - set(self._hb_fields)
        if unknown:
            unknown_names = ", ".join(sorted(unknown))
            raise ValueError(f"Unknown field(s): {unknown_names}")
        for name, value in kwargs.items():
            setattr(self, name, value)

    def _to_mapping(self) -> dict[str, t.Any]:
        return {name: getattr(self, name) for name in self._hb_fields}

    @classmethod
    def _from_mapping(cls, mapping: t.Mapping[str, t.Any]) -> t.Self:
        assert isinstance(mapping, LazyStructMapping)
        self = cls.__new__(cls)
        self._hb_state = mapping
        return self

    def encode(self) -> tuple[bytes, ec.BlockStore]:
        entry = self._hb_struct.encode(self)
        if not isinstance(entry.root, ec.Table):
            raise ValueError("Root struct must encode as a block entry")
        block = ec.Block.from_array(entry.root)
        return block.encode(), entry.outlinks

    @classmethod
    def _decode_from_table(cls, table: ec.Table, fetch: FetchFn) -> t.Self:
        return cls._hb_struct.decode(table, fetch)

    @classmethod
    def decode(cls, data: tx.Buffer, fetch: FetchFn | ec.BlockStore) -> t.Self:
        if isinstance(fetch, ec.BlockStore):
            fetch = fetch.fetch
        table = ec.Block.decode(data)
        if not isinstance(table.body, ec.Table):
            raise ValueError(f"Expected TABLE block, got {type(table.body)}")
        return cls._decode_from_table(table.body, fetch)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, self.__class__):
            return NotImplemented
        for name in self._hb_fields:
            if getattr(self, name) != getattr(other, name):
                return False
        return True

    def __repr__(self) -> str:
        fields = ", ".join(
            f"{name}={getattr(self, name)!r}" for name in self._hb_fields
        )
        return f"{self.__class__.__name__}({fields})"
