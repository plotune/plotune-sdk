import math
import time

import pytest

from plotune_sdk import protocol
from plotune_sdk.contract import WINDOW_MIN
from plotune_sdk.crypto import new_token
from plotune_sdk.runtime import PlotuneRuntime
from plotune_sdk.server import Session
from plotune_sdk.sinks import Sink, SinkSignal, parse_open_request


class FakeWebSocket:
    def __init__(self):
        self.sent = []
        self.close_code = None

    async def send(self, data):
        self.sent.append(data)

    async def close(self, code=1000, reason=""):
        self.close_code = code


def make_runtime(*, live=True, events=True):
    runtime = PlotuneRuntime(ext_name="events-test")
    seen = []
    if live:

        @runtime.on_sink
        def open_sink(_sink):
            return None

    if events:

        @runtime.on_event
        def on_event(event):
            seen.append(event)

    return runtime, seen


SINK_SIGNALS = [
    {
        "id": 1,
        "key": "motor/speed",
        "name": "speed",
        "group": ["motor"],
        "unit": "rpm",
        "kind": "number",
    }
]


def open_message(sink=1, mode="events"):
    return {
        "type": "sink.open",
        "id": 1,
        "sink": sink,
        "mode": mode,
        "epoch": time.time(),
        "window": WINDOW_MIN,
        "signals": SINK_SIGNALS,
    }


@pytest.mark.asyncio
async def test_an_event_is_mapped_to_signal_keys():
    runtime, seen = make_runtime(live=False, events=True)
    websocket = FakeWebSocket()
    session = Session(runtime, websocket, new_token())
    await session._sink_open(open_message())
    assert any('"type":"ok"' in item for item in websocket.sent if isinstance(item, str))
    await session._on_sink_event(
        {
            "type": "sink.event",
            "sink": 1,
            "name": "Overspeed",
            "time": 1796700012.345,
            "values": {"1": 3550.0},
        }
    )
    assert len(seen) == 1
    event = seen[0]
    assert event.sink == 1
    assert event.name == "Overspeed"
    assert event.time == pytest.approx(1796700012.345)
    assert event.values == {"motor/speed": 3550.0}
    assert event.values_by_id == {1: 3550.0}
    # An empty name is allowed: the contract limits it to 40 characters.
    await session._on_sink_event({"type": "sink.event", "sink": 1, "name": "", "time": 2.0, "values": {"1": 1.0}})
    assert seen[-1].name == ""
    await session.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [
        {"name": "x" * 41, "time": 1.0, "values": {"1": 1.0}},
        {"name": "ok", "time": math.nan, "values": {"1": 1.0}},
        {"name": "ok", "time": 1.0, "values": {"9": 1.0}},
        {"name": "ok", "time": 1.0, "values": {"1": math.nan}},
    ],
)
async def test_a_bad_event_closes_4400(event):
    runtime, _ = make_runtime(live=False, events=True)
    websocket = FakeWebSocket()
    session = Session(runtime, websocket, new_token())
    await session._sink_open(open_message())
    await session._on_sink_event(dict(event, type="sink.event", sink=1))
    assert websocket.close_code == 4400
    await session.cleanup()


@pytest.mark.asyncio
async def test_a_kind_4_frame_on_an_events_sink_closes_4400():
    runtime, _ = make_runtime(live=False, events=True)
    websocket = FakeWebSocket()
    session = Session(runtime, websocket, new_token())
    await session._sink_open(open_message())
    await session._on_binary(protocol.encode_sink(1, 1, 0, [(1, [0.0], [1.0])]))
    assert websocket.close_code == 4400
    await session.cleanup()


@pytest.mark.asyncio
async def test_a_sink_event_on_a_live_sink_closes_4400():
    runtime, _ = make_runtime(live=True, events=True)
    websocket = FakeWebSocket()
    session = Session(runtime, websocket, new_token())
    session.sinks.add(
        Sink(
            1,
            time.time(),
            WINDOW_MIN,
            [SinkSignal(1, "motor/speed", "speed", "rpm", "number")],
            "live",
        )
    )
    await session._on_sink_event(
        {"type": "sink.event", "sink": 1, "name": "Overspeed", "time": 1.0, "values": {"1": 1.0}}
    )
    assert websocket.close_code == 4400
    await session.cleanup()


def test_features_include_sinks_and_events_for_an_event_handler():
    runtime, _ = make_runtime(live=False, events=True)
    assert "sinks" in runtime.features
    assert "events" in runtime.features
    live_runtime, _ = make_runtime(live=True, events=False)
    assert "sinks" in live_runtime.features
    assert "events" not in live_runtime.features


def test_parse_open_request_mode():
    live = parse_open_request(open_message(mode="live"))
    assert live[1] == "live"
    events = parse_open_request(open_message(mode="events"))
    assert events[1] == "events"
    with pytest.raises(Exception) as error:
        parse_open_request(open_message(mode="wrong"))
    assert error.value.code == "bad_request"
    default = dict(open_message())
    default.pop("mode")
    assert parse_open_request(default)[1] == "live"


@pytest.mark.asyncio
async def test_an_extension_without_events_refuses_events_mode():
    runtime, _ = make_runtime(live=True, events=False)
    websocket = FakeWebSocket()
    session = Session(runtime, websocket, new_token())
    with pytest.raises(Exception) as error:
        await session._sink_open(open_message())
    assert error.value.code == "not_supported"
    await session.cleanup()
