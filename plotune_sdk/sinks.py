"""The sinks feature: the app's Route sends signals to the extension."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from plotune_sdk.contract import MAX_SINKS
from plotune_sdk.signals import validate_definition


class SinkError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class SinkSignal:
    id: int
    key: str
    name: str
    unit: str
    kind: str


@dataclass
class Event:
    """One conditional event on an events sink."""

    sink: int
    name: str
    time: float
    values: dict[str, float]
    values_by_id: dict[int, float] = field(default_factory=dict)


@dataclass
class Sink:
    id: int
    epoch: float
    window: int
    signals: list[SinkSignal]
    mode: str = "live"
    dropped: int = 0
    on_batch: Callable[[list[tuple[str, list[float], list[float]]]], Any] | None = None
    on_event: Callable[[Event], Any] | None = None
    on_close: Callable[[], Any] | None = None
    failed: bool = False
    zone: str | None = None
    """The zone key when this sink feeds a panel's signal zone (section 14.5)."""
    view: Any = None
    """The :class:`~plotune_sdk.panels.View` of a zone sink."""

    def signal_by_id(self, signal_id: int) -> SinkSignal | None:
        for signal in self.signals:
            if signal.id == signal_id:
                return signal
        return None

    async def fail(self, message: str) -> None:
        """Tell the app that this sink ended, with a short reason."""
        self.failed = True
        if self.on_close is not None:
            result = self.on_close()
            if hasattr(result, "__await__"):
                await result
        await self._session.send_sink_failed(self.id, message[:120])

    _session: Any = field(default=None, repr=False)


class SinkRegistry:
    def __init__(self) -> None:
        self.sinks: dict[int, Sink] = {}
        self.limit = MAX_SINKS

    def add(self, sink: Sink) -> None:
        if len(self.sinks) >= self.limit:
            raise SinkError("too_large", f"At most {self.limit} sinks are open")
        self.sinks[sink.id] = sink

    def get(self, sink_id: int) -> Sink | None:
        return self.sinks.get(sink_id)

    def remove(self, sink_id: int) -> Sink | None:
        return self.sinks.pop(sink_id, None)

    def clear(self) -> None:
        self.sinks.clear()


def parse_open_request(request: dict[str, Any]) -> tuple[int, str, float, int, list[SinkSignal]]:
    sink_id = request.get("sink")
    if not isinstance(sink_id, int) or isinstance(sink_id, bool) or not (1 <= sink_id <= 0xFFFFFFFF):
        raise SinkError("bad_request", "sink is 1 to 2^32-1")
    mode = request.get("mode", "live")
    if mode not in ("live", "events"):
        raise SinkError("bad_request", "mode is live or events")
    epoch = request.get("epoch")
    if not isinstance(epoch, (int, float)) or isinstance(epoch, bool) or not math.isfinite(float(epoch)):
        raise SinkError("bad_request", "epoch is a number")
    window = request.get("window")
    if not isinstance(window, int) or isinstance(window, bool) or window < 8 * 1024 * 1024:
        raise SinkError("bad_request", "window is at least 8 MiB")
    signals = request.get("signals")
    if not isinstance(signals, list) or not signals:
        raise SinkError("bad_request", "a sink names at least one signal")
    parsed: list[SinkSignal] = []
    seen = set()
    for entry in signals:
        if not isinstance(entry, dict):
            raise SinkError("bad_request", "a sink signal is an object")
        signal_id = entry.get("id")
        if not isinstance(signal_id, int) or isinstance(signal_id, bool) or not (1 <= signal_id <= 0xFFFFFFFF):
            raise SinkError("bad_request", "a sink signal id is 1 to 2^32-1")
        if signal_id in seen:
            raise SinkError("bad_request", "a sink signal id is used once")
        seen.add(signal_id)
        key = entry.get("key")
        try:
            definition = validate_definition(
                key,
                entry.get("name", key),
                entry.get("group"),
                entry.get("unit", ""),
                entry.get("kind", "number"),
                entry.get("values"),
            )
        except ValueError as exc:
            raise SinkError("bad_request", str(exc)) from exc
        parsed.append(
            SinkSignal(signal_id, definition["key"], definition["name"], definition["unit"], definition["kind"])
        )
    return sink_id, mode, float(epoch), window, parsed
