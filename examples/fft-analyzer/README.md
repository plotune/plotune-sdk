# FFT analyzer (Rust)

Drop a signal on the panel's zone (or route one to the extension) and get its spectrum back as live
signals: `fft/peak-hz`, `fft/peak-amplitude`, `fft/rms` and `fft/band-rms`.  The panel sets the window size,
the window, a band and a warning limit, and shows the sample rate, the energy by band and the band's share
of the RMS.  Windows overlap by half.

```bash
cargo build --release
./target/release/plotune-fft-analyzer
```

Paste the printed address into Bridge Web or Desk, or let Desk start it from `plugin.json`.
