# Conformance suite

`plotune_sdk.conformance` plays the app side of extension contract version 2 and
checks the MUSTs that an extension can observe.  It is shipped in the package,
so an extension author can run it before publishing.

## Run

```bash
# installed from this repository
plotune-conformance --command "python3 main.py"

# or
python -m plotune_sdk.conformance --command "python3 main.py"
```

The command is started the way Desk starts method A extensions:

- `PLOTUNE_EXTENSION_TOKEN` is set to a new 32-byte token, base64url without
  padding;
- stdin is a pipe and stays open;
- the first line on stdout must be
  `{"plotune":"extension","contract":2,"port":<1-65535>}` within 15 s.

At the end the suite closes stdin and expects the process to exit.  It also
checks that the token never appears in stdout or stderr.

Options:

| Option | Meaning |
|---|---|
| `--command` | the extension command, quoted |
| `--origin` | another Origin for the app side; the extension must allow it too (`--allow-origin`) |
| `--token` | use a token instead of a new one |
| `--full` | also send an 8 MiB text frame and a 4 MiB binary frame |
| `--json` | machine-readable result |
| `--replay FILE` | also play a contract transcript (`.ndjson`), e.g. `examples/panels.ndjson`; repeatable |

Exit code 0 means every check passed or was skipped; 1 means a MUST failed; 2
means the extension could not be started.

## What is checked

- The start line and the token placement.
- Origin: the three allowed values pass; another value gets HTTP 403; no Origin
  passes; the path gets 404; a wrong subprotocol gets 400.
- Challenge nonce, `hello`, both proofs, wrong app proof (4401), no common
  version (4406), first frame not `hello` (4400), invalid JSON (4400), no
  `hello` within 5 s (4400).
- `welcome` fields, `epoch`, features, extension id/name/version.
- `signals` and `status`: ids, keys, names, groups, units, kinds, enum values,
  limits.
- `subscribe`, then kind 1 frames: header, block count, `times` sharing, finite
  and non-decreasing times, seconds since `epoch`, subscribed ids only, `ack`.
- `ping` and unknown requests/notices.
- Binary validation: a short frame closes 4400/1009; with `--full`, an
  over-limit binary or text frame closes 4400 or 1009.
- `settings`: schema layout and field labels/types, values types, apply,
  wrong-type refusal, every button through `settings.action`.
- `sinks`: open, a kind 4 frame, the `ack`, close.
- `events`: an events sink opens, a valid `sink.event` is accepted, kind 4 on
  it closes 4400, a name over 40 characters closes 4400, and an extension
  without `events` refuses `"mode":"events"` with `not_supported`.
- `panels`: with `hello.features` the `panels` notice (keys, titles, `rev`), and
  for every panel `panel.open` with a valid layout and values and the same `rev`,
  `panel.set` on an unknown view (`not_found`), `panel.close`, and `panel.open`
  of an unknown panel (`not_found`).  Without `hello.features`, `welcome` does
  not list `panels` and no `panels` notice comes.  With only `page`, `section`
  and `value` announced, an open panel uses nothing else.
- `files`: open with a synthetic file, file signal entries, a sample range
  (the fake app answers `file.read` with zeros).
- One app at a time (second gets 4409) and `bye` (1000).
- The token is not in any app message, in stdout or in stderr.
- stdin EOF ends the extension.

## Transcripts

`--replay FILE` plays a transcript of the contract (`{"from":"app"|"ext","message":{...}}`
per line).  The handshake follows the transcript's `hello` with new nonces; then
every app message is sent as written and every extension message must arrive
with exactly that content.  An extension message may arrive before the app
message it follows, and `status` and `ack` may come at any time.  The extension
must behave as the transcript's extension does (`tests/fixtures/panels_bench.py`
does so for `panels.ndjson`).

## What it cannot check

- Method B: the suite starts method A only.  The SDK tests cover the token
  store, `--new-token` and the printed address.
- Whether an extension is fast enough for a particular device.
- That a file reader parses a real format; the suite uses synthetic bytes and
  checks the wire shape.
- A file that a specific extension cannot read may be refused with
  `bad_request`; that is accepted as a contract-shaped answer.

## Use as a library

```python
from plotune_sdk.conformance import AppClient, run_all, Target

client = AppClient("ws://127.0.0.1:43120/plotune/v2", token)
welcome = await client.connect()
...
```

`AppClient` implements the app side: challenge, proofs, requests and answers,
notices, binary frames, and it answers `file.read` with zeros.
