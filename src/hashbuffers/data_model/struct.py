from __future__ import annotations

import typing as t
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass, field

from .. import codec as ec
from .common import FetchFn, FieldType, is_outlink, resolve_outlink

T = t.TypeVar("T")


class _Unset:
    pass


_UNSET = _Unset()


@dataclass
class LazyLink(t.Generic[T]):
    """A struct value stored behind one outlink, fetched on first `get()`.

    `fetch` is stored rather than passed in, so that the caller can hand over a
    `checked_fetch` that validates what this link is allowed to point at.
    """

    link: ec.Link
    decode: t.Callable[[ec.Array, FetchFn], T]
    fetch: FetchFn
    _value: T | _Unset = field(default=_UNSET, init=False, repr=False)

    def get(self) -> T:
        if isinstance(self._value, _Unset):
            array = resolve_outlink(self.link, self.fetch)
            self._value = self.decode(array, self.fetch)
        return self._value


@dataclass(frozen=True)
class StructField(t.Generic[T]):
    index: int
    name: str
    type: FieldType[T]
    required: bool = False
    inline: bool = False


class LazyStructMapping(MutableMapping[str, t.Any]):
    """Decoded struct fields.

    Present fields are already values. An outlinked field stays a `LazyLink`
    until it is read.
    """

    def __init__(self, values: dict[str, t.Any]) -> None:
        self._values = values

    def __getitem__(self, key: str) -> t.Any:
        value = self._values[key]
        if isinstance(value, LazyLink):
            value = value.get()
            self._values[key] = value
        return value

    def __setitem__(self, key: str, value: t.Any) -> None:
        if key not in self._values:
            raise KeyError(key)
        self._values[key] = value

    def __delitem__(self, key: str) -> None:
        raise TypeError("Cannot delete a struct field")

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)


class StructType(FieldType[t.Mapping[str, t.Any]]):
    def __init__(
        self,
        fields: t.Collection[StructField[t.Any]],
        struct_id: int | None = None,
    ) -> None:
        self.fields = {field.index: field for field in fields}
        self.struct_id = struct_id
        names = set(field.name for field in fields)
        if len(fields) != len(self.fields) or len(names) != len(self.fields):
            raise ValueError("Duplicate field indices or names")

    def encode(self, value: t.Mapping[str, t.Any]) -> ec.BlockTree:
        entries: dict[int, ec.Array | None] = {}
        outlinks: ec.BlockStore = ec.BlockStore()

        for name in value:
            if not any(field.name == name for field in self.fields.values()):
                raise ValueError(f"Unknown field name: {name}")

        for field in self.fields.values():
            field_value = value.get(field.name)
            if field_value is None:
                if field.required:
                    raise ValueError(f"Required field '{field.name}' is missing")
                else:
                    continue
            tree = field.type.encode(field_value)
            entries[field.index] = tree.root
            outlinks.update(tree.outlinks)

        max_index = max(entries.keys(), default=-1)
        entries_list: list[ec.Array | ec.InlineArray | None] = [None] * (max_index + 1)
        for index, entry in entries.items():
            if self.fields[index].inline and entry is not None:
                entry = ec.InlineArray(entry)
            entries_list[index] = entry
        tree = ec.fit_struct(entries_list).extended_with(outlinks)
        if self.struct_id is not None and isinstance(tree.root, ec.Table):
            tree.root.struct_id = self.struct_id
        return tree

    def _decode_field(
        self, field: StructField[t.Any], array: ec.Array, fetch: FetchFn
    ) -> t.Any:
        if isinstance(array, ec.Links) and field.inline:
            # inline field must be fully contained in the struct block
            raise ValueError(f"Inline field '{field.name}' cannot be linked.")

        if is_outlink(array):
            if not field.type.is_outlinkable():
                raise ValueError(f"Outlinked field '{field.name}' is not outlinkable")
            return LazyLink(array[0], field.type.decode, fetch)

        field.type.configure(array)
        return field.type.decode(array, fetch)

    def decode(self, entry: ec.Array, fetch: FetchFn) -> LazyStructMapping:
        if not isinstance(entry, ec.Table):
            raise ValueError(f"Expected TABLE block, got {type(entry)}")
        # 0xffff means the id is absent. Embedded TABLEs have no header to carry one.
        if self.struct_id is not None and entry.struct_id not in (
            self.struct_id,
            ec.STRUCT_ID_UNSPECIFIED,
        ):
            raise ValueError(
                f"Struct ID mismatch: expected {self.struct_id}, got {entry.struct_id}"
            )

        values: dict[str, t.Any] = {}
        for struct_field in self.fields.values():
            slot = entry.get(struct_field.index)
            array = slot.decode()
            if array is None:
                if struct_field.required:
                    raise ValueError(f"Required field '{struct_field.name}' is missing")
                values[struct_field.name] = None
                continue
            values[struct_field.name] = self._decode_field(struct_field, array, fetch)
        return LazyStructMapping(values)

    def is_outlinkable(self) -> bool:
        return True
