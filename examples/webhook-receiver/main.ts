/**
 * Webhook receiver: JSON posted to a local HTTP endpoint becomes live signals.
 *
 *   curl -X POST http://127.0.0.1:8787/ci -d '{"build": {"seconds": 84, "passed": true}}'
 *
 * gives the signals ci/build.seconds and ci/build.passed.  Every number or true/false in the
 * body is a sample; a top-level "time" (Unix seconds or milliseconds) sets its time.
 */

import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { FormLayout, indicator, InvalidSettings, PlotuneRuntime, type Signal } from "plotune-sdk";

const BODY_MAX = 256 * 1024;

const runtime = new PlotuneRuntime({ persistSettings: true });

const config = { host: "127.0.0.1", port: 8787, secret: null as string | null, maxSignals: 200 };
const signals = new Map<string, Signal>();
const routes = new Map<string, number>();
let received = 0;
let rejected = 0;
let server: Server | null = null;
let drawing: NodeJS.Timeout | null = null;

/** The app draws a panel at most 5 times a second (contract 14.8): send the latest values at that pace. */
function redraw(): void {
  drawing ??= setTimeout(() => {
    drawing = null;
    panel.update({ values: snapshot() });
  }, 200);
}

// ------------------------------------------------------------------ settings
runtime.onSettings(() => {
  const form = new FormLayout();
  form
    .addTab("Endpoint")
    .addChoice("host", "Listen on", [["127.0.0.1", "This computer"], ["0.0.0.0", "Local network"]], { default: "127.0.0.1" })
    .addNumber("port", "Port", { default: 8787, min: 1, max: 65535 })
    .addPassword("secret", "Secret (Bearer)")
    .addNumber("maxSignals", "Most signals", { default: 200, min: 1, max: 5000 });
  return form;
});

runtime.onSettingsApply(async (values) => {
  const next = { host: values.host, port: values.port, secret: values.secret || null, maxSignals: values.maxSignals };
  if (!Number.isInteger(next.port)) throw new InvalidSettings({ port: "A whole number" });
  try {
    await listen(next.host, next.port);
  } catch (error) {
    throw new InvalidSettings({ port: `Not free: ${(error as NodeJS.ErrnoException).code ?? "error"}` });
  }
  Object.assign(config, next);
});

// --------------------------------------------------------------------- panel
const panel = runtime.panel("receiver", "Webhook receiver", { description: "Requests and signals of the endpoint" });
const page = panel.addPage("Receiver");
page.addSection("Endpoint", { columns: 2 })
  .addIndicator("state", "State")
  .addValue("Address", { key: "address" })
  .addValue("Requests", { key: "received" })
  .addValue("Rejected", { key: "rejected" })
  .addValue("Signals", { key: "signals" })
  .addValue("Last route", { key: "last" });
page.addSection("Routes").addPie("routes", "Requests by route", { span: 2 });
page.addSection("Signals").addButton("reset", "Forget signals", { confirm: "ask" });

panel.onOpen(() => snapshot());
panel.onAction((_view, action) => {
  if (action !== "reset") return;
  for (const key of signals.keys()) runtime.removeSignal(key);
  signals.clear();
  routes.clear();
  panel.update({ values: snapshot() });
});
runtime.onNotifyAction((key, action) => {
  if (key === "auth" && action === "dismiss") runtime.clearNotify("auth");
});

function address(): string {
  return server ? `http://${config.host}:${config.port}/<route>` : "not listening";
}

function snapshot() {
  return {
    state: server ? indicator("good", "Listening") : indicator("bad", "Stopped"),
    address: address(),
    received,
    rejected,
    signals: signals.size,
    last: [...routes.keys()].at(-1) ?? "-",
    routes: [...routes].slice(-8).map(([label, value]) => ({ label: label.slice(0, 40), value })),
  };
}

// ---------------------------------------------------------------------- HTTP
/** Each number or boolean leaf of *body* as [dot.path, value]. */
function* leaves(body: unknown, path: string, depth = 0): Generator<[string, number | boolean]> {
  if (depth > 8) return;
  if (typeof body === "number" && Number.isFinite(body)) yield [path, body];
  else if (typeof body === "boolean") yield [path, body];
  else if (body && typeof body === "object") {
    for (const [key, value] of Object.entries(body)) {
      if (depth === 0 && key === "time") continue;
      yield* leaves(value, path ? `${path}.${key}` : key, depth + 1);
    }
  }
}

function sampleTime(body: any): number {
  const time = body?.time;
  if (typeof time !== "number" || !Number.isFinite(time)) return Date.now() / 1000;
  return time > 1e12 ? time / 1000 : time;
}

function accept(route: string, body: unknown): number {
  const time = sampleTime(body);
  let count = 0;
  for (const [path, value] of leaves(body, "")) {
    const key = `${route}/${path || "value"}`.slice(0, 256);
    let signal = signals.get(key);
    if (!signal) {
      if (signals.size >= config.maxSignals) continue;
      const kind = typeof value === "boolean" ? "boolean" : "number";
      signal = runtime.signal(key, { name: (path || "value").slice(0, 128), group: ["webhook", route], kind });
      signals.set(key, signal);
    }
    signal.push(value, time);
    count++;
  }
  return count;
}

function reply(response: ServerResponse, status: number, body: object): void {
  response.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(body));
}

function authorized(request: IncomingMessage): boolean {
  if (!config.secret) return true;
  return request.headers.authorization === `Bearer ${config.secret}`;
}

async function handle(request: IncomingMessage, response: ServerResponse): Promise<void> {
  if (request.method !== "POST") return reply(response, 405, { error: "POST JSON to /<route>" });
  if (!authorized(request)) {
    rejected++;
    runtime.notify("auth", "Webhook rejected", `A request without the right secret came from ${request.socket.remoteAddress}`, {
      actions: [["dismiss", "Dismiss"]],
    });
    redraw();
    return reply(response, 401, { error: "wrong secret" });
  }
  const route = (new URL(request.url ?? "/", "http://x").pathname.replace(/^\/+|\/+$/g, "") || "hook").replaceAll("/", ".");
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of request) {
    size += chunk.length;
    if (size > BODY_MAX) return reply(response, 413, { error: "at most 256 KiB" });
    chunks.push(chunk);
  }
  let body: unknown;
  try {
    body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    return reply(response, 400, { error: "the body is not JSON" });
  }
  const accepted = accept(route, body);
  received++;
  routes.delete(route);
  routes.set(route, (routes.get(route) ?? 0) + 1);
  redraw();
  reply(response, 200, { accepted });
}

async function listen(host: string, port: number): Promise<void> {
  if (server && host === config.host && port === config.port) return;
  const next = createServer((request, response) => {
    handle(request, response).catch(() => reply(response, 500, { error: "failed" }));
  });
  await new Promise<void>((ready, fail) => {
    next.once("error", fail);
    next.listen(port, host, () => ready());
  });
  const previous = server;
  server = next;
  previous?.close();
  runtime.setStatus("running", `Listening on ${host}:${port}`);
}

const { done } = await runtime.start();
const saved = runtime.settings;
Object.assign(config, {
  host: saved.host ?? config.host,
  port: saved.port ?? config.port,
  maxSignals: saved.maxSignals ?? config.maxSignals,
});
listen(config.host, config.port).catch((error) => runtime.setStatus("error", `Port ${config.port}: ${error.code ?? error}`));
await done;
server?.close();
