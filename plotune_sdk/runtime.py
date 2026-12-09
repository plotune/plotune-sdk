"""The public API of plotune-sdk 1.0.

An extension creates a :class:`PlotuneRuntime`, declares signals and handlers,
and calls :meth:`PlotuneRuntime.start`.  Desk starts it with a token in the
environment (method A); a user starts it and pastes the address it prints
(method B).
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from plotune_sdk.cli import Options, parse_args
from plotune_sdk.contract import (
    CONTRACT_VERSION,
    FIELD_ERROR_MAX,
    MESSAGE_MAX,
    STATUS_STATES,
    WEBSOCKET_PATH,
)
from plotune_sdk.crypto import is_token
from plotune_sdk.errors import InvalidSettings, RequestError
from plotune_sdk.files import FileError, FileRecording, FormFile, RemoteFile
from plotune_sdk.forms import FormLayout, validate_schema
from plotune_sdk.log import get_logger
from plotune_sdk.server import ExtensionServer
from plotune_sdk.signals import Signal, SignalRegistry, validate_definition
from plotune_sdk.sinks import Sink, SinkError
from plotune_sdk.tokenstore import default_data_dir, load_or_create_token, token_file

logger = get_logger("plotune_runtime")

_ID_RE = re.compile(r"^[a-z0-9-]{3,64}$")
_MISSING = object()


def _clip(text: str, maximum: int) -> str:
    return text if len(text) <= maximum else text[: maximum - 1] + "\u2026"


class PlotuneRuntime:
    """The extension's runtime: signals, settings, files, sinks and the server."""

    def __init__(
        self,
        ext_name: str = "default-extension",
        core_url: str | None = None,
        host: str = "127.0.0.1",
        port: int | None = None,
        config: dict | None = None,
        tray_icon: bool = True,
        data_dir: os.PathLike | str | None = None,
        extension: dict | None = None,
        persist_settings: bool = False,
    ):
        # ``core_url`` and ``tray_icon`` are accepted so source written for
        # SDK 0.1.21 still runs; contract version 2 has no core and no tray.
        self.ext_name = ext_name
        self.core_url = core_url
        self.host = host
        self.port = port
        self.config = dict(config or {})
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.persist_settings = persist_settings
        self._explicit_extension = dict(extension or {})
        self._manifest: dict | None = None
        self._manifest_path: Path | None = None

        self.epoch = time.time()
        self._lock = threading.RLock()
        self._signals = SignalRegistry()
        self._signal_version = 0
        self._status: dict[str, str] = {"state": "idle"}
        self._pending_lock = threading.Lock()
        self._pending_total = 0
        self._pending_limit = 1_000_000
        self._overflow_dropped = 0

        self._settings_schema_handler: Callable[..., Any] | None = None
        self._settings_apply_handler: Callable[..., Any] | None = None
        self._settings_action_handler: Callable[..., Any] | None = None
        self._file_handler: Callable[..., Any] | None = None
        self._sink_handler: Callable[..., Any] | None = None
        self._event_handler: Callable[..., Any] | None = None
        self._connect_handler: Callable[..., Any] | None = None

        self._settings_values: dict[str, Any] = {}
        self._settings_passwords: dict[str, str | None] = {}
        self._defaults: dict[str, Any] = {}
        self._field_definitions: dict[str, dict[str, Any]] = {}
        self._button_keys = set()

        self._active_session = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._server: ExtensionServer | None = None
        self._stdin_task: asyncio.Task | None = None
        self._token: str | None = None
        self._method_a = False

    # ------------------------------------------------------------ handlers
    def on_settings(self, func: Callable[..., Any] | None = None):
        """Register the function that returns the settings form.

        The function may return a :class:`FormLayout` or a schema dict.  It is
        called with one argument (``None``) when it accepts one, so handlers
        written for SDK 0.1.21 keep working.
        """

        def decorator(handler):
            self._settings_schema_handler = handler
            return handler

        return decorator(func) if func is not None else decorator

    def on_settings_apply(self, func: Callable[..., Any] | None = None):
        """Register the function that receives submitted settings values.

        Raise :class:`plotune_sdk.errors.InvalidSettings` to report field
        errors; nothing is applied then.
        """

        def decorator(handler):
            self._settings_apply_handler = handler
            return handler

        return decorator(func) if func is not None else decorator

    def on_settings_action(self, func: Callable[..., Any] | None = None):
        """Register the function for a settings button.

        It receives ``values, button`` when it accepts two arguments.  It may
        return a dict of new values.
        """

        def decorator(handler):
            self._settings_action_handler = handler
            return handler

        return decorator(func) if func is not None else decorator

    def on_file(self, func: Callable[..., Any] | None = None):
        """Register the function that opens a file the app sent.

        It receives a :class:`~plotune_sdk.files.RemoteFile` and returns a
        :class:`~plotune_sdk.files.FileRecording`.
        """

        def decorator(handler):
            self._file_handler = handler
            return handler

        return decorator(func) if func is not None else decorator

    def on_sink(self, func: Callable[..., Any] | None = None):
        """Register the function that opens a sink.

        It receives a :class:`~plotune_sdk.sinks.Sink`; set ``sink.on_batch``,
        ``sink.on_event`` and ``sink.on_close`` inside it.
        """

        def decorator(handler):
            self._sink_handler = handler
            return handler

        return decorator(func) if func is not None else decorator

    def on_event(self, func: Callable[..., Any] | None = None):
        """Register the function that receives conditional events.

        It receives a :class:`~plotune_sdk.sinks.Event` for every ``sink.event``
        on an events sink.  A per-sink ``sink.on_event`` takes precedence.
        """

        def decorator(handler):
            self._event_handler = handler
            return handler

        return decorator(func) if func is not None else decorator

    def on_connect(self, func: Callable[..., Any] | None = None):
        """Register a function called after a successful handshake."""

        def decorator(handler):
            self._connect_handler = handler
            return handler

        return decorator(func) if func is not None else decorator

    # ------------------------------------------------------------- signals
    def signal(
        self,
        key: str,
        name: str | None = None,
        group: Any = None,
        unit: str = "",
        kind: str = "number",
        values: dict[Any, str] | None = None,
    ) -> Signal:
        """Declare a live signal and return it.  Push values with ``push``."""
        definition = validate_definition(key, name, group, unit, kind, values)
        with self._lock:
            signal = self._signals.add(definition)
            signal._runtime = self
            self._signal_version += 1
            return signal

    add_signal = signal

    def update_signal(self, key: str, **changes) -> Signal:
        """Change a signal; the app sees a remove and an add with the same key."""
        with self._lock:
            old = self._signals.get(key)
            if old is None:
                raise KeyError(key)
            definition = dict(old.definition)
            definition.update(changes)
            pending = old.pending_count()
            self._signals.remove(key)
            signal = self._signals.add(validate_definition(**definition))
            signal._runtime = self
            self._signal_version += 1
        self._took_pending(pending)
        return signal

    def remove_signal(self, key: str) -> None:
        with self._lock:
            signal = self._signals.get(key)
            if signal is None:
                return
            pending = signal.pending_count()
            self._signals.remove(key)
            self._signal_version += 1
        self._took_pending(pending)

    def signal_list(self) -> list[Signal]:
        with self._lock:
            return list(self._signals.signals.values())

    def signal_get(self, key: str) -> Signal | None:
        with self._lock:
            return self._signals.get(key)

    def _push(self, signal: Signal, timestamp: float, value: float) -> None:
        session = self._active_session
        if session is None or signal.key not in session.subscribed_keys:
            return
        if signal._append(timestamp, value):
            self._account_pending(signal, 1)

    def _push_many(self, signal: Signal, times, values) -> None:
        session = self._active_session
        if session is None or signal.key not in session.subscribed_keys:
            return
        count = signal._append_many(times, values)
        if count:
            self._account_pending(signal, count)

    def _account_pending(self, signal: Signal, count: int) -> None:
        with self._pending_lock:
            self._pending_total += count
            overflow = self._pending_total - self._pending_limit
        if overflow <= 0:
            return
        dropped = 0
        while overflow > 0:
            removed = signal._drop_oldest()
            if not removed:
                break
            dropped += removed
            overflow -= removed
        if dropped:
            with self._pending_lock:
                self._pending_total = max(0, self._pending_total - dropped)
                self._overflow_dropped += dropped

    def _took_pending(self, count: int) -> None:
        if count <= 0:
            return
        with self._pending_lock:
            self._pending_total = max(0, self._pending_total - count)

    def _take_overflow_dropped(self) -> int:
        with self._pending_lock:
            dropped = self._overflow_dropped
            self._overflow_dropped = 0
            return dropped

    # -------------------------------------------------------------- status
    @property
    def status(self) -> dict[str, str]:
        return dict(self._status)

    @property
    def settings_values(self) -> dict[str, Any]:
        """The current values, for an extension that keeps its own state."""
        return dict(self._settings_values)

    def set_status(self, state: str, message: str | None = None) -> None:
        """Set the extension's own state: idle, connecting, running or error."""
        if state not in STATUS_STATES:
            raise ValueError(f"state is one of {STATUS_STATES}")
        self._status = {"state": state}
        if message:
            self._status["message"] = _clip(str(message), MESSAGE_MAX)
        self._send_status_soon()

    def _send_status_soon(self) -> None:
        session = self._active_session
        loop = self._loop
        if session is None or loop is None:
            return
        try:
            loop.call_soon_threadsafe(lambda: asyncio.create_task(session.send_status()))
        except RuntimeError:
            pass

    # -------------------------------------------------------------- server
    @property
    def extension_info(self) -> dict[str, str]:
        manifest = self._manifest or {}
        config = self.config or {}
        explicit = self._explicit_extension
        extension_id = explicit.get("id") or manifest.get("id") or config.get("id") or self.ext_name
        name = explicit.get("name") or manifest.get("name") or config.get("name") or extension_id
        version = explicit.get("version") or manifest.get("version") or config.get("version") or "1.0.0"
        if not isinstance(extension_id, str) or not _ID_RE.match(extension_id):
            raise ValueError("the extension id is 3 to 64 characters of a-z, 0-9 and -; " f"got {extension_id!r}")
        return {"id": extension_id, "name": str(name), "version": str(version)}

    @property
    def extension_id(self) -> str:
        return self.extension_info["id"]

    @property
    def features(self) -> list[str]:
        features = ["signals"]
        if self._settings_schema_handler is not None:
            features.append("settings")
        if self._file_handler is not None:
            features.append("files")
        if self._sink_handler is not None or self._event_handler is not None:
            features.append("sinks")
        if self._event_handler is not None:
            features.append("events")
        return features

    def claim_session(self, session) -> bool:
        if self._active_session is not None and not self._active_session.closed:
            return False
        self._active_session = session
        return True

    async def connected(self, session) -> None:
        if self._connect_handler is not None:
            await self._invoke(self._connect_handler, (session,))

    # ------------------------------------------------------------ settings
    async def settings_payload(self, session) -> tuple[dict[str, Any], dict[str, Any]]:
        schema, fields = await self._schema(session)
        values = self._display_values(fields)
        self._remember(fields, values)
        return schema, values

    async def apply_settings(self, incoming: dict[str, Any], session, button: str | None):
        schema, fields = await self._schema(session)
        if button is not None:
            if button not in self._button_keys or self._settings_action_handler is None:
                raise RequestError("not_found", "No such button")
            # A button sees the values but they are not applied yet; only the
            # values it returns become current.  A field that is still empty is
            # not an error for the button.
            proposed, passwords, files, _errors = self._translate(incoming, fields)
            result = await self._invoke(self._settings_action_handler, (proposed, button))
            if isinstance(result, dict):
                proposed = self._normalize_values(result, fields)
                self._commit(fields, proposed, passwords, files)
            self._close_files(files)
        else:
            proposed, passwords, files, errors = self._translate(incoming, fields)
            if errors:
                self._close_files(files)
                raise InvalidSettings(errors)
            if self._settings_apply_handler is not None:
                await self._invoke(self._settings_apply_handler, (proposed,))
            self._commit(fields, proposed, passwords, files)
            self._close_files(files)
        if self.persist_settings:
            try:
                self.save_settings()
            except OSError:
                pass
        schema, values = await self.settings_payload(session)
        return schema, values

    async def _schema(self, session):
        handler = self._settings_schema_handler
        if handler is None:
            raise RequestError("not_supported", "This extension has no settings")
        result = await self._invoke(handler, (None,))
        if isinstance(result, FormLayout):
            schema = result.to_schema()
            fields = schema["fields"]
            self._defaults = result.initial_values()
            self._button_keys = set(result.button_keys())
        elif isinstance(result, dict):
            validate_schema(result)
            schema = result
            fields = result["fields"]
            self._defaults = {key: _default_for(definition) for key, definition in fields.items()}
            self._button_keys = {key for key, definition in fields.items() if definition["type"] == "button"}
        else:
            raise RequestError("internal", "The settings form is missing")
        self._field_definitions = fields
        return schema, fields

    def _display_values(self, fields: dict[str, dict[str, Any]]) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for key, definition in fields.items():
            if definition["type"] == "button":
                continue
            if key in self._settings_values:
                values[key] = _normalize_value(self._settings_values[key], definition, self._defaults.get(key))
            else:
                values[key] = self._defaults.get(key, _default_for(definition))
            if definition["type"] == "password":
                values[key] = self._settings_passwords.get(key) is not None
        return values

    def _remember(self, fields: dict[str, dict[str, Any]], values: dict[str, Any]) -> None:
        remembered = {}
        for key, value in values.items():
            definition = fields.get(key)
            if definition is None or definition["type"] in ("button", "password"):
                continue
            remembered[key] = value
        self._settings_values = remembered

    def _translate(
        self, incoming: dict[str, Any], fields: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, str | None], dict[str, FormFile | None], dict[str, str]]:
        proposed: dict[str, Any] = {}
        passwords = dict(self._settings_passwords)
        files: dict[str, FormFile | None] = {}
        errors: dict[str, str] = {}
        for key, definition in fields.items():
            if definition["type"] == "button":
                continue
            kind = definition["type"]
            if key in incoming:
                raw = incoming[key]
            else:
                raw = _MISSING
            if kind == "password":
                if raw is _MISSING or raw is True:
                    current = passwords.get(key)
                    if definition.get("required") and not current:
                        errors[key] = "Required"
                    continue
                if raw is False:
                    passwords[key] = None
                    if definition.get("required"):
                        errors[key] = "Required"
                    continue
                if isinstance(raw, str):
                    if not raw and definition.get("required"):
                        errors[key] = "Required"
                    else:
                        passwords[key] = raw
                    continue
                errors[key] = "A password"
                continue
            if kind == "file":
                if raw is _MISSING:
                    value = self._settings_values.get(key)
                    files[key] = FormFile(value["name"]) if isinstance(value, dict) and value.get("name") else None
                elif raw is None:
                    files[key] = None
                elif isinstance(raw, dict) and "file" in raw:
                    handle = raw.get("file")
                    name = raw.get("name")
                    size = raw.get("size")
                    if (
                        not isinstance(handle, int)
                        or isinstance(handle, bool)
                        or not (1 <= handle <= 0xFFFFFFFF)
                        or not isinstance(name, str)
                        or not isinstance(size, int)
                        or isinstance(size, bool)
                        or size < 0
                    ):
                        errors[key] = "A file"
                        continue
                    remote = RemoteFile(self._session(), handle, name, size, settings_only=True)
                    files[key] = FormFile(name, size, remote)
                elif isinstance(raw, dict) and isinstance(raw.get("name"), str):
                    files[key] = FormFile(raw["name"])
                else:
                    errors[key] = "A file"
                    continue
                if definition.get("required") and files.get(key) is None:
                    errors[key] = "Required"
                continue
            if raw is _MISSING:
                value = self._settings_values.get(key, self._defaults.get(key))
            else:
                value = raw
            if kind == "text":
                if not isinstance(value, str):
                    errors[key] = "Text"
                elif definition.get("required") and not value:
                    errors[key] = "Required"
            elif kind == "number":
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    errors[key] = "A number"
                else:
                    if "min" in definition and value < definition["min"]:
                        errors[key] = f"At least {definition['min']}"
                    if "max" in definition and value > definition["max"]:
                        errors[key] = f"At most {definition['max']}"
            elif kind == "checkbox":
                if not isinstance(value, bool):
                    errors[key] = "On or off"
            elif kind == "combobox":
                options = definition.get("options") or []
                if not isinstance(value, str) or value not in options:
                    errors[key] = "Choose one"
            proposed[key] = value
        for key, definition in fields.items():
            if definition["type"] == "password":
                proposed[key] = passwords.get(key)
            elif definition["type"] == "file":
                proposed[key] = files.get(key)
        for key, error in list(errors.items()):
            errors[key] = _clip(error, FIELD_ERROR_MAX)
        return proposed, passwords, files, errors

    def _commit(
        self,
        fields: dict[str, dict[str, Any]],
        proposed: dict[str, Any],
        passwords: dict[str, str | None],
        files: dict[str, FormFile | None],
    ) -> None:
        remembered: dict[str, Any] = {}
        for key, definition in fields.items():
            if definition["type"] in ("button", "password"):
                continue
            if definition["type"] == "file":
                form_file = files.get(key)
                remembered[key] = {"name": form_file.name} if form_file is not None else None
            elif key in proposed:
                remembered[key] = proposed[key]
        self._settings_values = remembered
        self._settings_passwords = passwords

    def _normalize_values(self, values: dict[str, Any], fields: dict[str, dict[str, Any]]) -> dict[str, Any]:
        normalized = {}
        for key, definition in fields.items():
            if definition["type"] == "button":
                continue
            normalized[key] = (
                _normalize_value(values[key], definition, self._defaults.get(key))
                if key in values
                else self._settings_values.get(key)
            )
        return normalized

    def _close_files(self, files: dict[str, FormFile | None]) -> None:
        for form_file in files.values():
            if form_file is not None:
                form_file.close()

    def _session(self):
        if self._active_session is None:
            raise RequestError("internal", "The connection is gone")
        return self._active_session

    # --------------------------------------------------------------- files
    async def open_file(self, remote: RemoteFile) -> FileRecording:
        if self._file_handler is None:
            raise FileError("not_supported", "This extension has no files")
        result = await self._invoke(self._file_handler, (remote,))
        if result is None:
            raise FileError("bad_request", "The file is not readable")
        if not isinstance(result, FileRecording):
            raise FileError("bad_request", "The file reader returned no recording")
        return result

    # --------------------------------------------------------------- sinks
    async def open_sink(self, sink: Sink) -> None:
        if sink.mode == "events":
            if self._event_handler is None and self._sink_handler is None:
                raise SinkError("not_supported", "This extension has no events")
        elif self._sink_handler is None:
            raise SinkError("not_supported", "This extension has no sinks")
        if self._sink_handler is None:
            return
        result = await self._invoke(self._sink_handler, (sink,))
        if result is None:
            return
        if callable(result):
            if sink.mode == "events":
                sink.on_event = result
            else:
                sink.on_batch = result
        elif hasattr(result, "on_event") or hasattr(result, "on_batch"):
            sink.on_batch = getattr(result, "on_batch", None)
            sink.on_event = getattr(result, "on_event", None)
            sink.on_close = getattr(result, "on_close", sink.on_close)
        else:
            raise SinkError("bad_request", "The sink handler returned no handler")

    # ------------------------------------------------------------- helpers
    async def _invoke(self, handler: Callable[..., Any], args: tuple[Any, ...]) -> Any:
        try:
            signature = inspect.signature(handler)
            parameters = [
                parameter
                for parameter in signature.parameters.values()
                if parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
            ]
            has_varargs = any(parameter.kind == parameter.VAR_POSITIONAL for parameter in signature.parameters.values())
            count = len(args) if has_varargs else min(len(args), len(parameters))
        except (TypeError, ValueError):
            count = len(args)
        result = handler(*args[:count])
        if inspect.isawaitable(result):
            result = await result
        return result

    def data_path(self, name: str) -> Path:
        """A path in the extension's own data folder."""
        root = self.data_dir if self.data_dir is not None else default_data_dir(self.extension_id)
        root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(root, 0o700)
        except OSError:
            pass
        return root / name

    def save_settings(self, path: Path | None = None, include_passwords: bool = False) -> Path:
        """Write the current settings as JSON, readable only by the user."""
        target = Path(path) if path is not None else self.data_path("settings.json")
        payload = dict(self._settings_values)
        if include_passwords:
            payload.update({key: value for key, value in self._settings_passwords.items() if value is not None})
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target

    def load_settings(self, path: Path | None = None) -> None:
        target = Path(path) if path is not None else self.data_path("settings.json")
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(payload, dict):
            self._settings_values.update(payload)

    # --------------------------------------------------------------- start
    def start(self, argv: Sequence[str] | None = None) -> None:
        """Run the extension until it is stopped or stdin ends (method A)."""
        options = parse_args(argv if argv is not None else sys.argv[1:])
        self._prepare(options)
        try:
            asyncio.run(self._run(options))
        except KeyboardInterrupt:
            pass

    def _prepare(self, options: Options) -> None:
        if options.data_dir:
            self.data_dir = Path(options.data_dir)
        self._manifest_path = Path.cwd() / "plugin.json"
        self._manifest = _read_manifest(self._manifest_path)
        info = self.extension_info  # validates the id early
        token_from_env = os.environ.get("PLOTUNE_EXTENSION_TOKEN")
        if token_from_env is not None:
            if not is_token(token_from_env):
                raise SystemExit("PLOTUNE_EXTENSION_TOKEN is not a valid extension token")
            self._token = token_from_env
            self._method_a = True
        else:
            directory = Path(options.data_dir) if options.data_dir else self.data_dir
            path = token_file(info["id"], directory)
            self._token = load_or_create_token(path, new=options.new_token)
            self._method_a = False
        logger.info("extension %s %s", info["id"], info["version"])

    async def _run(self, options: Options) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                self._loop.add_signal_handler(signum, self.stop)
            except (NotImplementedError, RuntimeError):
                pass
        host = options.host or self.host
        if self._method_a:
            port = 0
        elif options.port is not None:
            port = options.port
        elif self.port is not None:
            port = self.port
        else:
            port = int((self._manifest or {}).get("port") or 0)
        if port < 0 or port > 65535:
            raise SystemExit("the port is 0 to 65535")
        self._server = ExtensionServer(self, host, port, self._token or "", options.allow_origins)
        actual_port = await self._server.start()
        if self._method_a:
            line = {"plotune": "extension", "contract": CONTRACT_VERSION, "port": actual_port}
            print(json.dumps(line), flush=True)
            self._stdin_task = asyncio.create_task(self._watch_stdin())
        else:
            address_host = host
            print(
                f"ws://{address_host}:{actual_port}{WEBSOCKET_PATH}#token={self._token}",
                file=sys.stderr,
                flush=True,
            )
        await self._stop_event.wait()
        if self._stdin_task is not None:
            self._stdin_task.cancel()
        session = self._active_session
        if session is not None:
            await session.close_gracefully()
        await self._server.close()

    async def _watch_stdin(self) -> None:
        loop = asyncio.get_running_loop()

        def read() -> None:
            # A daemon thread: a SIGTERM stop must not wait for a blocked read
            # on a pipe that Desk keeps open until it closes stdin itself.
            try:
                while True:
                    if not os.read(0, 4096):
                        break
            except OSError:
                pass
            try:
                loop.call_soon_threadsafe(self.stop)
            except RuntimeError:
                pass

        threading.Thread(target=read, name="plotune-stdin", daemon=True).start()
        await asyncio.Event().wait()

    def stop(self) -> None:
        """Ask the runtime to stop; safe to call from any thread."""
        loop = self._loop
        event = self._stop_event
        if loop is None or event is None:
            return
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            pass


def _read_manifest(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"plugin.json cannot be read: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit("plugin.json is an object")
    if data.get("contract") != CONTRACT_VERSION:
        raise SystemExit("this extension's plugin.json is not contract 2; version 1 extensions are not supported")
    return data


def _default_for(definition: dict[str, Any]) -> Any:
    kind = definition["type"]
    if kind == "number":
        if "min" in definition:
            return definition["min"]
        return 0
    if kind == "checkbox":
        return False
    if kind == "password":
        return False
    if kind == "file":
        return None
    if kind == "combobox":
        options = definition.get("options") or [""]
        return options[0]
    if kind == "button":
        return None
    return ""


def _normalize_value(value: Any, definition: dict[str, Any], default: Any) -> Any:
    kind = definition["type"]
    if kind == "number":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
        try:
            return float(value) if value not in (None, "") else (default if default is not None else 0)
        except (TypeError, ValueError):
            return value
    if kind == "text":
        return "" if value is None else str(value)
    if kind == "checkbox":
        return bool(value)
    if kind == "file":
        if isinstance(value, dict) and isinstance(value.get("name"), str):
            return {"name": value["name"]}
        if value is None:
            return None
        return value
    if kind == "combobox":
        options = definition.get("options") or []
        return value if value in options else (options[0] if options else "")
    if kind == "password":
        return bool(value)
    return value
