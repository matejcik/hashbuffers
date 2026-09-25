"""Tests for trezorproto bridge: protobuf MessageType <-> Hashbuffers."""

import pytest
from trezorlib import messages, protobuf

from hashbuffers.trezorproto import deserialize, message_from_json, serialize


class TestSimpleMessages:
    def test_success_roundtrip(self):
        msg = messages.Success(message="Operation successful")
        decoded = deserialize(messages.Success, *serialize(msg))
        assert decoded.message == "Operation successful"

    def test_success_default(self):
        msg = messages.Success()
        decoded = deserialize(messages.Success, *serialize(msg))
        assert decoded.message == ""

    def test_failure_roundtrip(self):
        msg = messages.Failure(
            code=messages.FailureType.DataError, message="Data error"
        )
        decoded = deserialize(messages.Failure, *serialize(msg))
        assert decoded.code == messages.FailureType.DataError
        assert decoded.message == "Data error"

    def test_failure_null_fields(self):
        msg = messages.Failure()
        decoded = deserialize(messages.Failure, *serialize(msg))
        assert decoded.code is None
        assert decoded.message is None


class TestBytesFields:
    def test_bytes_roundtrip(self):
        msg = messages.Entropy(entropy=b"\xde\xad\xbe\xef" * 8)
        decoded = deserialize(messages.Entropy, *serialize(msg))
        assert decoded.entropy == b"\xde\xad\xbe\xef" * 8

    def test_empty_bytes(self):
        msg = messages.Entropy(entropy=b"")
        decoded = deserialize(messages.Entropy, *serialize(msg))
        assert decoded.entropy == b""


class TestEnumFields:
    def test_enum_roundtrip(self):
        msg = messages.Failure(code=messages.FailureType.ActionCancelled)
        decoded = deserialize(messages.Failure, *serialize(msg))
        assert decoded.code == messages.FailureType.ActionCancelled

    def test_enum_zero_value(self):
        """Enum with value 0 should round-trip (not be confused with NULL)."""
        msg = messages.SignTx(
            outputs_count=1,
            inputs_count=1,
            amount_unit=messages.AmountUnit.BITCOIN,  # value 0
        )
        decoded = deserialize(messages.SignTx, *serialize(msg))
        assert decoded.amount_unit == messages.AmountUnit.BITCOIN


class TestBoolFields:
    def test_bool_roundtrip(self):
        msg = messages.SignTx(
            outputs_count=1,
            inputs_count=1,
            serialize=False,
            decred_staking_ticket=True,
        )
        decoded = deserialize(messages.SignTx, *serialize(msg))
        assert decoded.serialize is False
        assert decoded.decred_staking_ticket is True

    def test_bool_default(self):
        msg = messages.SignTx(outputs_count=1, inputs_count=1)
        decoded = deserialize(messages.SignTx, *serialize(msg))
        assert decoded.serialize is True
        assert decoded.decred_staking_ticket is False


class TestLargeIntegers:
    def test_large_u32(self):
        msg = messages.SignTx(
            outputs_count=0xDEADBEEF,
            inputs_count=1,
        )
        decoded = deserialize(messages.SignTx, *serialize(msg))
        assert decoded.outputs_count == 0xDEADBEEF


class TestRepeatedFields:
    def test_repeated_strings(self):
        msg = messages.BenchmarkNames(names=["alpha", "beta", "gamma"])
        decoded = deserialize(messages.BenchmarkNames, *serialize(msg))
        assert decoded.names == ["alpha", "beta", "gamma"]

    def test_empty_repeated(self):
        msg = messages.BenchmarkNames()
        decoded = deserialize(messages.BenchmarkNames, *serialize(msg))
        assert decoded.names == []

    def test_repeated_ints(self):
        msg = messages.TxInput(
            address_n=[44, 0, 0, 0, 0],
            prev_hash=b"\xab" * 32,
            prev_index=0,
            amount=100000,
        )
        decoded = deserialize(messages.TxInput, *serialize(msg))
        assert decoded.address_n == [44, 0, 0, 0, 0]


class TestNestedMessages:
    def test_nested_roundtrip(self):
        msg = messages.TxAck(
            tx=messages.TransactionType(
                version=2,
                lock_time=500000,
            )
        )
        decoded = deserialize(messages.TxAck, *serialize(msg))
        assert decoded.tx is not None
        assert decoded.tx.version == 2
        assert decoded.tx.lock_time == 500000

    def test_nested_null(self):
        msg = messages.TxAck()
        decoded = deserialize(messages.TxAck, *serialize(msg))
        assert decoded.tx is None


class TestSignTx:
    def test_complex_message(self):
        msg = messages.SignTx(
            outputs_count=5,
            inputs_count=3,
            coin_name="Litecoin",
            version=2,
            lock_time=500000,
            amount_unit=messages.AmountUnit.MILLIBITCOIN,
            decred_staking_ticket=False,
            serialize=True,
        )
        decoded = deserialize(messages.SignTx, *serialize(msg))
        assert decoded.outputs_count == 5
        assert decoded.inputs_count == 3
        assert decoded.coin_name == "Litecoin"
        assert decoded.version == 2
        assert decoded.lock_time == 500000
        assert decoded.amount_unit == messages.AmountUnit.MILLIBITCOIN
        assert decoded.decred_staking_ticket is False
        assert decoded.serialize is True


class TestTxInput:
    def test_full_roundtrip(self):
        msg = messages.TxInput(
            address_n=[44, 0, 0, 0, 0],
            prev_hash=b"\xab" * 32,
            prev_index=0,
            script_sig=b"\x00\x14" + b"\xcd" * 20,
            sequence=0xFFFFFFFE,
            script_type=messages.InputScriptType.SPENDWITNESS,
            amount=100000,
        )
        decoded = deserialize(messages.TxInput, *serialize(msg))
        assert decoded.address_n == [44, 0, 0, 0, 0]
        assert decoded.prev_hash == b"\xab" * 32
        assert decoded.prev_index == 0
        assert decoded.script_sig == b"\x00\x14" + b"\xcd" * 20
        assert decoded.sequence == 0xFFFFFFFE
        assert decoded.script_type == messages.InputScriptType.SPENDWITNESS
        assert decoded.amount == 100000

    def test_defaults_preserved(self):
        msg = messages.TxInput(
            prev_hash=b"\x00" * 32,
            prev_index=0,
            amount=0,
        )
        decoded = deserialize(messages.TxInput, *serialize(msg))
        assert decoded.sequence == 4294967295
        assert decoded.script_type == messages.InputScriptType.SPENDADDRESS
        assert decoded.coinjoin_flags == 0


class TestEmptyMessage:
    def test_empty_roundtrip(self):
        msg = messages.BenchmarkListNames()
        decoded = deserialize(messages.BenchmarkListNames, *serialize(msg))
        assert isinstance(decoded, messages.BenchmarkListNames)


class TestMessageFromJson:
    def test_roundtrip_via_to_dict(self):
        original = messages.Failure(
            code=messages.FailureType.DataError, message="Data error"
        )
        recovered = message_from_json(
            "Failure", protobuf.to_dict(original, hexlify_bytes=True)
        )
        assert recovered == original
        decoded = deserialize(messages.Failure, *serialize(recovered))
        assert decoded == original

    def test_unknown_type(self):
        with pytest.raises(ValueError, match="Unknown protobuf message type"):
            message_from_json("NotARealMessage", {})

    def test_not_a_message_class(self):
        with pytest.raises(ValueError, match="Not a protobuf message class"):
            message_from_json("FailureType", {})
