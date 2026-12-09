"""Live signals and the samples an extension pushes.

An extension declares signals with a stable key and pushes values.  The session
batches the values into binary frames, one frame at least every 100 ms while
there are samples and at most every 10 ms (the default is 20 ms).

Samples are stored in :class:`array` buffers of C doubles, not as Python
objects per sample.  ``push`` is the single-sample API of 1.0; ``push_many``
lets a producer hand a whole frame of values in one call, and accepts a NumPy
array as an optional fast path when NumPy is installed (it is not a dependency).
"""

from __future__ import annotations

import math
import sys
import threading
import time
from array import array
from collections.abc import Iterable, Sequence
from typing import Any

from plotune_sdk.contract import GROUP_MAX, KEY_MAX, MAX_SIGNALS, NAME_MAX, SIGNAL_KINDS, UNIT_MAX

_LITTLE = sys.byteorder == "little"
_numpy: Any = None
_numpy_checked = False


def _get_numpy(times, values):
    """Return NumPy for NumPy inputs; lists and arrays never import it."""
    global _numpy, _numpy_checked
    if _numpy_checked:
        return _numpy or None
    looks_numpy = type(times).__module__.split(".")[0] == "numpy" or type(values).__module__.split(".")[0] == "numpy"
    if not looks_numpy:
        return None
    _numpy_checked = True
    try:
        import numpy as module
    except ImportError:
        _numpy = False
    else:
        _numpy = module
    return _numpy or None


def _group_list(group: Any) -> list[str]:
    if group is None:
        return []
    if isinstance(group, str):
        levels = [part for part in group.split("/") if part]
    else:
        levels = [str(part) for part in group]
    if len(levels) > GROUP_MAX:
        raise ValueError(f"a signal group has at most {GROUP_MAX} levels")
    for level in levels:
        if not level or len(level) > NAME_MAX:
            raise ValueError("a group level is 1 to 128 characters")
    return levels


def validate_definition(
    key: Any,
    name: Any = None,
    group: Any = None,
    unit: Any = None,
    kind: Any = None,
    values: Any = None,
) -> dict[str, Any]:
    """Validate and normalize one signal definition."""
    if not isinstance(key, str) or not key:
        raise ValueError("a signal key is a non-empty string")
    if len(key) > KEY_MAX:
        raise ValueError(f"a signal key is at most {KEY_MAX} characters")
    name = key if name is None else name
    if not isinstance(name, str) or not name or len(name) > NAME_MAX:
        raise ValueError(f"a signal name is 1 to {NAME_MAX} characters")
    unit = "" if unit is None else unit
    if not isinstance(unit, str) or len(unit) > UNIT_MAX:
        raise ValueError(f"a signal unit is at most {UNIT_MAX} characters")
    kind = "number" if kind is None else kind
    if kind not in SIGNAL_KINDS:
        raise ValueError(f"a signal kind is one of {SIGNAL_KINDS}")
    labels: dict[str, str] = {}
    if values is not None:
        if not isinstance(values, dict):
            raise ValueError("a signal's values is an object")
        for raw_key, label in values.items():
            try:
                number = float(raw_key)
            except (TypeError, ValueError) as exc:
                raise ValueError("a signal value key is a whole number") from exc
            if not math.isfinite(number) or number != int(number):
                raise ValueError("a signal value key is a whole number")
            if not isinstance(label, str):
                raise ValueError("a signal value label is a string")
            labels[str(int(number))] = label
    return {
        "key": key,
        "name": name,
        "group": _group_list(group),
        "unit": unit,
        "kind": kind,
        "values": labels if kind == "enum" else {},
    }


def definition_message(definition: dict[str, Any], signal_id: int) -> dict[str, Any]:
    message = {
        "id": signal_id,
        "key": definition["key"],
        "name": definition["name"],
        "group": definition["group"],
        "unit": definition["unit"],
        "kind": definition["kind"],
    }
    if definition["kind"] == "enum":
        message["values"] = definition["values"]
    return message


def _coerce_value(value: Any, kind: str) -> float:
    if value is None:
        return float("nan")
    if isinstance(value, bool):
        value = 1.0 if value else 0.0
    if not isinstance(value, (int, float)):
        raise ValueError("a sample value is a number or None")
    number = float(value)
    if kind == "boolean":
        if number not in (0.0, 1.0):
            raise ValueError("a boolean signal's value is 0 or 1")
    return number


class SampleBuffer:
    """Growable arrays of times and values with cheap removal from the front."""

    __slots__ = ("start", "times", "values")

    def __init__(self) -> None:
        self.times = array("d")
        self.values = array("d")
        self.start = 0

    def __len__(self) -> int:
        return len(self.times) - self.start

    def append(self, timestamp: float, value: float) -> None:
        self.times.append(timestamp)
        self.values.append(value)

    def extend(self, times: Sequence[float], values: Sequence[float]) -> None:
        if self.start:
            self._compact_all()
        self.times.extend(times)
        self.values.extend(values)

    def first_time(self) -> float:
        return self.times[self.start]

    def last_time(self) -> float:
        return self.times[-1]

    def drop(self, count: int) -> None:
        self.start += count
        if self.start > 4096 and self.start * 2 > len(self.times):
            self._compact_all()

    def _compact_all(self) -> None:
        if self.start:
            del self.times[: self.start]
            del self.values[: self.start]
            self.start = 0

    def clear(self) -> None:
        self.times = array("d")
        self.values = array("d")
        self.start = 0

    def take(self) -> tuple[array, array]:
        if self.start:
            times = self.times[self.start :]
            values = self.values[self.start :]
        else:
            times = self.times
            values = self.values
        self.times = array("d")
        self.values = array("d")
        self.start = 0
        return times, values


class Signal:
    """One live signal of the extension."""

    def __init__(self, definition: dict[str, Any]):
        self.definition = definition
        self.key = definition["key"]
        self._pending = SampleBuffer()
        self._lock = threading.Lock()
        self._last_time: float = -math.inf
        self._last_sent: float = -math.inf
        self.removed = False

    @property
    def name(self) -> str:
        return self.definition["name"]

    @property
    def kind(self) -> str:
        return self.definition["kind"]

    def push(self, value: Any, time: float | None = None) -> None:
        """Push a value.  Without *time* the current Unix time is used."""
        self.push_at(time if time is not None else time_now(), value)

    def push_at(self, timestamp: float, value: Any) -> None:
        """Push a value at *timestamp*, Unix seconds."""
        runtime = getattr(self, "_runtime", None)
        if runtime is None:
            return
        try:
            moment = float(timestamp)
        except (TypeError, ValueError):
            return
        if not math.isfinite(moment):
            return
        try:
            number = _coerce_value(value, self.definition["kind"])
        except ValueError:
            return
        runtime._push(self, moment, number)

    def push_many(self, times: Any, values: Any) -> None:
        """Push a batch of samples in one call.

        *times* and *values* are sequences of the same length.  A NumPy array
        is copied with a fast path when NumPy is installed; the SDK does not
        depend on it.  A batch with a non-finite time or a time that goes back
        raises ``ValueError``; the extension should not send such a batch.
        """
        runtime = getattr(self, "_runtime", None)
        if runtime is None:
            return
        times_array, values_array = self._as_arrays(times, values)
        if len(times_array):
            runtime._push_many(self, times_array, values_array)

    def _as_arrays(self, times: Any, values: Any) -> tuple[array, array]:
        kind = self.definition["kind"]
        numpy = _get_numpy(times, values)
        if numpy is not None and isinstance(times, numpy.ndarray) and isinstance(values, numpy.ndarray):
            times_np = numpy.asarray(times, dtype=numpy.float64)
            values_np = numpy.asarray(values, dtype=numpy.float64)
            if times_np.ndim != 1 or values_np.ndim != 1 or times_np.size != values_np.size:
                raise ValueError("times and values are one-dimensional and have the same length")
            if times_np.size:
                if not bool(numpy.all(numpy.isfinite(times_np))):
                    raise ValueError("a time is not finite")
                if times_np.size > 1 and not bool(numpy.all(times_np[1:] >= times_np[:-1])):
                    raise ValueError("a time goes back")
                if kind == "boolean" and not bool(numpy.all((values_np == 0) | (values_np == 1))):
                    raise ValueError("a boolean signal's value is 0 or 1")
                if _LITTLE:
                    times_array = array("d")
                    times_array.frombytes(times_np.astype("<f8", copy=False).tobytes())
                    values_array = array("d")
                    values_array.frombytes(values_np.astype("<f8", copy=False).tobytes())
                    return times_array, values_array
            else:
                return array("d"), array("d")
        if isinstance(times, array):
            times_array = times
            previous = -math.inf
            for moment in times_array:
                if not math.isfinite(moment) or moment < previous:
                    raise ValueError("a time is not finite or goes back")
                previous = moment
        else:
            times_array = array("d")
            previous = -math.inf
            for timestamp in times:
                moment = float(timestamp)
                if not math.isfinite(moment) or moment < previous:
                    raise ValueError("a time is not finite or goes back")
                times_array.append(moment)
                previous = moment
        if isinstance(values, array):
            values_array = values
            if kind == "boolean" and any(value not in (0.0, 1.0) for value in values_array):
                raise ValueError("a boolean signal's value is 0 or 1")
        else:
            values_array = array("d")
            for value in values:
                values_array.append(_coerce_value(value, kind))
        if len(times_array) != len(values_array):
            raise ValueError("times and values have the same length")
        return times_array, values_array

    def _append(self, timestamp: float, value: float) -> bool:
        with self._lock:
            if timestamp < self._last_time:
                return False
            self._last_time = timestamp
            self._pending.append(timestamp, value)
            return True

    def _append_many(self, times: array, values: array) -> int:
        with self._lock:
            count = len(times)
            if not count:
                return 0
            if times[0] < self._last_time:
                if times[-1] < self._last_time:
                    return 0
                skip = 0
                while skip < count and times[skip] < self._last_time:
                    skip += 1
                times = times[skip:]
                values = values[skip:]
                count -= skip
            self._pending.extend(times, values)
            self._last_time = times[-1]
            return count

    def _take_pending(self) -> tuple[array, array]:
        with self._lock:
            times, values = self._pending.take()
            if len(times):
                self._last_sent = max(self._last_sent, times[-1])
            return times, values

    def clear_pending(self) -> None:
        with self._lock:
            self._pending.clear()

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def _drop_oldest(self) -> int:
        with self._lock:
            if not len(self._pending):
                return 0
            self._pending.drop(1)
            return 1


def time_now() -> float:
    return time.time()


class SignalRegistry:
    def __init__(self) -> None:
        self.signals: dict[str, Signal] = {}
        self._counter = 0

    def add(self, definition: dict[str, Any]) -> Signal:
        key = definition["key"]
        if key in self.signals:
            raise ValueError(f"a signal with key {key!r} already exists")
        if len(self.signals) >= MAX_SIGNALS:
            raise ValueError(f"at most {MAX_SIGNALS} signals")
        signal = Signal(definition)
        self.signals[key] = signal
        self._counter += 1
        return signal

    def remove(self, key: str) -> Signal | None:
        signal = self.signals.pop(key, None)
        if signal is not None:
            signal.removed = True
        return signal

    def get(self, key: str) -> Signal | None:
        return self.signals.get(key)

    def clear(self) -> None:
        self.signals.clear()

    def __iter__(self) -> Iterable[Signal]:
        return iter(self.signals.values())
