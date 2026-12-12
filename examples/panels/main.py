"""A simulated motor with one panel, on plotune-sdk 2.0.

The panel sets the target speed and the mode, shows the speed signal, the load
and the state, stops the motor, and takes a temperature signal from the app on
its zone: above the limit it raises a warning with a "Stop motor" action.
"""

from __future__ import annotations

import asyncio
import random
import time

from plotune_sdk import PlotuneRuntime, Refused, indicator

runtime = PlotuneRuntime("plotune-motor-sim", name="Motor simulator", version="1.0.0")
speed = runtime.signal("motor/speed", name="speed", group=["motor"], unit="rpm")

state = {"target": 1200.0, "enable": False, "mode": "pid", "limit": 80.0, "speed": 0.0}

panel = runtime.panel("motor", "Motor", description="Target speed and state", icon="gauge")
page = panel.add_page("Motor", columns=2)
page.add_section("Control").add_slider(
    "target", "Target speed", default=state["target"], min=0, max=3000, step=10, unit="rpm"
).add_switch("enable", "Run", default=False, confirm="arm").add_choice(
    "mode", "Mode", options=[("pid", "PID"), ("open", "Open loop")], default="pid"
).add_number(
    "limit", "Temperature limit", default=state["limit"], min=20, max=150, unit="C"
)
page.add_section("State").add_value("Speed", signal="motor/speed").add_meter(
    "Load", key="load", min=0, max=100
).add_indicator("state", "State").add_button("stop", "Stop", confirm="ask").add_zone(
    "temp", "Temperature", kinds=["number"], count=1
)


def _state_value():
    return indicator("good", "Run") if state["enable"] else indicator("neutral", "Stopped")


@panel.on_open
def opened(view):
    view.update(actions={"stop": state["enable"]})
    return {key: state[key] for key in ("target", "enable", "mode", "limit")} | {"state": _state_value(), "load": 0}


@panel.on_set
def changed(view, key, value):
    if key == "mode" and state["enable"]:
        raise Refused("Stop the motor first")
    state[key] = value
    if key == "enable":
        panel.update(values={"state": _state_value()}, actions={"stop": value})
    return value


@panel.on_action
def pressed(view, action):
    if action == "stop":
        _stop()


@panel.on_zone
def temperature(view, key, sink):
    def on_batch(batch):
        for _key, _times, values in batch:
            if values and values[-1] > state["limit"]:
                runtime.notify(
                    "hot",
                    "Motor hot",
                    f"Temperature {values[-1]:.0f} C is over the limit.",
                    actions=[("stop", "Stop motor", "ask")],
                )

    sink.on_batch = on_batch


@runtime.on_notify_action
def warning_action(key, action):
    if action == "stop":
        _stop()
    runtime.clear_notify(key)


def _stop():
    state["enable"] = False
    panel.update(values={"enable": False, "state": _state_value()}, actions={"stop": False})


@runtime.on_connect
async def start(_session):
    if not getattr(start, "running", False):
        start.running = True
        asyncio.create_task(_simulate())


async def _simulate():
    while True:
        goal = state["target"] if state["enable"] else 0.0
        state["speed"] += (goal - state["speed"]) * 0.05 + random.uniform(-2, 2)
        state["speed"] = max(state["speed"], 0.0)
        speed.push(state["speed"], time.time())
        panel.update(values={"load": round(min(100.0, state["speed"] / 30.0))})
        await asyncio.sleep(0.2)


runtime.set_status("running")

if __name__ == "__main__":
    runtime.start()
