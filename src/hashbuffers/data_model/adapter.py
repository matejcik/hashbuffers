from __future__ import annotations

import typing as t
from dataclasses import dataclass, field

import typing_extensions as tx

from .. import codec as ec
from .common import FetchFn, FieldType, FixedFieldType

Inner = t.TypeVar("Inner")
Outer = t.TypeVar("Outer")


@dataclass(frozen=True)
class AdapterCodec(t.Generic[Outer, Inner]):
    encode: t.Callable[[Outer], Inner]
    decode: t.Callable[[Inner], Outer]

    @staticmethod
    def identity() -> AdapterCodec[Outer, Outer]:
        return AdapterCodec(lambda x: x, lambda x: x)


@dataclass(frozen=True)
class AdapterFieldType(FieldType[Outer], t.Generic[Outer, Inner]):
    inner: FieldType[Inner]
    adapter: AdapterCodec[Outer, Inner]

    self_as_fixed: FixedFieldType[Outer] | None = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "self_as_fixed",
            FixedAdapterFieldType.new(self.inner, self.adapter),
        )

    def encode(self, value: Outer) -> ec.BlockTree:
        return self.inner.encode(self.adapter.encode(value))

    def decode(self, entry: ec.Array, fetch: FetchFn) -> Outer:
        value = self.inner.decode(entry, fetch)
        return self.adapter.decode(value)

    def as_fixed(self) -> FixedFieldType[Outer] | None:
        return self.self_as_fixed

    def is_outlinkable(self) -> bool:
        return self.inner.is_outlinkable()

    def configure(self, entry: ec.Array) -> None:
        self.inner.configure(entry)


@dataclass(frozen=True)
class FixedAdapterFieldType(FixedFieldType[Outer], t.Generic[Outer, Inner]):
    inner: FixedFieldType[Inner]
    adapter: AdapterCodec[Outer, Inner]

    @classmethod
    def new(
        cls,
        inner: FieldType[Inner],
        adapter: AdapterCodec[Outer, Inner],
    ) -> t.Self | None:
        fixed_field_type = inner.as_fixed()
        if fixed_field_type is None:
            return None
        return cls(fixed_field_type, adapter)

    def get_size(self) -> int:
        return self.inner.get_size()

    def get_alignment(self) -> int:
        return self.inner.get_alignment()

    def encode_bytes(self, value: Outer) -> bytes:
        return self.inner.encode_bytes(self.adapter.encode(value))

    def decode_bytes(self, data: tx.Buffer) -> Outer:
        return self.adapter.decode(self.inner.decode_bytes(data))
