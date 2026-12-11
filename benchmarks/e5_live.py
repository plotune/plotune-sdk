"""Measure assumption E5.

1,000 signals at 1 kHz, f64 samples, one frame every 20 ms.  The script starts
the extension in a subprocess, plays the app side, acknowledges every frame and
reports the bytes per second and the extension's CPU time.

Run from the repository root:

    python benchmarks/e5_live.py --seconds 5
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import shlex
import struct
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from websockets.asyncio.client import connect

from plotune_sdk.contract import SUBPROTOCOL, WINDOW_MIN
from plotune_sdk.crypto import is_nonce, new_nonce, new_token, proof, proof_matches


def cpu_seconds(pid: int) -> float:
    ticks = os.sysconf("SC_CLK_TCK")
    try:
        text = pathlib.Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return 0.0
    fields = text.rsplit(")", 1)[1].split()
    utime = int(fields[11])
    stime = int(fields[12])
    return (utime + stime) / ticks


async def run(seconds: float, command: list[str], cwd: str, label: str) -> dict:
    token = new_token()
    env = dict(os.environ)
    env["PLOTUNE_EXTENSION_TOKEN"] = token
    env["PYTHONUNBUFFERED"] = "1"
    process = subprocess.Popen(  # noqa: ASYNC220 - a child process is the target
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    try:
        line = process.stdout.readline()
        if not line:
            raise RuntimeError(process.stderr.read())
        port = json.loads(line)["port"]
        url = f"ws://127.0.0.1:{port}/plotune/v2"
        async with connect(
            url,
            origin="https://bridge.plotune.net",
            subprotocols=[SUBPROTOCOL],
            compression=None,
            max_size=8 * 1024 * 1024,
            open_timeout=5,
        ) as websocket:
            challenge = json.loads(await websocket.recv())
            extension_nonce = challenge["nonce"]
            if not is_nonce(extension_nonce):
                raise RuntimeError("bad challenge")
            app_nonce = new_nonce()
            hello = {
                "type": "hello",
                "id": 1,
                "versions": [2],
                "nonce": app_nonce,
                "proof": proof(token, "app", extension_nonce, app_nonce),
                "app": {"name": "bridge-web", "version": "1.0.0"},
                "window": WINDOW_MIN,
            }
            await websocket.send(json.dumps(hello))
            welcome = json.loads(await websocket.recv())
            expected = proof(token, "extension", extension_nonce, app_nonce)
            if not proof_matches(expected, welcome.get("proof")):
                raise RuntimeError("bad extension proof")

            signals = None
            while signals is None:
                message = await websocket.recv()
                if isinstance(message, str):
                    value = json.loads(message)
                    if value.get("type") == "signals":
                        signals = value
            ids = [entry["id"] for entry in signals["add"]]
            await websocket.send(json.dumps({"type": "subscribe", "id": 2, "signals": ids}))

            started_cpu = cpu_seconds(process.pid)
            started_app_cpu = time.process_time()
            started = time.monotonic()
            frames = 0
            dropped = 0
            total = 0
            samples = 0
            while time.monotonic() - started < seconds:
                message = await asyncio.wait_for(websocket.recv(), 5)
                if not isinstance(message, bytes):
                    continue
                frames += 1
                total += len(message)
                seq = int.from_bytes(message[4:8], "little")
                dropped += int.from_bytes(message[8:12], "little")
                offset = 16
                while offset + 16 <= len(message):
                    _signal_id, count, shares_times, _reserved = struct.unpack_from("<IIII", message, offset)
                    offset += 16
                    if shares_times == 0:
                        offset += count * 8
                    offset += count * 8
                    samples += count
                await websocket.send(json.dumps({"type": "ack", "stream": 0, "seq": seq}))
            elapsed = time.monotonic() - started
            used_cpu = cpu_seconds(process.pid) - started_cpu
            app_cpu = time.process_time() - started_app_cpu
            return {
                "label": label,
                "seconds": elapsed,
                "frames": frames,
                "bytes": total,
                "bytes_per_second": total / elapsed,
                "cpu_seconds": used_cpu,
                "cpu_percent": 100.0 * used_cpu / elapsed,
                "app_cpu_seconds": app_cpu,
                "app_cpu_percent": 100.0 * app_cpu / elapsed,
                "dropped_samples": dropped,
                "signals": len(ids),
                "samples": samples,
                "samples_per_second": samples / elapsed,
                "bytes_per_frame": total / frames if frames else 0,
                "frames_per_second": frames / elapsed,
                "frame_interval_ms": 1000.0 * elapsed / frames if frames else 0,
            }
    finally:
        if process.stdin is not None:
            process.stdin.close()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=3)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument(
        "--command",
        default=None,
        help="the extension command; default: the Python E5 extension",
    )
    parser.add_argument("--cwd", default=str(ROOT))
    parser.add_argument("--label", default="python")
    parser.add_argument("--pin-cpu", type=int, default=None, help="pin the app and the extension to one CPU")
    args = parser.parse_args()
    if args.command:
        command = shlex.split(args.command)
    else:
        command = [sys.executable, str(ROOT / "benchmarks" / "e5_extension.py")]
    if args.pin_cpu is not None:
        try:
            os.sched_setaffinity(0, {args.pin_cpu})
        except (AttributeError, OSError):
            pass
    result = asyncio.run(run(args.seconds, command, args.cwd, args.label))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
