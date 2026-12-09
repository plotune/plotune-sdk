"""Binary frames of contract version 2.

Everything is little-endian and starts with a 16-byte header.  The decoder is
strict: a wrong length, kind, block count, leftover bytes, a non-finite or
backward time is an error, which the session turns into close code 4400.
"""

from __future__ import annotations

import math
import struct
import sys
from array import array
from collections.abc import Sequence
from dataclasses import dataclass, field

from plotune_sdk.contract import (
    BINARY_FRAME_MAX,
    BINARY_HEADER_SIZE,
    KIND_FILE_BYTES,
    KIND_FILE_SAMPLES,
    KIND_LIVE,
    KIND_SINK,
)

_HEADER = struct.Struct("<B3xIII")
_BLOCK = struct.Struct("<IIII")
_LITTLE = sys.byteorder == "little"


class FrameError(ValueError):
    """A malformed binary frame."""


@dataclass
class IncomingFrame:
    kind: int
    seq: int
    dropped: int
    sink: int
    payload: bytes = b""
    blocks: list[tuple[int, list[float], list[float]]] = field(default_factory=list)
    times: list[float] = field(default_factory=list)
    values: list[float] = field(default_factory=list)


def _pack_doubles(values: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(values)}d", *values)


def encode_live(seq: int, dropped: int, blocks: Sequence[tuple[int, Sequence[float], Sequence[float]]]) -> bytes:
    """A kind 1 frame: live samples of one or more signals."""
    prepared = _prepare_blocks(blocks)
    size = 16 + sum(16 + 16 * count for _, _, _, count, _ in prepared)
    buffer = bytearray(size)
    written = _encode_blocks(buffer, KIND_LIVE, seq, dropped, 0, prepared)
    return bytes(buffer[:written])


def encode_live_into(buffer: bytearray, seq: int, dropped: int, blocks, epoch: float = 0.0) -> int:
    """Write a kind 1 frame into *buffer* and return its length.

    *blocks* are ``(signal_id, times, start, count, values)`` where times and
    values are ``array('d')`` buffers.  No Python object is made per sample.
    """
    return _encode_blocks(buffer, KIND_LIVE, seq, dropped, 0, blocks, epoch)


def _prepare_blocks(blocks):
    prepared = []
    for signal_id, times, values in blocks:
        count = len(times)
        if count < 1 or len(values) != count:
            raise ValueError("a block needs n times and n values")
        times_array = times if isinstance(times, array) else array("d", times)
        values_array = values if isinstance(values, array) else array("d", values)
        prepared.append((signal_id, times_array, 0, count, values_array))
    return prepared


def _encode_blocks(buffer, kind, seq, dropped, sink, blocks, epoch: float = 0.0) -> int:
    if not blocks:
        raise ValueError("a frame has at least one block")
    _HEADER.pack_into(buffer, 0, kind, seq & 0xFFFFFFFF, dropped & 0xFFFFFFFF, sink & 0xFFFFFFFF)
    offset = 16
    previous_times = None
    previous_start = 0
    previous_count = 0
    for signal_id, times, start, count, values in blocks:
        if count < 1 or len(values) < start + count or len(times) < start + count:
            raise ValueError("a block needs n times and n values")
        shared = (
            previous_times is not None
            and previous_count == count
            and _same_doubles(times, start, previous_times, previous_start, count)
        )
        _BLOCK.pack_into(buffer, offset, signal_id, count, 1 if shared else 0, 0)
        offset += 16
        if not shared:
            _copy_doubles(buffer, offset, times, start, count, epoch)
            offset += count * 8
        _copy_doubles(buffer, offset, values, start, count)
        offset += count * 8
        previous_times = times
        previous_start = start
        previous_count = count
    return offset


def _same_doubles(left, left_start, right, right_start, count) -> bool:
    return left[left_start : left_start + count] == right[right_start : right_start + count]


def _copy_doubles(buffer, offset, source, start, count, epoch: float = 0.0) -> None:
    if epoch:
        struct.pack_into(f"<{count}d", buffer, offset, *(value - epoch for value in source[start : start + count]))
        return
    if _LITTLE:
        view = memoryview(source)
        if view.format == "d" and view.itemsize == 8:
            raw = view.cast("B")
            buffer[offset : offset + count * 8] = raw[start * 8 : (start + count) * 8]
            return
    struct.pack_into(f"<{count}d", buffer, offset, *source[start : start + count])


def encode_sink(
    sink: int, seq: int, dropped: int, blocks: Sequence[tuple[int, Sequence[float], Sequence[float]]]
) -> bytes:
    """A kind 4 frame: samples the app sends to a sink."""
    prepared = _prepare_blocks(blocks)
    size = 16 + sum(16 + 16 * count for _, _, _, count, _ in prepared)
    buffer = bytearray(size)
    written = _encode_blocks(buffer, KIND_SINK, seq, dropped, sink, prepared)
    return bytes(buffer[:written])


def encode_file_bytes(request_id: int, data: bytes) -> bytes:
    if len(data) > BINARY_FRAME_MAX:
        raise ValueError("file bytes are over the binary limit")
    return _HEADER.pack(KIND_FILE_BYTES, request_id & 0xFFFFFFFF, 0, 0) + data


def encode_file_samples(request_id: int, times: Sequence[float], values: Sequence[float]) -> bytes:
    if len(times) != len(values):
        raise ValueError("file samples need one value per time")
    body = _pack_doubles(times) + _pack_doubles(values)
    if len(body) > BINARY_FRAME_MAX:
        raise ValueError("file samples are over the binary limit")
    return _HEADER.pack(KIND_FILE_SAMPLES, request_id & 0xFFFFFFFF, 0, 0) + body


def decode(data: bytes) -> IncomingFrame:
    """Parse and validate one frame.  Raise FrameError on any violation."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise FrameError("a binary frame is bytes")
    data = bytes(data)
    if len(data) < BINARY_HEADER_SIZE:
        raise FrameError("a frame is shorter than its header")
    if len(data) > BINARY_FRAME_MAX + BINARY_HEADER_SIZE:
        raise FrameError("a frame is over its limit")
    kind, seq, dropped, sink = _HEADER.unpack_from(data, 0)
    if kind not in (KIND_LIVE, KIND_FILE_BYTES, KIND_FILE_SAMPLES, KIND_SINK):
        raise FrameError("unknown frame kind")
    body = data[BINARY_HEADER_SIZE:]
    if kind in (KIND_FILE_BYTES, KIND_FILE_SAMPLES):
        if dropped != 0 or sink != 0:
            raise FrameError("file frames have no dropped or sink field")
    if kind == KIND_LIVE and sink != 0:
        raise FrameError("only sink frames name a sink")
    if kind == KIND_FILE_BYTES:
        return IncomingFrame(kind=kind, seq=seq, dropped=0, sink=0, payload=body)
    if kind == KIND_FILE_SAMPLES:
        if len(body) == 0 or len(body) % 16:
            raise FrameError("file samples need whole f64 pairs")
        count = len(body) // 16
        times = list(struct.unpack(f"<{count}d", body[: count * 8]))
        values = list(struct.unpack(f"<{count}d", body[count * 8 :]))
        _check_times(times, "file samples")
        return IncomingFrame(kind=kind, seq=seq, dropped=0, sink=0, times=times, values=values)
    blocks: list[tuple[int, list[float], list[float]]] = []
    offset = 0
    previous: list[float] | None = None
    while offset < len(body):
        if len(body) - offset < _BLOCK.size:
            raise FrameError("a block header is cut off")
        signal_id, count, shares_times, reserved = _BLOCK.unpack_from(body, offset)
        offset += _BLOCK.size
        if reserved != 0:
            raise FrameError("a reserved block field is not zero")
        if count < 1:
            raise FrameError("a block has at least one sample")
        if shares_times not in (0, 1):
            raise FrameError("a block's times field is 0 or 1")
        if shares_times:
            if previous is None or len(previous) != count:
                raise FrameError("a block shares times with no matching block before it")
            times = list(previous)
        else:
            needed = count * 8
            if len(body) - offset < needed:
                raise FrameError("a block's times are cut off")
            times = list(struct.unpack_from(f"<{count}d", body, offset))
            offset += needed
            _check_times(times, "a block")
        needed = count * 8
        if len(body) - offset < needed:
            raise FrameError("a block's values are cut off")
        values = list(struct.unpack_from(f"<{count}d", body, offset))
        offset += needed
        blocks.append((signal_id, times, values))
        previous = times
    if not blocks:
        raise FrameError("a sample frame has at least one block")
    return IncomingFrame(kind=kind, seq=seq, dropped=dropped, sink=sink, blocks=blocks)


def _check_times(times: Sequence[float], what: str) -> None:
    previous = None
    for value in times:
        if not math.isfinite(value):
            raise FrameError(f"{what} has a time that is not finite")
        if previous is not None and value < previous:
            raise FrameError(f"{what} has a time that goes back")
        previous = value


def block_size(times: Sequence[float], values: Sequence[float], shares_times: bool) -> int:
    return _BLOCK.size + (0 if shares_times else len(times) * 8) + len(values) * 8
