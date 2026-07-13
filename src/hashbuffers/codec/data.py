import typing as t
from dataclasses import dataclass

from ..util import pack_flat_array, unpack_flat_array
from .base import Block, BlockType, Tagged16


@dataclass
class DataBlock(Block[bytes]):
    data: bytes
    stride: int

    BLOCK_TYPE = BlockType.DATA

    @classmethod
    def build(cls, data: bytes, *, stride: int) -> t.Self:
        if stride <= 0:
            raise ValueError("Stride must be positive")
        new = cls(cls.BLOCK_TYPE, 0, data, stride)
        new.size = new.compute_size()
        return new

    def compute_size(self) -> int:
        return 4 + len(self.data)

    @classmethod
    def build_array(cls, data: t.Sequence[bytes], stride: int | None = None) -> t.Self:
        if not data:
            raise ValueError("Data sequence must not be empty")
        elem_size = len(data[0])
        if not all(len(elem) == elem_size for elem in data):
            raise ValueError("All elements must have the same length")
        if stride is None:
            stride = elem_size
        if stride < elem_size:
            raise ValueError("Stride must be at least element size")
        if stride <= 0:
            raise ValueError("Stride must be positive")
        array_data = pack_flat_array(data, stride)
        return cls.build(array_data, stride=stride)

    def get_data(self) -> memoryview:
        return memoryview(self.data)

    def get_element(self, index: int) -> bytes:
        return self.data[index * self.stride : (index + 1) * self.stride]

    def element_count(self) -> int:
        return len(self.data) // self.stride

    def validate(self) -> None:
        super().validate()
        if self.size < 4:
            raise ValueError("DATA block must be at least 4 bytes")
        if self.stride <= 0:
            raise ValueError("Stride must be positive")
        if len(self.data) % self.stride != 0:
            raise ValueError(
                f"Data length {len(self.data)} is not a multiple of stride {self.stride}"
            )

    def _encode_without_validation(self) -> bytes:
        w = self._start_encode()
        # encode elem_info t16: 3 reserved bits (all zero) | 13 bits stride
        w.write(Tagged16(0, self.stride).encode())
        w.write(self.data)
        return w.getvalue()

    @classmethod
    def _decode_without_validation(cls, data: bytes) -> t.Self:
        r, size = cls._start_decode(data)
        elem_info = Tagged16.decode(r.read_exact(2))
        if elem_info.parameters != 0:
            raise ValueError("Reserved bits in elem_info are set")
        stride = elem_info.number
        if stride == 0:
            raise ValueError("Stride must not be zero")
        array_data = r.read_until(size)
        r.done()
        return cls(cls.BLOCK_TYPE, size, array_data, stride)

    def __len__(self) -> int:
        return self.element_count()

    def __iter__(self) -> t.Iterator[bytes]:
        return unpack_flat_array(self.data, self.stride)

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
