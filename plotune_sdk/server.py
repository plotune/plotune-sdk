"""The WebSocket server of contract version 2.

One extension is one WebSocket server at ``ws://127.0.0.1:<port>/plotune/v2``
with subprotocol ``plotune.extension.v2``.  The app is the client.
"""

from __future__ import annotations

import asyncio
import heapq
import json
import math
from collections import deque
from typing import Any

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from plotune_sdk import protocol
from plotune_sdk.contract import (
    ALLOWED_ORIGINS,
    BINARY_FRAME_MAX,
    CLOSE_BAD_PROOF,
    CLOSE_BROKEN,
    CLOSE_BUSY,
    CLOSE_NO_VERSION,
    CLOSE_NORMAL,
    CONTRACT_VERSION,
    HANDSHAKE_TIMEOUT,
    KIND_FILE_BYTES,
    KIND_FILE_SAMPLES,
    KIND_SINK,
    MAX_FILES,
    MAX_OPEN_REQUESTS,
    MAX_SINKS_PANELS,
    MESSAGE_MAX,
    REQUEST_TIMEOUT,
    REQUEST_TIMEOUT_LONG,
    SUBPROTOCOL,
    TEXT_FRAME_MAX,
    WEBSOCKET_PATH,
    WINDOW_MIN,
)
from plotune_sdk.crypto import is_nonce, new_nonce, proof, proof_matches
from plotune_sdk.errors import ProtocolViolation, Refused, RequestError
from plotune_sdk.files import (
    FileError,
    FileRegistry,
    OpenedFile,
    RemoteFile,
    check_max,
    collect_samples,
    describe,
)
from plotune_sdk.log import get_logger
from plotune_sdk.panels import View, check_input, check_value
from plotune_sdk.signals import SampleBuffer, definition_message
from plotune_sdk.sinks import Event, Sink, SinkError, SinkRegistry, parse_open_request

logger = get_logger("plotune_server")

_KNOWN_REQUESTS = {
    "ping": None,
    "subscribe": "signals",
    "settings.get": "settings",
    "settings.apply": "settings",
    "settings.action": "settings",
    "file.open": "files",
    "file.samples": "files",
    "sink.open": "sinks",
    "sink.close": "sinks",
    "panel.open": "panels",
    "panel.set": "panels",
    "panel.action": "panels",
    "notify.action": "panels",
}

_REQUEST_TIMEOUTS = {
    "ping": 20.0,
    "settings.apply": REQUEST_TIMEOUT_LONG,
    "settings.action": REQUEST_TIMEOUT_LONG,
    "file.open": REQUEST_TIMEOUT_LONG,
    "file.samples": REQUEST_TIMEOUT,
    "sink.close": REQUEST_TIMEOUT_LONG,
    "panel.set": REQUEST_TIMEOUT_LONG,
    "panel.action": REQUEST_TIMEOUT_LONG,
    "notify.action": REQUEST_TIMEOUT_LONG,
}


class ExtensionServer:
    """Binds the socket and creates one session per connection."""

    def __init__(
        self,
        runtime,
        host: str,
        port: int,
        token: str,
        allowed_origins: list[str] | None = None,
    ):
        self.runtime = runtime
        self.host = host
        self.port = port
        self.token = token
        self.allowed_origins = list(allowed_origins or [])
        self.server = None

    async def start(self) -> int:
        origins = list(ALLOWED_ORIGINS) + [None] + self.allowed_origins
        self.server = await serve(
            self._handle,
            self.host,
            self.port,
            origins=origins,
            subprotocols=[SUBPROTOCOL],
            compression=None,
            max_size=TEXT_FRAME_MAX,
            max_queue=16,
            ping_interval=10,
            ping_timeout=30,
            close_timeout=3,
            process_request=self._process_request,
            server_header=None,
        )
        sockets = self.server.sockets or []
        if not sockets:
            raise RuntimeError("the WebSocket server did not bind a socket")
        self.port = sockets[0].getsockname()[1]
        return self.port

    def _process_request(self, connection, request):
        if request.path != WEBSOCKET_PATH:
            return connection.respond(404, "not found")
        offered = request.headers.get("Sec-WebSocket-Protocol", "")
        if SUBPROTOCOL not in [part.strip() for part in offered.split(",")]:
            return connection.respond(400, "wrong subprotocol")
        return None

    async def _handle(self, websocket) -> None:
        session = Session(self.runtime, websocket, self.token)
        try:
            await session.run()
        except Exception:
            logger.exception("a connection ended with an error")
        finally:
            await session.cleanup()

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None


class Session:
    def __init__(self, runtime, websocket, token: str):
        self.runtime = runtime
        self.ws = websocket
        self.token = token
        self.window = WINDOW_MIN
        self.app_name = ""
        self.features: list[str] = list(runtime.features)
        # ``app_panels``: the app announced panels (settings may use switch,
        # choice, slider).  ``panels``: both sides speak panels.
        self.app_panels = False
        self.panels = False
        self.components: set[str] = set()
        self.views: dict[int, View] = {}
        self.used_views: set[int] = set()
        self.notices: dict[str, dict[str, Any]] = {}
        self.extension_info: dict[str, Any] = dict(runtime.extension_info)
        self.epoch: float = runtime.epoch

        self.subscribed_keys: set[str] = set()
        self.known: dict[str, tuple[Any, int]] = {}
        self.id_by_key: dict[str, int] = {}
        self.key_by_id: dict[int, str] = {}
        self.next_signal_id = 1

        self.backlog: dict[str, SampleBuffer] = {}
        self.seq = 0
        self.dropped = 0
        self.unacked = 0
        self.sent_frames: deque[tuple[int, int]] = deque()

        self.app_open: dict[int, asyncio.Task] = {}
        self.app_used: set[int] = set()
        self.answered: set[int] = set()

        self.next_request_id = 1
        self.pending_requests: dict[int, asyncio.Future] = {}
        self.read_limit = asyncio.Semaphore(8)

        self.files = FileRegistry()
        self.sinks = SinkRegistry()
        self.last_sink_time: dict[tuple[int, int], float] = {}
        self.sink_last_seq: dict[int, int] = {}

        self.sender_task: asyncio.Task | None = None
        self.send_lock = asyncio.Lock()
        self.frame_buffer = bytearray(BINARY_FRAME_MAX + 16)
        self.closed = False
        self.welcome_sent = False
        self.status_ready = False
        self.signal_version = -1
        self.ext_nonce = ""

    # ---------------------------------------------------------------- run
    async def run(self) -> None:
        if not await self._handshake():
            return
        await self.runtime.connected(self)
        await self._sync_signals(force=True)
        if self.panels:
            await self._send_panels()
        await self._send_status()
        self.status_ready = True
        self.sender_task = asyncio.create_task(self._sender_loop())
        try:
            async for raw in self.ws:
                if isinstance(raw, str):
                    await self._on_text(raw)
                else:
                    await self._on_binary(raw)
                if self.closed:
                    break
        except ConnectionClosed:
            pass
        finally:
            self.closed = True

    async def cleanup(self) -> None:
        if self.closed and self.sender_task is None:
            return
        self.closed = True
        if self.sender_task is not None:
            self.sender_task.cancel()
            try:
                await self.sender_task
            except (asyncio.CancelledError, Exception):
                pass
            self.sender_task = None
        for task in list(self.app_open.values()):
            task.cancel()
        self.app_open.clear()
        for future in list(self.pending_requests.values()):
            if not future.done():
                future.set_exception(ConnectionError("the connection is closed"))
        self.pending_requests.clear()
        self.files.close_all()
        for sink in list(self.sinks.sinks.values()):
            self._run_close(sink)
        self.sinks.clear()
        self.subscribed_keys.clear()
        self.backlog.clear()
        for view in list(self.views.values()):
            await self._close_view(view)
        self.views.clear()
        if getattr(self.runtime, "_active_session", None) is self:
            self.runtime._active_session = None

    # ----------------------------------------------------------- handshake
    async def _handshake(self) -> bool:
        self.ext_nonce = new_nonce()
        await self._send_json({"type": "challenge", "nonce": self.ext_nonce})
        try:
            raw = await asyncio.wait_for(self.ws.recv(), HANDSHAKE_TIMEOUT)
        except (asyncio.TimeoutError, ConnectionClosed):
            await self._close(CLOSE_BROKEN)
            return False
        if not isinstance(raw, str):
            await self._close(CLOSE_BROKEN)
            return False
        hello = _load_message(raw)
        if hello is None or hello.get("type") != "hello":
            await self._close(CLOSE_BROKEN)
            return False
        if not _valid_hello_shape(hello):
            await self._close(CLOSE_BROKEN)
            return False
        versions = hello["versions"]
        if CONTRACT_VERSION not in versions:
            await self._close(CLOSE_NO_VERSION)
            return False
        expected = proof(self.token, "app", self.ext_nonce, hello["nonce"])
        if not proof_matches(expected, hello["proof"]):
            await self._close(CLOSE_BAD_PROOF)
            return False

        self.app_name = hello["app"]["name"]
        self.window = max(int(hello["window"]), WINDOW_MIN)
        self.agree_features(hello)
        if not self.runtime.claim_session(self):
            await self._close(CLOSE_BUSY)
            return False

        extension_proof = proof(self.token, "extension", self.ext_nonce, hello["nonce"])
        welcome = {
            "type": "welcome",
            "re": hello["id"],
            "version": CONTRACT_VERSION,
            "proof": extension_proof,
            "extension": self.extension_info,
            "features": self.features,
            "epoch": self.epoch,
        }
        await self._send_json(welcome)
        self.welcome_sent = True
        return True

    def agree_features(self, hello: dict[str, Any]) -> None:
        """Section 4.1 and 14.1: ``panels`` only when the app sent it."""
        app_features = hello.get("features")
        self.app_panels = isinstance(app_features, list) and "panels" in app_features
        self.panels = self.app_panels and "panels" in self.features
        if not self.panels:
            self.features = [feature for feature in self.features if feature != "panels"]
            return
        panels = hello.get("panels")
        components = panels.get("components") if isinstance(panels, dict) else None
        self.components = {item for item in components or [] if isinstance(item, str)}
        self.sinks.limit = MAX_SINKS_PANELS
        if "sinks" not in self.features and any(panel.zones for panel in self.runtime.panels):
            self.features.insert(self.features.index("panels"), "sinks")

    # --------------------------------------------------------- main input
    async def _on_text(self, raw: str) -> None:
        message = _load_message(raw)
        if message is None:
            await self._protocol_error()
            return
        if "re" in message and "id" not in message and message.get("type") in ("ok", "error"):
            self._resolve_answer(message)
            return
        if "id" in message:
            await self._on_request(message)
            return
        await self._on_notice(message)

    async def _on_notice(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == "bye":
            await self._close(CLOSE_NORMAL)
        elif kind == "cancel":
            request_id = message.get("re")
            task = self.app_open.get(request_id) if isinstance(request_id, int) else None
            if task is not None:
                task.cancel()
        elif kind == "ack":
            self._on_ack(message)
        elif kind == "file.close":
            handle = message.get("file")
            if isinstance(handle, int) and "files" in self.features:
                self.files.close(handle)
        elif kind == "sink.event":
            await self._on_sink_event(message)
        elif kind == "panel.close":
            view_id = message.get("view")
            view = self.views.pop(view_id, None) if self.panels and _is_int(view_id, 1, 0xFFFFFFFF) else None
            if view is not None:
                await self._close_view(view)
        # Unknown notices are ignored.

    async def _on_request(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if not _is_int(request_id, 1, 0x7FFFFFFF):
            await self._protocol_error()
            return
        if request_id in self.app_used or request_id in self.app_open:
            await self._protocol_error()
            return
        kind = message.get("type")
        if kind not in _KNOWN_REQUESTS:
            await self._answer_error(request_id, "unknown_type", "This request is not known")
            self.answered.discard(request_id)
            return
        feature = _KNOWN_REQUESTS[kind]
        if feature is not None and feature not in self.features:
            await self._answer_error(request_id, "not_supported", "This feature is not offered")
            self.answered.discard(request_id)
            return
        if len(self.app_open) >= MAX_OPEN_REQUESTS:
            await self._answer_error(request_id, "too_large", "At most 32 open requests")
            self.answered.discard(request_id)
            return
        self.app_used.add(request_id)
        task = asyncio.create_task(self._run_request(message))
        self.app_open[request_id] = task
        task.add_done_callback(lambda _: self.app_open.pop(request_id, None))

    async def _run_request(self, message: dict[str, Any]) -> None:
        request_id = message["id"]
        kind = message["type"]
        timeout = _REQUEST_TIMEOUTS.get(kind, REQUEST_TIMEOUT)
        try:
            await asyncio.wait_for(self._dispatch(message), timeout)
        except asyncio.CancelledError:
            if request_id not in self.answered:
                await self._answer_error_safe(request_id, "cancelled", "The request was cancelled")
            raise
        except asyncio.TimeoutError:
            if request_id not in self.answered:
                await self._answer_error_safe(request_id, "timeout", "The answer took too long")
        except RequestError as exc:
            if request_id not in self.answered:
                await self._answer_error_safe(request_id, exc.code, exc.message, exc.fields)
        except ProtocolViolation:
            raise
        except Exception:
            logger.exception("request %s failed", kind)
            if request_id not in self.answered:
                await self._answer_error_safe(request_id, "internal", "The extension failed")
        finally:
            self.app_open.pop(request_id, None)
            self.answered.discard(request_id)

    async def _dispatch(self, message: dict[str, Any]) -> None:
        request_id = message["id"]
        kind = message["type"]
        if kind == "ping":
            await self._answer_ok(request_id)
        elif kind == "subscribe":
            signals = message.get("signals")
            if not isinstance(signals, list) or not all(_is_int(item, 1, 0xFFFFFFFF) for item in signals):
                raise RequestError("bad_request", "signals is a list of ids")
            keys = []
            for signal_id in signals:
                key = self.key_by_id.get(signal_id)
                if key is not None:
                    keys.append(key)
            self.subscribed_keys = set(keys)
            cleared = 0
            for signal in self.runtime.signal_list():
                cleared += signal.pending_count()
                signal.clear_pending()
            self.runtime._took_pending(cleared)
            self.backlog.clear()
            await self._answer_ok(request_id)
        elif kind == "settings.get":
            schema, values = await self.runtime.settings_payload(self)
            await self._answer_ok(request_id, schema=schema, values=values)
        elif kind == "settings.apply":
            values = message.get("values")
            if not isinstance(values, dict):
                raise RequestError("bad_request", "values is an object")
            schema, current = await self.runtime.apply_settings(values, self, button=None)
            await self._answer_ok(request_id, schema=schema, values=current)
        elif kind == "settings.action":
            button = message.get("button")
            values = message.get("values")
            if not isinstance(button, str) or not button:
                raise RequestError("bad_request", "button is a key")
            if not isinstance(values, dict):
                raise RequestError("bad_request", "values is an object")
            schema, current = await self.runtime.apply_settings(values, self, button=button)
            await self._answer_ok(request_id, schema=schema, values=current)
        elif kind == "file.open":
            await self._file_open(message)
        elif kind == "file.samples":
            await self._file_samples(message)
        elif kind == "sink.open":
            await self._sink_open(message)
        elif kind == "sink.close":
            await self._sink_close(message)
        elif kind == "panel.open":
            await self._panel_open(message)
        elif kind == "panel.set":
            await self._panel_set(message)
        elif kind == "panel.action":
            await self._panel_action(message)
        elif kind == "notify.action":
            await self._notify_action(message)
        else:  # pragma: no cover - guarded by _KNOWN_REQUESTS
            raise RequestError("unknown_type", "This request is not known")

    # ------------------------------------------------------------- files
    async def _file_open(self, message: dict[str, Any]) -> None:
        request_id = message["id"]
        handle = message.get("file")
        name = message.get("name")
        size = message.get("size")
        if not _is_int(handle, 1, 0xFFFFFFFF) or not isinstance(name, str):
            raise RequestError("bad_request", "file and name are wrong")
        if not _is_int(size, 0, 2**63 - 1):
            raise RequestError("bad_request", "size is wrong")
        if len(self.files.files) >= MAX_FILES:
            raise RequestError("too_large", "At most 8 files are open")
        if self.files.get(handle) is not None:
            raise RequestError("bad_request", "This file handle is in use")
        remote = RemoteFile(self, handle, name, size)
        try:
            recording = await self.runtime.open_file(remote)
            definitions, ids = describe(recording)
        except FileError as exc:
            raise RequestError(exc.code, exc.message) from exc
        if recording is None:
            raise RequestError("bad_request", "The file is not readable")
        self.files.add(OpenedFile(remote, recording, definitions, ids))
        try:
            await self._answer_ok(
                request_id,
                startedAt=recording.started_at,
                duration=recording.duration,
                signals=definitions,
            )
        except BaseException:
            self.files.close(handle)
            raise

    async def _file_samples(self, message: dict[str, Any]) -> None:
        request_id = message["id"]
        handle = message.get("file")
        signal_id = message.get("signal")
        start = message.get("from")
        end = message.get("to")
        if not _is_int(handle, 1, 0xFFFFFFFF) or not _is_int(signal_id, 1, 0xFFFFFFFF):
            raise RequestError("bad_request", "file and signal are ids")
        if not _is_number(start) or not _is_number(end):
            raise RequestError("bad_request", "from and to are numbers")
        start, end = float(start), float(end)
        if start > end:
            raise RequestError("bad_request", "from is not after to")
        maximum = check_max(message.get("max"))
        opened = self.files.get(handle)
        if opened is None:
            raise RequestError("not_found", "No such file")
        try:
            rows = await collect_samples(opened, signal_id, start, end, maximum)
        except FileError as exc:
            raise RequestError(exc.code, exc.message) from exc
        times = [row[0] for row in rows]
        values = [row[1] for row in rows]
        await self._answer_binary(request_id, protocol.encode_file_samples(request_id, times, values))

    async def request_file_read(self, remote: RemoteFile, offset: int, length: int) -> bytes:
        async with self.read_limit:
            reply = await self._request_app(
                "file.read",
                {"file": remote.handle, "offset": offset, "length": length},
                REQUEST_TIMEOUT,
            )
        if not isinstance(reply, protocol.IncomingFrame):
            raise RequestError("internal", "The app did not send file bytes")
        if reply.kind != KIND_FILE_BYTES:
            raise RequestError("internal", "The app sent the wrong frame")
        if len(reply.payload) != length:
            raise RequestError("internal", "The app sent fewer bytes")
        return reply.payload

    # ------------------------------------------------------------- sinks
    async def _sink_open(self, message: dict[str, Any]) -> None:
        request_id = message["id"]
        if len(self.sinks.sinks) >= self.sinks.limit:
            raise RequestError("too_large", f"At most {self.sinks.limit} sinks are open")
        try:
            sink_id, mode, epoch, window, signals = parse_open_request(message)
        except SinkError as exc:
            raise RequestError(exc.code, exc.message) from exc
        if mode == "events" and "events" not in self.features:
            raise RequestError("not_supported", "This extension does not offer events")
        if self.sinks.get(sink_id) is not None:
            raise RequestError("bad_request", "This sink is already open")
        sink = Sink(sink_id, epoch, window, signals, mode)
        sink._session = self
        if "zone" in message:
            sink.view, sink.zone = self._zone_for(message["zone"], mode, signals)
            sink.view.sinks[sink.zone] = sink
        self.sinks.add(sink)
        self.last_sink_time = {key: value for key, value in self.last_sink_time.items() if key[0] != sink_id}
        self.sink_last_seq.pop(sink_id, None)
        try:
            await self.runtime.open_sink(sink)
        except RequestError:
            self._forget_sink(sink)
            raise
        except SinkError as exc:
            self._forget_sink(sink)
            raise RequestError(exc.code, exc.message) from exc
        except Exception as exc:
            self._forget_sink(sink)
            raise RequestError("internal", "The sink could not be opened") from exc
        try:
            await self._answer_ok(request_id)
        except BaseException:
            self._forget_sink(sink)
            raise

    def _forget_sink(self, sink: Sink) -> None:
        self.sinks.remove(sink.id)
        if sink.view is not None and sink.view.sinks.get(sink.zone) is sink:
            del sink.view.sinks[sink.zone]

    def _zone_for(self, zone: Any, mode: str, signals) -> tuple[View, str]:
        if not self.panels:
            raise RequestError("bad_request", "zone needs panels")
        if not isinstance(zone, dict) or not _is_int(zone.get("view"), 1, 0xFFFFFFFF):
            raise RequestError("bad_request", "zone has a view and a key")
        view = self.views.get(zone["view"])
        if view is None:
            raise RequestError("not_found", "No such view")
        key = zone.get("key")
        item = view.panel.zones.get(key) if isinstance(key, str) else None
        if item is None:
            raise RequestError("not_found", "No such zone")
        if mode != "live":
            raise RequestError("bad_request", "A zone sink is live")
        if len(signals) > item["count"] or any(signal.kind not in item["kinds"] for signal in signals):
            raise RequestError("bad_request", "The signals do not fit the zone")
        if view.panel.zone_handler is None:
            raise RequestError("not_supported", "This panel takes no signals")
        return view, item["key"]

    async def _sink_close(self, message: dict[str, Any]) -> None:
        request_id = message["id"]
        sink_id = message.get("sink")
        if not _is_int(sink_id, 1, 0xFFFFFFFF):
            raise RequestError("bad_request", "sink is an id")
        sink = self.sinks.get(sink_id)
        if sink is None:
            raise RequestError("not_found", "No such sink")
        await self._finish_sink(sink)
        await self._answer_ok(request_id)

    async def _finish_sink(self, sink: Sink) -> None:
        self._forget_sink(sink)
        if sink.on_close is not None:
            try:
                result = sink.on_close()
                if hasattr(result, "__await__"):
                    await result
            except Exception:
                logger.exception("a sink close handler failed")

    async def send_sink_failed(self, sink_id: int, message: str) -> None:
        sink = self.sinks.get(sink_id)
        if sink is not None:
            self._forget_sink(sink)
        await self._send_json({"type": "sink.failed", "sink": sink_id, "message": _clip(message, MESSAGE_MAX)})

    # ------------------------------------------------------------ panels
    async def _panel_open(self, message: dict[str, Any]) -> None:
        request_id = message["id"]
        key = message.get("panel")
        view_id = message.get("view")
        if not isinstance(key, str) or not _is_int(view_id, 1, 0xFFFFFFFF):
            raise RequestError("bad_request", "panel and view are wrong")
        panel = {panel.key: panel for panel in self.runtime.panels}.get(key)
        if panel is None:
            raise RequestError("not_found", "No such panel")
        if view_id in self.used_views:
            raise RequestError("bad_request", "This view is in use")
        self.used_views.add(view_id)
        view = View(panel, view_id, self)
        missing = panel.components() - self.components
        if missing:
            # Section 14.1: say so instead of opening half working.
            self.views[view_id] = view
            view.closed = True
            text = _clip("Needs a newer app: " + ", ".join(sorted(missing)), 64)
            await self._answer_ok(
                request_id, rev=panel.rev, layout=[{"type": "page", "items": []}], values={}, message=text
            )
            return
        layout = panel.layout()
        self.views[view_id] = view
        view._opening = True
        try:
            if panel.open_handler is not None:
                result = await self.runtime._invoke(panel.open_handler, (view,))
                if isinstance(result, dict):
                    for value_key, value in result.items():
                        check_value(value_key, value)
                    view.values.update(result)
            fields: dict[str, Any] = {"rev": panel.rev, "layout": layout, "values": dict(view.values)}
            if view.actions:
                fields["actions"] = dict(view.actions)
            if view.message is not None:
                fields["message"] = view.message
            await self._answer_ok(request_id, **fields)
        except BaseException:
            self.views.pop(view_id, None)
            view.closed = True
            raise
        finally:
            view._opening = False

    def _open_view(self, message: dict[str, Any]) -> View:
        if not _is_int(message.get("view"), 1, 0xFFFFFFFF):
            raise RequestError("bad_request", "view is 1 to 2^32-1")
        view = self.views.get(message["view"])
        if view is None or view.closed:
            raise RequestError("not_found", "No such view")
        return view

    async def _panel_set(self, message: dict[str, Any]) -> None:
        view = self._open_view(message)
        field = message.get("field")
        item = view.panel.inputs.get(field) if isinstance(field, str) else None
        if item is None:
            raise RequestError("not_found", "No such field")
        value = message.get("value")
        try:
            check_input(item, value)
        except ValueError as exc:
            raise RequestError("bad_request", str(exc)) from exc
        result = value
        if view.panel.set_handler is not None:
            result = await self.runtime._invoke(view.panel.set_handler, (view, item["key"], value))
            if result is None:
                result = value
        view.values[item["key"]] = result
        await self._answer_ok(message["id"], value=result)

    async def _panel_action(self, message: dict[str, Any]) -> None:
        view = self._open_view(message)
        action = message.get("action")
        if not isinstance(action, str) or action not in view.panel.buttons:
            raise RequestError("not_found", "No such button")
        state = view.actions.get(action)
        if state is not None and not state["enabled"]:
            raise Refused(state.get("reason") or "Not available now")
        if view.panel.action_handler is not None:
            await self.runtime._invoke(view.panel.action_handler, (view, action))
        await self._answer_ok(message["id"])

    async def _notify_action(self, message: dict[str, Any]) -> None:
        key, action = message.get("key"), message.get("action")
        shown = self.notices.get(key) if isinstance(key, str) else None
        if (
            shown is None
            or not isinstance(action, str)
            or action not in [entry["key"] for entry in shown.get("actions", [])]
        ):
            raise RequestError("not_found", "No such warning action")
        handler = self.runtime._notify_action_handler
        if handler is not None:
            await self.runtime._invoke(handler, (key, action))
        await self._answer_ok(message["id"])

    async def _close_view(self, view: View) -> None:
        if view.closed:
            return
        view.closed = True
        if view.panel.close_handler is not None:
            try:
                await self.runtime._invoke(view.panel.close_handler, (view,))
            except Exception:
                logger.exception("a panel close handler failed")

    async def _send_panels(self) -> None:
        await self._send_json({"type": "panels", "panels": [panel.summary() for panel in self.runtime.panels]})

    async def send_panels(self) -> None:
        if self.panels and self.welcome_sent and self.status_ready and not self.closed:
            await self._send_panels()

    async def send_notify(self, message: dict[str, Any]) -> None:
        if not self.panels or not self.welcome_sent or self.closed:
            return
        if message.get("clear"):
            self.notices.pop(message["key"], None)
        else:
            self.notices[message["key"]] = message
        await self._send_json(message)

    def send_soon(self, message: dict[str, Any]) -> None:
        """Send *message* from any thread, after what is already queued."""
        if self.closed:
            return

        async def send() -> None:
            try:
                await self._send_json(message)
            except (ConnectionClosed, OSError):
                pass

        try:
            asyncio.get_running_loop().create_task(send())
            return
        except RuntimeError:
            pass
        loop = self.runtime._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(lambda: asyncio.ensure_future(send()))
            except RuntimeError:
                pass

    async def _on_binary(self, raw: bytes) -> None:
        try:
            frame = protocol.decode(raw)
        except protocol.FrameError:
            await self._protocol_error()
            return
        if frame.kind == KIND_SINK:
            await self._on_sink_frame(frame)
            return
        if frame.kind in (KIND_FILE_BYTES, KIND_FILE_SAMPLES):
            future = self.pending_requests.get(frame.seq)
            if future is not None and not future.done():
                future.set_result(frame)
            return
        await self._protocol_error()

    async def _on_sink_event(self, message: dict[str, Any]) -> None:
        if "events" not in self.features:
            await self._protocol_error()
            return
        sink_id = message.get("sink")
        if not _is_int(sink_id, 1, 0xFFFFFFFF):
            await self._protocol_error()
            return
        sink = self.sinks.get(sink_id)
        if sink is None or sink.mode != "events":
            await self._protocol_error()
            return
        name = message.get("name")
        if not isinstance(name, str) or len(name) > 40:
            await self._protocol_error()
            return
        when = message.get("time")
        if not _is_number(when):
            await self._protocol_error()
            return
        raw_values = message.get("values")
        if not isinstance(raw_values, dict):
            await self._protocol_error()
            return
        values_by_id: dict[int, float] = {}
        values: dict[str, float] = {}
        for raw_id, raw_value in raw_values.items():
            if not isinstance(raw_id, str):
                await self._protocol_error()
                return
            try:
                signal_id = int(raw_id)
            except (TypeError, ValueError):
                await self._protocol_error()
                return
            signal = sink.signal_by_id(signal_id)
            if signal is None or not _is_number(raw_value):
                await self._protocol_error()
                return
            values_by_id[signal_id] = float(raw_value)
            values[signal.key] = float(raw_value)
        event = Event(sink=sink_id, name=name, time=float(when), values=values, values_by_id=values_by_id)
        handler = sink.on_event or self.runtime._event_handler
        if handler is not None:
            try:
                await self.runtime._invoke(handler, (event,))
            except Exception:
                logger.exception("an event handler failed")
                try:
                    await sink.fail("The event handler failed")
                except Exception:
                    pass

    async def _on_sink_frame(self, frame: protocol.IncomingFrame) -> None:
        if "sinks" not in self.features:
            await self._protocol_error()
            return
        sink = self.sinks.get(frame.sink)
        if sink is None or sink.mode != "live":
            await self._protocol_error()
            return
        batch: list[tuple[str, list[float], list[float]]] = []
        for signal_id, times, values in frame.blocks:
            signal = sink.signal_by_id(signal_id)
            if signal is None:
                await self._protocol_error()
                return
            key = (sink.id, signal_id)
            last = self.last_sink_time.get(key)
            if last is not None and times[0] < last:
                await self._protocol_error()
                return
            self.last_sink_time[key] = times[-1]
            batch.append((signal.key, times, values))
        sink.dropped = frame.dropped
        if sink.on_batch is not None:
            try:
                result = sink.on_batch(batch)
                if hasattr(result, "__await__"):
                    await result
            except Exception:
                logger.exception("a sink handler failed")
                try:
                    await sink.fail("The sink handler failed")
                except Exception:
                    pass
        last_seq = self.sink_last_seq.get(sink.id)
        if last_seq is not None and frame.seq <= last_seq:
            return
        self.sink_last_seq[sink.id] = frame.seq
        await self._send_json({"type": "ack", "stream": sink.id, "seq": frame.seq})

    # ------------------------------------------------------------ signals
    async def _sync_signals(self, force: bool = False) -> None:
        version = self.runtime._signal_version
        if not force and version == self.signal_version:
            return
        current = {signal.key: signal for signal in self.runtime.signal_list()}
        removed: list[int] = []
        for key, (signal, signal_id) in list(self.known.items()):
            if key not in current or current[key] is not signal:
                removed.append(signal_id)
                del self.known[key]
                self.key_by_id.pop(signal_id, None)
                self.id_by_key.pop(key, None)
                self.subscribed_keys.discard(key)
                self.backlog.pop(key, None)
        added = []
        for key, signal in current.items():
            if key in self.known:
                continue
            signal_id = self.next_signal_id
            self.next_signal_id += 1
            if signal_id > 0xFFFFFFFF:
                raise ProtocolViolation("out of signal ids")
            self.known[key] = (signal, signal_id)
            self.id_by_key[key] = signal_id
            self.key_by_id[signal_id] = key
            added.append(definition_message(signal.definition, signal_id))
        self.signal_version = version
        if added or removed or force:
            await self._send_json({"type": "signals", "add": added, "remove": removed})

    async def _send_status(self) -> None:
        status = dict(self.runtime.status)
        message = {"type": "status", "state": status.get("state", "idle")}
        if status.get("message"):
            message["message"] = _clip(str(status["message"]), MESSAGE_MAX)
        await self._send_json(message)

    async def send_status(self) -> None:
        if self.welcome_sent and self.status_ready and not self.closed:
            await self._send_status()

    async def _sender_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while not self.closed:
            started = loop.time()
            try:
                await self._pump()
            except asyncio.CancelledError:
                raise
            except ConnectionClosed:
                self.closed = True
                return
            except Exception:
                logger.exception("the sample sender failed")
                return
            # The default is one frame every 20 ms.  The wait follows the
            # pump, so a pump that takes time does not add to the interval;
            # 10 ms is the contract's fastest frame rate.
            elapsed = loop.time() - started
            await asyncio.sleep(max(0.01, 0.02 - elapsed))

    async def _pump(self) -> None:
        await self._sync_signals()
        self._collect()
        if not self.backlog:
            return
        self._prune_one_second()
        if not self.backlog:
            return
        available = self.window - self.unacked
        if available <= 0:
            return
        if self._worst_size() > available:
            self._prune_until(available)
        if not self.backlog:
            return
        seq = self.seq + 1
        blocks, counts = self._build_blocks(BINARY_FRAME_MAX - 16, seq, self.dropped)
        if not blocks:
            return
        size = protocol.encode_live_into(self.frame_buffer, seq, self.dropped, blocks, self.epoch)
        await self._send_bytes(bytes(self.frame_buffer[:size]))
        self.seq = seq
        self.unacked += size
        self.sent_frames.append((seq, size))
        self.dropped = 0
        for key, count in counts.items():
            queue = self.backlog.get(key)
            if queue is None:
                continue
            queue.drop(count)
            if not len(queue):
                self.backlog.pop(key, None)

    def _collect(self) -> None:
        taken = 0
        for key in list(self.subscribed_keys):
            entry = self.known.get(key)
            if entry is None:
                continue
            times, values = entry[0]._take_pending()
            count = len(times)
            if not count:
                continue
            taken += count
            queue = self.backlog.get(key)
            if queue is None:
                queue = SampleBuffer()
                self.backlog[key] = queue
            queue.extend(times, values)
        if taken:
            self.runtime._took_pending(taken)
        self.dropped += self.runtime._take_overflow_dropped()

    def _worst_size(self) -> int:
        size = 16
        for queue in self.backlog.values():
            size += 16 + 24 * len(queue)
        return size

    def _drop_oldest(self, heap: list[tuple[float, str]]) -> int:
        while heap:
            _, key = heapq.heappop(heap)
            queue = self.backlog.get(key)
            if queue is None:
                continue
            if len(queue):
                queue.drop(1)
                self.dropped += 1
                if len(queue):
                    heapq.heappush(heap, (queue.first_time(), key))
                else:
                    self.backlog.pop(key, None)
                return 1
        return 0

    def _prune_one_second(self) -> None:
        if not self.backlog:
            return
        newest = max(queue.last_time() for queue in self.backlog.values() if len(queue))
        oldest = min(queue.first_time() for queue in self.backlog.values() if len(queue))
        if newest - oldest <= 1.0:
            return
        heap = [(queue.first_time(), key) for key, queue in self.backlog.items() if len(queue)]
        heapq.heapify(heap)
        while heap:
            oldest = heap[0][0]
            if newest - oldest <= 1.0:
                break
            if not self._drop_oldest(heap):
                break

    def _prune_until(self, limit: int) -> None:
        # The estimate is 16 bytes per signal plus 24 bytes per sample.  Drop
        # the oldest samples in one pass instead of recomputing the size after
        # every sample.
        overhead = 16 + 16 * len(self.backlog)
        total = sum(len(queue) for queue in self.backlog.values())
        excess = overhead + 24 * total - limit
        if excess <= 0:
            return
        to_drop = (excess + 23) // 24
        heap = [(queue.first_time(), key) for key, queue in self.backlog.items() if len(queue)]
        heapq.heapify(heap)
        for _ in range(to_drop):
            if not self._drop_oldest(heap):
                break

    def _build_blocks(self, limit_bytes: int, seq: int, dropped: int):
        keys = sorted(self.backlog, key=lambda key: self.id_by_key.get(key, 0xFFFFFFFF))
        if not keys:
            return [], {}
        budget = limit_bytes - 16 - 16 * len(keys)
        per_signal = None
        if budget > 0:
            per_signal = max(1, budget // (24 * len(keys)))
        blocks = []
        counts: dict[str, int] = {}
        for key in keys:
            signal_id = self.id_by_key.get(key)
            if signal_id is None:
                continue
            queue = self.backlog[key]
            count = len(queue) if per_signal is None else min(len(queue), per_signal)
            if count < 1:
                continue
            blocks.append((signal_id, queue.times, queue.start, count, queue.values))
            counts[key] = count
        return blocks, counts

    def _on_ack(self, message: dict[str, Any]) -> None:
        if message.get("stream") != 0:
            return
        seq = message.get("seq")
        if not _is_int(seq, 0, 0xFFFFFFFF):
            return
        while self.sent_frames and self.sent_frames[0][0] <= seq:
            _, size = self.sent_frames.popleft()
            self.unacked -= size
        self.unacked = max(self.unacked, 0)

    # ------------------------------------------------------- app requests
    async def _request_app(self, kind: str, fields: dict[str, Any], timeout: float):
        if self.closed:
            raise RequestError("internal", "The connection is closed")
        request_id = self.next_request_id
        self.next_request_id += 1
        if self.next_request_id > 0x7FFFFFFF:
            self.next_request_id = 1
        future = asyncio.get_running_loop().create_future()
        self.pending_requests[request_id] = future
        try:
            await self._send_json(dict(fields, type=kind, id=request_id))
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending_requests.pop(request_id, None)

    def _resolve_answer(self, message: dict[str, Any]) -> None:
        request_id = message.get("re")
        if not isinstance(request_id, int):
            return
        future = self.pending_requests.get(request_id)
        if future is None or future.done():
            return
        if message.get("type") == "error":
            future.set_exception(
                RequestError(
                    str(message.get("code", "internal")),
                    str(message.get("message", "The app failed")),
                    message.get("fields") if isinstance(message.get("fields"), dict) else None,
                )
            )
        else:
            future.set_result(message)

    # ------------------------------------------------------------ answers
    async def _answer_ok(self, request_id: int, **fields) -> None:
        message = {"type": "ok", "re": request_id}
        message.update(fields)
        await self._send_json(message)
        self.answered.add(request_id)

    async def _answer_error(
        self,
        request_id: int,
        code: str,
        message: str,
        fields: dict[str, str] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "type": "error",
            "re": request_id,
            "code": code,
            "message": _clip(message, MESSAGE_MAX),
        }
        if fields:
            payload["fields"] = {str(key): _clip(str(value), 60) for key, value in fields.items()}
        await self._send_json(payload)
        self.answered.add(request_id)

    async def _answer_error_safe(self, request_id: int, code: str, message: str, fields=None) -> None:
        try:
            await self._answer_error(request_id, code, message, fields)
        except (ConnectionClosed, OSError):
            pass

    async def _answer_binary(self, request_id: int, frame: bytes) -> None:
        await self._send_bytes(frame)
        self.answered.add(request_id)

    # -------------------------------------------------------------- output
    async def _send_json(self, message: dict[str, Any]) -> None:
        text = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        await self._send_text(text)

    async def _send_text(self, text: str) -> None:
        if len(text.encode("utf-8")) > TEXT_FRAME_MAX:
            raise ValueError("a text frame is over 8 MiB")
        async with self.send_lock:
            await self.ws.send(text)

    async def _send_bytes(self, data: bytes) -> None:
        if len(data) > BINARY_FRAME_MAX + 16:
            raise ValueError("a binary frame is over its limit")
        async with self.send_lock:
            await self.ws.send(data)

    async def _protocol_error(self) -> None:
        await self._close(CLOSE_BROKEN)

    async def _close(self, code: int, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await self.ws.close(code=code, reason=reason)
        except (ConnectionClosed, OSError, asyncio.CancelledError):
            pass

    async def close_gracefully(self) -> None:
        if self.closed:
            return
        try:
            await self._send_json({"type": "bye"})
        except (ConnectionClosed, OSError):
            pass
        await self._close(CLOSE_NORMAL)

    def _run_close(self, sink: Sink) -> None:
        if sink.on_close is None:
            return
        try:
            result = sink.on_close()
            if hasattr(result, "__await__"):
                asyncio.create_task(result)
        except Exception:
            logger.exception("a sink close handler failed")


def _load_message(raw: str) -> dict[str, Any] | None:
    try:
        message = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        return None
    return message


def _valid_hello_shape(hello: dict[str, Any]) -> bool:
    if not _is_int(hello.get("id"), 1, 0x7FFFFFFF):
        return False
    versions = hello.get("versions")
    if not isinstance(versions, list) or not versions or not all(_is_int(v, 1, 1000) for v in versions):
        return False
    if not is_nonce(hello.get("nonce")) or not isinstance(hello.get("proof"), str):
        return False
    app = hello.get("app")
    if not isinstance(app, dict) or app.get("name") not in ("desk", "bridge-web"):
        return False
    if not isinstance(app.get("version"), str):
        return False
    if not _is_int(hello.get("window"), WINDOW_MIN, 2**63 - 1):
        return False
    return True


def _is_int(value: Any, minimum: int, maximum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _clip(text: str, maximum: int) -> str:
    return text if len(text) <= maximum else text[: maximum - 1] + "\u2026"
