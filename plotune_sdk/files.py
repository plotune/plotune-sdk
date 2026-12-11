"""The files feature: an extension asks the app for bytes, never for a path.

The app opens a file, the extension reads it through ``file.read`` requests and
answers ``file.samples`` from its own parsed copy.
"""

from __future__ import annotations

import inspect
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from plotune_sdk.contract import FILE_READ_MAX, MAX_FILE_SAMPLES, MAX_FILES, MAX_SIGNALS
from plotune_sdk.signals import definition_message, validate_definition


class FileError(Exception):
    """A request error while working with a file."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class FileSignal:
    key: str
    name: str | None = None
    group: Any = None
    unit: str = ""
    kind: str = "number"
    values: dict[Any, str] | None = None
    count: int | None = None

    def definition(self) -> dict[str, Any]:
        return validate_definition(self.key, self.name, self.group, self.unit, self.kind, self.values)


@dataclass
class FileRecording:
    """What an extension knows about an opened file."""

    signals: Sequence[FileSignal]
    started_at: float | None = None
    duration: float | None = None
    # sample_reader(file_signal, start, end, max_count) -> iterable of (t, v)
    sample_reader: Callable[..., Any] | None = None


class RemoteFile:
    """A file the app opened.  Read it in parts with ``read``."""

    def __init__(self, session, handle: int, name: str, size: int, settings_only: bool = False):
        self.session = session
        self.handle = handle
        self.name = name
        self.size = size
        self.settings_only = settings_only
        self.closed = False

    def _check(self) -> None:
        if self.closed:
            raise FileError("not_found", "The file is closed")
        if not isinstance(self.size, int) or self.size < 0:
            raise FileError("bad_request", "The file size is wrong")

    async def read(self, offset: int = 0, length: int | None = None) -> bytes:
        """Read up to *length* bytes (4 MiB at most) at *offset*."""
        self._check()
        if length is None:
            length = self.size - offset
        if not isinstance(offset, int) or not isinstance(length, int):
            raise ValueError("offset and length are integers")
        if offset < 0 or length < 1 or offset + length > self.size:
            raise ValueError("the range is not inside the file")
        if length > FILE_READ_MAX:
            raise ValueError("one file.read is at most 4 MiB")
        return await self.session.request_file_read(self, offset, length)

    async def read_all(self, chunk: int = 1024 * 1024) -> bytes:
        """Read the whole file in parts."""
        parts = []
        offset = 0
        while offset < self.size:
            length = min(chunk, self.size - offset)
            parts.append(await self.read(offset, length))
            offset += length
        return b"".join(parts)


class FormFile:
    """A file value inside a settings form.

    A new file has a ``remote`` handle that is valid until the settings answer.
    A file the user kept has only a name.
    """

    def __init__(self, name: str, size: int | None = None, remote: RemoteFile | None = None):
        self.name = name
        self.size = size
        self.remote = remote

    async def read(self, offset: int = 0, length: int | None = None) -> bytes:
        if self.remote is None:
            raise FileError("not_found", "The file was not sent again")
        return await self.remote.read(offset, length)

    async def read_all(self, chunk: int = 1024 * 1024) -> bytes:
        if self.remote is None:
            raise FileError("not_found", "The file was not sent again")
        return await self.remote.read_all(chunk)

    def close(self) -> None:
        if self.remote is not None:
            self.remote.closed = True


@dataclass
class OpenedFile:
    remote: RemoteFile
    recording: FileRecording
    definitions: list[dict[str, Any]]
    ids: dict[int, int]  # file signal id -> index in recording.signals


class FileRegistry:
    def __init__(self) -> None:
        self.files: dict[int, OpenedFile] = {}

    def add(self, opened: OpenedFile) -> None:
        if len(self.files) >= MAX_FILES:
            raise FileError("too_large", "At most 8 files are open")
        self.files[opened.remote.handle] = opened

    def get(self, handle: int) -> OpenedFile | None:
        return self.files.get(handle)

    def close(self, handle: int) -> None:
        opened = self.files.pop(handle, None)
        if opened is not None:
            opened.remote.closed = True

    def close_all(self) -> None:
        for handle in list(self.files):
            self.close(handle)


def describe(recording: FileRecording) -> tuple[list[dict[str, Any]], dict[int, int]]:
    """Validate a recording and build the signal entries of the ok answer."""
    if not isinstance(recording, FileRecording):
        raise FileError("bad_request", "The file reader returned no recording")
    if not recording.signals:
        raise FileError("bad_request", "The file has no signals")
    if len(recording.signals) > MAX_SIGNALS:
        raise FileError("too_large", f"A file has at most {MAX_SIGNALS} signals")
    if recording.duration is not None:
        duration = float(recording.duration)
        if not math.isfinite(duration) or duration < 0:
            raise FileError("bad_request", "The file duration is wrong")
    definitions: list[dict[str, Any]] = []
    ids: dict[int, int] = {}
    for index, signal in enumerate(recording.signals):
        if not isinstance(signal, FileSignal):
            raise FileError("bad_request", "A file signal is wrong")
        definition = signal.definition()
        signal_id = index + 1
        entry = definition_message(definition, signal_id)
        if signal.count is not None:
            if not isinstance(signal.count, int) or signal.count < 0:
                raise FileError("bad_request", "A signal count is wrong")
            entry["count"] = signal.count
        definitions.append(entry)
        ids[signal_id] = index
    return definitions, ids


async def collect_samples(opened: OpenedFile, signal_id: int, start: float, end: float, maximum: int):
    """Return the samples of one range, sorted by time, or raise FileError."""
    recording = opened.recording
    reader = recording.sample_reader
    if reader is None:
        raise FileError("not_found", "This file has no samples")
    index = opened.ids.get(signal_id)
    if index is None:
        raise FileError("not_found", "No such signal")
    signal = recording.signals[index]
    try:
        result = reader(signal, start, end, maximum)
        if inspect.isawaitable(result):
            result = await result
    except FileError:
        raise
    except Exception as exc:
        raise FileError("internal", "Reading the file failed") from exc
    rows = []
    for row in result:
        try:
            when, value = row
            when = float(when)
            value = float(value)
        except (TypeError, ValueError) as exc:
            raise FileError("internal", "The file reader returned a wrong sample") from exc
        if not math.isfinite(when):
            raise FileError("internal", "The file reader returned a wrong time")
        if when < start:
            continue
        if when > end or (when == end and not _includes_end(recording, end)):
            continue
        rows.append((when, value))
        if len(rows) > maximum:
            raise FileError("too_many", "Ask for a smaller range")
    rows.sort(key=lambda item: item[0])
    return rows


def _includes_end(recording: FileRecording, end: float) -> bool:
    return recording.duration is not None and end == recording.duration


def check_max(maximum: Any) -> int:
    if not isinstance(maximum, int) or isinstance(maximum, bool):
        raise FileError("bad_request", "max is a whole number")
    if maximum < 1:
        raise FileError("bad_request", "max is at least 1")
    if maximum > MAX_FILE_SAMPLES:
        raise FileError("too_large", f"max is at most {MAX_FILE_SAMPLES}")
    return maximum
