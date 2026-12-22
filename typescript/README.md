# plotune-sdk for Node.js

The TypeScript SDK for **Plotune extensions, contract version 2**: the same features as the
Python SDK (signals, settings, files, sinks, events, panels).  Node.js 22.18 or later.

Not on npm yet: build it from this folder (`npm ci && npm run build`) and depend on the folder.

```ts
import { FormLayout, PlotuneRuntime } from "plotune-sdk";

const runtime = new PlotuneRuntime({ id: "my-extension", persistSettings: true });
const speed = runtime.signal("motor/speed", { name: "speed", group: ["motor"], unit: "rpm" });

runtime.onSettings(() => {
  const form = new FormLayout();
  form.addTab("Source").addText("host", "Host", { default: "127.0.0.1" }).addNumber("port", "Port", { default: 9000, min: 1, max: 65535 });
  return form;
});

runtime.onConnect(() => runtime.setStatus("running"));
setInterval(() => speed.push(1234.5), 20);

const { done } = await runtime.start();
await done;
```

The API follows the Python SDK's, in camelCase: `runtime.onSink`, `runtime.panel(...).addPage().addSection()`,
`view.update({ values })`, `runtime.notify(...)`, `InvalidSettings`, `Refused`.  The command line options
(`--host`, `--port`, `--new-token`, `--allow-origin`, `--data-dir`) and the two connection methods are the same;
see the [main README](../README.md).

`examples/webhook-receiver/` is a complete extension.

## Development

```bash
npm ci
npm run check   # types
npm test        # unit tests; with plotune-conformance installed (pip install plotune-sdk), the conformance suite too
npm run build   # dist/
```
