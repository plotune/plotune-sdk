"""Run the conformance suite against an extension.

Example::

    python -m plotune_sdk.conformance --command "python main.py"

The extension is started the way Desk starts it: with a token in
``PLOTUNE_EXTENSION_TOKEN`` and stdin open.  A start line on stdout gives the
port.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import queue
import shlex
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict

from plotune_sdk.conformance.checks import Result, Target, run_all
from plotune_sdk.conformance.replay import ReplayError, load, replay
from plotune_sdk.crypto import new_token


class ExtensionProcess:
    def __init__(self, command: list[str], token: str):
        self.command = command
        self.token = token
        env = dict(os.environ)
        env["PLOTUNE_EXTENSION_TOKEN"] = token
        env["PYTHONUNBUFFERED"] = "1"
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        self.stdout_lines: list[str] = []
        self.stderr_lines: list[str] = []
        self.lines: queue.Queue[str | None] = queue.Queue()
        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.stdout_lines.append(line)
            self.lines.put(line)
        self.lines.put(None)

    def _read_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            self.stderr_lines.append(line)

    async def start_line(self, timeout: float = 15.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("the extension printed no start line within 15 s")
            try:
                line = await asyncio.to_thread(self.lines.get, True, remaining)
            except queue.Empty:
                raise RuntimeError("the extension printed no start line within 15 s")
            if line is None:
                raise RuntimeError("the extension exited before its start line")
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(message, dict) and message.get("plotune") == "extension":
                return message

    def close_stdin(self) -> None:
        if self.process.stdin is not None:
            try:
                self.process.stdin.close()
            except OSError:
                pass

    def wait(self, timeout: float) -> bool:
        try:
            self.process.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    def terminate(self) -> None:
        if self.process.poll() is not None:
            return
        try:
            self.process.send_signal(signal.SIGTERM)
        except OSError:
            pass
        if not self.wait(3):
            try:
                self.process.kill()
            except OSError:
                pass
            self.wait(3)

    def output(self) -> str:
        self._stdout_thread.join(timeout=1)
        self._stderr_thread.join(timeout=1)
        return "".join(self.stdout_lines) + "".join(self.stderr_lines)


async def run(
    target_command: list[str], origin: str, full: bool, token: str | None, replays: list[str] | None = None
) -> tuple[list[Result], dict]:
    token = token or new_token()
    extension = ExtensionProcess(target_command, token)
    try:
        start = await extension.start_line(15)
        if start.get("contract") != 2:
            raise RuntimeError(f"the start line says contract {start.get('contract')!r}, not 2")
        port = start.get("port")
        if not isinstance(port, int) or not (1 <= port <= 65535):
            raise RuntimeError(f"the start line has no usable port: {port!r}")
        target = Target(url=f"ws://127.0.0.1:{port}/plotune/v2", token=token, origin=origin, full=full)
        results = await run_all(target)
        for path in replays or []:
            name = f"replay {os.path.basename(path)}"
            try:
                results.append(Result(name, "PASS", await replay(target, load(path))))
            except ReplayError as exc:
                results.append(Result(name, "FAIL", str(exc)))
            except Exception as exc:
                results.append(Result(name, "FAIL", f"{type(exc).__name__}: {exc}"))
        extension.close_stdin()
        exited = await asyncio.to_thread(extension.wait, 6)
        if exited:
            results.append(Result("stdin EOF", "PASS", "the extension exits"))
        else:
            extension.terminate()
            results.append(Result("stdin EOF", "FAIL", "the extension did not exit within 6 s"))
        combined = extension.output()
        if token in combined:
            results.append(Result("token is never printed", "FAIL", "the token appears in the log"))
        else:
            results.append(Result("token is never printed", "PASS", "the token is not in stdout or stderr"))
        return results, start
    finally:
        extension.terminate()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="plotune-conformance", description=__doc__)
    parser.add_argument("--command", required=True, help="the extension command, quoted")
    parser.add_argument("--origin", default="https://bridge.plotune.net")
    parser.add_argument("--token", default=None, help="use this token instead of a new one")
    parser.add_argument("--full", action="store_true", help="also check the frame size limits")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument(
        "--replay",
        action="append",
        default=[],
        metavar="FILE",
        help="also play a contract transcript (.ndjson), e.g. examples/panels.ndjson",
    )
    args = parser.parse_args(argv)
    command = shlex.split(args.command)
    if not command:
        print("empty command", file=sys.stderr)
        return 2
    try:
        results, start = asyncio.run(run(command, args.origin, args.full, args.token, args.replay))
    except RuntimeError as exc:
        print(f"cannot start the extension: {exc}", file=sys.stderr)
        return 2
    failed = [result for result in results if result.status == "FAIL"]
    skipped = [result for result in results if result.status == "SKIP"]
    if args.as_json:
        print(
            json.dumps(
                {
                    "start": start,
                    "results": [asdict(result) for result in results],
                    "passed": len(results) - len(failed) - len(skipped),
                    "failed": len(failed),
                    "skipped": len(skipped),
                },
                indent=2,
            )
        )
    else:
        for result in results:
            suffix = f" - {result.detail}" if result.detail else ""
            print(f"{result.status:4} {result.name}{suffix}")
        print()
        print(f"{len(results) - len(failed) - len(skipped)} passed, " f"{len(failed)} failed, {len(skipped)} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
