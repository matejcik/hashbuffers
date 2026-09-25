"""Smoke tests for hashbuffers.__main__ CLI."""

from __future__ import annotations

import base64
import io
import sys

import pytest

from hashbuffers.__main__ import _read_stdin, _try_decode, main


class _FakeStdin:
    def __init__(self, data: bytes) -> None:
        self.buffer = io.BytesIO(data)

    def isatty(self) -> bool:
        return False


def test_try_decode_hex() -> None:
    raw = bytes.fromhex("060001002a20")
    assert _try_decode(raw.hex()) == raw
    assert _try_decode(f"  {raw.hex()}  ") == raw


def test_try_decode_base64() -> None:
    raw = bytes.fromhex("060001002a20")
    encoded = base64.b64encode(raw).decode("ascii")
    assert _try_decode(encoded) == raw


def test_try_decode_invalid() -> None:
    with pytest.raises(ValueError, match="Cannot decode"):
        _try_decode("not-valid-encoding!!!")


def test_read_stdin_hex(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = bytes.fromhex("060001002a20")
    monkeypatch.setattr(sys, "stdin", _FakeStdin(raw.hex().encode("ascii")))
    assert _read_stdin() == raw


def test_read_stdin_raw_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = bytes.fromhex("060001002a20")
    monkeypatch.setattr(sys, "stdin", _FakeStdin(raw))
    assert _read_stdin() == raw


def test_read_stdin_empty_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", _FakeStdin(b""))
    with pytest.raises(SystemExit) as exc:
        _read_stdin()
    assert exc.value.code == 1


# Empty TABLE block: type TABLE, content size 0, struct id 0.
_EMPTY_TABLE = "00200000"


def test_main_hex_arg(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["hashbuffers", _EMPTY_TABLE])
    main()
    out = capsys.readouterr().out
    assert "TABLE block" in out


def test_main_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["hashbuffers", "--json", _EMPTY_TABLE])
    main()
    out = capsys.readouterr().out
    assert '"block_type": "TABLE"' in out


def test_main_invalid_arg_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["hashbuffers", "not-valid-encoding!!!"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1


def test_main_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["hashbuffers"])
    monkeypatch.setattr(sys, "stdin", _FakeStdin(_EMPTY_TABLE.encode("ascii")))
    main()
    out = capsys.readouterr().out
    assert "TABLE block" in out


def test_main_max_depth(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A 3-level nested TABLE; --max-depth 1 stops descent after one level.
    # Embedded TABLE elements are headerless arrays: a 2-byte vtable entry whose
    # value is the heap start (2), followed by 2 bytes of padding to 4-alignment.
    inner = b""  # empty TABLE array
    level1 = bytes.fromhex("02200000") + inner
    level2 = bytes.fromhex("08200000") + bytes.fromhex("02200000") + level1
    monkeypatch.setattr(sys, "argv", ["hashbuffers", "--max-depth", "1", level2.hex()])
    main()
    out = capsys.readouterr().out
    assert "max depth 1 reached" in out
