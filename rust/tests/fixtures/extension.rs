//! Every feature, for the conformance suite (the twin of tests/fixtures/extension.py).

use std::time::Duration;

use plotune_sdk::{json, now, FileRecording, FileSignal, FormLayout, RequestError, Runtime, SignalKind, SignalOptions};

fn main() -> std::io::Result<()> {
    let runtime = Runtime::new("plotune-conformance-fixture");
    let motor = |name: &str| SignalOptions::default().name(name).group("motor");
    let speed = runtime.signal("motor/speed", motor("speed").unit("rpm"));
    let temperature = runtime.signal("motor/temperature", motor("temperature").unit("C"));
    let gear = runtime.signal("motor/gear", motor("gear").labels([(0, "Off"), (1, "On"), (2, "Reverse")]));
    let enabled = runtime.signal("motor/enabled", motor("enabled").kind(SignalKind::Boolean));
    std::thread::spawn(move || {
        let mut phase: f64 = 0.0;
        loop {
            let t = now();
            phase += 0.02;
            speed.push_at(t, 1000.0 + 100.0 * phase.sin());
            temperature.push_at(t, 40.0 + 5.0 * (phase / 3.0).sin());
            gear.push_at(t, if phase.sin() < 0.0 { 0.0 } else { 1.0 });
            enabled.push_at(t, if (phase / 2.0).sin() > -0.5 { 1.0 } else { 0.0 });
            std::thread::sleep(Duration::from_millis(20));
        }
    });

    runtime.on_settings(|| {
        FormLayout::new()
            .tab("Connection")
            .text("host", "Host")
            .default("127.0.0.1")
            .number("port", "Port")
            .min(1.0)
            .max(65535.0)
            .default(9000)
            .password("secret", "Secret")
            .tab("Options")
            .combobox("mode", "Mode", &["Slow", "Fast"])
            .default("Fast")
            .checkbox("auto", "Auto")
            .default(true)
            .file("config", "Config")
            .accept(&["json"])
            .group("Tools")
            .text("last_scan", "Last scan")
            .button("scan", "Scan")
    });
    runtime.on_settings_apply(|settings| {
        if settings.str("host") == "invalid" {
            return Err(RequestError::invalid_settings([("host", "Not reachable")]));
        }
        Ok(())
    });
    runtime.on_settings_action(|settings, button| {
        if button != "scan" {
            return Err(RequestError::invalid_settings([("scan", "Unknown")]));
        }
        let mut values = settings.values.clone();
        values.insert("last_scan".into(), json!(format!("{:.3}", now())));
        Ok(Some(values))
    });

    runtime.on_file(|remote| {
        if remote.size > 0 {
            remote.read(0, remote.size.min(8))?;
        }
        let signal = |key: &str| FileSignal::new(key, SignalOptions::default().group("file").unit("V")).count(1001);
        Ok(FileRecording {
            signals: vec![signal("ch0"), signal("ch1")],
            started_at: Some(now() - 10.0),
            duration: Some(10.0),
            samples: Some(Box::new(|signal, start, end, _max| {
                let offset = if signal.key == "ch0" { 0.0 } else { 1.0 };
                Ok((0..=1000)
                    .map(|i| i as f64 * 0.01)
                    .filter(|t| *t >= start && *t <= end)
                    .map(|t| (t, (t * std::f64::consts::TAU).sin() + offset))
                    .collect())
            })),
        })
    });

    runtime.on_sink(|sink| {
        sink.on_batch(|_batch| Ok(()));
        sink.on_close(|| {});
        Ok(())
    });
    runtime.on_event(|_event| Ok(()));
    runtime.set_status("running", None);
    runtime.run()
}
