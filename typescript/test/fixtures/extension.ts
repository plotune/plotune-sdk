/** Every feature, for the conformance suite (the twin of tests/fixtures/extension.py). */

import { FormLayout, InvalidSettings, PlotuneRuntime, type FileSignal } from "../../src/index.ts";

const runtime = new PlotuneRuntime({ id: "plotune-conformance-fixture" });

const speed = runtime.signal("motor/speed", { name: "speed", group: ["motor"], unit: "rpm" });
const temperature = runtime.signal("motor/temperature", { name: "temperature", group: ["motor"], unit: "C" });
const gear = runtime.signal("motor/gear", { name: "gear", group: ["motor"], kind: "enum", values: { 0: "Off", 1: "On", 2: "Reverse" } });
const enabled = runtime.signal("motor/enabled", { name: "enabled", group: ["motor"], kind: "boolean" });

let phase = 0;
setInterval(() => {
  const now = Date.now() / 1000;
  phase += 0.02;
  speed.push(1000 + 100 * Math.sin(phase), now);
  temperature.push(40 + 5 * Math.sin(phase / 3), now);
  gear.push(Math.sin(phase) < 0 ? 0 : 1, now);
  enabled.push(Math.sin(phase / 2) > -0.5, now);
}, 20);

runtime.onSettings(() => {
  const layout = new FormLayout();
  layout.addTab("Connection").addText("host", "Host", { default: "127.0.0.1" }).addNumber("port", "Port", { default: 9000, min: 1, max: 65535 }).addPassword("secret", "Secret");
  layout.addTab("Options").addCombobox("mode", "Mode", ["Slow", "Fast"], { default: "Fast" }).addCheckbox("auto", "Auto", { default: true }).addFile("config", "Config", { accept: ["json"] });
  layout.addGroup("Tools").addText("last_scan", "Last scan").addButton("scan", "Scan");
  return layout;
});

runtime.onSettingsApply((values) => {
  if (values.host === "invalid") throw new InvalidSettings({ host: "Not reachable" });
});

runtime.onSettingsAction((values, button) => {
  if (button !== "scan") throw new InvalidSettings({ scan: "Unknown" });
  return { ...values, last_scan: (Date.now() / 1000).toFixed(3) };
});

runtime.onFile(async (remote) => {
  if (remote.size) await remote.read(0, Math.min(8, remote.size));
  const signals: FileSignal[] = ["ch0", "ch1"].map((key) => ({ key, name: key, group: ["file"], unit: "V", count: 1001 }));
  return {
    signals,
    startedAt: Date.now() / 1000 - 10,
    duration: 10,
    sampleReader: (signal, start, end) => {
      const rows: [number, number][] = [];
      for (let index = 0; index <= 1000; index++) {
        const when = index * 0.01;
        if (when >= start && when <= end) rows.push([when, Math.sin(when * 6.28) + (signal.key === "ch0" ? 0 : 1)]);
      }
      return rows;
    },
  };
});

runtime.onSink((sink) => {
  sink.onBatch = () => undefined;
  sink.onClose = () => undefined;
});

runtime.onEvent(() => undefined);
runtime.setStatus("running");

const { done } = await runtime.start();
await done;
process.exit(0);
