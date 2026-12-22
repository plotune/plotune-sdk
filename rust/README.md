# plotune-sdk for Rust

The Rust SDK for **Plotune extensions, contract version 2**: the same features as the Python SDK
(signals, settings, files, sinks, events, panels).

Not on crates.io yet: depend on this repository.

```toml
[dependencies]
plotune-sdk = { git = "https://github.com/plotune/plotune-sdk" }
```

```rust
use plotune_sdk::{FormLayout, Runtime, SignalOptions};

fn main() -> std::io::Result<()> {
    let runtime = Runtime::new("my-extension").persist_settings();
    let speed = runtime.signal("motor/speed", SignalOptions::default().name("speed").group("motor").unit("rpm"));

    runtime.on_settings(|| FormLayout::new().tab("Source").text("host", "Host").default("127.0.0.1"));
    runtime.on_connect({
        let runtime = runtime.clone();
        move || runtime.set_status("running", None)
    });
    std::thread::spawn(move || loop {
        speed.push(1234.5);
        std::thread::sleep(std::time::Duration::from_millis(20));
    });
    runtime.run()
}
```

- Handlers are closures returning `Result<_, RequestError>`; they run on a blocking thread pool, so they may
  block (`RemoteFile::read` waits for the app).  `RequestError::invalid_settings` and `RequestError::refused`
  are the contract's field errors and refusals.
- Builders (`FormLayout`, `PanelLayout`) chain: a modifier such as `.default()`, `.min()` or `.confirm()`
  changes what was added last.  They panic on a broken declaration.
- `Signal`, `Runtime`, `Panel` and `View` are cheap clones and safe from any thread.
- `Runtime::run` blocks; `Runtime::serve` is the async form for a program with its own tokio runtime.

The command line options and the two connection methods are those of the [main README](../README.md).
`examples/fft-analyzer/` is a complete extension.

## Development

```bash
cargo clippy --all-targets
cargo test   # with plotune-conformance installed (pip install plotune-sdk), the conformance suite too
```
