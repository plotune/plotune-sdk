/** The "Lab bench" extension of the contract's panels.ndjson (the twin of tests/fixtures/panels_bench.py). */

import { indicator, PlotuneRuntime, Refused } from "../../src/index.ts";

const runtime = new PlotuneRuntime({ id: "plotune-bench", name: "Lab bench", version: "1.0.0" });
runtime.signal("motor/speed", { name: "speed", group: ["motor"], unit: "rpm" });

const panel = runtime.panel("motor-tuning", "Motor tuning", { description: "PID gains, speed target", icon: "gauge" });
panel.rev = 3;
const page = panel.addPage("Tuning", { columns: 2 });
page.addSection("Gains", { columns: 2 })
  .addNumber("kp", "Kp", { default: 0.8, min: 0, max: 10, step: 0.01, presets: [0.5, 1] })
  .addSlider("target", "Target speed", { default: 1200, min: 0, max: 3000, step: 10, unit: "rpm", confirm: "none" })
  .addSwitch("enable", "Enable", { default: false, confirm: "arm" })
  .addChoice("mode", "Mode", [["pid", "PID"], ["open", "Open loop"]], { default: "pid" })
  .addText("note", "Note", { default: "", maxLength: 64 });
page.addSection("State")
  .addValue("Speed", { signal: "motor/speed" })
  .addIndicator("state", "State")
  .addMeter("Load", { key: "load", min: 0, max: 100 })
  .addPie("time", "Time in mode")
  .addButton("clear", "Clear fault", { confirm: "ask" })
  .addLink("Bench console", "https://bench.example.com/")
  .addZone("max-temp", "Max temperature", { kinds: ["number"], count: 1 });

panel.onOpen((view) => {
  setTimeout(() => view.update({ values: { load: 47 }, message: "Waiting for the board" }), 50);
  view.update({ actions: { clear: { enabled: false, reason: "No fault" } } });
  return {
    state: indicator("good", "Run"),
    load: 42,
    time: [{ label: "Auto", value: 42 }, { label: "Manual", value: 8 }],
  };
});

panel.onSet((view, key, value) => {
  if (key === "mode") {
    view.update({ values: { state: indicator("bad", "Fault") }, actions: { clear: true }, message: null });
    throw new Refused("Motor must be stopped");
  }
  return value;
});

panel.onZone((_view, _key, sink) => {
  sink.onBatch = () => undefined;
  runtime.notify("bat", "Battery critical", "Battery at 18 % and falling.", { actions: [["land", "Land now", "ask"]] });
});

runtime.onNotifyAction((key) => runtime.clearNotify(key));

const { done } = await runtime.start();
await done;
process.exit(0);
