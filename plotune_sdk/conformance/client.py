"""A fake app client for the conformance suite.

It speaks the app side of contract version 2 so any extension can be checked
without Plotune Desk or Bridge Web.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from plotune_sdk import protocol
from plotune_sdk.contract import (
    CONTRACT_VERSION,
    SUBPROTOCOL,
    TEXT_FRAME_MAX,
    WINDOW_MIN,
)
from plotune_sdk.crypto import is_nonce, new_nonce, proof, proof_matches


class HandshakeError(AssertionError):
    pass


class AppClient:
    """One app connection to an extension."""

    def __init__(
        self,
        url: str,
        token: str,
        origin: str = "https://bridge.plotune.net",
        app_name: str = "bridge-web",
        versions: Sequence[int] | None = None,
        window: int = WINDOW_MIN,
        proof_override: str | None = None,
        nonce: str | None = None,
        features: Sequence[str] | None = None,
        components: Sequence[str] | None = None,
    ):
        self.url = url
        self.token = token
        self.origin = origin
        self.app_name = app_name
        self.versions = list(versions or [CONTRACT_VERSION])
        self.window = window
        self.proof_override = proof_override
        self.nonce = nonce or new_nonce()
        self.features = list(features) if features is not None else None
        self.components = list(components) if components is not None else None
        self.ws = None
        self.welcome: dict[str, Any] | None = None
        self.challenge: dict[str, Any] | None = None
        self.answers: dict[int, asyncio.Future] = {}
        self.notices: list[dict[str, Any]] = []
        self.notice_event = asyncio.Event()
        self.reader: asyncio.Task | None = None
        self.next_id = 1
        self.binary_frames: list[protocol.IncomingFrame] = []
        self.closed = False
        # Every JSON message after welcome, in order (for transcripts).
        self.received: list[dict[str, Any]] = []

    async def connect(self) -> dict[str, Any]:
        self.ws = await connect(
            self.url,
            origin=self.origin,
            subprotocols=[SUBPROTOCOL],
            compression=None,
            max_size=TEXT_FRAME_MAX,
            open_timeout=5,
            close_timeout=2,
        )
        try:
            raw = await asyncio.wait_for(self.ws.recv(), 5)
            self.challenge = _json(raw)
        except (asyncio.TimeoutError, ConnectionClosed) as exc:
            error = HandshakeError("no challenge")
            error.code = _close_code(exc)
            raise error from exc
        if not isinstance(self.challenge, dict) or self.challenge.get("type") != "challenge":
            raise HandshakeError("the first message is not a challenge")
        if not is_nonce(self.challenge.get("nonce")):
            raise HandshakeError("the challenge nonce is not 16 bytes base64url")
        app_proof = self.proof_override or proof(self.token, "app", self.challenge["nonce"], self.nonce)
        hello = {
            "type": "hello",
            "id": 1,
            "versions": self.versions,
            "nonce": self.nonce,
            "proof": app_proof,
            "app": {"name": self.app_name, "version": "1.0.0"},
            "window": self.window,
        }
        if self.features is not None:
            hello["features"] = self.features
        if self.components is not None:
            hello["panels"] = {"components": self.components}
        await self.ws.send(json.dumps(hello))
        try:
            raw = await asyncio.wait_for(self.ws.recv(), 5)
            self.welcome = _json(raw)
        except (asyncio.TimeoutError, ConnectionClosed) as exc:
            error = HandshakeError("no welcome")
            error.code = _close_code(exc)
            raise error from exc
        if not isinstance(self.welcome, dict) or self.welcome.get("type") != "welcome":
            raise HandshakeError("the answer is not a welcome")
        if self.welcome.get("re") != 1:
            raise HandshakeError("welcome re is not hello id")
        expected = proof(self.token, "extension", self.challenge["nonce"], self.nonce)
        if not proof_matches(expected, self.welcome.get("proof")):
            raise HandshakeError("the extension proof is wrong")
        self.reader = asyncio.create_task(self._read_loop())
        return self.welcome

    async def _read_loop(self) -> None:
        try:
            async for raw in self.ws:
                if isinstance(raw, str):
                    message = _json(raw)
                    if not isinstance(message, dict):
                        continue
                    self.received.append(message)
                    self.notice_event.set()
                    if "re" in message and message.get("type") in ("ok", "error"):
                        future = self.answers.pop(message["re"], None)
                        if future is not None and not future.done():
                            future.set_result(message)
                    elif "id" in message and message.get("type") == "file.read":
                        request_id = message["id"]
                        length = message.get("length", 1)
                        offset = message.get("offset", 0)
                        if isinstance(length, int) and isinstance(offset, int) and 1 <= length <= 4 * 1024 * 1024:
                            await self.ws.send(protocol.encode_file_bytes(request_id, b"\x00" * length))
                        else:
                            await self.ws.send(
                                json.dumps(
                                    {
                                        "type": "error",
                                        "re": request_id,
                                        "code": "bad_request",
                                        "message": "bad read",
                                    }
                                )
                            )
                    else:
                        self.notices.append(message)
                        self.notice_event.set()
                else:
                    frame = protocol.decode(raw)
                    self.binary_frames.append(frame)
                    future = self.answers.pop(frame.seq, None)
                    if future is not None and not future.done():
                        future.set_result(frame)
                    else:
                        self.notices.append({"type": "_binary", "frame": frame})
                        self.notice_event.set()
        except ConnectionClosed:
            pass
        finally:
            self.closed = True
            for future in self.answers.values():
                if not future.done():
                    future.set_exception(ConnectionError("closed"))
            self.notice_event.set()

    async def request(self, kind: str, timeout: float = 12.0, **fields) -> Any:
        request_id = self.next_id
        self.next_id += 1
        future = asyncio.get_running_loop().create_future()
        self.answers[request_id] = future
        await self.send_json(dict(fields, type=kind, id=request_id))
        try:
            return await asyncio.wait_for(future, timeout)
        finally:
            self.answers.pop(request_id, None)

    async def send_json(self, message: dict[str, Any]) -> None:
        await self.ws.send(json.dumps(message, separators=(",", ":")))

    async def send_notice(self, kind: str, **fields) -> None:
        await self.send_json(dict(fields, type=kind))

    async def send_raw_text(self, text: str) -> None:
        await self.ws.send(text)

    async def send_raw_bytes(self, data: bytes) -> None:
        await self.ws.send(data)

    async def next_notice(self, timeout: float = 5.0) -> dict[str, Any]:
        while not self.notices:
            self.notice_event.clear()
            if not await _wait_event(self.notice_event, timeout):
                raise asyncio.TimeoutError("no notice")
        return self.notices.pop(0)

    async def wait_notice(self, kind: str, timeout: float = 5.0, predicate=None) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise asyncio.TimeoutError(f"no {kind} notice")
            message = await self.next_notice(remaining)
            if message.get("type") == kind and (predicate is None or predicate(message)):
                return message

    async def open_challenge(self) -> dict[str, Any]:
        """Open the socket and read the challenge, without sending hello."""
        self.ws = await connect(
            self.url,
            origin=self.origin,
            subprotocols=[SUBPROTOCOL],
            compression=None,
            max_size=TEXT_FRAME_MAX,
            open_timeout=5,
            close_timeout=2,
        )
        raw = await asyncio.wait_for(self.ws.recv(), 5)
        self.challenge = _json(raw)
        return self.challenge or {}

    async def wait_close(self, timeout: float = 6.0) -> int | None:
        try:
            await asyncio.wait_for(self.ws.wait_closed(), timeout)
        except asyncio.TimeoutError:
            return None
        return self.ws.close_code

    async def expect_close(self, timeout: float = 6.0) -> int:
        try:
            async for raw in self.ws:
                pass
        except ConnectionClosed as exc:
            return _close_code(exc)
        return 1006

    async def close(self) -> None:
        if self.reader is not None:
            self.reader.cancel()
            try:
                await self.reader
            except (asyncio.CancelledError, Exception):
                pass
            self.reader = None
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()


def _close_code(error: ConnectionClosed) -> int | None:
    received = getattr(error, "rcvd", None)
    return received.code if received is not None else None


def _json(raw: Any) -> Any:
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None


async def _wait_event(event: asyncio.Event, timeout: float) -> bool:
    try:
        await asyncio.wait_for(event.wait(), timeout)
        return True
    except asyncio.TimeoutError:
        return False
