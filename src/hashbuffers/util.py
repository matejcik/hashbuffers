import typing as t

import typing_extensions as tx

T = t.TypeVar("T")


def chunk_even_sized(elements: t.Sequence[T], max_per_chunk: int) -> list[list[T]]:
    """Fair chunking: split `elements` into the minimal number of chunks of at
    most `max_per_chunk` elements, where any two chunks differ in size by at most
    one. Used for DATA arrays and for the LINKS layers of a link tree.
    """
    if max_per_chunk <= 0:
        raise ValueError(f"max_per_chunk {max_per_chunk} is not positive")

    element_count = len(elements)
    if element_count == 0:
        return []

    chunk_count = -(-element_count // max_per_chunk)  # ceil
    n_big = -(-element_count // chunk_count)
    n_small = element_count // chunk_count
    big_chunk_count = element_count % chunk_count

    chunks: list[list[T]] = []
    start = 0
    for _ in range(big_chunk_count):
        chunks.append(list(elements[start : start + n_big]))
        start += n_big
    while start < element_count:
        chunks.append(list(elements[start : start + n_small]))
        start += n_small
    return chunks


def unpack_flat_array(data: tx.Buffer, elem_size: int) -> t.Iterator[memoryview]:
    """Split a flat DATA payload into `elem_size`-byte elements."""
    data = memoryview(data)
    if len(data) % elem_size != 0:
        raise ValueError(
            f"Data length {len(data)} is not divisible by element size {elem_size}"
        )
    for i in range(0, len(data), elem_size):
        yield data[i : i + elem_size]


def bit_length(value: int, signed: bool) -> int:
    if value == 0:
        # zero is canonically encoded as the empty array even in signed case
        return 0
    if not signed:
        return value.bit_length()
    else:
        return (value + (value < 0)).bit_length() + 1
