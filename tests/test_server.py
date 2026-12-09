import asyncio
import json
import math
import time

import pytest
from conftest import raw_connect
from websockets.exceptions import InvalidStatus

from plotune_sdk import protocol
from plotune_sdk.conformance.client import AppClient, HandshakeError
from plotune_sdk.contract import WINDOW_MIN


def client(extension, **kwargs):
    return AppClient(extension.url, extension.token, **kwargs)


async def wait_frame(app, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return None
        try:
            message = await app.next_notice(remaining)
        except asyncio.TimeoutError:
            return None
        if message.get("type") == "_binary":
            return message["frame"]


@pytest.mark.asyncio
async def test_handshake_signals_status_live_frame_and_ack(extension):
    assert extension.start["contract"] == 2
    app = client(extension)
    try:
        welcome = await app.connect()
        assert welcome["version"] == 2
        assert "signals" in welcome["features"]
        assert extension.token not in json.dumps(welcome)
        signals = await app.wait_notice("signals")
        assert signals["add"]
        status = await app.wait_notice("status")
        assert status["state"] in ("idle", "connecting", "running", "error")
        ids = [entry["id"] for entry in signals["add"]]
        answer = await app.request("subscribe", signals=ids)
        assert answer["type"] == "ok"
        frame = await wait_frame(app)
        assert frame is not None
        assert frame.kind == 1 and frame.sink == 0
        assert frame.seq == 1
        assert {block[0] for block in frame.blocks} <= set(ids)
        assert all(0 <= when < 100_000_000 for block in frame.blocks for when in block[1])
        await app.send_notice("ack", stream=0, seq=frame.seq)
        ping = await app.request("ping")
        assert ping["type"] == "ok"
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_settings_get_apply_and_action(extension):
    app = client(extension)
    try:
        await app.connect()
        answer = await app.request("settings.get")
        assert answer["type"] == "ok"
        values = answer["values"]
        assert values["secret"] is False
        assert "default" not in answer["schema"]["fields"]["host"]
        bad = dict(values, host="invalid")
        answer = await app.request("settings.apply", timeout=31, values=bad)
        assert answer["type"] == "error"
        assert answer["code"] == "invalid_settings"
        assert answer["fields"]["host"] == "Not reachable"
        good = dict(values, host="127.0.0.2")
        answer = await app.request("settings.apply", timeout=31, values=good)
        assert answer["type"] == "ok"
        assert answer["values"]["host"] == "127.0.0.2"
        answer = await app.request("settings.action", timeout=31, button="scan", values=good)
        assert answer["type"] == "ok"
        assert answer["values"]["last_scan"]
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_file_open_samples_and_close(extension):
    app = client(extension)
    try:
        await app.connect()
        answer = await app.request("file.open", timeout=31, file=7, name="test.bin", size=64)
        assert answer["type"] == "ok", answer
        signals = answer["signals"]
        assert signals and signals[0]["id"] == 1
        reply = await app.request("file.samples", file=7, signal=1, **{"from": 0, "to": 0.05, "max": 100})
        assert isinstance(reply, protocol.IncomingFrame)
        assert reply.kind == 3
        assert len(reply.times) == len(reply.values)
        assert reply.times == sorted(reply.times)
        await app.send_notice("file.close", file=7)
        answer = await app.request("file.samples", file=7, signal=1, **{"from": 0, "to": 0.1, "max": 10})
        assert answer["type"] == "error"
        assert answer["code"] == "not_found"
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_sink_open_frame_ack_and_close(extension):
    app = client(extension)
    try:
        await app.connect()
        answer = await app.request(
            "sink.open",
            sink=3,
            epoch=time.time(),
            window=WINDOW_MIN,
            signals=[{"id": 1, "key": "route/value", "name": "value", "unit": "", "kind": "number"}],
        )
        assert answer["type"] == "ok"
        frame = protocol.encode_sink(3, 1, 0, [(1, [0.0, 0.1], [1.0, math.nan])])
        await app.send_raw_bytes(frame)
        ack = await app.wait_notice("ack", predicate=lambda item: item.get("stream") == 3)
        assert ack["seq"] == 1
        answer = await app.request("sink.close", timeout=31, sink=3)
        assert answer["type"] == "ok"
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_a_second_app_is_closed_with_4409(extension):
    first = client(extension)
    second = client(extension)
    try:
        await first.connect()
        with pytest.raises(HandshakeError) as error:
            await second.connect()
        assert getattr(error.value, "code", None) == 4409
        assert (await first.request("ping"))["type"] == "ok"
    finally:
        await second.close()
        await first.close()


@pytest.mark.asyncio
async def test_bye_closes_1000(extension):
    app = client(extension)
    try:
        await app.connect()
        await app.send_notice("bye")
        assert await app.wait_close(5) == 1000
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_a_foreign_origin_gets_403(extension):
    with pytest.raises(InvalidStatus) as error:
        async with raw_connect(extension.url, origin="https://evil.example"):
            pass
    assert error.value.response.status_code == 403


@pytest.mark.asyncio
async def test_a_wrong_path_gets_404(extension):
    with pytest.raises(InvalidStatus) as error:
        async with raw_connect(extension.url.replace("/plotune/v2", "/plotune/v1")):
            pass
    assert error.value.response.status_code == 404


@pytest.mark.asyncio
async def test_a_wrong_proof_closes_4401(extension):
    app = client(extension, proof_override="A" * 43)
    try:
        with pytest.raises(HandshakeError) as error:
            await app.connect()
        assert getattr(error.value, "code", None) == 4401
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_a_wrong_version_closes_4406(extension):
    app = client(extension, versions=[1])
    try:
        with pytest.raises(HandshakeError) as error:
            await app.connect()
        assert getattr(error.value, "code", None) == 4406
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_a_short_binary_frame_closes_4400(extension):
    app = client(extension)
    try:
        await app.connect()
        await app.send_raw_bytes(b"\x04\x00")
        assert await app.wait_close(4) == 4400
    finally:
        await app.close()


@pytest.mark.asyncio
async def test_cancel_of_a_slow_request_answers_cancelled():
    from conftest import start_extension

    slow = start_extension(env_extra={"PLOTUNE_TEST_SLOW_SETTINGS": "1"})
    app = client(slow)
    try:
        await app.connect()
        task = asyncio.create_task(app.request("settings.get"))
        await asyncio.sleep(0.1)
        await app.send_json({"type": "cancel", "re": 1})
        answer = await asyncio.wait_for(task, 2)
        assert answer["type"] == "error"
        assert answer["code"] == "cancelled"
        assert (await app.request("ping"))["type"] == "ok"
    finally:
        await app.close()
        slow.stop()


@pytest.mark.asyncio
async def test_stdin_eof_ends_the_extension(extension):
    extension.stop()
    assert extension.process.returncode == 0


@pytest.mark.asyncio
async def test_events_sink_accepts_an_event_and_refuses_kind_4(extension):
    app = client(extension)
    try:
        await app.connect()
        answer = await app.request(
            "sink.open",
            sink=4,
            mode="events",
            epoch=time.time(),
            window=WINDOW_MIN,
            signals=[{"id": 1, "key": "route/value", "name": "value", "unit": "", "kind": "number"}],
        )
        assert answer["type"] == "ok"
        await app.send_notice(
            "sink.event",
            sink=4,
            name="Overspeed",
            time=time.time(),
            values={"1": 3550.0},
        )
        assert (await app.request("ping"))["type"] == "ok"
        answer = await app.request("sink.close", timeout=31, sink=4)
        assert answer["type"] == "ok"

        answer = await app.request(
            "sink.open",
            sink=5,
            mode="events",
            epoch=time.time(),
            window=WINDOW_MIN,
            signals=[{"id": 1, "key": "route/value", "name": "value", "unit": "", "kind": "number"}],
        )
        assert answer["type"] == "ok"
        await app.send_raw_bytes(protocol.encode_sink(5, 1, 0, [(1, [0.0], [1.0])]))
        assert await app.wait_close(4) == 4400
    finally:
        await app.close()
