import typing as t
from abc import ABC, abstractmethod

import typing_extensions as tx

from .. import codec as ec
from ..util import align_up

T = t.TypeVar("T")

FetchFn = t.Callable[[bytes], ec.Block]


class FieldType(ABC, t.Generic[T]):
    """Type of a hashbuffers schema member.

    Represents a struct member or an element of a variable-length array.
    Converts between a value of type T and its representation as an Array.
    """

    @abstractmethod
    def encode(self, value: T) -> ec.BlockTree:
        """Encode a value of this field's type into an array.

        Possibly storing sub-fields in a block tree.
        """
        raise NotImplementedError

    def configure(self, entry: ec.Array) -> None:
        """Fill out array's auxilliary variables from schema.

        Called before decoding an array received in a TABLE, in which case
        fields carried by the block header are missing. Provides schema
        knowledge.
        """

    @abstractmethod
    def decode(self, entry: ec.Array, fetch: FetchFn) -> T:
        """Decode a value of this field's type from an array.

        `fetch` can be used to resolve links.

        The array is assumed to have all its required auxilliary variables set.
        """
        raise NotImplementedError

    @abstractmethod
    def is_outlinkable(self) -> bool:
        """Whether this field's values can ever be outlinked.

        Per spec, outlinks are only allowed if the encoded value is over
        LINK_SIZE bytes. Some field types (e.g., primitive ints) can never
        exceed that size, so encountering a link instead of an inline array in a
        TABLE is always an error, regardless of the link fetch result.
        """
        raise NotImplementedError

    def as_fixed(self) -> "FixedFieldType[T] | None":
        """If this field type is fixed-size, return the corresponding
        FixedFieldType instance.

        Used by the schema DSL to convert a field type into its equivalent
        array-element type.
        """
        return None


class FixedFieldType(ABC, t.Generic[T]):
    """Fixed-size field type.

    Represents an element of a DATA array, that is, converts between a value of
    type T and a fixed-size byte representation of that value.
    """

    @abstractmethod
    def get_size(self) -> int:
        """Return the byte size of encoded representation of T."""
        raise NotImplementedError

    @abstractmethod
    def get_alignment(self) -> int:
        """Return the alignment of encoded representation of T."""
        raise NotImplementedError

    @abstractmethod
    def encode_bytes(self, value: T) -> bytes:
        """Encode a value of this field's type into a byte string of exactly
        `get_size()` bytes."""
        raise NotImplementedError

    @abstractmethod
    def decode_bytes(self, data: tx.Buffer) -> T:
        """Decode a byte string of exactly `get_size()` bytes into a value of
        this field's type."""
        raise NotImplementedError

    def get_stride(self) -> int:
        """Return the length in bytes of an element of a byte array representing
        this type.

        Includes the necessary padding to align the encoded value to its
        alignment.
        """
        return align_up(self.get_size(), self.get_alignment())


def is_outlink(entry: ec.Array) -> t.TypeGuard[ec.Links]:
    """Whether the given array is a single-element outlink."""
    return isinstance(entry, ec.Links) and len(entry) == 1


def resolve_outlink(link: ec.Link, fetch: FetchFn) -> ec.Array:
    """Resolve a single-element outlink into its target array."""
    block = fetch(link.digest)
    if block.element_count() != link.limit:
        raise ValueError(f"Expected {link.limit} entries, got {block.element_count()}")
    return block.body


def maybe_resolve_outlink(entry: ec.Array, fetch: FetchFn) -> ec.Array:
    """Resolve a single-element outlink into its target array, if it is one.

    Otherwise, return the original array unchanged.
    """
    if not is_outlink(entry):
        return entry
    return resolve_outlink(entry[0], fetch)
