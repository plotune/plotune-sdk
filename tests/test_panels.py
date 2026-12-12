"""Panels (contract section 14), one test per item of the SDK's part."""

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from plotune_sdk import FormLayout, PlotuneRuntime, Refused, indicator
from plotune_sdk.contract import PANEL_COMPONENTS, WINDOW_MIN
from plotune_sdk.crypto import new_token
from plotune_sdk.errors import RequestError
from plotune_sdk.panels import validate_layout
from plotune_sdk.server import Session

HERE = Path(__file__).resolve().parent
BENCH = HERE / "fixtures" / "panels_bench.py"
TRANSCRIPT = HERE / "contract" / "panels.ndjson"


class FakeWebSocket:
    def __init__(self):
        self.sent = []
        self.close_code = None

    async def send(self, data):
        self.sent.append(data)

    async def close(self, code=1000, reason=""):
        self.close_code = code

    def messages(self, kind=None):
        found = [json.loads(item) for item in self.sent if isinstance(item, str)]
        return [message for message in found if kind is None or message.get("type") == kind]


def make_runtime():
    runtime = PlotuneRuntime("panels-test")
    panel = runtime.panel("motor", "Motor", description="Gains", icon="gauge")
    page = panel.add_page("Tuning")
    page.add_section("Gains").add_number("kp", "Kp", default=0.8, min=0, max=10).add_switch(
        "enable", "Enable", default=False
    ).add_choice("mode", "Mode", options=[("pid", "PID"), ("open", "Open")], default="pid").add_text(
        "note", "Note", max_length=8
    )
    page.add_section("State").add_indicator("state", "State").add_button("clear", "Clear").add_zone(
        "temp", "Temperature", kinds=["number"], count=2
    )
    return runtime, panel


def make_session(runtime, panels=True, components=PANEL_COMPONENTS):
    websocket = FakeWebSocket()
    session = Session(runtime, websocket, new_token())
    hello = {"features": ["panels"], "panels": {"components": list(components)}} if panels else {}
    session.agree_features(hello)
    return session, websocket


def answer(websocket, request_id):
    for message in websocket.messages():
        if message.get("re") == request_id:
            return message
    raise AssertionError(f"no answer to {request_id}")


async def request(session, message):
    try:
        await session._dispatch(message)
    except RequestError as exc:
        return {"type": "error", "re": message["id"], "code": exc.code, "message": exc.message}
    return answer(session.ws, message["id"])


async def open_view(session, view=7, request_id=2, panel="motor"):
    return await request(session, {"type": "panel.open", "id": request_id, "panel": panel, "view": view})


# 1. hello.features / welcome.features / components
def test_panels_are_listed_only_when_the_app_sent_them():
    runtime, _ = make_runtime()
    assert "panels" in runtime.features
    with_panels, _ = make_session(runtime, panels=True)
    assert with_panels.features == ["signals", "sinks", "panels"]
    assert with_panels.sinks.limit == 64
    without, _ = make_session(runtime, panels=False)
    assert without.features == ["signals"]
    assert without.sinks.limit == 8


@pytest.mark.asyncio
async def test_a_panel_with_a_missing_component_says_so():
    runtime, _ = make_runtime()
    session, websocket = make_session(runtime, components=["page", "section", "number"])
    ok = await open_view(session)
    assert ok["type"] == "ok"
    assert ok["layout"] == [{"type": "page", "items": []}]
    assert ok["message"].startswith("Needs a newer app:")
    assert len(ok["message"]) <= 64
    error = await request(session, {"type": "panel.set", "id": 3, "view": 7, "field": "kp", "value": 1})
    assert error["code"] == "not_found"


# 2. description, open, update, set, action, close
def test_the_description_is_valid_and_limited():
    _, panel = make_runtime()
    validate_layout(panel.layout(), PANEL_COMPONENTS)
    assert panel.summary() == {"key": "motor", "title": "Motor", "description": "Gains", "icon": "gauge", "rev": 0}
    with pytest.raises(ValueError):
        panel.add_page("Two").add_number("kp", "Again")  # a key is unique in the panel
    with pytest.raises(ValueError):
        panel.add_page("X" * 41)
    with pytest.raises(ValueError):
        panel.add_page().add_link("Docs", "http://example.com/")
    with pytest.raises(ValueError):
        panel.add_page().add_indicator("Bad Key", "State")
    with pytest.raises(ValueError):
        panel.add_page().add_meter("Load")  # needs a key or a signal


@pytest.mark.asyncio
async def test_open_answers_rev_layout_values_actions_and_message():
    runtime, panel = make_runtime()
    panel.rev = 4

    @panel.on_open
    def opened(view):
        view.update(actions={"clear": {"enabled": False, "reason": "No fault"}}, message="Waiting")
        return {"state": indicator("good", "Run")}

    session, websocket = make_session(runtime)
    ok = await open_view(session)
    assert ok["rev"] == 4
    assert ok["layout"] == panel.layout()
    assert ok["values"] == {"kp": 0.8, "enable": False, "mode": "pid", "state": {"tone": "good", "text": "Run"}}
    assert ok["actions"] == {"clear": {"enabled": False, "reason": "No fault"}}
    assert ok["message"] == "Waiting"
    # Values set while opening travel in the answer, not as panel.update.
    await asyncio.sleep(0)
    assert websocket.messages("panel.update") == []
    error = await open_view(session, request_id=3)
    assert error["code"] == "bad_request"  # a view number is not reused
    error = await open_view(session, view=8, request_id=4, panel="nope")
    assert error["code"] == "not_found"


@pytest.mark.asyncio
async def test_update_sends_only_changed_keys_per_view():
    runtime, panel = make_runtime()
    session, websocket = make_session(runtime)
    runtime._active_session = session
    await open_view(session, view=7, request_id=2)
    await open_view(session, view=8, request_id=3)
    first, second = session.views[7], session.views[8]
    first.update(values={"kp": 0.8, "state": indicator("bad", "Fault")}, message="Board lost")
    first.update(values={"kp": 0.8})  # nothing changed: nothing sent
    second.update(message=None)  # no message yet: nothing sent
    await asyncio.sleep(0.01)
    updates = websocket.messages("panel.update")
    assert updates == [
        {
            "type": "panel.update",
            "view": 7,
            "values": {"state": {"tone": "bad", "text": "Fault"}},
            "message": "Board lost",
        }
    ]
    assert "state" not in second.values  # views never mix
    panel.update(actions={"clear": True})
    await asyncio.sleep(0.01)
    assert [m["view"] for m in websocket.messages("panel.update")[1:]] == [7, 8]
    first.update(message=None)
    await asyncio.sleep(0.01)
    assert websocket.messages("panel.update")[-1] == {"type": "panel.update", "view": 7, "message": None}
    with pytest.raises(ValueError):
        first.update(values={"state": {"tone": "pink", "text": "x"}})
    with pytest.raises(ValueError):
        first.update(actions={"nope": True})


@pytest.mark.asyncio
async def test_set_returns_the_value_in_effect_or_refused():
    runtime, panel = make_runtime()
    seen = []

    @panel.on_set
    def changed(view, key, value):
        seen.append((view.id, key, value))
        if key == "mode":
            raise Refused("Motor must be stopped")
        if key == "kp":
            return round(value, 1)
        return None

    session, _ = make_session(runtime)
    await open_view(session)
    ok = await request(session, {"type": "panel.set", "id": 3, "view": 7, "field": "kp", "value": 0.81})
    assert ok == {"type": "ok", "re": 3, "value": 0.8}
    ok = await request(session, {"type": "panel.set", "id": 4, "view": 7, "field": "enable", "value": True})
    assert ok["value"] is True and session.views[7].values["enable"] is True
    refused = await request(session, {"type": "panel.set", "id": 5, "view": 7, "field": "mode", "value": "open"})
    assert refused["code"] == "refused" and refused["message"] == "Motor must be stopped"
    assert session.views[7].values["mode"] == "pid"
    for field, value in (("kp", 11), ("kp", True), ("enable", 1), ("mode", "x"), ("note", "123456789")):
        bad = await request(session, {"type": "panel.set", "id": 6, "view": 7, "field": field, "value": value})
        assert bad["code"] == "bad_request", (field, value)
    missing = await request(session, {"type": "panel.set", "id": 7, "view": 7, "field": "state", "value": 1})
    assert missing["code"] == "not_found"
    assert seen == [(7, "kp", 0.81), (7, "enable", True), (7, "mode", "open")]


@pytest.mark.asyncio
async def test_action_runs_the_handler_and_refuses_a_disabled_button():
    runtime, panel = make_runtime()
    pressed = []
    panel.on_action(lambda view, action: pressed.append(action))
    session, _ = make_session(runtime)
    await open_view(session)
    ok = await request(session, {"type": "panel.action", "id": 3, "view": 7, "action": "clear"})
    assert ok == {"type": "ok", "re": 3}
    session.views[7].update(actions={"clear": {"enabled": False, "reason": "No fault"}})
    refused = await request(session, {"type": "panel.action", "id": 4, "view": 7, "action": "clear"})
    assert refused["code"] == "refused" and refused["message"] == "No fault"
    missing = await request(session, {"type": "panel.action", "id": 5, "view": 7, "action": "nope"})
    assert missing["code"] == "not_found"
    assert pressed == ["clear"]


@pytest.mark.asyncio
async def test_close_stops_the_view_and_views_end_with_the_connection():
    runtime, panel = make_runtime()
    closed = []
    panel.on_close(lambda view: closed.append(view.id))
    session, websocket = make_session(runtime)
    await open_view(session, view=7, request_id=2)
    await open_view(session, view=8, request_id=3)
    view = session.views[7]
    await session._on_notice({"type": "panel.close", "view": 7})
    await session._on_notice({"type": "panel.close", "view": 99})  # unknown views are ignored
    assert closed == [7] and view.closed
    view.update(values={"kp": 1.0})
    await asyncio.sleep(0.01)
    assert websocket.messages("panel.update") == []
    gone = await request(session, {"type": "panel.set", "id": 4, "view": 7, "field": "kp", "value": 1})
    assert gone["code"] == "not_found"
    await session.cleanup()
    assert closed == [7, 8]


@pytest.mark.asyncio
async def test_a_rev_change_sends_the_panels_notice_again():
    runtime, panel = make_runtime()
    session, websocket = make_session(runtime)
    session.welcome_sent = session.status_ready = True
    runtime._active_session = session
    runtime._loop = asyncio.get_running_loop()
    panel.changed()
    await asyncio.sleep(0.01)
    notices = websocket.messages("panels")
    assert notices[-1]["panels"][0]["rev"] == 1


# 3. zones
def zone_open(sink=1, view=7, key="temp", signals=None, request_id=10):
    return {
        "type": "sink.open",
        "id": request_id,
        "sink": sink,
        "epoch": time.time(),
        "window": WINDOW_MIN,
        "zone": {"view": view, "key": key},
        "signals": signals or [{"id": 1, "key": "zone:temp/1", "name": "maxCellTemp", "unit": "C", "kind": "number"}],
    }


@pytest.mark.asyncio
async def test_a_zone_sink_goes_to_the_panels_zone_handler():
    runtime, panel = make_runtime()
    routed = []

    @panel.on_zone
    def zone(view, key, sink):
        routed.append((view.id, key, sink.id))
        return lambda batch: None

    session, _ = make_session(runtime)
    await open_view(session)
    ok = await request(session, zone_open())
    assert ok == {"type": "ok", "re": 10}
    assert routed == [(7, "temp", 1)]
    assert session.views[7].sinks["temp"].zone == "temp"
    for message, code in (
        (zone_open(sink=2, view=99), "not_found"),
        (zone_open(sink=3, key="nope"), "not_found"),
        (zone_open(sink=4, signals=[{"id": 1, "key": "zone:temp/1", "name": "a", "kind": "boolean"}]), "bad_request"),
    ):
        assert (await request(session, message))["code"] == code
    closed = await request(session, {"type": "sink.close", "id": 11, "sink": 1})
    assert closed["type"] == "ok" and "temp" not in session.views[7].sinks


@pytest.mark.asyncio
async def test_a_zone_without_panels_or_handler_is_refused():
    runtime, _ = make_runtime()
    session, _ = make_session(runtime)
    await open_view(session)
    assert (await request(session, zone_open()))["code"] == "not_supported"


@pytest.mark.asyncio
async def test_64_sinks_with_panels():
    runtime, panel = make_runtime()
    runtime.on_sink(lambda sink: (lambda batch: None))
    session, _ = make_session(runtime)
    plain = dict(zone_open())
    plain.pop("zone")
    for number in range(1, 65):
        ok = await request(session, dict(plain, sink=number, id=100 + number))
        assert ok["type"] == "ok", number
    over = await request(session, dict(plain, sink=65, id=200))
    assert over["code"] == "too_large"


# 4. notify
@pytest.mark.asyncio
async def test_notify_clear_and_notify_action():
    runtime, _ = make_runtime()
    actions = []

    @runtime.on_notify_action
    def warning_action(key, action):
        if action == "wait":
            raise Refused("Not now")
        actions.append((key, action))

    session, websocket = make_session(runtime)
    runtime._active_session = session
    runtime._loop = asyncio.get_running_loop()
    session.welcome_sent = True
    runtime.notify(
        "bat",
        "Battery critical",
        "Battery at 18 %",
        level="critical",
        actions=[("land", "Land now", "ask"), ("wait", "Wait")],
    )
    await asyncio.sleep(0.01)
    assert websocket.messages("notify")[-1] == {
        "type": "notify",
        "key": "bat",
        "level": "critical",
        "title": "Battery critical",
        "text": "Battery at 18 %",
        "actions": [{"key": "land", "label": "Land now", "confirm": "ask"}, {"key": "wait", "label": "Wait"}],
    }
    ok = await request(session, {"type": "notify.action", "id": 3, "key": "bat", "action": "land"})
    assert ok["type"] == "ok" and actions == [("bat", "land")]
    refused = await request(session, {"type": "notify.action", "id": 4, "key": "bat", "action": "wait"})
    assert refused["code"] == "refused"
    runtime.clear_notify("bat")
    await asyncio.sleep(0.01)
    assert websocket.messages("notify")[-1] == {"type": "notify", "key": "bat", "clear": True}
    gone = await request(session, {"type": "notify.action", "id": 5, "key": "bat", "action": "land"})
    assert gone["code"] == "not_found"
    with pytest.raises(ValueError):
        runtime.notify("bat", "T", "x" * 121)
    with pytest.raises(ValueError):
        runtime.notify("bat", "T", "x", actions=[("a", "A")] * 4)


@pytest.mark.asyncio
async def test_notify_is_not_sent_without_panels():
    runtime, _ = make_runtime()
    session, websocket = make_session(runtime, panels=False)
    session.welcome_sent = True
    await session.send_notify({"type": "notify", "key": "bat", "clear": True})
    assert websocket.messages("notify") == []


# 5. settings: switch, choice, slider only after the app announced panels
def settings_runtime():
    runtime = PlotuneRuntime("settings-panels-test")

    @runtime.on_settings
    def form():
        layout = FormLayout()
        layout.add_tab("Motor").add_switch("enable", "Enable").add_choice(
            "mode", "Mode", options=[(1, "PID"), (2, "Open loop")]
        ).add_slider("target", "Target", min=0, max=100)
        return layout

    return runtime


@pytest.mark.asyncio
async def test_settings_use_the_new_names_only_with_panels():
    runtime = settings_runtime()
    session, _ = make_session(runtime, panels=True)
    schema, values = await runtime.settings_payload(session)
    assert [schema["fields"][key]["type"] for key in ("enable", "mode", "target")] == ["switch", "choice", "slider"]
    assert values == {"enable": False, "mode": 1, "target": 0}
    old, _ = make_session(runtime, panels=False)
    schema, values = await runtime.settings_payload(old)
    assert [schema["fields"][key]["type"] for key in ("enable", "mode", "target")] == ["checkbox", "combobox", "number"]
    assert schema["fields"]["mode"]["options"] == ["PID", "Open loop"]
    assert values["mode"] == "PID"
    schema, values = await runtime.apply_settings({"enable": True, "mode": "Open loop", "target": 50}, old, None)
    assert values == {"enable": True, "mode": "Open loop", "target": 50}
    assert runtime.settings_values["mode"] == 2
    with pytest.raises(RequestError) as error:
        await runtime.apply_settings({"mode": 3}, session, None)
    assert error.value.code == "invalid_settings"


# 6. the contract's transcript and the conformance suite
def run_conformance(command, *extra):
    return subprocess.run(
        [sys.executable, "-m", "plotune_sdk.conformance", "--command", command, *extra],
        cwd=str(HERE / "fixtures"),
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_the_conformance_suite_replays_the_panels_transcript():
    process = run_conformance(f"{sys.executable} {BENCH}", "--replay", str(TRANSCRIPT))
    assert process.returncode == 0, process.stdout + process.stderr
    assert "PASS replay panels.ndjson" in process.stdout
    assert "PASS panels -" in process.stdout


def test_the_replay_fails_on_a_difference(tmp_path):
    changed = tmp_path / "panels.ndjson"
    changed.write_text(TRANSCRIPT.read_text().replace("Motor must be stopped", "Motor must stop"))
    process = run_conformance(f"{sys.executable} {BENCH}", "--replay", str(changed))
    assert process.returncode == 1
    assert "FAIL replay panels.ndjson" in process.stdout


def test_the_panels_example_passes_the_conformance_suite():
    example = HERE.parent / "examples" / "panels" / "main.py"
    process = run_conformance(f"{sys.executable} {example}")
    assert process.returncode == 0, process.stdout + process.stderr
    assert "PASS panels -" in process.stdout
