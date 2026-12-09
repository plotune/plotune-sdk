# Rust live source

A minimal Plotune extension in Rust.  It implements the live-signal part of
contract version 2 directly, without the Python SDK: the WebSocket server, the
Origin check, the challenge/hello/welcome proof, `signals`, `subscribe`,
`status`, `ping`, kind 1 binary frames and the close codes.

## Crates

| Crate | Why |
|---|---|
| `tungstenite` 0.26 | the WebSocket server and handshake |
| `hmac` 0.12 + `sha2` 0.10 | the two HMAC-SHA-256 proofs |
| `base64` 0.22 | base64url without padding for nonces and proofs |
| `serde_json` 1.0 | the JSON messages |
| `rand` 0.8 | the 16-byte nonce |

These pull `http`, `httparse`, `sha1`, `data-encoding` and `utf-8` in
transitively; no TLS crate is needed because method A is `ws://127.0.0.1`.

## Build

```bash
cargo build --release --offline
```

## Run

It is a method A extension: Desk sets `PLOTUNE_EXTENSION_TOKEN`, starts the
binary and reads the start line from stdout.  To run it by hand:

```bash
PLOTUNE_EXTENSION_TOKEN="$(python3 -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode())')" \
  ./target/release/plotune-rust-live
```

The process prints `{"plotune":"extension","contract":2,"port":...}` and exits
when stdin ends.

## Bench mode

`--signals N`, `--samples N` and `--interval-ms N` change the load; the default
is 3 signals, 20 samples per frame and 20 ms (the conformance shape).

```bash
PLOTUNE_EXTENSION_TOKEN=... ./target/release/plotune-rust-live --signals 1000 --samples 20 --interval-ms 20
```

Measured with `benchmarks/e5_live.py --command ...`: 1,000 signals at 1 kHz,
176,176 bytes per frame, 46.7 frames per second, 934,884 samples per second at
4.4 % of one core (median of three 10 s runs on 2026-12-09).  The Python app
side used another 4.0 % of a core.

## Conformance

```bash
plotune-conformance --command "./target/release/plotune-rust-live" --full
```

Settings, files and sinks are not advertised, so those checks are skipped.
