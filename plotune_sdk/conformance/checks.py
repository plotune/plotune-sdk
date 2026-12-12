"""The checks of the conformance suite.

Each check is independent and opens its own connection, so one failure does not
hide another.  A check that needs a feature the extension does not offer is
reported as skipped, not failed.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from plotune_sdk import protocol
from plotune_sdk.conformance.client import AppClient, HandshakeError
from plotune_sdk.contract import (
    BINARY_FRAME_MAX,
    CONTRACT_VERSION,
    MAX_PANELS,
    MAX_SIGNALS,
    PANEL_COMPONENTS,
    SIGNAL_KINDS,
    STATUS_STATES,
    SUBPROTOCOL,
    TEXT_FRAME_MAX,
    WINDOW_MIN,
)
from plotune_sdk.forms import validate_schema
from plotune_sdk.panels import check_key, check_value, validate_layout


@dataclass
class Result:
    name: str
    status: str  # PASS, FAIL, SKIP
    detail: str = ""


@dataclass
class Target:
    url: str
    token: str
    origin: str = "https://bridge.plotune.net"
    full: bool = False
    timeout: float = 8.0

    def client(self, **kwargs) -> AppClient:
        kwargs.setdefault("origin", self.origin)
        return AppClient(self.url, self.token, **kwargs)


async def run_all(target: Target) -> list[Result]:
    results: list[Result] = []

    async def run(name, coroutine):
        try:
            detail = await coroutine
            results.append(Result(name, "PASS", detail or ""))
        except Skip as exc:
            results.append(Result(name, "SKIP", str(exc)))
        except Fail as exc:
            results.append(Result(name, "FAIL", str(exc)))
        except Exception as exc:
            results.append(Result(name, "FAIL", f"{type(exc).__name__}: {exc}"))

    await run("handshake", _handshake(target))
    await run("origin", _origin(target))
    await run("path", _path(target))
    await run("subprotocol", _subprotocol(target))
    await run("wrong app proof", _wrong_proof(target))
    await run("version", _version(target))
    await run("first frame is not hello", _first_not_hello(target))
    await run("invalid JSON", _invalid_json(target))
    await run("no hello", _no_hello(target))
    await run("unknown request", _unknown_request(target))
    await run("unknown notice", _unknown_notice(target))
    await run("ping", _ping(target))
    await run("signals", _signals(target))
    await run("subscribe and live frames", _live_frames(target))
    await run("binary frame validation", _bad_binary(target))
    if target.full:
        await run("binary frame limit", _oversize_binary(target))
        await run("text frame limit", _oversize_text(target))
    else:
        results.append(Result("binary frame limit", "SKIP", "use --full"))
        results.append(Result("text frame limit", "SKIP", "use --full"))
    await run("settings", _settings(target))
    await run("sinks", _sinks(target))
    await run("events", _events(target))
    await run("panels", _panels(target))
    await run("panels need the app", _panels_need_the_app(target))
    await run("panels with few components", _panels_few_components(target))
    await run("files", _files(target))
    await run("one app", _one_app(target))
    await run("bye", _bye(target))
    await run("token is never sent", _token_not_sent(target))
    return results


class Skip(Exception):
    pass


class Fail(AssertionError):
    pass


def _close(client: AppClient) -> None:
    # Closing is a coroutine; callers await this helper.
    return client.close()


# ------------------------------------------------------------------ checks
async def _handshake(target: Target) -> str:
    client = target.client()
    try:
        welcome = await client.connect()
        _expect(welcome.get("version") == CONTRACT_VERSION, "welcome version is not 2")
        extension = welcome.get("extension")
        _expect(isinstance(extension, dict), "welcome has no extension object")
        for key in ("id", "name", "version"):
            _expect(isinstance(extension.get(key), str) and extension[key], f"extension.{key} is missing")
        _expect(3 <= len(extension["id"]) <= 64, "extension id length")
        _expect(
            all(char in "abcdefghijklmnopqrstuvwxyz0123456789-" for char in extension["id"]), "extension id characters"
        )
        features = welcome.get("features")
        _expect(isinstance(features, list), "features is a list")
        _expect(
            all(feature in ("signals", "files", "sinks", "settings", "events") for feature in features),
            # ``panels`` only when the app sent it (section 14.1); this hello did not.
            "unknown feature",
        )
        _expect(len(features) == len(set(features)), "a feature is listed twice")
        _expect(isinstance(welcome.get("epoch"), (int, float)) and math.isfinite(welcome["epoch"]), "epoch is a number")
        _expect(target.token not in json.dumps(welcome), "the token is in welcome")
        entries = []
        if "signals" in features:
            signals = await client.wait_notice("signals")
            entries = _validate_signal_list(signals)
            _expect(len(entries) <= MAX_SIGNALS, "too many signals")
        status = await client.wait_notice("status")
        _expect(status.get("state") in STATUS_STATES, "status state is wrong")
        if status.get("message") is not None:
            _expect(isinstance(status["message"], str) and len(status["message"]) <= 120, "status message length")
        return f"{len(entries)} signals, features {features}"
    finally:
        await _close(client)


async def _origin(target: Target) -> str:
    try:
        async with connect(
            target.url,
            origin="https://evil.example",
            subprotocols=[SUBPROTOCOL],
            compression=None,
            max_size=TEXT_FRAME_MAX,
        ):
            raise Fail("a foreign Origin was accepted")
    except InvalidStatus as exc:
        _expect(exc.response.status_code == 403, f"Origin answer is {exc.response.status_code}, not 403")
    return "foreign Origin gets 403"


async def _path(target: Target) -> str:
    wrong = target.url.replace("/plotune/v2", "/plotune/v1")
    try:
        async with connect(
            wrong,
            origin=target.origin,
            subprotocols=[SUBPROTOCOL],
            compression=None,
            max_size=TEXT_FRAME_MAX,
        ):
            raise Fail("a wrong path was accepted")
    except InvalidStatus as exc:
        _expect(exc.response.status_code == 404, f"path answer is {exc.response.status_code}, not 404")
    return "wrong path gets 404"


async def _subprotocol(target: Target) -> str:
    try:
        async with connect(
            target.url,
            origin=target.origin,
            subprotocols=["not.plotune"],
            compression=None,
            max_size=TEXT_FRAME_MAX,
        ):
            raise Fail("a wrong subprotocol was accepted")
    except InvalidStatus as exc:
        _expect(exc.response.status_code == 400, f"subprotocol answer is {exc.response.status_code}, not 400")
    return "wrong subprotocol gets 400"


async def _wrong_proof(target: Target) -> str:
    client = target.client(proof_override="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
    try:
        await client.connect()
        raise Fail("a wrong app proof was accepted")
    except HandshakeError as exc:
        _expect(getattr(exc, "code", None) == 4401, f"close code {getattr(exc, 'code', None)}, not 4401")
    return "wrong app proof closes 4401"


async def _version(target: Target) -> str:
    client = target.client(versions=[1])
    try:
        await client.connect()
        raise Fail("an unsupported version was accepted")
    except HandshakeError as exc:
        _expect(getattr(exc, "code", None) == 4406, f"close code {getattr(exc, 'code', None)}, not 4406")
    return "no common version closes 4406"


async def _first_not_hello(target: Target) -> str:
    client = target.client()
    try:
        await client.open_challenge()
        await client.send_json({"type": "ping", "id": 1})
        code = await client.expect_close(4)
        _expect(code == 4400, f"close code {code}, not 4400")
    finally:
        await _close(client)
    return "a first frame that is not hello closes 4400"


async def _invalid_json(target: Target) -> str:
    client = target.client()
    try:
        await client.open_challenge()
        await client.send_raw_text("{")
        code = await client.expect_close(4)
        _expect(code == 4400, f"close code {code}, not 4400")
    finally:
        await _close(client)
    return "invalid JSON closes 4400"


async def _no_hello(target: Target) -> str:
    client = target.client()
    try:
        await client.open_challenge()
        code = await client.expect_close(7)
        _expect(code == 4400, f"close code {code}, not 4400")
    finally:
        await _close(client)
    return "no hello within 5 s closes 4400"


async def _unknown_request(target: Target) -> str:
    client = target.client()
    try:
        await client.connect()
        answer = await client.request("does.not.exist")
        _expect(answer.get("type") == "error", "an unknown request did not answer with error")
        _expect(answer.get("code") == "unknown_type", f"code {answer.get('code')}, not unknown_type")
    finally:
        await _close(client)
    return "an unknown request gets unknown_type"


async def _unknown_notice(target: Target) -> str:
    client = target.client()
    try:
        await client.connect()
        await client.send_notice("unknown.notice", value=1)
        answer = await client.request("ping")
        _expect(answer.get("type") == "ok", "the connection did not survive an unknown notice")
    finally:
        await _close(client)
    return "an unknown notice is ignored"


async def _ping(target: Target) -> str:
    client = target.client()
    try:
        await client.connect()
        answer = await client.request("ping", timeout=20)
        _expect(answer.get("type") == "ok", "ping was not answered with ok")
    finally:
        await _close(client)
    return "ping is answered with ok"


async def _signals(target: Target) -> str:
    client = target.client()
    try:
        welcome = await client.connect()
        if "signals" not in welcome.get("features", []):
            raise Skip("no signals feature")
        message = await client.wait_notice("signals")
        entries = _validate_signal_list(message)
        return f"{len(entries)} signals"
    finally:
        await _close(client)


async def _live_frames(target: Target) -> str:
    client = target.client()
    try:
        welcome = await client.connect()
        if "signals" not in welcome.get("features", []):
            raise Skip("no signals feature")
        signals = _validate_signal_list(await client.wait_notice("signals"))
        if not signals:
            raise Skip("the extension has no signals")
        subscribed = [entry["id"] for entry in signals]
        answer = await client.request("subscribe", signals=subscribed)
        _expect(answer.get("type") == "ok", "subscribe was not answered with ok")
        frame = await _next_frame(client, 3.0)
        if frame is None:
            raise Skip("the extension sent no live frame within 3 s")
        last_times: dict[int, float] = {}
        _validate_live_frame(frame, set(subscribed), last_times)
        await client.send_notice("ack", stream=0, seq=frame.seq)
        # Subscribe to one signal and make sure no other signal appears.
        one = subscribed[0]
        answer = await client.request("subscribe", signals=[one])
        _expect(answer.get("type") == "ok", "the second subscribe was not answered")
        # A frame that was already on the way may carry the old subscription;
        # let those pass, then the next frame must name only the new one.
        grace = asyncio.get_running_loop().time() + 0.15
        while True:
            remaining = grace - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                await client.next_notice(remaining)
            except asyncio.TimeoutError:
                break
        later = await _next_frame(client, 2.0)
        if later is not None:
            _validate_live_frame(later, {one}, last_times)
            await client.send_notice("ack", stream=0, seq=later.seq)
        return f"first frame seq {frame.seq}, {len(frame.blocks)} blocks"
    finally:
        await _close(client)


async def _bad_binary(target: Target) -> str:
    client = target.client()
    try:
        await client.connect()
        await client.send_raw_bytes(b"\x04\x00")
        code = await client.wait_close(4)
        _expect(code == 4400, f"close code {code}, not 4400")
    finally:
        await _close(client)
    return "a malformed binary frame closes 4400"


async def _oversize_binary(target: Target) -> str:
    client = target.client()
    try:
        await client.connect()
        body = b"\x00" * (BINARY_FRAME_MAX + 1)
        frame = (
            b"\x04\x00\x00\x00"
            + (1).to_bytes(4, "little")
            + (0).to_bytes(4, "little")
            + (0).to_bytes(4, "little")
            + body
        )
        await client.send_raw_bytes(frame)
        code = await client.wait_close(6)
        _expect(code in (4400, 1009), f"close code {code}")
    finally:
        await _close(client)
    return "an over-limit binary frame closes 4400 or 1009"


async def _oversize_text(target: Target) -> str:
    client = target.client()
    try:
        await client.connect()
        try:
            await client.send_raw_text("x" * (TEXT_FRAME_MAX + 1))
        except Exception:
            pass
        code = await client.wait_close(8)
        _expect(code in (4400, 1009), f"close code {code}")
    finally:
        await _close(client)
    return "an over-limit text frame closes 4400 or 1009"


async def _settings(target: Target) -> str:
    client = target.client()
    try:
        welcome = await client.connect()
        if "settings" not in welcome.get("features", []):
            raise Skip("no settings feature")
        answer = await client.request("settings.get")
        _expect(answer.get("type") == "ok", "settings.get did not answer ok")
        schema = answer.get("schema")
        values = answer.get("values")
        try:
            validate_schema(schema)
        except ValueError as exc:
            raise Fail(f"the schema is not valid: {exc}") from exc
        _expect(isinstance(values, dict), "settings.get has no values object")
        _validate_values(schema, values)
        known = {key for key, definition in schema["fields"].items() if definition["type"] != "button"}
        _expect(set(values) == known, "values do not name every field")
        current = {key: values[key] for key in known}
        answer = await client.request("settings.apply", timeout=31, values=current)
        _expect(answer.get("type") == "ok", f"settings.apply answered {answer.get('code', answer.get('type'))}")
        _validate_values(answer["schema"], answer["values"])
        # A field with a wrong type must be refused, not crash the connection.
        broken = dict(current)
        chosen = None
        for key, definition in schema["fields"].items():
            if definition["type"] == "number":
                broken[key] = "not a number"
                chosen = key
                break
        if chosen is None:
            for key, definition in schema["fields"].items():
                if definition["type"] == "text":
                    broken[key] = 17
                    chosen = key
                    break
        if chosen is not None:
            answer = await client.request("settings.apply", timeout=31, values=broken)
            _expect(
                answer.get("type") == "error" and answer.get("code") in ("bad_request", "invalid_settings"),
                f"a wrong field type answered {answer.get('code', answer.get('type'))}",
            )
        for key, definition in schema["fields"].items():
            if definition["type"] != "button":
                continue
            answer = await client.request("settings.action", timeout=31, button=key, values=current)
            _expect(answer.get("type") == "ok", f"button {key} answered {answer.get('code', answer.get('type'))}")
        return f"{len(known)} fields"
    finally:
        await _close(client)


async def _sinks(target: Target) -> str:
    client = target.client()
    try:
        welcome = await client.connect()
        if "sinks" not in welcome.get("features", []):
            raise Skip("no sinks feature")
        answer = await client.request(
            "sink.open",
            sink=1,
            epoch=time.time(),
            window=WINDOW_MIN,
            signals=[{"id": 1, "key": "conformance/value", "name": "value", "unit": "", "kind": "number"}],
        )
        _expect(answer.get("type") == "ok", f"sink.open answered {answer.get('code', answer.get('type'))}")
        frame = protocol.encode_sink(1, 1, 0, [(1, [0.0, 0.1], [1.0, 2.0])])
        await client.send_raw_bytes(frame)
        ack = await client.wait_notice("ack", timeout=3, predicate=lambda message: message.get("stream") == 1)
        _expect(ack.get("seq") == 1, f"ack seq is {ack.get('seq')}")
        answer = await client.request("sink.close", timeout=31, sink=1)
        _expect(answer.get("type") == "ok", "sink.close was not answered with ok")
        return "a kind 4 frame is acknowledged"
    finally:
        await _close(client)


async def _events(target: Target) -> str:
    signals = [{"id": 1, "key": "conformance/value", "name": "value", "unit": "", "kind": "number"}]
    client = target.client()
    try:
        welcome = await client.connect()
        if "events" not in welcome.get("features", []):
            answer = await client.request(
                "sink.open",
                sink=1,
                mode="events",
                epoch=time.time(),
                window=WINDOW_MIN,
                signals=signals,
            )
            _expect(
                answer.get("type") == "error" and answer.get("code") == "not_supported",
                f"an extension without events answered {answer.get('code', answer.get('type'))}",
            )
            raise Skip("no events feature (events mode is refused)")
        answer = await client.request(
            "sink.open",
            sink=1,
            mode="events",
            epoch=time.time(),
            window=WINDOW_MIN,
            signals=signals,
        )
        _expect(answer.get("type") == "ok", f"sink.open events answered {answer.get('code', answer.get('type'))}")
        await client.send_notice(
            "sink.event",
            sink=1,
            name="Overspeed",
            time=time.time(),
            values={"1": 1.5},
        )
        answer = await client.request("ping")
        _expect(answer.get("type") == "ok", "the connection did not survive a sink.event")
        answer = await client.request("sink.close", timeout=31, sink=1)
        _expect(answer.get("type") == "ok", "sink.close of an events sink was not answered")
    finally:
        await _close(client)

    # A kind 4 frame on an events sink is a broken protocol.
    frame_client = target.client()
    try:
        await frame_client.connect()
        answer = await frame_client.request(
            "sink.open",
            sink=2,
            mode="events",
            epoch=time.time(),
            window=WINDOW_MIN,
            signals=signals,
        )
        _expect(answer.get("type") == "ok", "the second events sink did not open")
        await frame_client.send_raw_bytes(protocol.encode_sink(2, 1, 0, [(1, [0.0], [1.0])]))
        code = await frame_client.wait_close(4)
        _expect(code == 4400, f"kind 4 on an events sink closed {code}, not 4400")
    finally:
        await _close(frame_client)

    # A name over 40 characters is a broken protocol too.
    bad_client = target.client()
    try:
        await bad_client.connect()
        answer = await bad_client.request(
            "sink.open",
            sink=3,
            mode="events",
            epoch=time.time(),
            window=WINDOW_MIN,
            signals=signals,
        )
        _expect(answer.get("type") == "ok", "the third events sink did not open")
        await bad_client.send_notice(
            "sink.event",
            sink=3,
            name="x" * 41,
            time=time.time(),
            values={"1": 1.0},
        )
        code = await bad_client.wait_close(4)
        _expect(code == 4400, f"a long event name closed {code}, not 4400")
    finally:
        await _close(bad_client)
    return "an event is accepted; kind 4 and a long name close 4400"


def _panels_client(target: Target, components=PANEL_COMPONENTS) -> AppClient:
    return target.client(features=["panels"], components=list(components))


def _validate_panels_notice(message: dict[str, Any]) -> list[dict[str, Any]]:
    panels = message.get("panels")
    _expect(isinstance(panels, list) and len(panels) <= MAX_PANELS, "panels is a list of at most 32")
    keys = set()
    for entry in panels:
        _expect(isinstance(entry, dict), "a panel entry is an object")
        try:
            check_key(entry.get("key"), "panel key")
        except ValueError as exc:
            raise Fail(str(exc)) from exc
        _expect(entry["key"] not in keys, f"panel {entry['key']!r} is listed twice")
        keys.add(entry["key"])
        _expect(isinstance(entry.get("title"), str) and 1 <= len(entry["title"]) <= 40, "panel title length")
        _expect(isinstance(entry.get("rev"), int) and 0 <= entry["rev"] <= 0xFFFFFFFF, "panel rev")
        if "description" in entry:
            _expect(isinstance(entry["description"], str) and len(entry["description"]) <= 64, "description length")
    return panels


async def _panels(target: Target) -> str:
    client = _panels_client(target)
    try:
        welcome = await client.connect()
        features = welcome.get("features", [])
        if "panels" not in features:
            raise Skip("no panels feature")
        if "signals" in features:
            await client.wait_notice("signals")
        panels = _validate_panels_notice(await client.wait_notice("panels"))
        view = 1
        for entry in panels:
            answer = await client.request("panel.open", panel=entry["key"], view=view)
            _expect(answer.get("type") == "ok", f"panel.open {entry['key']} answered {answer.get('code')}")
            _expect(answer.get("rev") == entry["rev"], f"panel {entry['key']}: rev differs from the panels notice")
            try:
                validate_layout(answer.get("layout"), PANEL_COMPONENTS)
                for key, value in (answer.get("values") or {}).items():
                    check_value(key, value)
            except ValueError as exc:
                raise Fail(f"panel {entry['key']}: {exc}") from exc
            if answer.get("message") is not None:
                _expect(isinstance(answer["message"], str) and len(answer["message"]) <= 64, "message length")
            answer = await client.request("panel.set", view=view + 1000, field="x", value=1)
            _expect(answer.get("code") == "not_found", "panel.set on an unknown view is not not_found")
            await client.send_notice("panel.close", view=view)
            view += 1
        answer = await client.request("panel.open", panel="no-such-panel-x", view=view)
        _expect(answer.get("code") == "not_found", "panel.open of an unknown panel is not not_found")
        answer = await client.request("ping")
        _expect(answer.get("type") == "ok", "the connection did not survive panel.close")
        return f"{len(panels)} panels open and close"
    finally:
        await _close(client)


async def _panels_need_the_app(target: Target) -> str:
    client = target.client()
    try:
        welcome = await client.connect()
        _expect("panels" not in welcome.get("features", []), "panels is listed although the app did not send it")
        answer = await client.request("ping")
        _expect(answer.get("type") == "ok", "ping failed")
        _expect(not [m for m in client.received if m.get("type") == "panels"], "a panels notice without panels")
        return "no panels without hello.features"
    finally:
        await _close(client)


async def _panels_few_components(target: Target) -> str:
    client = _panels_client(target, ["page", "section", "value"])
    try:
        welcome = await client.connect()
        if "panels" not in welcome.get("features", []):
            raise Skip("no panels feature")
        panels = _validate_panels_notice(await client.wait_notice("panels"))
        for view, entry in enumerate(panels, 1):
            answer = await client.request("panel.open", panel=entry["key"], view=view)
            _expect(answer.get("type") == "ok", f"panel.open {entry['key']} answered {answer.get('code')}")
            try:
                validate_layout(answer.get("layout"), ["page", "section", "value"])
            except ValueError as exc:
                raise Fail(f"panel {entry['key']}: {exc}") from exc
        return "only listed components are used"
    finally:
        await _close(client)


async def _files(target: Target) -> str:
    client = target.client()
    try:
        welcome = await client.connect()
        if "files" not in welcome.get("features", []):
            raise Skip("no files feature")
        answer = await client.request("file.open", timeout=31, file=1, name="conformance.bin", size=64)
        if answer.get("type") == "error":
            _expect(
                answer.get("code") in ("bad_request", "not_found"),
                f"file.open answered {answer.get('code')}",
            )
            return f"file.open refused with {answer.get('code')}"
        _expect(answer.get("type") == "ok", "file.open did not answer ok")
        signals = answer.get("signals")
        _expect(isinstance(signals, list) and signals, "file.open has no signals")
        for entry in signals:
            _validate_signal_entry(entry)
        first = signals[0]["id"]
        duration = answer.get("duration")
        end = duration if isinstance(duration, (int, float)) else 1.0
        reply = await client.request("file.samples", file=1, signal=first, **{"from": 0, "to": end, "max": 250000})
        if isinstance(reply, protocol.IncomingFrame):
            _expect(reply.kind == 3, f"file.samples answered kind {reply.kind}")
            _expect(len(reply.times) == len(reply.values), "file.samples times and values differ")
        else:
            _expect(reply.get("code") in ("too_many", "bad_request"), f"file.samples answered {reply.get('code')}")
        await client.send_notice("file.close", file=1)
        return f"{len(signals)} file signals"
    finally:
        await _close(client)


async def _one_app(target: Target) -> str:
    first = target.client()
    second = target.client()
    try:
        await first.connect()
        try:
            await second.connect()
            raise Fail("a second app was accepted")
        except HandshakeError as exc:
            _expect(getattr(exc, "code", None) == 4409, f"second app close code {getattr(exc, 'code', None)}")
        answer = await first.request("ping")
        _expect(answer.get("type") == "ok", "the first app was disturbed")
    finally:
        await _close(second)
        await _close(first)
    return "a second app closes 4409"


async def _bye(target: Target) -> str:
    client = target.client()
    try:
        await client.connect()
        await client.send_notice("bye")
        code = await client.wait_close(5)
        _expect(code == 1000, f"close code {code}, not 1000")
    finally:
        await _close(client)
    return "bye closes 1000"


async def _token_not_sent(target: Target) -> str:
    client = target.client()
    seen: list[str] = []

    try:
        welcome = await client.connect()
        seen.append(json.dumps(welcome))
        deadline = asyncio.get_running_loop().time() + 2
        while asyncio.get_running_loop().time() < deadline:
            try:
                message = await client.next_notice(0.3)
            except asyncio.TimeoutError:
                break
            seen.append(json.dumps(message, default=str))
        answer = await client.request("settings.get") if "settings" in welcome.get("features", []) else None
        if answer is not None:
            seen.append(json.dumps(answer, default=str))
        joined = "\n".join(seen)
        _expect(target.token not in joined, "the token appears in an app message")
    finally:
        await _close(client)
    return "the token is not in any message"


# --------------------------------------------------------------- validators
def _expect(condition, message: str) -> None:
    if not condition:
        raise Fail(message)


def _validate_signal_list(message: dict[str, Any]) -> list[dict[str, Any]]:
    _expect(isinstance(message, dict) and message.get("type") == "signals", "not a signals message")
    added = message.get("add")
    removed = message.get("remove")
    _expect(isinstance(added, list) and isinstance(removed, list), "signals has add and remove")
    for entry in added:
        _validate_signal_entry(entry)
    return added


def _validate_signal_entry(entry: dict[str, Any]) -> None:
    _expect(isinstance(entry, dict), "a signal is an object")
    signal_id = entry.get("id")
    _expect(
        isinstance(signal_id, int) and not isinstance(signal_id, bool) and 1 <= signal_id <= 0xFFFFFFFF, "signal id"
    )
    key = entry.get("key")
    _expect(isinstance(key, str) and 0 < len(key) <= 256, "signal key")
    name = entry.get("name")
    _expect(isinstance(name, str) and 0 < len(name) <= 128, "signal name")
    group = entry.get("group", [])
    _expect(isinstance(group, list) and len(group) <= 8, "signal group")
    _expect(all(isinstance(level, str) and 0 < len(level) <= 128 for level in group), "group level")
    unit = entry.get("unit", "")
    _expect(isinstance(unit, str) and len(unit) <= 32, "signal unit")
    kind = entry.get("kind")
    _expect(kind in SIGNAL_KINDS, "signal kind")
    if kind == "enum":
        values = entry.get("values")
        _expect(isinstance(values, dict), "an enum signal has values")
        for raw_key, label in values.items():
            _expect(isinstance(label, str), "enum label")
            try:
                number = float(raw_key)
            except (TypeError, ValueError):
                raise Fail("enum value key is not a number")
            _expect(number == int(number), "enum value key is not whole")


def _validate_values(schema: dict[str, Any], values: dict[str, Any]) -> None:
    for key, definition in schema["fields"].items():
        if definition["type"] == "button":
            continue
        _expect(key in values, f"value {key} is missing")
        value = values[key]
        kind = definition["type"]
        if kind == "number":
            _expect(isinstance(value, (int, float)) and not isinstance(value, bool), f"{key} is not a number")
        elif kind in ("text", "combobox"):
            _expect(isinstance(value, str), f"{key} is not a string")
        elif kind == "checkbox" or kind == "password":
            _expect(isinstance(value, bool), f"{key} is not a boolean")
        elif kind == "file":
            _expect(
                value is None or (isinstance(value, dict) and isinstance(value.get("name"), str)),
                f"{key} is not a file",
            )
        if kind == "combobox":
            _expect(value in definition.get("options", []), f"{key} is not an option")


async def _next_frame(client: AppClient, timeout: float):
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return None
        try:
            message = await client.next_notice(remaining)
        except asyncio.TimeoutError:
            return None
        if message.get("type") == "_binary":
            return message["frame"]


def _validate_live_frame(frame: protocol.IncomingFrame, subscribed: set, last_times: dict[int, float]) -> None:
    _expect(frame.kind == 1, f"live frame kind {frame.kind}")
    _expect(frame.sink == 0, "a live frame names a sink")
    _expect(frame.seq >= 1, "live seq starts at 1")
    _expect(frame.blocks, "a live frame has no blocks")
    for signal_id, times, values in frame.blocks:
        _expect(signal_id in subscribed, f"a frame has unsubscribed signal {signal_id}")
        _expect(len(times) == len(values) and len(times) >= 1, "a block has n times and n values")
        previous = last_times.get(signal_id)
        for when in times:
            _expect(math.isfinite(when), "a time is not finite")
            _expect(0 <= when < 100_000_000, "a live time is not seconds since epoch")
            if previous is not None:
                _expect(when >= previous, "a time goes back")
            previous = when
        last_times[signal_id] = previous
