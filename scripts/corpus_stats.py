#!/usr/bin/env python3
"""Compare protobuf vs hashbuffers encodings of a Trezor protobuf corpus.

Encode every unique corpus message both ways, weight stats by sighting count,
and save a tagged JSON snapshot so later hashbuffers tweaks can be compared
without keeping both library versions around.

Each snapshot also totals, per TABLE entry type, the bytes that type consumes
across the corpus: the 2-byte vtable slot, heap payload, and padding up to the
next item. The format no longer has padding, so that column is always 0; it is
kept so new snapshots stay comparable with older ones.

INLINE is not emitted by the current encoder. Scalar integer fields whose
value fits in 13 bits are stored as DATA instead. The snapshot sums, for
those fields, the DATA payload and the padding before the next item: that
is the heap space enabling INLINE would drop.

Run this with the *firmware* venv so trezorlib matches the corpus::

    cd trezor-firmware
    uv run python ../wire-format/scripts/corpus_stats.py --tag baseline
    uv run python ../wire-format/scripts/corpus_stats.py --tag after-inline
    uv run python ../wire-format/scripts/corpus_stats.py --compare baseline after-inline
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import typing as t
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum
from pathlib import Path

# Load hashbuffers from this checkout, not a possibly stale site-packages copy.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trezorlib import messages, protobuf

from hashbuffers import codec as ec
from hashbuffers.data_model.common import FetchFn
from hashbuffers.trezorproto import serialize
from hashbuffers.util import bit_length

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATS_DIR = REPO_ROOT / "stats"
DEFAULT_CORPUS_ROOT = REPO_ROOT.parent / "trezor-firmware" / "tests" / "protobuf_corpus"
BLE_LIMIT_DEFAULT = 210
TAG_RE = re.compile(r"^[A-Za-z0-9._+-]+$")


@dataclass
class EntryCost:
    """Bytes consumed by one table-entry type across walked TABLE blocks."""

    count: int = 0
    entry: int = 0
    heap: int = 0
    padding: int = 0
    sentinel: int = 0

    @property
    def total(self) -> int:
        return self.entry + self.heap + self.padding + self.sentinel

    def add_scaled(self, other: EntryCost, weight: int) -> None:
        self.count += other.count * weight
        self.entry += other.entry * weight
        self.heap += other.heap * weight
        self.padding += other.padding * weight
        self.sentinel += other.sentinel * weight

    def as_dict(self) -> dict[str, int]:
        return {
            "count": self.count,
            "entry": self.entry,
            "heap": self.heap,
            "padding": self.padding,
            "sentinel": self.sentinel,
            "total": self.total,
        }


def _padding_until_next(slots: Sequence[ec.Slot], index: int) -> int:
    """Gap between this slot's payload and the next slot's payload.

    Always 0: spans are packed with no padding. Kept for snapshot comparability.
    """
    return 0


def _account_table(table: ec.Table, acc: dict[str, EntryCost]) -> None:
    slots = table.slots
    for i, slot in enumerate(slots):
        cost = acc[slot.entry.type.name]
        cost.count += 1
        cost.entry += 2
        cost.heap += len(slot.body_bytes)
        cost.padding += _padding_until_next(slots, i)

        if slot.entry.type is ec.EntryType.TABLE:
            try:
                nested = slot.decode()
            except Exception:
                continue
            if isinstance(nested, ec.Table):
                _account_table(nested, acc)


def entry_costs_of(root: bytes, store: ec.BlockStore) -> dict[str, EntryCost]:
    """Sum per-type table-entry cost over the root and every stored block."""
    acc: dict[str, EntryCost] = defaultdict(EntryCost)

    def consider(data: bytes) -> None:
        try:
            block = ec.Block.decode(data)
        except Exception:
            return
        if isinstance(block.body, ec.Table):
            _account_table(block.body, acc)

    consider(root)
    for outlink in store.blocks.values():
        consider(outlink.block_bytes)
    return acc


@dataclass
class InlineSaving:
    """Heap bytes of scalar ints that fit INLINE but are stored as DATA.

    ``raw`` is the integer payload. ``padding`` is the gap before the next
    item. Both would disappear if the value lived in the vtable slot.
    """

    count: int = 0
    raw: int = 0
    padding: int = 0

    @property
    def total(self) -> int:
        return self.raw + self.padding

    def add_scaled(self, other: InlineSaving, weight: int) -> None:
        self.count += other.count * weight
        self.raw += other.raw * weight
        self.padding += other.padding * weight

    def as_dict(self) -> dict[str, int]:
        return {
            "count": self.count,
            "raw": self.raw,
            "padding": self.padding,
            "total": self.total,
        }


def _scalar_int_signed(field: protobuf.Field) -> bool | None:
    """Signedness of a scalar integer field, or None if it is not one.

    Repeated fields are arrays, so they are not INLINE candidates. Bool and
    enums are integer-backed (U8 / U16).
    """
    if field.repeated:
        return None
    if field.proto_type in ("uint32", "uint64", "bool"):
        return False
    if field.proto_type in ("sint32", "sint64"):
        return True
    py_type = field.py_type
    if isinstance(py_type, type) and issubclass(py_type, IntEnum):
        return False
    return None


def _account_inline(
    msg_type: type[protobuf.MessageType],
    table: ec.Table,
    fetch: FetchFn,
    acc: InlineSaving,
) -> None:
    for ftag, field in msg_type.FIELDS.items():
        index = ftag - 1
        slot = table.get(index)
        if slot.is_null():
            continue

        signed = _scalar_int_signed(field)
        if signed is not None:
            if slot.entry.type is not ec.EntryType.DATA:
                continue
            raw = bytes(slot.body_bytes)
            value = int.from_bytes(raw, "little", signed=signed) if raw else 0
            if bit_length(value, signed) > ec.VALUE_BITS:
                continue
            acc.count += 1
            acc.raw += len(raw)
            if index < len(table.slots):
                acc.padding += _padding_until_next(table.slots, index)
            continue

        if field.repeated:
            continue
        try:
            array = slot.decode()
        except Exception:
            continue
        if array is None:
            continue
        # A one-link LINKS array in a message slot is a pointer to that field's
        # block. Follow it when the target is a TABLE; a longer LINKS array is
        # a link tree, not a nested message.
        if isinstance(array, ec.Links):
            if len(array) != 1:
                continue
            try:
                array = fetch(array[0].digest).body
            except Exception:
                continue
        if isinstance(array, ec.Table):
            _account_inline(field.py_type, array, fetch, acc)


def inline_savings_of(
    msg: protobuf.MessageType, root: bytes, store: ec.BlockStore
) -> InlineSaving:
    """Bytes a message spends on DATA scalars that would fit INLINE."""
    acc = InlineSaving()
    try:
        block = ec.Block.decode(root)
    except Exception:
        return acc
    if isinstance(block.body, ec.Table):
        _account_inline(type(msg), block.body, store.fetch, acc)
    return acc


@dataclass
class MsgStat:
    type: str
    count: int
    pb: int
    hb: int
    hb_store: int
    hb_blocks: int
    error: str | None = None
    entry_costs: dict[str, EntryCost] = field(default_factory=dict)
    inline_saving: InlineSaving = field(default_factory=InlineSaving)

    @property
    def loss(self) -> int:
        return self.hb - self.pb


def _wavg(rows: list[MsgStat], attr: str) -> float | None:
    sight = sum(r.count for r in rows)
    if not sight:
        return None
    return sum(getattr(r, attr) * r.count for r in rows) / sight


def _error_summary(errors: list[MsgStat]) -> list[dict[str, t.Any]]:
    grouped: dict[tuple[str, str], list[MsgStat]] = defaultdict(list)
    for s in errors:
        grouped[(s.type, s.error or "")].append(s)
    out: list[dict[str, t.Any]] = []
    for (type_name, err), rows in sorted(
        grouped.items(), key=lambda kv: -sum(r.count for r in kv[1])
    ):
        out.append(
            {
                "type": type_name,
                "error": err,
                "unique": len(rows),
                "sightings": sum(r.count for r in rows),
            }
        )
    return out


def git_info(repo: Path) -> dict[str, t.Any]:
    try:
        commit = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "-C", str(repo), "status", "--porcelain"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        )
        return {"commit": commit, "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def resolve_corpus(path: Path | None) -> Path:
    if path is None:
        path = DEFAULT_CORPUS_ROOT
    path = path.resolve()
    if (path / "messages").is_dir():
        return path
    if not path.is_dir():
        raise SystemExit(f"Corpus path not found: {path}")
    runs = [p for p in path.iterdir() if p.is_dir() and (p / "messages").is_dir()]
    if not runs:
        raise SystemExit(f"No corpus runs with a messages/ directory under {path}")
    return max(runs, key=lambda p: p.name)


def iter_records(run_dir: Path) -> t.Iterator[dict[str, t.Any]]:
    messages_root = run_dir / "messages"
    if not messages_root.is_dir():
        raise SystemExit(f"Not a corpus run directory: {run_dir}")
    for path in sorted(messages_root.rglob("*.json")):
        yield json.loads(path.read_text())


def message_from_record(record: dict[str, t.Any]) -> protobuf.MessageType:
    type_name = record["type"]
    try:
        cls = getattr(messages, type_name)
    except AttributeError as e:
        raise ValueError(f"Unknown protobuf message type: {type_name}") from e
    if not isinstance(cls, type) or not issubclass(cls, protobuf.MessageType):
        raise ValueError(f"Not a protobuf message class: {type_name}")
    return protobuf.dict_to_proto(cls, record["payload"])


def encode_one(record: dict[str, t.Any]) -> MsgStat:
    type_name = record["type"]
    count = int(record["count"])
    try:
        msg = message_from_record(record)
        pb_size = msg.ByteSize()
        root, store = serialize(msg)
        return MsgStat(
            type=type_name,
            count=count,
            pb=pb_size,
            hb=len(root),
            hb_store=sum(len(b.block_bytes) for b in store.blocks.values()),
            hb_blocks=len(store.blocks),
            entry_costs=entry_costs_of(root, store),
            inline_saving=inline_savings_of(msg, root, store),
        )
    except Exception as e:
        return MsgStat(
            type=type_name,
            count=count,
            pb=0,
            hb=0,
            hb_store=0,
            hb_blocks=0,
            error=f"{type(e).__name__}: {e}",
        )


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = q * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def _weighted_quantile(pairs: list[tuple[int, int]], q: float) -> float:
    """``pairs`` is (value, weight)."""
    items = [(v, w) for v, w in pairs if w > 0]
    if not items:
        return 0.0
    items.sort()
    total = sum(w for _, w in items)
    if total <= 0:
        return 0.0
    threshold = q * (total - 1)
    acc = 0
    for value, weight in items:
        acc += weight
        if acc - 1 >= threshold:
            return float(value)
    return float(items[-1][0])


def _summarize_values(
    pairs: list[tuple[int, int]],
) -> dict[str, t.Any]:
    """Summarize (value, weight) pairs. Unique stats ignore weight."""
    if not pairs:
        return {
            "n": 0,
            "min": 0,
            "max": 0,
            "mean": 0.0,
            "median": 0.0,
            "p90": 0.0,
            "p95": 0.0,
            "p99": 0.0,
            "weighted_mean": 0.0,
            "weighted_median": 0.0,
            "weighted_p90": 0.0,
            "weighted_p95": 0.0,
            "weighted_p99": 0.0,
        }
    values = [v for v, _ in pairs]
    values_sorted = sorted(values)
    weights = [w for _, w in pairs]
    wsum = sum(weights) or 1
    return {
        "n": len(pairs),
        "min": min(values),
        "max": max(values),
        "mean": statistics.fmean(values),
        "median": statistics.median(values),
        "p90": _quantile(values_sorted, 0.90),
        "p95": _quantile(values_sorted, 0.95),
        "p99": _quantile(values_sorted, 0.99),
        "weighted_mean": sum(v * w for v, w in pairs) / wsum,
        "weighted_median": _weighted_quantile(pairs, 0.50),
        "weighted_p90": _weighted_quantile(pairs, 0.90),
        "weighted_p95": _weighted_quantile(pairs, 0.95),
        "weighted_p99": _weighted_quantile(pairs, 0.99),
    }


def build_report(
    stats: list[MsgStat],
    *,
    tag: str,
    corpus: Path,
    limit: int,
) -> dict[str, t.Any]:
    ok = [s for s in stats if s.error is None]
    errors = [s for s in stats if s.error is not None]
    unique = sum(1 for _ in ok)
    sightings = sum(s.count for s in ok)

    pb_u = sum(s.pb for s in ok)
    hb_u = sum(s.hb for s in ok)
    store_u = sum(s.hb_store for s in ok)
    pb_w = sum(s.pb * s.count for s in ok)
    hb_w = sum(s.hb * s.count for s in ok)
    store_w = sum(s.hb_store * s.count for s in ok)

    def ble_counts(pred: t.Callable[[MsgStat], bool]) -> dict[str, int]:
        matched = [s for s in ok if pred(s)]
        return {
            "unique": len(matched),
            "sightings": sum(s.count for s in matched),
        }

    by_type_acc: dict[str, list[MsgStat]] = defaultdict(list)
    for s in ok:
        by_type_acc[s.type].append(s)

    by_type: list[dict[str, t.Any]] = []
    for type_name, rows in sorted(by_type_acc.items()):
        t_unique = len(rows)
        t_sight = sum(r.count for r in rows)
        t_pb_w = sum(r.pb * r.count for r in rows)
        t_hb_w = sum(r.hb * r.count for r in rows)
        t_store_w = sum(r.hb_store * r.count for r in rows)
        loss_pairs = [(r.loss, r.count) for r in rows]
        hb_only_over = [r for r in rows if r.pb <= limit < r.hb]
        pb_only_over = [r for r in rows if r.hb <= limit < r.pb]
        both_over = [r for r in rows if r.pb > limit and r.hb > limit]
        by_type.append(
            {
                "type": type_name,
                "unique": t_unique,
                "sightings": t_sight,
                "pb_bytes_unique": sum(r.pb for r in rows),
                "hb_bytes_unique": sum(r.hb for r in rows),
                "pb_bytes_weighted": t_pb_w,
                "hb_bytes_weighted": t_hb_w,
                "hb_store_weighted": t_store_w,
                "loss_unique": sum(r.loss for r in rows),
                "loss_weighted": t_hb_w - t_pb_w,
                "avg_loss": (t_hb_w - t_pb_w) / t_sight if t_sight else 0.0,
                "avg_pb": t_pb_w / t_sight if t_sight else 0.0,
                "avg_hb": t_hb_w / t_sight if t_sight else 0.0,
                "ratio": (t_hb_w / t_pb_w) if t_pb_w else None,
                "loss": _summarize_values(loss_pairs),
                "outlinked_unique": sum(1 for r in rows if r.hb_blocks),
                "ble": {
                    "hb_only_over_unique": len(hb_only_over),
                    "hb_only_over_sightings": sum(r.count for r in hb_only_over),
                    "hb_only_over_avg_pb": _wavg(hb_only_over, "pb"),
                    "hb_only_over_avg_hb": _wavg(hb_only_over, "hb"),
                    "pb_only_over_unique": len(pb_only_over),
                    "pb_only_over_sightings": sum(r.count for r in pb_only_over),
                    "both_over_unique": len(both_over),
                    "both_over_sightings": sum(r.count for r in both_over),
                },
            }
        )

    worst = sorted(ok, key=lambda s: s.loss, reverse=True)[:20]
    hb_wins = [s for s in ok if s.loss < 0]

    unique_costs: dict[str, EntryCost] = defaultdict(EntryCost)
    weighted_costs: dict[str, EntryCost] = defaultdict(EntryCost)
    for s in ok:
        for name, cost in s.entry_costs.items():
            unique_costs[name].add_scaled(cost, 1)
            weighted_costs[name].add_scaled(cost, s.count)

    def _costs_json(d: dict[str, EntryCost]) -> dict[str, dict[str, int]]:
        return {
            k: v.as_dict() for k, v in sorted(d.items(), key=lambda kv: -kv[1].total)
        }

    unique_inline = InlineSaving()
    weighted_inline = InlineSaving()
    for s in ok:
        unique_inline.add_scaled(s.inline_saving, 1)
        weighted_inline.add_scaled(s.inline_saving, s.count)

    report = {
        "tag": tag,
        "created": datetime.now().isoformat(timespec="seconds"),
        "corpus": str(corpus),
        "corpus_name": corpus.name,
        "limit": limit,
        "hashbuffers": git_info(REPO_ROOT),
        "errors": _error_summary(errors),
        "totals": {
            "unique": unique,
            "sightings": sightings,
            "encode_errors_unique": len(errors),
            "encode_errors_sightings": sum(s.count for s in errors),
            "pb_bytes_unique": pb_u,
            "hb_bytes_unique": hb_u,
            "hb_store_unique": store_u,
            "pb_bytes_weighted": pb_w,
            "hb_bytes_weighted": hb_w,
            "hb_store_weighted": store_w,
            "loss_unique": hb_u - pb_u,
            "loss_weighted": hb_w - pb_w,
            "avg_loss_unique": (hb_u - pb_u) / unique if unique else 0.0,
            "avg_loss_weighted": (hb_w - pb_w) / sightings if sightings else 0.0,
            "ratio_unique": (hb_u / pb_u) if pb_u else None,
            "ratio_weighted": (hb_w / pb_w) if pb_w else None,
            "hb_smaller_unique": len(hb_wins),
            "hb_smaller_sightings": sum(s.count for s in hb_wins),
            "outlinked_unique": sum(1 for s in ok if s.hb_blocks),
            "outlinked_sightings": sum(s.count for s in ok if s.hb_blocks),
            "pb": _summarize_values([(s.pb, s.count) for s in ok]),
            "hb": _summarize_values([(s.hb, s.count) for s in ok]),
            "loss": _summarize_values([(s.loss, s.count) for s in ok]),
        },
        "ble": {
            "limit": limit,
            "hb_only_over": ble_counts(lambda s: s.pb <= limit < s.hb),
            "pb_only_over": ble_counts(lambda s: s.hb <= limit < s.pb),
            "both_over": ble_counts(lambda s: s.pb > limit and s.hb > limit),
            "both_under": ble_counts(lambda s: s.pb <= limit and s.hb <= limit),
        },
        "entry_types": {
            "unique": _costs_json(unique_costs),
            "weighted": _costs_json(weighted_costs),
        },
        "inline_savings": {
            "unique": unique_inline.as_dict(),
            "weighted": weighted_inline.as_dict(),
        },
        "by_type": sorted(by_type, key=lambda r: r["loss_weighted"], reverse=True),
        "worst_messages": [
            {
                "type": s.type,
                "count": s.count,
                "pb": s.pb,
                "hb": s.hb,
                "hb_store": s.hb_store,
                "loss": s.loss,
            }
            for s in worst
        ],
    }
    return report


def _fmt_int(n: int | float) -> str:
    return f"{int(round(n)):,}"


def _fmt_float(n: float, digits: int = 1) -> str:
    return f"{n:,.{digits}f}"


def _fmt_ratio(n: float | None) -> str:
    if n is None:
        return "n/a"
    return f"{n:.2f}x"


def print_report(report: dict[str, t.Any], *, top: int) -> None:
    t = report["totals"]
    ble = report["ble"]
    limit = report["limit"]
    git = report["hashbuffers"]
    commit = git.get("commit") or "?"
    dirty = " dirty" if git.get("dirty") else ""

    print(f"tag:     {report['tag']}")
    print(f"corpus:  {report['corpus_name']}  ({report['corpus']})")
    print(f"hb git:  {commit}{dirty}")
    print(
        f"n:       {t['unique']:,} unique / {t['sightings']:,} sightings"
        + (
            f"  ({t['encode_errors_unique']} encode errors, "
            f"{t.get('encode_errors_sightings', 0):,} sightings)"
            if t["encode_errors_unique"]
            else ""
        )
    )
    print()
    print("TOTALS  (unique | weighted by sightings)")
    print(
        f"  protobuf     {_fmt_int(t['pb_bytes_unique']):>12} B   |  "
        f"{_fmt_int(t['pb_bytes_weighted']):>12} B"
    )
    print(
        f"  hashbuffers  {_fmt_int(t['hb_bytes_unique']):>12} B   |  "
        f"{_fmt_int(t['hb_bytes_weighted']):>12} B"
    )
    if t["hb_store_weighted"] or t["hb_store_unique"]:
        print(
            f"  hb outlinks  {_fmt_int(t['hb_store_unique']):>12} B   |  "
            f"{_fmt_int(t['hb_store_weighted']):>12} B"
            f"   ({t['outlinked_unique']} unique msgs)"
        )
    print(
        f"  size loss    {_fmt_int(t['loss_unique']):>12} B   |  "
        f"{_fmt_int(t['loss_weighted']):>12} B"
        f"   ({_fmt_ratio(t['ratio_unique'])} | {_fmt_ratio(t['ratio_weighted'])})"
    )
    print(
        f"  avg loss / msg            {_fmt_float(t['avg_loss_unique']):>8} B   |  "
        f"{_fmt_float(t['avg_loss_weighted']):>8} B"
    )
    loss = t["loss"]
    print(
        f"  loss min/median/p90/max   {loss['min']}/{_fmt_float(loss['median'], 0)}/"
        f"{_fmt_float(loss['p90'], 0)}/{loss['max']} B  (unique)"
    )
    print(
        f"  loss w.median/w.p90       {_fmt_float(loss['weighted_median'], 0)}/"
        f"{_fmt_float(loss['weighted_p90'], 0)} B"
    )
    if t["hb_smaller_unique"]:
        print(
            f"  hb smaller than pb        {t['hb_smaller_unique']} unique / "
            f"{t['hb_smaller_sightings']} sightings"
        )
    print()
    print(f"BLE PACKET  (payload > {limit} B)")
    ho = ble["hb_only_over"]
    po = ble["pb_only_over"]
    bo = ble["both_over"]
    bu = ble["both_under"]
    print(
        f"  pb fits, hb doesn't   {ho['unique']:>6} unique / {ho['sightings']:>7} sightings"
    )
    print(
        f"  hb fits, pb doesn't   {po['unique']:>6} unique / {po['sightings']:>7} sightings"
    )
    print(
        f"  both over             {bo['unique']:>6} unique / {bo['sightings']:>7} sightings"
    )
    print(
        f"  both under            {bu['unique']:>6} unique / {bu['sightings']:>7} sightings"
    )

    et = report.get("entry_types", {}).get("weighted", {})
    if et:
        print()
        print("TABLE ENTRY TYPES  (weighted by sightings)")
        print(
            f"  {'type':<8} {'count':>12} {'entry':>12} {'heap':>12} "
            f"{'padding':>12} {'sentinel':>10} {'total':>12}"
        )
        for name, c in et.items():
            print(
                f"  {name:<8} {_fmt_int(c['count']):>12} {_fmt_int(c['entry']):>12} "
                f"{_fmt_int(c['heap']):>12} {_fmt_int(c['padding']):>12} "
                f"{_fmt_int(c['sentinel']):>10} {_fmt_int(c['total']):>12}"
            )

    inline = report.get("inline_savings", {}).get("weighted")
    inline_u = report.get("inline_savings", {}).get("unique")
    if inline and inline_u:
        print()
        print("INLINE SAVINGS  (scalar ints ≤13 bits, stored as DATA)")
        print(
            "  enabling INLINE would drop the payload and the padding before the next item"
        )
        print(
            f"  {'':<10} {'count':>12} {'raw':>12} {'padding':>12} {'would save':>12}"
        )
        print(
            f"  {'unique':<10} {_fmt_int(inline_u['count']):>12} "
            f"{_fmt_int(inline_u['raw']):>12} {_fmt_int(inline_u['padding']):>12} "
            f"{_fmt_int(inline_u['total']):>12}"
        )
        print(
            f"  {'weighted':<10} {_fmt_int(inline['count']):>12} "
            f"{_fmt_int(inline['raw']):>12} {_fmt_int(inline['padding']):>12} "
            f"{_fmt_int(inline['total']):>12}"
        )

    rows = report["by_type"][:top]
    print()
    print(f"BY TYPE  (top {len(rows)} by weighted size loss)")
    header = (
        f"  {'type':<28} {'uniq':>6} {'sight':>7} {'pb':>10} {'hb':>10} "
        f"{'loss':>10} {'avg':>7} {'ratio':>6} {'ble+':>6}"
    )
    print(header)
    print("  " + "-" * (len(header) - 2))
    for r in rows:
        ratio = _fmt_ratio(r["ratio"]) if r["ratio"] is not None else "n/a"
        print(
            f"  {r['type']:<28} {r['unique']:>6} {r['sightings']:>7} "
            f"{_fmt_int(r['pb_bytes_weighted']):>10} {_fmt_int(r['hb_bytes_weighted']):>10} "
            f"{_fmt_int(r['loss_weighted']):>10} {_fmt_float(r['avg_loss']):>7} "
            f"{ratio:>6} {r['ble']['hb_only_over_sightings']:>6}"
        )

    by_avg = sorted(
        (r for r in report["by_type"] if r["sightings"] >= 10),
        key=lambda r: r["avg_loss"],
        reverse=True,
    )[:10]
    if by_avg:
        print()
        print("BY TYPE  (highest avg loss, ≥10 sightings)")
        print(f"  {'type':<28} {'avg loss':>9} {'ratio':>6} {'sight':>7} {'uniq':>6}")
        for r in by_avg:
            print(
                f"  {r['type']:<28} {_fmt_float(r['avg_loss']):>9} "
                f"{_fmt_ratio(r['ratio']):>6} {r['sightings']:>7} {r['unique']:>6}"
            )

    ble_types = [r for r in report["by_type"] if r["ble"]["hb_only_over_sightings"]]
    if ble_types:
        print()
        print(f"BLE CROSSINGS  (pb ≤ {limit} < hb), by sightings")
        print(f"  {'type':<28} {'uniq':>6} {'sight':>7} {'avg pb':>8} {'avg hb':>8}")
        for r in sorted(
            ble_types, key=lambda r: r["ble"]["hb_only_over_sightings"], reverse=True
        )[:15]:
            print(
                f"  {r['type']:<28} {r['ble']['hb_only_over_unique']:>6} "
                f"{r['ble']['hb_only_over_sightings']:>7} "
                f"{_fmt_float(r['ble']['hb_only_over_avg_pb'] or 0):>8} "
                f"{_fmt_float(r['ble']['hb_only_over_avg_hb'] or 0):>8}"
            )

    if report["worst_messages"]:
        print()
        print("WORST UNIQUE MESSAGES  (by absolute loss)")
        print(f"  {'type':<28} {'n':>5} {'pb':>6} {'hb':>6} {'loss':>6}")
        for m in report["worst_messages"][:10]:
            print(
                f"  {m['type']:<28} {m['count']:>5} {m['pb']:>6} {m['hb']:>6} {m['loss']:>6}"
            )

    if report["errors"]:
        print()
        n_err = sum(e["unique"] for e in report["errors"])
        print(f"ENCODE ERRORS ({n_err} unique messages)")
        for e in report["errors"][:10]:
            print(
                f"  {e['type']} x{e['unique']}"
                f" ({e['sightings']} sightings): {e['error']}"
            )


def _delta(a: float | None, b: float | None) -> str:
    if a is None or b is None:
        return "n/a"
    d = b - a
    sign = "+" if d > 0 else ""
    return f"{sign}{_fmt_float(d)}"


def print_comparison(old: dict[str, t.Any], new: dict[str, t.Any]) -> None:
    print(f"compare:  {old['tag']}  →  {new['tag']}")
    if old.get("corpus_name") != new.get("corpus_name"):
        print(
            f"warning: corpus changed ({old.get('corpus_name')} → {new.get('corpus_name')})"
        )
    ot, nt = old["totals"], new["totals"]
    print()
    print("TOTALS  (weighted)")
    print(
        f"  protobuf      {_fmt_int(ot['pb_bytes_weighted']):>12}  →  "
        f"{_fmt_int(nt['pb_bytes_weighted']):>12}   "
        f"({_delta(ot['pb_bytes_weighted'], nt['pb_bytes_weighted'])} B)"
    )
    print(
        f"  hashbuffers   {_fmt_int(ot['hb_bytes_weighted']):>12}  →  "
        f"{_fmt_int(nt['hb_bytes_weighted']):>12}   "
        f"({_delta(ot['hb_bytes_weighted'], nt['hb_bytes_weighted'])} B)"
    )
    print(
        f"  size loss     {_fmt_int(ot['loss_weighted']):>12}  →  "
        f"{_fmt_int(nt['loss_weighted']):>12}   "
        f"({_delta(ot['loss_weighted'], nt['loss_weighted'])} B)"
    )
    print(
        f"  avg loss/msg  {_fmt_float(ot['avg_loss_weighted']):>12}  →  "
        f"{_fmt_float(nt['avg_loss_weighted']):>12}   "
        f"({_delta(ot['avg_loss_weighted'], nt['avg_loss_weighted'])} B)"
    )
    print(
        f"  ratio         {_fmt_ratio(ot['ratio_weighted']):>12}  →  "
        f"{_fmt_ratio(nt['ratio_weighted']):>12}"
    )
    o_ble = old["ble"]["hb_only_over"]["sightings"]
    n_ble = new["ble"]["hb_only_over"]["sightings"]
    print(
        f"  BLE hb-only   {o_ble:>12,}  →  {n_ble:>12,}   "
        f"({_delta(o_ble, n_ble)} sightings)"
    )

    oet = old.get("entry_types", {}).get("weighted", {})
    net = new.get("entry_types", {}).get("weighted", {})
    if oet or net:
        print()
        print("TABLE ENTRY TYPES  (weighted total)")
        names = sorted(
            set(oet) | set(net),
            key=lambda n: -int(net.get(n, {}).get("total", 0)),
        )
        print(
            f"  {'type':<8} {'old':>12} {'new':>12} {'Δ total':>12} "
            f"{'Δ pad':>10} {'Δ sent':>10}"
        )
        for name in names:
            o = oet.get(name, {})
            n = net.get(name, {})
            otot = int(o.get("total", 0))
            ntot = int(n.get("total", 0))
            print(
                f"  {name:<8} {_fmt_int(otot):>12} {_fmt_int(ntot):>12} "
                f"{_fmt_int(ntot - otot):>12} "
                f"{_fmt_int(int(n.get('padding', 0)) - int(o.get('padding', 0))):>10} "
                f"{_fmt_int(int(n.get('sentinel', 0)) - int(o.get('sentinel', 0))):>10}"
            )

    o_in = old.get("inline_savings", {}).get("weighted")
    n_in = new.get("inline_savings", {}).get("weighted")
    if o_in or n_in:
        o_in = o_in or {}
        n_in = n_in or {}
        print()
        print("INLINE SAVINGS  (weighted; bytes DATA ints ≤13 bits still spend)")
        print(f"  {'':<10} {'old':>12} {'new':>12} {'Δ':>12}")
        for key in ("count", "raw", "padding", "total"):
            ov = int(o_in.get(key, 0))
            nv = int(n_in.get(key, 0))
            print(
                f"  {key:<10} {_fmt_int(ov):>12} {_fmt_int(nv):>12} "
                f"{_fmt_int(nv - ov):>12}"
            )

    old_types = {r["type"]: r for r in old["by_type"]}
    new_types = {r["type"]: r for r in new["by_type"]}
    names = sorted(set(old_types) | set(new_types))
    deltas: list[tuple[int, str, dict[str, t.Any], dict[str, t.Any]]] = []
    for name in names:
        o = old_types.get(name, {})
        n = new_types.get(name, {})
        d = n.get("loss_weighted", 0) - o.get("loss_weighted", 0)
        deltas.append((d, name, o, n))

    improved = sorted(deltas, key=lambda x: x[0])[:15]
    worsened = sorted(deltas, key=lambda x: x[0], reverse=True)[:10]
    print()
    print("BY TYPE  (biggest loss improvement = more negative Δ)")
    print(f"  {'type':<28} {'old loss':>10} {'new loss':>10} {'Δ':>10} {'avg Δ':>8}")
    shown = False
    for d, name, o, n in improved:
        if d >= 0:
            continue
        shown = True
        sight = n.get("sightings") or o.get("sightings") or 1
        print(
            f"  {name:<28} {_fmt_int(o.get('loss_weighted', 0)):>10} "
            f"{_fmt_int(n.get('loss_weighted', 0)):>10} {_fmt_int(d):>10} "
            f"{_fmt_float(d / sight):>8}"
        )
    if not shown:
        print("  (none)")

    if any(d > 0 for d, _, _, _ in worsened):
        print()
        print("BY TYPE  (regressions)")
        print(f"  {'type':<28} {'old loss':>10} {'new loss':>10} {'Δ':>10}")
        for d, name, o, n in worsened:
            if d <= 0:
                continue
            print(
                f"  {name:<28} {_fmt_int(o.get('loss_weighted', 0)):>10} "
                f"{_fmt_int(n.get('loss_weighted', 0)):>10} {_fmt_int(d):>10}"
            )


def tag_path(stats_dir: Path, tag: str) -> Path:
    return stats_dir / f"{tag}.json"


def load_report(path: Path) -> dict[str, t.Any]:
    if not path.is_file():
        raise SystemExit(f"No saved stats at {path}")
    return json.loads(path.read_text())


def save_report(report: dict[str, t.Any], path: Path, *, force: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        raise SystemExit(
            f"Refusing to overwrite {path} (pass --force, or pick a new --tag)"
        )
    path.write_text(json.dumps(report, indent=2) + "\n")


def collect_stats(
    corpus: Path, *, limit_messages: int | None, progress: bool
) -> list[MsgStat]:
    records = list(iter_records(corpus))
    if limit_messages is not None:
        records = records[:limit_messages]
    total = len(records)
    stats: list[MsgStat] = []
    for i, record in enumerate(records, 1):
        stats.append(encode_one(record))
        if progress and (i % 500 == 0 or i == total):
            print(f"  encoded {i}/{total}", file=sys.stderr)
    return stats


def _validate_tag(tag: str) -> str:
    if not TAG_RE.match(tag):
        raise SystemExit(f"Invalid tag {tag!r}: use letters, digits, and ._+- only")
    return tag


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Compare protobuf vs hashbuffers size on a Trezor message corpus.",
    )
    parser.add_argument(
        "--tag",
        help="Name for this snapshot (saved as stats/<tag>.json).",
    )
    parser.add_argument(
        "--corpus",
        type=Path,
        help="Corpus run directory, or parent of several runs (latest is used). "
        f"Default: {DEFAULT_CORPUS_ROOT}",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=BLE_LIMIT_DEFAULT,
        help=f"BLE payload threshold in bytes (default {BLE_LIMIT_DEFAULT}; "
        "hardware packet is 244 B).",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=20,
        help="How many types to show in the size-loss table (default 20).",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_STATS_DIR,
        help=f"Directory for tagged JSON snapshots (default {DEFAULT_STATS_DIR}).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing tagged snapshot.",
    )
    parser.add_argument(
        "--max",
        type=int,
        default=None,
        metavar="N",
        help="Only encode the first N unique messages (debug).",
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        metavar=("OLD", "NEW"),
        help="Diff two previously saved tags instead of encoding.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List saved snapshots and exit.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Do not print encode progress.",
    )
    args = parser.parse_args(argv)

    stats_dir: Path = args.out_dir

    if args.list:
        files = sorted(stats_dir.glob("*.json"))
        if not files:
            print(f"No snapshots in {stats_dir}")
            return
        for path in files:
            data = json.loads(path.read_text())
            git = data.get("hashbuffers", {})
            commit = git.get("commit") or "?"
            dirty = "+" if git.get("dirty") else ""
            tot = data.get("totals", {})
            print(
                f"  {path.stem:<24}  {data.get('created', '?'):<20}  "
                f"hb {commit}{dirty:<1}  loss {_fmt_int(tot.get('loss_weighted', 0))} B  "
                f"corpus {data.get('corpus_name', '?')}"
            )
        return

    if args.compare:
        old_tag, new_tag = (_validate_tag(t) for t in args.compare)
        old = load_report(tag_path(stats_dir, old_tag))
        new = load_report(tag_path(stats_dir, new_tag))
        print_comparison(old, new)
        return

    if not args.tag:
        parser.error("--tag is required (or use --compare / --list)")

    tag = _validate_tag(args.tag)
    corpus = resolve_corpus(args.corpus)
    print(f"encoding corpus {corpus.name} …", file=sys.stderr)
    stats = collect_stats(corpus, limit_messages=args.max, progress=not args.quiet)
    report = build_report(stats, tag=tag, corpus=corpus, limit=args.limit)
    out = tag_path(stats_dir, tag)
    save_report(report, out, force=args.force)
    print_report(report, top=args.top)
    print()
    print(f"saved {out}")


if __name__ == "__main__":
    main()
