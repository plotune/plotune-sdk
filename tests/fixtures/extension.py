"""A small extension used by the SDK tests and the conformance self-test.

It offers every feature so the conformance suite can exercise all of them.
"""

from __future__ import annotations

import asyncio
import math
import os
import time

from plotune_sdk import FileRecording, FileSignal, FormLayout, InvalidSettings, PlotuneRuntime

runtime = PlotuneRuntime(ext_name="plotune-conformance-fixture")

speed = runtime.signal("motor/speed", name="speed", group=["motor"], unit="rpm", kind="number")
temperature = runtime.signal("motor/temperature", name="temperature", group=["motor"], unit="C", kind="number")
gear = runtime.signal(
    "motor/gear",
    name="gear",
    group=["motor"],
    kind="enum",
    values={0: "Off", 1: "On", 2: "Reverse"},
)
enabled = runtime.signal("motor/enabled", name="enabled", group=["motor"], kind="boolean")

_streaming = False
_last_apply = {}


@runtime.on_connect
async def start_stream(_session):
    global _streaming
    if _streaming:
        return
    _streaming = True
    asyncio.create_task(_stream())


async def _stream():
    phase = 0.0
    while True:
        now = time.time()
        phase += 0.02
        speed.push(1000.0 + 100.0 * math.sin(phase), now)
        temperature.push(40.0 + 5.0 * math.sin(phase / 3.0), now)
        gear.push(0 if math.sin(phase) < 0 else 1, now)
        enabled.push(1 if math.sin(phase / 2.0) > -0.5 else 0, now)
        await asyncio.sleep(0.02)


@runtime.on_settings
async def form(_data=None):
    if os.environ.get("PLOTUNE_TEST_SLOW_SETTINGS") == "1":
        await asyncio.sleep(5)
    layout = FormLayout()
    layout.add_tab("Connection").add_text("host", "Host", default="127.0.0.1").add_number(
        "port", "Port", default=9000, min_val=1, max_val=65535
    ).add_password("secret", "Secret")
    layout.add_tab("Options").add_combobox("mode", "Mode", options=["Slow", "Fast"], default="Fast").add_checkbox(
        "auto", "Auto", default=True
    ).add_file("config", "Config", accept=["json"])
    layout.add_group("Tools").add_text("last_scan", "Last scan").add_button("scan", "Scan")
    return layout


@runtime.on_settings_apply
def apply(values):
    if values.get("host") == "invalid":
        raise InvalidSettings({"host": "Not reachable"})
    _last_apply.clear()
    _last_apply.update(values)


@runtime.on_settings_action
def action(values, button):
    if button != "scan":
        raise InvalidSettings({"scan": "Unknown"})
    values = dict(values)
    values["last_scan"] = f"{time.time():.3f}"
    return values


@runtime.on_file
async def open_file(remote):
    # Exercise file.read: read a small header before answering.
    if remote.size:
        header = await remote.read(0, min(8, remote.size))
        assert len(header) == min(8, remote.size)
    duration = 10.0
    signals = [
        FileSignal("ch0", "ch0", group=["file"], unit="V", kind="number", count=1001),
        FileSignal("ch1", "ch1", group=["file"], unit="V", kind="number", count=1001),
    ]

    def samples(signal, start, end, maximum):
        rows = []
        for index in range(1001):
            when = index * 0.01
            if when < start or when > end:
                continue
            value = math.sin(when * 6.28) + (0.0 if signal.key == "ch0" else 1.0)
            rows.append((when, value))
        return rows

    return FileRecording(signals=signals, started_at=time.time() - duration, duration=duration, sample_reader=samples)


@runtime.on_sink
def open_sink(sink):
    async def on_batch(batch):
        sink.dropped = sum(1 for _ in batch)

    sink.on_batch = on_batch
    sink.on_close = lambda: None


EVENTS = []


@runtime.on_event
def on_event(event):
    EVENTS.append(event)


runtime.set_status("running")

if __name__ == "__main__":
    runtime.start()
