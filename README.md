# Plotune SDK 1.0

The Python SDK for **Plotune extensions, contract version 2**.  An extension is
a program that listens as a WebSocket server on `127.0.0.1`; Plotune Desk and
Bridge Web are the clients.  The contract defines every message; this SDK
implements the extension side and gives an extension a small API for signals,
settings, files and sinks.

Version 1 of the contract is not supported.  See [MIGRATION.md](MIGRATION.md)
for the changes from SDK 0.1.21 and [RELEASE-NOTES.md](RELEASE-NOTES.md).

## Install

```bash
pip install plotune-sdk
```

Plotune Desk 1.x and extensions written for SDK 0.1.x need `pip install "plotune-sdk<1"`.

The runtime dependencies are `websockets` (the WebSocket server) and
`platformdirs` (the user's data folder).  Tests additionally use `pytest` and
`pytest-asyncio`.

## Quick start

```python
import asyncio
import time

from plotune_sdk import FormLayout, PlotuneRuntime

runtime = PlotuneRuntime(ext_name="my-extension", persist_settings=True)

speed = runtime.signal("motor/speed", name="speed", group=["motor"], unit="rpm")


@runtime.on_settings
def form():
    layout = FormLayout()
    layout.add_tab("Source").add_text("host", "Host", default="127.0.0.1").add_number(
        "port", "Port", default=9000, min_val=1, max_val=65535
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
        "port", "Port", default=9000, min_val=1, max_val=65535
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
are skipped.  Use `--full` for the 8 MiB text and 4 MiB binary limit checks.  The
suite is also an importable client: `plotune_sdk.conformance.AppClient`.

## Examples

- `examples/sandbox/` — the Sandbox generator on SDK 1.0 (signals and settings).
- `examples/rust-live/` — a minimal live source in Rust, no SDK.
- `benchmarks/e5_live.py` — the 1,000-signal measurement of assumption E5.

## License

Apache 2.0.
