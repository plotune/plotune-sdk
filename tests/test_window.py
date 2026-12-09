import pytest

from plotune_sdk.contract import BINARY_FRAME_MAX, WINDOW_MIN
from plotune_sdk.crypto import new_token
from plotune_sdk.runtime import PlotuneRuntime
from plotune_sdk.server import Session


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, data):
        self.sent.append(data)

    async def close(self, code=1000, reason=""):
        pass


@pytest.mark.asyncio
async def test_the_sender_drops_old_samples_when_the_window_is_full():
    runtime = PlotuneRuntime(ext_name="window-test")
    signals = [runtime.signal(f"window/s{index}", group=["window"]) for index in range(20)]
    websocket = FakeWebSocket()
    session = Session(runtime, websocket, new_token())
    session.window = WINDOW_MIN
    await session._sync_signals(force=True)
    session.subscribed_keys = {signal.key for signal in signals}

    # 20 signals with 20,000 samples each is about 9.6 MB in the worst case,
    # more than the 8 MiB window.
    for index in range(20000):
        moment = index * 0.001
        for signal in signals:
            signal._append(moment, float(index))
    session._collect()
    session._prune_one_second()
    assert session.dropped > 0
    for _ in range(4):
        await session._pump()

    assert session.unacked <= WINDOW_MIN
    frames = [item for item in websocket.sent if isinstance(item, bytes)]
    assert frames
    assert all(len(frame) <= BINARY_FRAME_MAX for frame in frames)
    await session.cleanup()


@pytest.mark.asyncio
async def test_an_ack_releases_the_window():
    runtime = PlotuneRuntime(ext_name="window-test")
    signal = runtime.signal("window/one")
    websocket = FakeWebSocket()
    session = Session(runtime, websocket, new_token())
    session.window = WINDOW_MIN
    await session._sync_signals(force=True)
    session.subscribed_keys = {"window/one"}
    for index in range(100):
        signal._append(index * 0.001, 1.0)
    await session._pump()
    assert session.unacked > 0
    first_seq = session.sent_frames[0][0]
    session._on_ack({"type": "ack", "stream": 0, "seq": first_seq})
    assert session.unacked == 0
    await session.cleanup()
