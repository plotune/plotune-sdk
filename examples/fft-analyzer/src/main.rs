//! FFT analyzer: drop a signal on the panel (or route one to the extension) and get its
//! spectrum back as live signals: dominant frequency, its amplitude, RMS and the RMS of a
//! band.  The panel shows them, the energy by band as a pie, and warns over a limit.

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use plotune_sdk::{indicator, json, pie, Map, Panel, Runtime, Signal, SignalOptions, SinkBlock, Update, Value};
use rustfft::{num_complex::Complex, FftPlanner};

/// What the panel sets; shared by every view and sink.
#[derive(Clone)]
struct Config {
    size: usize,
    hann: bool,
    band: (f64, f64),
    alert: f64,
}

struct Outputs {
    peak_hz: Signal,
    peak_amp: Signal,
    rms: Signal,
    band_rms: Signal,
}

/// The samples of one input and the spectrum work on them.
struct Analyzer {
    config: Arc<Mutex<Config>>,
    outputs: Arc<Outputs>,
    panel: Panel,
    runtime: Runtime,
    epoch: f64,
    times: VecDeque<f64>,
    values: VecDeque<f64>,
    alerting: bool,
    /// The app draws a panel at most 5 times a second (contract 14.8).
    drawn: Option<Instant>,
}

impl Analyzer {
    fn feed(&mut self, block: &SinkBlock) {
        let size = self.config.lock().unwrap().size;
        for (&t, &v) in block.times.iter().zip(&block.values) {
            if v.is_finite() {
                self.times.push_back(t);
                self.values.push_back(v);
            }
        }
        while self.values.len() >= size {
            self.analyze(size);
            // 50 % overlap: the next window starts half way in.
            self.times.drain(..size / 2);
            self.values.drain(..size / 2);
        }
    }

    fn analyze(&mut self, size: usize) {
        let config = self.config.lock().unwrap().clone();
        let times: Vec<f64> = self.times.iter().take(size).copied().collect();
        let span = times[size - 1] - times[0];
        if span <= 0.0 {
            return;
        }
        let rate = (size - 1) as f64 / span;
        let mean = self.values.iter().take(size).sum::<f64>() / size as f64;
        let mut buffer: Vec<Complex<f64>> = self
            .values
            .iter()
            .take(size)
            .enumerate()
            .map(|(i, v)| {
                let w = if config.hann { 0.5 - 0.5 * (std::f64::consts::TAU * i as f64 / (size - 1) as f64).cos() } else { 1.0 };
                Complex::new((v - mean) * w, 0.0)
            })
            .collect();
        FftPlanner::new().plan_fft_forward(size).process(&mut buffer);

        // One-sided amplitude spectrum, corrected for the window's gain.
        let gain = if config.hann { 0.5 } else { 1.0 };
        let half = size / 2;
        let amplitude: Vec<f64> = buffer[..half].iter().map(|c| 2.0 * c.norm() / (size as f64 * gain)).collect();
        let bin_hz = rate / size as f64;
        let (peak, peak_amp) = amplitude.iter().enumerate().skip(1).fold((0, 0.0), |best, (i, &a)| if a > best.1 { (i, a) } else { best });
        let rms = (self.values.iter().take(size).map(|v| (v - mean).powi(2)).sum::<f64>() / size as f64).sqrt();
        let band_power: f64 = amplitude
            .iter()
            .enumerate()
            .filter(|(i, _)| (config.band.0..=config.band.1).contains(&(*i as f64 * bin_hz)))
            .map(|(_, a)| a * a / 2.0)
            .sum();

        let when = self.epoch + times[size - 1];
        self.outputs.peak_hz.push_at(when, peak as f64 * bin_hz);
        self.outputs.peak_amp.push_at(when, peak_amp);
        self.outputs.rms.push_at(when, rms);
        self.outputs.band_rms.push_at(when, band_power.sqrt());

        // Energy in four equal bands up to Nyquist, for the pie.
        let quarter = half.div_ceil(4);
        let nyquist = rate / 2.0;
        let slices: Vec<(String, f64)> = (0..4)
            .map(|q| {
                let energy: f64 = amplitude.iter().skip(q * quarter).take(quarter).map(|a| a * a).sum();
                (format!("{:.0}-{:.0} Hz", nyquist * q as f64 / 4.0, nyquist * (q + 1) as f64 / 4.0), energy)
            })
            .collect();
        let due = self.drawn.is_none_or(|t| t.elapsed() >= Duration::from_millis(200));
        if due {
            self.drawn = Some(Instant::now());
        }
        let total: f64 = slices.iter().map(|s| s.1).sum::<f64>().max(f64::MIN_POSITIVE);
        if due {
            self.panel.update(
                &Update::new()
                    .value("state", indicator("good", "Analyzing"))
                    .value("rate", format!("{rate:.1} Hz"))
                    .value("resolution", format!("{bin_hz:.3} Hz"))
                    .value("band", (band_power.sqrt() / rms.max(f64::MIN_POSITIVE) * 100.0).min(100.0))
                    .value("bands", pie(slices.iter().map(|(label, energy)| (label.as_str(), (energy / total * 100.0).round())))),
            );
        }

        let over = config.alert > 0.0 && peak_amp > config.alert;
        if over && !self.alerting {
            let text = format!("{:.2} at {:.1} Hz is over {:.2}.", peak_amp, peak as f64 * bin_hz, config.alert);
            self.runtime.notify("peak", "Vibration peak", &text, false, &[("ok", "OK", None)]);
        } else if !over && self.alerting {
            self.runtime.clear_notify("peak");
        }
        self.alerting = over;
    }
}

fn number(value: &Value) -> f64 {
    value.as_f64().unwrap_or(0.0)
}

fn main() -> std::io::Result<()> {
    let runtime = Runtime::from_manifest();
    let out = |key: &str, name: &str, unit: &str| runtime.signal(key, SignalOptions::default().name(name).group("fft").unit(unit));
    let outputs = Arc::new(Outputs {
        peak_hz: out("fft/peak-hz", "dominant frequency", "Hz"),
        peak_amp: out("fft/peak-amplitude", "dominant amplitude", ""),
        rms: out("fft/rms", "RMS", ""),
        band_rms: out("fft/band-rms", "band RMS", ""),
    });
    let config = Arc::new(Mutex::new(Config { size: 1024, hann: true, band: (10.0, 100.0), alert: 0.0 }));

    let panel = runtime.panel("analyzer", "FFT analyzer", |p| {
        p.description("Spectrum of a dropped signal")
            .icon("waveform")
            .page("Analyzer")
            .section("Input")
            .columns(2)
            .zone("input", "Signal to analyze")
            .indicator("state", "State")
            .value("Sample rate", "rate")
            .value("Resolution", "resolution")
            .section("Settings")
            .columns(2)
            .choice("size", "Window size", &[(256, "256"), (1024, "1024"), (4096, "4096"), (16384, "16384")])
            .default(1024)
            .choice("window", "Window", &[("hann", "Hann"), ("rect", "Rectangular")])
            .default("hann")
            .number("low", "Band from")
            .min(0.0)
            .unit("Hz")
            .default(10.0)
            .number("high", "Band to")
            .min(0.0)
            .unit("Hz")
            .default(100.0)
            .number("alert", "Warn above")
            .min(0.0)
            .presets(&[0.0, 0.5, 1.0, 5.0])
            .default(0.0)
            .section("Spectrum")
            .columns(2)
            .value_of_signal("Dominant frequency", "fft/peak-hz")
            .value_of_signal("Dominant amplitude", "fft/peak-amplitude")
            .value_of_signal("RMS", "fft/rms")
            .meter("Band share of RMS", "band")
            .min(0.0)
            .max(100.0)
            .pie("bands", "Energy by band")
            .span(2)
    });

    {
        let config = config.clone();
        panel.on_open(move |_view| {
            let c = config.lock().unwrap();
            let mut values = Map::new();
            values.insert("state".into(), indicator("neutral", "Drop a signal"));
            values.insert("size".into(), json!(c.size));
            values.insert("window".into(), json!(if c.hann { "hann" } else { "rect" }));
            values.insert("low".into(), json!(c.band.0));
            values.insert("high".into(), json!(c.band.1));
            values.insert("alert".into(), json!(c.alert));
            Ok(values)
        });
    }
    {
        let config = config.clone();
        panel.on_set(move |_view, key, value| {
            let mut c = config.lock().unwrap();
            match key {
                "size" => c.size = number(value) as usize,
                "window" => c.hann = value == "hann",
                "low" => c.band.0 = number(value).min(c.band.1),
                "high" => c.band.1 = number(value).max(c.band.0),
                "alert" => c.alert = number(value),
                _ => {}
            }
            Ok(match key {
                "low" => Some(json!(c.band.0)),
                "high" => Some(json!(c.band.1)),
                _ => None,
            })
        });
    }

    // A dropped signal (panels) and a routed one (any app) feed the same analyzer.
    let analyzer = {
        let (config, outputs, panel, runtime) = (config.clone(), outputs.clone(), panel.clone(), runtime.clone());
        move |epoch: f64| Analyzer {
            config: config.clone(),
            outputs: outputs.clone(),
            panel: panel.clone(),
            runtime: runtime.clone(),
            epoch,
            times: VecDeque::new(),
            values: VecDeque::new(),
            alerting: false,
            drawn: None,
        }
    };
    let make = analyzer.clone();
    panel.on_zone(move |_view, _zone, sink| {
        let mut analyzer = make(sink.epoch);
        sink.on_batch(move |batch| {
            batch.iter().take(1).for_each(|block| analyzer.feed(block));
            Ok(())
        });
        Ok(())
    });
    runtime.on_sink(move |sink| {
        let mut analyzer = analyzer(sink.epoch);
        sink.on_batch(move |batch| {
            batch.iter().take(1).for_each(|block| analyzer.feed(block));
            Ok(())
        });
        Ok(())
    });
    runtime.on_notify_action({
        let runtime = runtime.clone();
        move |key, _action| {
            runtime.clear_notify(key);
            Ok(())
        }
    });

    runtime.set_status("running", None);
    runtime.run()
}
