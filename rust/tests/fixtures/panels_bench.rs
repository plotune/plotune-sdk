//! The "Lab bench" extension of the contract's panels.ndjson (the twin of tests/fixtures/panels_bench.py).

use std::time::Duration;

use plotune_sdk::{indicator, json, pie, Confirm, Map, RequestError, Runtime, SignalOptions, Update};

fn main() -> std::io::Result<()> {
    let runtime = Runtime::new("plotune-bench").name("Lab bench").version("1.0.0");
    runtime.signal("motor/speed", SignalOptions::default().name("speed").group("motor").unit("rpm"));

    let panel = runtime.panel("motor-tuning", "Motor tuning", |p| {
        p.description("PID gains, speed target")
            .icon("gauge")
            .page("Tuning")
            .columns(2)
            .section("Gains")
            .columns(2)
            .number("kp", "Kp")
            .min(0.0)
            .max(10.0)
            .step(0.01)
            .presets(&[0.5, 1.0])
            .default(0.8)
            .slider("target", "Target speed")
            .min(0.0)
            .max(3000.0)
            .step(10.0)
            .unit("rpm")
            .confirm(Confirm::None)
            .default(1200)
            .switch("enable", "Enable")
            .confirm(Confirm::Arm)
            .default(false)
            .choice("mode", "Mode", &[("pid", "PID"), ("open", "Open loop")])
            .default("pid")
            .text("note", "Note")
            .max_length(64)
            .default("")
            .section("State")
            .value_of_signal("Speed", "motor/speed")
            .indicator("state", "State")
            .meter("Load", "load")
            .min(0.0)
            .max(100.0)
            .pie("time", "Time in mode")
            .button("clear", "Clear fault")
            .confirm(Confirm::Ask)
            .link("Bench console", "https://bench.example.com/")
            .zone("max-temp", "Max temperature")
    });
    panel.set_rev(3);

    panel.on_open(|view| {
        let later = view.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(50));
            later.update(&Update::new().value("load", 47).message("Waiting for the board"));
        });
        view.update(&Update::new().disable("clear", "No fault"));
        let mut values = Map::new();
        values.insert("state".into(), indicator("good", "Run"));
        values.insert("load".into(), json!(42));
        values.insert("time".into(), pie([("Auto", 42.0), ("Manual", 8.0)]));
        Ok(values)
    });
    panel.on_set(|view, key, _value| {
        if key == "mode" {
            view.update(&Update::new().value("state", indicator("bad", "Fault")).enable("clear").clear_message());
            return Err(RequestError::refused("Motor must be stopped"));
        }
        Ok(None)
    });
    let notifier = runtime.clone();
    panel.on_zone(move |_view, _key, sink| {
        sink.on_batch(|_batch| Ok(()));
        notifier.notify("bat", "Battery critical", "Battery at 18 % and falling.", false, &[("land", "Land now", Some(Confirm::Ask))]);
        Ok(())
    });
    let clearer = runtime.clone();
    runtime.on_notify_action(move |key, _action| {
        clearer.clear_notify(key);
        Ok(())
    });
    runtime.run()
}
