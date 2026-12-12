"""Play a contract transcript (``examples/*.ndjson``) against an extension.

Each line is ``{"from": "app"|"ext", "message": {...}}``.  The app's messages
are sent as written, after the handshake that the transcript's ``hello``
describes (with new nonces and proofs).  Every message of the extension must
arrive with exactly the content written; one may arrive before the app message
it follows in the transcript, because the two sides do not wait for each other.
``status`` and ``ack`` notices may come at any time and are not compared.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

_ANY_TIME = ("status", "ack")
_HANDSHAKE = ("challenge", "hello", "welcome")


class ReplayError(AssertionError):
    pass


def load(path: str | Path) -> list[dict[str, Any]]:
    entries = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        entry = json.loads(line)
        if entry.get("from") not in ("app", "ext") or not isinstance(entry.get("message"), dict):
            raise ValueError(f"{path}:{number}: not a transcript line")
        entries.append(entry)
    return entries


async def replay(target, entries: list[dict[str, Any]], timeout: float = 5.0) -> str:
    """Raise :class:`ReplayError` at the first difference; return a summary."""
    hello = _first(entries, "app", "hello")
    welcome_expected = _first(entries, "ext", "welcome")
    panels = hello.get("panels") if isinstance(hello.get("panels"), dict) else {}
    client = target.client(features=hello.get("features"), components=panels.get("components"))
    try:
        welcome = await client.connect()
        for key in ("version", "extension", "features"):
            if welcome.get(key) != welcome_expected.get(key):
                raise ReplayError(f"welcome {key} is {welcome.get(key)!r}, not {welcome_expected.get(key)!r}")
        pool = client.received
        used: set[int] = set()
        expected: list[dict[str, Any]] = []
        matched = 0
        for entry in entries:
            message = entry["message"]
            if message.get("type") in _HANDSHAKE:
                continue
            if entry["from"] == "ext":
                expected.append(message)
                continue
            matched += await _match(client, pool, used, expected, timeout)
            expected = []
            await client.send_json(message)
            if message.get("type") == "bye":
                break
        matched += await _match(client, pool, used, expected, timeout)
        await asyncio.sleep(0.2)
        extra = [m for i, m in enumerate(pool) if i not in used and m.get("type") not in _ANY_TIME]
        if extra:
            raise ReplayError(f"the extension also sent {json.dumps(extra[0])[:200]}")
        return f"{matched} messages of the extension matched"
    finally:
        await client.close()


async def _match(client, pool, used, expected, timeout) -> int:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    waiting = list(expected)
    while waiting:
        for index, message in enumerate(pool):
            if index not in used and message == waiting[0]:
                used.add(index)
                waiting.pop(0)
                break
        else:
            remaining = deadline - loop.time()
            if remaining <= 0 or client.closed:
                raise ReplayError(f"expected {json.dumps(waiting[0])[:200]}")
            client.notice_event.clear()
            try:
                await asyncio.wait_for(client.notice_event.wait(), remaining)
            except asyncio.TimeoutError:
                pass
    return len(expected)


def _first(entries, side: str, kind: str) -> dict[str, Any]:
    for entry in entries:
        if entry["from"] == side and entry["message"].get("type") == kind:
            return entry["message"]
    raise ValueError(f"the transcript has no {kind}")
