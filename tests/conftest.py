from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

from plotune_sdk.crypto import new_token

HERE = pathlib.Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "extension.py"


class ExtensionProcess:
    def __init__(self, process, token, start, stderr_lines):
        self.process = process
        self.token = token
        self.start = start
        self.port = start["port"]
        self.stderr_lines = stderr_lines

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/plotune/v2"

    def stop(self) -> None:
        if self.process.stdin is not None:
            try:
                self.process.stdin.close()
            except (OSError, ValueError):
                pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()


def start_extension(env_extra=None, args=None, cwd=None):
    token = new_token()
    env = dict(os.environ)
    env.update(env_extra or {})
    env["PYTHONUNBUFFERED"] = "1"
    if env_extra is None or "PLOTUNE_EXTENSION_TOKEN" not in env_extra:
        env["PLOTUNE_EXTENSION_TOKEN"] = token
    command = [sys.executable, str(FIXTURE)] + list(args or [])
    process = subprocess.Popen(
        command,
        cwd=str(cwd or FIXTURE.parent),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    line = process.stdout.readline()
    if not line:
        error = process.stderr.read() if process.stderr else ""
        process.kill()
        raise RuntimeError(f"the extension did not start: {error}")
    start = json.loads(line)
    return ExtensionProcess(process, token, start, [])


@pytest.fixture
def extension():
    instance = start_extension()
    yield instance
    instance.stop()


def raw_connect(url, origin="https://bridge.plotune.net", subprotocols=None):
    """A tiny helper for handshake-failure checks."""
    from websockets.asyncio.client import connect

    return connect(
        url,
        origin=origin,
        subprotocols=subprotocols or ["plotune.extension.v2"],
        compression=None,
        max_size=8 * 1024 * 1024,
    )
