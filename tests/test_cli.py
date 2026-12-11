import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from plotune_sdk.conformance.client import AppClient, HandshakeError

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "extension.py"
ADDRESS = re.compile(r"ws://127\.0\.0\.1:(\d+)/plotune/v2#token=([A-Za-z0-9_-]+)")


def _read_address(process, timeout=10.0):
    async def read():
        while True:
            line = await asyncio.to_thread(process.stderr.readline)
            if not line:
                raise RuntimeError("the extension stopped before printing its address")
            match = ADDRESS.search(line)
            if match:
                return match

    return asyncio.run(asyncio.wait_for(read(), timeout))


def _start(args, env):
    return subprocess.Popen(
        [sys.executable, str(FIXTURE)] + args,
        cwd=str(FIXTURE.parent),
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )


def _stop(process):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def test_method_b_prints_the_address_and_keeps_a_0600_token(tmp_path):
    env = dict(os.environ)
    env.pop("PLOTUNE_EXTENSION_TOKEN", None)
    env["PYTHONUNBUFFERED"] = "1"
    process = _start(["--data-dir", str(tmp_path), "--port", "0"], env)
    try:
        match = _read_address(process)
        port, token = match.group(1), match.group(2)
        token_file = tmp_path / "token"
        assert token_file.exists()
        assert oct(token_file.stat().st_mode & 0o777) == "0o600"
        assert token_file.read_text().strip() == token

        async def connect():
            app = AppClient(f"ws://127.0.0.1:{port}/plotune/v2", token)
            try:
                welcome = await app.connect()
                assert welcome["version"] == 2
            finally:
                await app.close()

        asyncio.run(connect())
    finally:
        _stop(process)


def test_new_token_invalidates_the_old_one(tmp_path):
    env = dict(os.environ)
    env.pop("PLOTUNE_EXTENSION_TOKEN", None)
    env["PYTHONUNBUFFERED"] = "1"

    first = _start(["--data-dir", str(tmp_path), "--port", "0"], env)
    try:
        port, old_token = _read_address(first).groups()
    finally:
        _stop(first)

    second = _start(["--data-dir", str(tmp_path), "--port", "0", "--new-token"], env)
    try:
        port, new_token = _read_address(second).groups()
        assert new_token != old_token

        async def check():
            old = AppClient(f"ws://127.0.0.1:{port}/plotune/v2", old_token)
            try:
                with pytest.raises(HandshakeError) as error:
                    await old.connect()
                assert getattr(error.value, "code", None) == 4401
            finally:
                await old.close()
            good = AppClient(f"ws://127.0.0.1:{port}/plotune/v2", new_token)
            try:
                assert (await good.connect())["version"] == 2
            finally:
                await good.close()

        asyncio.run(check())
    finally:
        _stop(second)
