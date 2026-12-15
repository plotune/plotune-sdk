# Plotune SDK 2.0

The Python SDK for **Plotune extensions, contract version 2**.  An extension is
a program that listens as a WebSocket server on `127.0.0.1`; Plotune Desk and
Bridge Web are the clients.  The contract defines every message; this SDK
implements the extension side and gives an extension a small API for signals,
settings, files, sinks and panels.

The same SDK is also written for Node.js in [`typescript/`](typescript/README.md) and
for Rust in [`rust/`](rust/README.md).  All three have the same features and pass
the same conformance suite; this page describes the Python one.

Version 1 of the contract is not supported.  See [MIGRATION.md](MIGRATION.md)
for the changes from SDK 1.0 and 0.1.21, and [RELEASE-NOTES.md](RELEASE-NOTES.md).

## Install

```bash
pip install plotune-sdk
```

Plotune Desk 1.x and extensions written for SDK 0.1.x need `pip install "plotune-sdk<1"`;
extensions written for SDK 1.0 need `pip install "plotune-sdk<2"` or the changes in MIGRATION.md.

### In the extension's folder (Arch, Debian, Ubuntu)

A system Python that is marked externally managed (PEP 668) refuses
`pip install`.  Make a virtual environment in the extension's folder instead:

```bash
python3 -m venv .venv
.venv/bin/pip install plotune-sdk
```

Desk does not take `.venv/bin/python` as the `run` command: it is a link to a
program outside the folder.  Start it from a script in the folder, `run.sh`:

```sh
#!/bin/sh
exec .venv/bin/python main.py
```

Make it executable (`chmod +x run.sh`) and set `"run": ["./run.sh"]` in
`plugin.json`.  `examples/panels/` is set up this way.  On Windows, keep
`"run": ["python", "main.py"]` with the SDK installed for that Python.

The runtime dependencies are `websockets` (the WebSocket server) and
`platformdirs` (the user's data folder).  Tests additionally use `pytest` and
`pytest-asyncio`.

## Quick start

```python
import asyncio
import time

from plotune_sdk import FormLayout, PlotuneRuntime

runtime = PlotuneRuntime("my-extension", persist_settings=True)

speed = runtime.signal("motor/speed", name="speed", group=["motor"], unit="rpm")


@runtime.on_settings
def form():
    layout = FormLayout()
    layout.add_tab("Source").add_text("host", "Host", default="127.0.0.1").add_number(
        "port", "Port", default=9000, min=1, max=65535
    )
    return layout


@runtime.on_settings_apply
def apply(values):
    # Raise InvalidSettings({"host": "Not reachable"}) to show a field error.
    pass


@runtime.on_connect
async def start(_session):
    runtime.set_status("running")
    asyncio.create_task(produce())


async def produce():
    while True:
        speed.push(1234.5, time.time())
        await asyncio.sleep(0.02)


if __name__ == "__main__":
    runtime.start()
```

`runtime.start()` reads the command line options the SDK owns and leaves the
rest for the extension:

| Option | Meaning |
|---|---|
| `--host HOST` | bind another address than `127.0.0.1` |
| `--port PORT` | method B: a fixed port; method A always binds port 0 |
| `--new-token` | method B: make a new token, the old one stops working |
| `--allow-origin ORIGIN` | add a development Origin (repeatable) |
| `--data-dir DIR` | the folder for the token and settings |

## Signals

```python
rpm = runtime.signal("motor/speed", name="speed", group=["motor"], unit="rpm")
gear = runtime.signal("motor/gear", group=["motor"], kind="enum", values={0: "Off", 1: "On"})
on = runtime.signal("motor/on", group=["motor"], kind="boolean")

rpm.push(1500.0)                  # now
rpm.push_at(1796700000.25, 1510)  # Unix seconds

# A producer that has a whole frame of values should use one call:
from array import array

times = array("d", [1796700000.25, 1796700000.251])
values = array("d", [1510.0, 1515.0])
rpm.push_many(times, values)
```

`push_many` accepts any two equal-length sequences.  A NumPy array is copied
through a fast path when NumPy is already installed; NumPy is not a
dependency.  Times are Unix seconds; a batch whose first time is older than
the last sample keeps only the newer part, and a time that goes back inside
one batch raises `ValueError`.

- `key` is stable across restarts; workspaces refer to it.  `name`, `group`
  (at most 8 levels), `unit` and `kind` (`number`, `boolean`, `enum`) describe
  the signal in the app's signal tree.
- A value of `None` is a gap.  Times must not go back; the SDK drops a sample
  whose time is older than the previous one.
- `runtime.remove_signal(key)` removes it and ends its subscription.
  `runtime.update_signal(key, ...)` removes and adds it with the same key in one
  message; the app gets a new signal id.
- `runtime.set_status("idle" | "connecting" | "running" | "error", message=None)`
  describes the extension's own device or server.  It is sent once after
  `signals` and on every change.

The extension sends samples only for the signals the app subscribed to, at
20 ms by default and never more often than every 10 ms.  A frame is sent at
least every 100 ms while there are samples.  The window is 8 MiB; when it is
full the SDK keeps at most one second of samples and drops the oldest.  The
`dropped` count travels in the next frame.

## Settings

The app draws the form in the extension's source configuration window; the
extension never draws an interface.

```python
from plotune_sdk import FormLayout, InvalidSettings

@runtime.on_settings
def form():
    layout = FormLayout()
    layout.add_tab("Connection").add_text("host", "Host").add_number(
        "port", "Port", default=9000, min=1, max=65535
    ).add_password("secret", "Secret")
    layout.add_tab("Input").add_combobox("mode", "Mode", options=["Slow", "Fast"]).add_checkbox(
        "auto", "Auto", default=True
    ).add_file("config", "Config", accept=["json"])
    layout.add_group("Tools").add_button("scan", "Scan")
    return layout


@runtime.on_settings_apply
def apply(values):
    if values["host"] == "invalid":
        raise InvalidSettings({"host": "Not reachable"})


@runtime.on_settings_action
def action(values, button):
    if button == "scan":
        return dict(values, host="found")
    raise InvalidSettings({button: "No such button"})
```

- The builder is the one of SDK 0.1.21: `add_tab`, `add_group`, `add_text`,
  `add_number`, `add_combobox`, `add_checkbox`, `add_file`, `add_button`, plus
  `add_password`.
- Defaults are values, not part of the schema.  Numbers are JSON numbers.
- A password is never sent back: the app sees `true` or `false`, sends a string
  to set it, `true` to keep it and `false` to remove it.
- A file field gives the handler a `FormFile` with a `read`/`read_all` method;
  the handle is valid until the answer.  Send a copy back by name with
  `{"name": "motor.dbc"}`.
- `settings.action` answers with a new schema and values; the button is one or
  two words and its key is the field key.
- `PlotuneRuntime(persist_settings=True)` saves the values after a successful
  apply.  `runtime.settings_values`, `runtime.save_settings()` and
  `runtime.load_settings()` are there when an extension wants to keep its own
  state.

## Files

An extension that advertises `files` gets a `file.open` request when the app
reads a format the extension owns.  The extension reads the bytes through the
app, never through a path:

```python
from plotune_sdk import FileRecording, FileSignal

@runtime.on_file
async def open_file(remote):
    header = await remote.read(0, 64)
    return FileRecording(
        started_at=..., duration=...,
        signals=[FileSignal("ch0", "ch0", group=["file"], unit="V")],
        sample_reader=lambda signal, start, end, maximum: read_range(signal, start, end, maximum),
    )
```

`sample_reader` returns `(time, value)` pairs in seconds from the start of the
recording.  The SDK sorts them and checks `max`; it never thins data out.

## Sinks

An extension that advertises `sinks` receives the app's Route signals:

```python
@runtime.on_sink
def open_sink(sink):
    async def on_batch(batch):
        for key, times, values in batch:
            ...
    sink.on_batch = on_batch
    sink.on_close = lambda: None
```

Batch values are in the sink's epoch; a non-finite value is a gap.

### Events

A sink can carry conditional events instead of samples.  The app opens it with
`"mode":"events"`; the SDK announces the `events` feature when an event handler
is registered (together with `sinks`).  No kind 4 frames arrive on such a sink.

```python
@runtime.on_event
def log_event(event):
    # event.sink, event.name, event.time (Unix seconds), event.values by signal key
    print(event.name, event.time, event.values)
```

The app sends `sink.event` notices with a name of 1..40 characters, a Unix time
and the values of the sink's signals at that time (keyed by the sink's signal
ids on the wire; the SDK gives you `values` by signal key and
`values_by_id`).  At most 50 events per second per sink; the app drops more.
A `sink.on_event` set by an `@runtime.on_sink` handler takes precedence over
the global `@runtime.on_event` handler.

## Panels

A panel is a live form that the extension describes and the app draws: pages,
sections, inputs (`number`, `slider`, `switch`, `choice`, `text`), displays
(`value`, `indicator`, `meter`, `pie`), buttons, links and signal zones.  The
extension sends no markup; the app decides the layout.

```python
from plotune_sdk import PlotuneRuntime, Refused, indicator

runtime = PlotuneRuntime("plotune-bench", name="Lab bench")
runtime.signal("motor/speed", name="speed", unit="rpm")

panel = runtime.panel("motor-tuning", "Motor tuning", icon="gauge")
page = panel.add_page("Tuning", columns=2)
page.add_section("Gains").add_number("kp", "Kp", default=0.8, min=0, max=10, step=0.01).add_choice(
    "mode", "Mode", options=[("pid", "PID"), ("open", "Open loop")], default="pid"
)
page.add_section("State").add_value("Speed", signal="motor/speed").add_indicator("state", "State").add_button(
    "clear", "Clear fault", confirm="ask"
).add_zone("max-temp", "Max temperature", kinds=["number"])


@panel.on_open
def opened(view):  # one open copy of the panel; views never share values
    view.update(actions={"clear": False})
    return {"state": indicator("good", "Run")}


@panel.on_set
def changed(view, key, value):
    if key == "mode" and motor_running():
        raise Refused("Motor must be stopped")
    return value  # the value now in effect


@panel.on_action
def pressed(view, action): ...


@panel.on_zone
def zone(view, key, sink):  # signals dropped on the zone arrive on a sink
    sink.on_batch = lambda batch: ...
```

- `view.update(values=..., actions=..., message=...)` sends only what changed;
  `panel.update(...)` does it for every open view.  Both are safe from any
  thread.  `message=None` clears the message.
- `on_close(view)` stops a view's work.  Views also end with the connection; the
  app opens them again after a reconnect.
- After changing the description, call `panel.changed()`: the `rev` goes up and
  the app opens the panel again.
- `runtime.notify(key, title, text, level="warning", actions=[("land", "Land now", "ask")])`
  shows a warning, `runtime.clear_notify(key)` withdraws it, and
  `@runtime.on_notify_action` receives `(key, action)`.
- `panels` is listed in `welcome` only when the app announced it; a panel that
  uses a component the app cannot draw opens empty with a short message.  With
  panels, up to 64 sinks are open.
- Settings forms may use `add_switch`, `add_choice` and `add_slider`.  Apps
  without panels get a checkbox, a combobox (of the labels) and a number field;
  the SDK converts the values back.

`examples/panels/` is a complete extension with one panel.

## Connection methods

**Method A, started by Desk.**  Desk reads `plugin.json`, starts `run` in the
extension's folder and puts a token in `PLOTUNE_EXTENSION_TOKEN`.  The extension
binds port 0, prints one line to stdout once it accepts connections:

```json
{"plotune":"extension","contract":2,"port":43121}
```

and exits at end of file on stdin.  It is restarted by Desk after 1, 5 and 30 s
when it exits by itself.

**Method B, started by the user.**  Without the environment token the
extension makes a token on its first start and keeps it in the user's data
folder with mode 0600.  It prints its address to the terminal:

```text
ws://127.0.0.1:43120/plotune/v2#token=<token>
```

The user pastes that address once, when adding the source.  The app removes the
fragment before it opens the socket.  `--new-token` makes a new token; the old
one stops working.

## Conformance suite

The repository ships a conformance suite that plays the app side and checks the
MUSTs of contract version 2:

```bash
plotune-conformance --command "python main.py"
# or
python -m plotune_sdk.conformance --command "python main.py" --full
```

It starts the extension the way Desk does, runs the checks and adds an exit code
of 1 for a failed MUST.  Checks for a feature the extension does not advertise
are skipped.  Use `--full` for the 8 MiB text and 4 MiB binary limit checks, and
`--replay FILE` to play a contract transcript such as `examples/panels.ndjson`.
The suite is also an importable client: `plotune_sdk.conformance.AppClient`.

## Examples

Each example is a different extension, one per language:

- `examples/panels/` (Python) — a simulated motor with one panel, a zone and a warning.
- `examples/webhook-receiver/` (TypeScript) — JSON posted to a local HTTP endpoint becomes live signals.
- `examples/fft-analyzer/` (Rust) — the spectrum of a dropped or routed signal as live signals.
- `benchmarks/e5_live.py` — the 1,000-signal measurement of assumption E5.

### Marketplace packages

The three examples are Plotune's first marketplace extensions (`plotune-motor-sim`, `plotune-webhook`,
`plotune-fft`). `scripts/package-extensions.sh` builds them into `dist/extensions/`: one zip per platform with
`plugin.json` at the root and everything `run` needs inside. The Rust one is a native program for Linux and
Windows; the Python one carries the SDK and its dependencies beside `main.py` (needs Python 3.10+ on PATH); the
TypeScript one carries them in `node_modules` (needs Node 22.18+ on PATH). Their version is the one in each
`plugin.json`, on the shared Plotune tag line.

Releasing them is done by hand, with no workflow:

```bash
scripts/package-extensions.sh
git tag extensions-2.0.7 && git push origin extensions-2.0.7
gh release create extensions-2.0.7 dist/extensions/*.zip --title "Extensions 2.0.7"
```

The tag starts with `extensions-`, not `v`, so it does not start the PyPI release. Then the catalog is updated
in the Plotune repository with `products/bridge-web/scripts/extensions/publish.mjs plotune/plotune-sdk
extensions-2.0.7`.

## License

Apache 2.0.
