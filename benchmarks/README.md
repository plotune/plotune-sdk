# Benchmarks

## E5: 1,000 signals at 1 kHz, f64 frames every 20 ms

`e5_live.py` starts an extension in a subprocess the way Desk starts it (token
in the environment, start line on stdout, stdin open), plays the app side,
subscribes to all signals, acknowledges every frame and counts frames, block
samples and bytes.  The extension's CPU time comes from `/proc/<pid>/stat`
(utime + stime) between the subscription and the end of the measurement; the
app's CPU time comes from `time.process_time()`.

```bash
# Python SDK
python benchmarks/e5_live.py --seconds 10 --label python

# Rust example (1,000 signals)
python benchmarks/e5_live.py --seconds 10 --label rust \
  --command "examples/rust-live/target/release/plotune-rust-live --signals 1000 --samples 20 --interval-ms 20"
```

`--pin-cpu N` pins both the app and the extension to one CPU for the case where
they share a core.  The producer tries to make 20 samples per signal every
20 ms.

### Round 1, before the optimization

Three 10-second runs on 2026-12-09 (CPython 3.12.3, one core) with the
original per-sample `push_at` path:

| Measurement | Median |
|---|---|
| samples per second | 468,892 |
| bytes per second | 3,880,047 |
| bytes per frame | 496,496 |
| frames per second | 7.8 (128 ms) |
| extension CPU | 99.9 % of one core |
| dropped samples | 0 |

Conclusion then: the Python sender could not reach 1 kHz; it reached about
469 kS/s and the frame interval grew past 100 ms.

### Round 2: profile and optimization

Profile:

```bash
E5_PROFILE_OUT=/tmp/e5.prof E5_PROFILE_SECONDS=5 \
  python benchmarks/e5_live.py --seconds 7 --label python
python benchmarks/e5_profile.py /tmp/e5.prof
```

The profile is cProfile in the extension process; its overhead changes the
absolute rate (about 275 kS/s in the profiled run), so use it for the split,
not for throughput.  `e5_profile.py` groups exclusive time by phase, assigning
builtins to their dominant caller.

| Phase | Before | After |
|---|---|---|
| push and store (`push_at`/`push_many`, validation, locks, `_take_pending`) | 72.8 % | 45.3 % |
| make the test samples (`produce`, generator, `math.sin`) | 13.6 % | 25.2 % |
| build blocks and frames (collect, encode, copy, share times) | 12.8 % | 24.9 % |
| asyncio loop | 0.2 % | 2.6 % |
| WebSocket send | 0.0 % | 0.5 % |
| other | 0.6 % | 1.5 % |

The fake app is a separate process and costs about 4 % of one core on the same
machine; it is not the reason for the extension's time.  A pinned run (both on
CPU 0) gives Python 999,210 S/s at 84.9 % + 3.5 % app, Rust 916,312 S/s at
6.2 % + 5.0 % app.

What changed in the SDK, without a contract change:

- Samples live in two `array('d')` buffers per signal, not one Python tuple per
  sample.  The frame builder copies them with `memoryview`/`struct.pack_into`
  into one reusable per-session buffer.
- `Signal.push_many(times, values)` pushes a whole frame in one call.  A NumPy
  array is copied through a fast path when NumPy is installed; NumPy is not a
  dependency.
- Times are subtracted from the epoch only for the first block of a frame; the
  other blocks share those times (`times` = 1).
- The sender waits `20 ms - pump time` instead of a fixed 20 ms after the pump,
  so a slow pump does not add to the frame interval.
- Signal sync is skipped when the signal version did not change, and
  `_collect` uses the session's own signal map and one accounting lock.

### Round 2 results

Three 10-second runs each, same machine, medians:

| Measurement | Python SDK | Rust example |
|---|---|---|
| samples per second | 998,374 | 934,884 |
| bytes per second | 8,722,823 | 8,235,203 |
| bytes per frame | 193,244 | 176,176 |
| frames per second | 45.1 | 46.7 |
| frame interval | 22.2 ms | 21.4 ms |
| extension CPU | 91.4 % of one core | 4.4 % of one core |
| app CPU | 4.1 % of one core | 4.0 % of one core |
| CPU per 1M samples | 0.92 s | 0.047 s |
| dropped samples | 0 | 0 |

The Rust example now has a bench mode (`--signals`, `--samples`,
`--interval-ms`) and reuses one frame buffer; the default is still the 3-signal
conformance configuration.

The host is shared with other work.  These numbers are from a window where the
extension had a free core; later runs under external load reached only about
340 kS/s and are excluded.  The CPU per 1M samples from the quiet runs is the
stable comparison: Python 0.92 s, Rust 0.047 s (about 19.5x).

### Answer to E5

**E5 is true for the format.**  The contract's f64 block layout carries 1,000
signals at 1 kHz in about 176 KB per 20 ms frame (8.8 MB/s) at 4.4 % of one CPU
in Rust.  The WebSocket send is under 1 % of the profile; the format is not the
limit.

**The Python SDK reaches about 1.0 MS/s at about 91 % of one core** (median
998 kS/s, 22.2 ms frames).  That is essentially the 1 kHz target, but with
little headroom; the remaining cost is sample generation and the per-sample
validation/storage path, not frame building or the socket.  A producer that
uses `push_many`/`array('d')` gets this; the old per-sample `push_at` path was
about 470 kS/s.  No compact block layout or other contract change is needed.
