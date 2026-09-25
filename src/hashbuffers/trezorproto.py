"""Bridge between trezorlib protobuf MessageType classes and Hashbuffers."""

from __future__ import annotations

import typing as t
from enum import IntEnum

from . import codec as ec
from .data_model.adapter import AdapterCodec, AdapterFieldType
from .data_model.common import FetchFn, FieldType
from .data_model.struct import StructField, StructType
from .schema import (
    I32,
    I64,
    U16,
    U32,
    U64,
    Array,
    Bool,
    Bytes,
    EnumType,
    String,
)

if t.TYPE_CHECKING:
    from trezorlib import protobuf

MT = t.TypeVar("MT", bound="protobuf.MessageType")


class _MessageRef(AdapterFieldType[MT, t.Mapping[str, t.Any]]):
    """Adapter from a protobuf message to the StructType of its fields.

    The adapter is built on first use so a message that contains itself does
    not recurse while the field list is constructed. Building the message
    reads every field, so a one-link outlink is followed then.
    """

    def __init__(self, msg_type: type[MT]) -> None:
        self.msg_type = msg_type
        adapter = AdapterCodec(encode=self._to_mapping, decode=self._from_mapping)
        struct = _hb_struct_for_message(msg_type)
        super().__init__(struct, adapter)

    def _to_mapping(self, msg: MT) -> t.Mapping[str, t.Any]:
        mapping: dict[str, t.Any] = {}
        for field in self.msg_type.FIELDS.values():
            value = getattr(msg, field.name, None)
            if field.repeated and value is None:
                value = []
            if value is None or (field.repeated and not value):
                continue
            mapping[field.name] = value
        return mapping

    def _from_mapping(self, mapping: t.Mapping[str, t.Any]) -> MT:
        kwargs: dict[str, t.Any] = {}
        for ftag, field in self.msg_type.FIELDS.items():
            value = mapping[field.name]
            if value is None:
                if field.repeated:
                    kwargs[field.name] = []
                elif field.required:
                    raise ValueError(
                        f"Required field '{field.name}' (tag {ftag}) is missing"
                    )
                elif field.default is not None:
                    kwargs[field.name] = field.default
                continue
            kwargs[field.name] = value
        return self.msg_type(**kwargs)


# Protobuf type name -> hashbuffers schema type
_PROTO_TYPE_MAP: dict[str, FieldType[t.Any]] = {
    "uint32": U32,
    "uint64": U64,
    "sint32": I32,
    "sint64": I64,
    "bool": Bool,
    "bytes": Bytes,
    "string": String,
}


def _hb_type_for_field(field: "protobuf.Field") -> FieldType[t.Any]:
    hb_type = _PROTO_TYPE_MAP.get(field.proto_type)
    if hb_type is not None:
        if field.repeated:
            return Array(hb_type)
        return hb_type

    py_type = field.py_type

    if issubclass(py_type, IntEnum):
        enum_type = EnumType(py_type, U16)
        if field.repeated:
            return Array(enum_type)
        return enum_type

    msg_type = _MessageRef(py_type)
    if field.repeated:
        return Array(msg_type)
    return msg_type


def _hb_struct_for_message(msg_type: type[MT]) -> StructType:
    fields: list[StructField[t.Any]] = []
    for ftag, field in msg_type.FIELDS.items():
        fields.append(
            StructField(
                index=ftag - 1,
                name=field.name,
                type=_hb_type_for_field(field),
                required=False,
            )
        )
    return StructType(fields, msg_type.MESSAGE_WIRE_TYPE)


def serialize(msg: "protobuf.MessageType") -> tuple[bytes, ec.BlockStore]:
    tree = _MessageRef(type(msg)).encode(msg)
    block = ec.Block.from_array(tree.root)
    return block.encode(), tree.outlinks


def deserialize(
    msg_type: type[MT],
    data: bytes,
    fetch: FetchFn | ec.BlockStore,
) -> MT:
    if isinstance(fetch, ec.BlockStore):
        fetch = fetch.fetch
    table = ec.TableBlock.decode(data)
    return _MessageRef(msg_type).decode(table.body, fetch)


def message_from_json(
    type_name: str, payload: dict[str, t.Any]
) -> "protobuf.MessageType":
    """Rebuild a trezorlib MessageType from a JSON corpus record.

    ``type_name`` is the class name in ``trezorlib.messages`` (the ``type`` field
    of a ``tests/protobuf_corpus`` record); ``payload`` is that record's
    ``payload`` dict as produced by ``protobuf.to_dict(..., hexlify_bytes=True)``.
    """
    from trezorlib import messages
    from trezorlib import protobuf as pb

    try:
        cls = getattr(messages, type_name)
    except AttributeError as e:
        raise ValueError(f"Unknown protobuf message type: {type_name}") from e
    if not isinstance(cls, type) or not issubclass(cls, pb.MessageType):
        raise ValueError(f"Not a protobuf message class: {type_name}")
    return pb.dict_to_proto(cls, payload)
