import typing as t

import typing_extensions as tx

from .. import codec as ec
from ..arrays import (
    LinkTree,
    TreeArray,
    build_data_array,
    build_data_array_from_buffer,
    build_table_array,
    build_utf8_data_array,
)
from ..util import unpack_flat_array
from .common import FetchFn, FieldType, FixedFieldType, is_outlink, resolve_outlink

T = t.TypeVar("T")
E = t.TypeVar("E")


class FixedArrayType(FixedFieldType[t.Sequence[T]]):
    element_type: FixedFieldType[T]
    count: int

    def __init__(self, element_type: FixedFieldType[T], count: int) -> None:
        self.element_type = element_type
        self.count = count

        if not 0 <= self.get_size() <= ec.SIZE_MAX:
            raise ValueError(f"Array size {self.get_size()} is too large")

    def get_size(self) -> int:
        return self.element_type.get_size() * self.count

    def encode_bytes(self, value: t.Sequence[T]) -> bytes:
        if len(value) != self.count:
            raise ValueError(
                f"FixedArray expects {self.count} elements, got {len(value)}"
            )
        byte_values = [self.element_type.encode_bytes(v) for v in value]
        assert all(len(bv) == self.element_type.get_size() for bv in byte_values)
        return b"".join(byte_values)

    def decode_bytes(self, data: tx.Buffer) -> t.Sequence[T]:
        data_len = len(memoryview(data))
        if data_len != self.get_size():
            raise ValueError(f"Expected {self.get_size()} bytes, got {data_len}")
        byte_values = unpack_flat_array(data, self.element_type.get_size())
        return [self.element_type.decode_bytes(v) for v in byte_values]


class BytestringType(FieldType[bytes]):
    def encode(self, value: bytes) -> ec.BlockTree:
        return build_data_array_from_buffer(value, stride=1)

    def decode(self, entry: ec.Array, fetch: FetchFn) -> bytes:
        tree = LinkTree(entry, fetch, ec.EntryType.DATA)
        result = bytearray()
        for _, leaf in tree.collect_leaves():
            assert isinstance(leaf, ec.Data)
            result.extend(leaf.data)
        return bytes(result)

    def is_outlinkable(self) -> bool:
        return True


class Utf8Type(FieldType[str]):
    """A UTF-8 string. Every split DATA leaf is a valid UTF-8 string."""

    def encode(self, value: str) -> ec.BlockTree:
        return build_utf8_data_array(value)

    def decode(self, entry: ec.Array, fetch: FetchFn) -> str:
        tree = LinkTree(entry, fetch, ec.EntryType.DATA)
        parts = []
        for _, leaf in tree.collect_leaves():
            assert isinstance(leaf, ec.Data)
            parts.append(bytes(leaf.data).decode("utf-8"))
        return "".join(parts)

    def is_outlinkable(self) -> bool:
        return True


def check_count(expected_count: int | None, actual_count: int) -> None:
    if expected_count is not None and actual_count != expected_count:
        raise ValueError(f"Array expects {expected_count} elements, got {actual_count}")


class DataArrayType(FieldType[t.Sequence[T]]):
    def __init__(self, field_type: FixedFieldType[T], count: int | None = None) -> None:
        self.fixed_field_type = field_type
        self.count = count

        if count is not None and count * field_type.get_size() <= ec.SIZE_MAX:
            self.fixed_array_type = FixedArrayType(field_type, count)
        else:
            self.fixed_array_type = None

    def configure(self, entry: ec.Array) -> None:
        if isinstance(entry, ec.Data):
            entry.stride = self.fixed_field_type.get_size()

    def decode(self, entry: ec.Array, fetch: FetchFn) -> t.Sequence[T]:
        stride = self.fixed_field_type.get_size()
        if isinstance(entry, ec.Data):
            if entry.stride != stride:
                raise ValueError(f"Expected stride {stride}, got {entry.stride}")
            # configure() may have changed the stride. re-run validation
            entry.validate()
        check_count(self.count, entry.element_count())
        return TreeArray(
            entry,
            fetch,
            ec.EntryType.DATA,
            self.fixed_field_type.decode_bytes,
        )

    def encode(self, value: t.Sequence[T]) -> ec.BlockTree:
        check_count(self.count, len(value))
        data = [self.fixed_field_type.encode_bytes(v) for v in value]
        assert all(len(d) == self.fixed_field_type.get_size() for d in data)
        return build_data_array(data, stride=self.fixed_field_type.get_size())

    def as_fixed(self) -> FixedArrayType[T] | None:
        return self.fixed_array_type

    def is_outlinkable(self) -> bool:
        if self.count is None:
            return True
        return self.fixed_field_type.get_size() * self.count > ec.Link.SIZE


class TableArrayType(FieldType[t.Sequence[T]]):
    def __init__(self, field_type: FieldType[T], count: int | None = None) -> None:
        self.field_type = field_type
        self.count = count

    def decode(self, entry: ec.Array, fetch: FetchFn) -> t.Sequence[T]:
        check_count(self.count, entry.element_count())
        return TreeArray(entry, fetch, ec.EntryType.TABLE, self._decode_fn(fetch))

    def _decode_fn(self, fetch: FetchFn) -> t.Callable[[ec.Slot], T]:
        def decode(entry: ec.Slot) -> T:
            array = entry.decode()
            if array is None:
                raise ValueError("NULL field in TABLE-array")
            if is_outlink(array):
                # an outlinked block carries its own aux variables
                array = resolve_outlink(array[0], fetch)
            else:
                # an embedded array gets them from the schema
                self.field_type.configure(array)
            return self.field_type.decode(array, fetch)

        return decode

    def encode(self, value: t.Sequence[T]) -> ec.BlockTree:
        check_count(self.count, len(value))
        trees = [self.field_type.encode(v) for v in value]
        store = ec.BlockStore()
        for tree in trees:
            store.update(tree.outlinks)
        return build_table_array(tree.root for tree in trees).extended_with(store)

    def is_outlinkable(self) -> bool:
        return True
