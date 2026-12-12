"""The "Lab bench" extension of the contract's examples/panels.ndjson.

It answers exactly what the transcript expects, so the replay compares every
message.  examples/panels/ is the readable example.
"""

from __future__ import annotations

import asyncio

from plotune_sdk import PlotuneRuntime, Refused, indicator

runtime = PlotuneRuntime("plotune-bench", name="Lab bench", version="1.0.0")
runtime.signal("motor/speed", name="speed", group=["motor"], unit="rpm")

panel = runtime.panel("motor-tuning", "Motor tuning", description="PID gains, speed target", icon="gauge")
panel.rev = 3
page = panel.add_page("Tuning", columns=2)
page.add_section("Gains", columns=2).add_number(
    "kp", "Kp", default=0.8, min=0, max=10, step=0.01, presets=[0.5, 1]
).add_slider("target", "Target speed", default=1200, min=0, max=3000, step=10, unit="rpm", confirm="none").add_switch(
    "enable", "Enable", default=False, confirm="arm"
).add_choice(
    "mode", "Mode", options=[("pid", "PID"), ("open", "Open loop")], default="pid"
).add_text(
    "note", "Note", default="", max_length=64
)
page.add_section("State").add_value("Speed", signal="motor/speed").add_indicator("state", "State").add_meter(
    "Load", key="load", min=0, max=100
).add_pie("time", "Time in mode").add_button("clear", "Clear fault", confirm="ask").add_link(
    "Bench console", "https://bench.example.com/"
).add_zone(
    "max-temp", "Max temperature", kinds=["number"], count=1
)


@panel.on_open
def opened(view):
    async def board():
        await asyncio.sleep(0.05)
        view.update(values={"load": 47}, message="Waiting for the board")

    asyncio.get_running_loop().create_task(board())
    view.update(actions={"clear": {"enabled": False, "reason": "No fault"}})
    return {
        "state": indicator("good", "Run"),
        "load": 42,
        "time": [{"label": "Auto", "value": 42}, {"label": "Manual", "value": 8}],
    }


@panel.on_set
def changed(view, key, value):
    if key == "mode":
        view.update(values={"state": indicator("bad", "Fault")}, actions={"clear": True}, message=None)
        raise Refused("Motor must be stopped")
    return value


@panel.on_zone
def zone(view, key, sink):
    sink.on_batch = lambda batch: None
    runtime.notify("bat", "Battery critical", "Battery at 18 % and falling.", actions=[("land", "Land now", "ask")])


@runtime.on_notify_action
def warning_action(key, action):
    runtime.clear_notify(key)


if __name__ == "__main__":
    runtime.start()
