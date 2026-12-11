"""The extension side of the E5 benchmark: 1,000 signals at 1 kHz."""

from __future__ import annotations

import asyncio
import cProfile
import math
import os
import time
from array import array

from plotune_sdk import PlotuneRuntime

SIGNAL_COUNT = 1000
SAMPLES_PER_FRAME = 20
FRAME_SECONDS = 0.02

runtime = PlotuneRuntime(ext_name="plotune-e5")
signals = [runtime.signal(f"e5/s{index:04d}", group=["e5"]) for index in range(SIGNAL_COUNT)]
_started = False
_PROFILE_PATH = os.environ.get("E5_PROFILE_OUT")
_PROFILE_SECONDS = float(os.environ.get("E5_PROFILE_SECONDS", "5"))
_profiler = cProfile.Profile() if _PROFILE_PATH else None
_profiled = False


@runtime.on_connect
async def start(_session):
    global _started, _profiled
    runtime.set_status("running")
    if _started:
        return
    _started = True
    asyncio.create_task(produce())
    if _profiler is not None and not _profiled:
        _profiled = True
        _profiler.enable()
        asyncio.get_running_loop().call_later(_PROFILE_SECONDS, _finish_profile)


def _finish_profile():
    if _profiler is not None:
        _profiler.disable()
        _profiler.dump_stats(_PROFILE_PATH)


async def produce():
    sequence = 0
    offsets = [sample * 0.001 for sample in range(SAMPLES_PER_FRAME)]
    frame_time = time.time()
    next_deadline = time.monotonic()
    while True:
        times = array("d", (frame_time + offset for offset in offsets))
        for index, signal in enumerate(signals):
            phase = sequence * 0.01 + index * 0.0001
            values = array("d", (math.sin(2 * math.pi * (phase + offset)) for offset in offsets))
            signal.push_many(times, values)
            if index % 100 == 99:
                await asyncio.sleep(0)
        sequence += 1
        frame_time += FRAME_SECONDS
        next_deadline += FRAME_SECONDS
        delay = next_deadline - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        else:
            # The producer could not keep up; yield and continue.
            await asyncio.sleep(0)


if __name__ == "__main__":
    runtime.start()
