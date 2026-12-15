# Release notes

## Extensions 2.0.7

The three examples become Plotune's first marketplace extensions, released as zips on the GitHub release
`extensions-2.0.7` (no PyPI release): `scripts/package-extensions.sh` builds them, see "Marketplace packages" in
the README. Their versions go from 1.0.0 to 2.0.7. The SDK packages do not change.

## 2.0.6

The TypeScript (`typescript/`) and Rust (`rust/`) SDKs, not yet on npm or crates.io, with the same features as Python: signals, settings, files, sinks, events and
panels.  Both pass the conformance suite, `--full` and the `panels.ndjson` replay.
New examples: `examples/webhook-receiver/` (TypeScript) and `examples/fft-analyzer/`
(Rust); `examples/sandbox/` and `examples/rust-live/` are removed.  The Python package
does not change.

## 2.0.5

The SDK now follows the Plotune project-wide release tag (Desk is at 2.0.4), so it
goes from 1.0.0 to 2.0.5; there are no SDK releases 2.0.0 to 2.0.4.

- Panels (contract section 14): `runtime.panel(...)` declares a panel with
  pages, sections and the 14 components; `@panel.on_open`, `on_set`,
  `on_action`, `on_close` and `on_zone` handle one view each.  `view.update` and
  `panel.update` send only changed values, button states and the message.
  `panels` is agreed through `hello.features`, components the app cannot draw
  are reported, and the `panels` notice carries each panel's `rev`.
- Signal zones: a `sink.open` with `zone` goes to the panel's zone handler; with
  panels on both sides up to 64 sinks are open.
- Warnings: `runtime.notify`, `runtime.clear_notify` and
  `@runtime.on_notify_action`.  New error code `refused` (`Refused(message)`).
- Settings may use `switch`, `choice` and `slider`; an app without panels gets
  `checkbox`, `combobox` and `number`.
- The conformance suite checks panels and plays contract transcripts with
  `--replay` (`examples/panels.ndjson` passes).  New example: `examples/panels/`.
- **Breaking:** the 1.0 API is cleaned up: `PlotuneRuntime(extension_id, name=,
  version=)`, `add_number(min=, max=)`, `on_settings` takes no argument, and the
  0.1.21 leftovers (`core_url`, `tray_icon`, `config`, `extension`,
  `add_signal`, `AVAILABLE_PORT`, `plotune_sdk.src`, ignored form arguments) are
  removed.  The wire is unchanged.  See [MIGRATION.md](MIGRATION.md).

## 1.0.0

- `signal.push_many(times, values)` and C-double sample buffers keep the SDK at
  about 1.0 MS/s for 1,000 signals at 1 kHz; `push`/`push_at` still work.
- Implements the extension side of Plotune extension contract version 2:
  WebSocket server at `/plotune/v2`, subprotocol `plotune.extension.v2`, Origin
  and token proofs, challenge/hello/welcome, requests and answers, limits,
  cancel, pings, close codes, live signals, settings, files, sinks, binary
  frames, the 20 ms batching, the 8 MiB window and the drop rule.
- Adds method A (started by Desk, token in `PLOTUNE_EXTENSION_TOKEN`, start line,
  stdin EOF) and method B (a token in the user's data folder with mode 0600,
  `--new-token`, an address printed once).
- Adds `@runtime.on_event` for the optional `events` sink mode: `sink.open`
  with `"mode":"events"` and `sink.event` notices, with no kind 4 frames.
- Adds a conformance suite that plays the app side:
  `plotune-conformance` / `python -m plotune_sdk.conformance`.
- Adds the Sandbox example on SDK 1.0 (`examples/sandbox/`) and a minimal live
  source in Rust without the SDK (`examples/rust-live/`).
- **Breaking:** extensions written for contract version 1 are not supported.
  There is no HTTP API, no Plotune Core registration, no tray icon and no
  remote stream.  See [MIGRATION.md](MIGRATION.md).
- Dependencies are now `websockets` and `platformdirs`; the FastAPI, uvicorn,
  httpx, pydantic, Pillow, pystray, diskcache and aiohttp dependencies are gone.
