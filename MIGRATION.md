# Migration

## From SDK 1.0 to 2.0.5

SDK 2.0.5 (the Plotune project-wide release tag) adds panels (contract section 14) and cleans up the 1.0 API.  The wire
is the same contract version 2: an app that spoke to a 1.0 extension speaks to a
2.0 extension unchanged.  Only Python source changes.  These are all the
breaking changes:

| 1.0 | 2.0 | Why |
|---|---|---|
| `PlotuneRuntime(ext_name=..., config={...}, extension={...})` | `PlotuneRuntime(extension_id, name=..., version=...)`; each falls back to `plugin.json` | three ways to name the extension, and `ext_name` was really the id; an extension without an id now fails at start instead of being called `default-extension` |
| `PlotuneRuntime(core_url=..., tray_icon=...)` accepted and ignored | removed | leftovers of SDK 0.1.21; contract 2 has no Core and no tray |
| `add_number(..., min_val=..., max_val=...)` | `add_number(..., min=..., max=...)` | the contract's names, the same as `add_slider` and the panel inputs |
| `add_number(default="100")` converted a string | a number only | contract 6: numbers are JSON numbers |
| `add_checkbox(..., required=...)`, `add_button(..., action=...)` accepted and ignored | removed | contract 6 has neither; a silently ignored argument hides a mistake |
| `@runtime.on_settings` called with one argument (`None`) | called with no argument: `def form():` | the argument only existed for 0.1.21 handlers |
| `runtime.add_signal(...)` | `runtime.signal(...)` | one name for one call |
| `from plotune_sdk import AVAILABLE_PORT` | `from plotune_sdk.utils import get_free_port` | `AVAILABLE_PORT` bound a socket at import time, and the port could be taken by the time it was used |
| `plotune_sdk.src.runtime`, `plotune_sdk.src.forms`, `plotune_sdk.src.server` | `from plotune_sdk import PlotuneRuntime, FormLayout` | compatibility modules for 0.1.21 imports |

A 1.0 extension usually needs only this:

```python
# 1.0
runtime = PlotuneRuntime(ext_name="my-extension")
layout.add_tab("Source").add_number("port", "Port", default=9000, min_val=1, max_val=65535)

@runtime.on_settings
def form(_data=None): ...

# 2.0
runtime = PlotuneRuntime("my-extension")
layout.add_tab("Source").add_number("port", "Port", default=9000, min=1, max=65535)

@runtime.on_settings
def form(): ...
```

New in 2.0, nothing to change for it:

- `runtime.panel(...)`, `Panel`, `View`, `Refused`, `indicator`: panels; see the
  README.  `panels` is listed in `welcome` only when the app sent it in `hello`.
- `runtime.notify`, `runtime.clear_notify`, `@runtime.on_notify_action`: warnings.
- `FormLayout` `add_switch`, `add_choice`, `add_slider`.  Apps without panels
  get `checkbox`, `combobox` and `number` instead; the SDK converts.
- With panels on both sides, 64 sinks may be open instead of 8.
- The error code `refused`, raised as `Refused(message)` from a panel or
  warning handler.
- `plotune-conformance --replay FILE` plays a contract transcript.

## From SDK 0.1.21 to 1.0

SDK 1.0 implements contract version 2.  Version 1 of the contract is gone: an
extension of 0.1.21 does not run unchanged, and there is no compatibility mode.
This document lists every change and why it was made.

### The shape of an extension

| 0.1.21 | 1.0 | Why |
|---|---|---|
| FastAPI/uvicorn HTTP server with `/health`, `/form`, `/fetch-meta`, `/add-variable`, `/bridge`, `/read-file`, `/fetch/{signal}` | one WebSocket server at `ws://127.0.0.1:<port>/plotune/v2`, subprotocol `plotune.extension.v2` | contract 1, section 1: there is one WebSocket for everything and no HTTP API |
| a `CoreClient` that registers with Plotune Core and sends heartbeats | no Core client, no registration, no heartbeat | contract 2 has no Core; the app connects to the extension |
| the extension connects to or streams through Core | the extension listens; the app is the client | a web page cannot be a server |
| `@runtime.server.on_ws()` and a per-signal WebSocket handler | `runtime.signal(...)` and `signal.push(value)` | contract 5: the extension pushes samples of the signals it declared |
| `@runtime.server.on_event("/fetch-meta")` returns `{"headers": [...]}` | declare each signal with `runtime.signal(key, name=..., group=..., unit=..., kind=...)` | contract 5.1: a signal has a stable key, group, unit and kind, not only a header name |
| `@runtime.server.on_event("/form")` (GET) returns a form; POST receives values | `@runtime.on_settings` returns a `FormLayout`; `@runtime.on_settings_apply` receives the values | contract 6: the same form, but as `settings.get` / `settings.apply` requests |
| buttons carry `{"method": ..., "url": ...}` and the Core sends an HTTP request | `@runtime.on_settings_action` receives the button key | contract 6: buttons are `settings.action`, not an external URL |
| `PlotuneRuntime(core_url=..., tray_icon=True)` and a tray menu | `PlotuneRuntime(ext_name=..., host=..., port=..., data_dir=...)`; `core_url` and `tray_icon` are accepted and ignored | the Core and the tray are not part of contract 2; keeping the names makes import-time changes smaller |
| `runtime.start()` starts a thread, the asyncio loop and the tray; the call blocks | `runtime.start()` runs the asyncio loop; it blocks until `stop`, a signal or end of file on stdin | method A requires that stdin EOF exits, with no tray or window |
| `runtime.create_stream()`, `PlotuneStream`, `on_consume`, `aproduce` | removed | contract 2 has no remote stream, consumer or producer feature |
| `PlotuneServer` as a separate object | `ExtensionServer` implements the wire; an extension uses `PlotuneRuntime` | there is only one server shape in contract 2 |
| `plotune_sdk.models` (pydantic), `CoreClient`, `Authenticator`, `get_cache`, `API_URL`, `STREAM_URL` | removed | all of them describe contract 1 or the Core |
| `AVAILABLE_PORT` | kept | a free port helper is still useful for method B and for tests |

### Forms

The fluent builder is the one of 0.1.21: `FormLayout`, `add_tab`, `add_group`,
`add_text`, `add_number`, `add_combobox`, `add_checkbox`, `add_file`,
`add_button`.  The differences:

- **Defaults are values now.**  A `default=` is used for `values` in
  `settings.get`; it is not part of the schema.  Contract 6 keeps current values
  in `values`, not in the schema.
- **Numbers are JSON numbers.**  `add_number(default=100)` stores `100`, not
  `"100"`.  A string default is converted for source compatibility.
- **`add_checkbox(required=True)` is accepted but ignored.**  Contract 6 allows
  `required` on all field types except `checkbox` and `button`.
- **`add_button(..., action={...})` is accepted but ignored.**  A button field
  is `{"type":"button","label":"..."}`; the app sends `settings.action` with the
  button key.  An action URL is not part of contract 2.
- **New:** `add_password`, `add_file(accept=[...])`, and `step`/`unit` on
  `add_number`.
- **Labels are at most 40 characters**, and a label is a name, not a sentence.
  The builder raises `ValueError` for a longer one.
- `form.initial_values()` returns the defaults for `values`.

`@runtime.on_settings` may return a `FormLayout` or a schema dict.  It is called
with one argument (`None`) when the function accepts one, so a 0.1.21
`generate_the_form(data)` function can be copied with its signature.

### Signals and values

0.1.21 had no signal list of its own: `/fetch-meta` returned names, and each
name was streamed through a WebSocket that the Core opened.  In 1.0:

```python
speed = runtime.signal("motor/speed", name="speed", group=["motor"], unit="rpm")
speed.push(1500.0, time.time())
```

- The extension declares all signals; the app shows them in its signal tree.
- `subscribe` replaces the set of signals the app wants; the SDK sends no past
  samples, only those pushed after the subscription.
- A removed signal ends its subscription automatically.
- `runtime.set_status(...)` is new; it replaces the v1 health endpoint as the
  way to show the extension's own state.
- `signal.push_many(times, values)` is new: one call for a frame of samples,
  with `array('d')` or a NumPy array as the fast path.  `push` and `push_at`
  still work.  Samples are stored as C doubles, not one Python object per
  sample.
- Samples are batched by the SDK (20 ms by default).  An extension must not send
  frames itself.

### Files and sinks

`files` and `sinks` are new in contract 2.  `@runtime.on_file` receives a
`RemoteFile` that reads through the app; there is no path.  `@runtime.on_sink`
receives the app's Route signals.  A v1 `/read-file` handler has no direct
replacement; its format becomes a `FileRecording` of `@runtime.on_file`.
`@runtime.on_event` receives the app's conditional events on an events sink;
this is an optional addition to contract 2 and has no v1 equivalent.

### Manifest and start

- `plugin.json` needs `"contract": 2`; a manifest without it is refused with a
  message that version 1 is not supported.
- `run` replaces `cmd`; `fileFormats` replaces `file_formats` (without dots);
  `port` is the method B port.
- Method A: Desk sets `PLOTUNE_EXTENSION_TOKEN`; the extension binds port 0,
  prints the start line, and exits at stdin EOF.
- Method B: without the environment token the extension keeps a token in its
  data folder (0600), prints the address once, and does not watch stdin.

### What stayed the same

- The package name, `PlotuneRuntime`, `FormLayout` and the fluent form calls.
- `AVAILABLE_PORT`.
- The idea that a handler is a normal Python function and may be `async`.
- `from plotune_sdk.src.runtime import PlotuneRuntime` and
  `from plotune_sdk.src.forms import FormLayout` still import through small
  compatibility modules (removed in 2.0).

### Assumption E6

E6 said "Handlers written for SDK 0.1.21 can move to a new SDK with few
changes."  The result is **partly**: the runtime object and every form call
survive, and a form handler with its `data` argument still works.  The signal
and value side does not survive: `/fetch-meta` plus `on_ws` becomes
`runtime.signal` plus `push`, because contract 2 defines a signal list with
stable keys and a single push stream.  This document is the promised record of
that change.
