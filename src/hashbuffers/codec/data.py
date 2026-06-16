import typing as t
from dataclasses import dataclass

from ..util import align_up, pack_flat_array, unpack_flat_array
from .base import Block, BlockType, Tagged16

# elem_info layout: 2 bits align_power | 1 bit reserved | 13 bits elem_size
ALIGN_POWER_MASK = 0b011
RESERVED_MASK = 0b100
MAX_ALIGN_POWER = 2
MAX_ELEM_ALIGN = 1 << MAX_ALIGN_POWER  # 4


@dataclass
class DataBlock(Block[bytes]):
    data: bytes
    elem_size: int
    elem_align: int

    BLOCK_TYPE = BlockType.DATA

    @classmethod
    def build(cls, data: bytes, *, elem_size: int, elem_align: int = 1) -> t.Self:
        if elem_size <= 0:
            raise ValueError("Element size must be positive")
        new = cls(cls.BLOCK_TYPE, 0, data, elem_size, elem_align)
        new.size = new.compute_size()
        return new

    def compute_size(self) -> int:
        return 4 + len(self.data)

    @classmethod
    def build_array(cls, data: t.Sequence[bytes], *, align: int = 1) -> t.Self:
        if not data:
            raise ValueError("Data sequence must not be empty")
        elem_size = len(data[0])
        if not all(len(elem) == elem_size for elem in data):
            raise ValueError("All elements must have the same length")
        if elem_size < 1:
            raise ValueError("Element size must be positive")
        array_data = pack_flat_array(data, align)
        return cls.build(array_data, elem_size=elem_size, elem_align=align)

    def get_data(self) -> memoryview:
        return memoryview(self.data)

    def get_element(self, index: int) -> bytes:
        return self.data[index * self.elem_size : (index + 1) * self.elem_size]

    def element_count(self) -> int:
        return len(self.data) // align_up(self.elem_size, self.elem_align)

    def validate(self) -> None:
        super().validate()
        if self.size < 4:
            raise ValueError("DATA block must be at least 4 bytes")
        if (
            self.elem_align < 1
            or self.elem_align.bit_count() != 1
            or self.elem_align > MAX_ELEM_ALIGN
        ):
            raise ValueError(
                f"Invalid element alignment: {self.elem_align} " f"(must be 1, 2, or 4)"
            )
        if self.elem_size <= 0:
            raise ValueError("Element size must be positive")
        stride = align_up(self.elem_size, self.elem_align)
        if len(self.data) % stride != 0:
            raise ValueError(
                f"Data length {len(self.data)} is not a multiple of stride {stride}"
            )

    def _encode_without_validation(self) -> bytes:
        w = self._start_encode()
        # encode elem_info t16: 2 bits align_power | 1 bit reserved (0) | 13 bits elem_size
        align_power = self.elem_align.bit_length() - 1
        w.write(Tagged16(align_power, self.elem_size).encode())
        w.write(self.data)
        return w.getvalue()

    @classmethod
    def _decode_without_validation(cls, data: bytes) -> t.Self:
        r, size = cls._start_decode(data)
        elem_info = Tagged16.decode(r.read_exact(2))
        if elem_info.parameters & RESERVED_MASK:
            raise ValueError("Reserved bit in elem_info is set")
        align_power = elem_info.parameters & ALIGN_POWER_MASK
        if align_power > MAX_ALIGN_POWER:
            raise ValueError(f"align_power {align_power} out of range")
        elem_size = elem_info.number
        elem_align = 1 << align_power
        array_data = r.read_until(size)
        r.done()
        return cls(cls.BLOCK_TYPE, size, array_data, elem_size, elem_align)

    def __len__(self) -> int:
        return self.element_count()

    def __iter__(self) -> t.Iterator[bytes]:
        return unpack_flat_array(self.data, self.elem_size, self.elem_align)

    @t.overload
    def __getitem__(self, index: int) -> bytes: ...
    @t.overload
    def __getitem__(self, index: slice) -> t.Sequence[bytes]: ...

    def __getitem__(self, index: int | slice) -> bytes | t.Sequence[bytes]:
        if isinstance(index, int):
            return self.get_element(index)
        else:
            start, stop, step = index.indices(self.element_count())
            return [self.get_element(i) for i in range(start, stop, step)]
