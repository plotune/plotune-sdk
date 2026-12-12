/**
 * One connection of an app: the handshake, requests, notices and the sample sender.
 * The same structure as plotune_sdk/server.py.
 */

import type { WebSocket } from "ws";
import {
  BINARY_FRAME_MAX, CLOSE_BAD_PROOF, CLOSE_BROKEN, CLOSE_BUSY, CLOSE_NO_VERSION, CLOSE_NORMAL, CONTRACT_VERSION,
  HANDSHAKE_TIMEOUT, KIND_FILE_BYTES, KIND_FILE_SAMPLES, KIND_SINK, MAX_FILES, MAX_OPEN_REQUESTS, MAX_SINKS,
  MAX_SINKS_PANELS, MESSAGE_MAX, REQUEST_TIMEOUT, REQUEST_TIMEOUT_LONG, TEXT_FRAME_MAX, WINDOW_MIN,
} from "./contract.ts";
import { isNonce, newNonce, proof, proofMatches } from "./crypto.ts";
import { clip, ProtocolViolation, Refused, RequestError } from "./errors.ts";
import { checkMax, collectSamples, describe, RemoteFile, type OpenedFile } from "./files.ts";
import { checkInput, checkValue, View, type PanelValue } from "./panels.ts";
import * as protocol from "./protocol.ts";
import type { PlotuneRuntime } from "./runtime.ts";
import { definitionMessage, SampleBuffer, type Signal } from "./signals.ts";
import { parseOpenRequest, type Sink, type PlotuneEvent } from "./sinks.ts";

type Message = Record<string, any>;

const KNOWN_REQUESTS: Record<string, string | null> = {
  ping: null,
  subscribe: "signals",
  "settings.get": "settings",
  "settings.apply": "settings",
  "settings.action": "settings",
  "file.open": "files",
  "file.samples": "files",
  "sink.open": "sinks",
  "sink.close": "sinks",
  "panel.open": "panels",
  "panel.set": "panels",
  "panel.action": "panels",
  "notify.action": "panels",
};

const REQUEST_TIMEOUTS: Record<string, number> = {
  ping: 20,
  "settings.apply": REQUEST_TIMEOUT_LONG,
  "settings.action": REQUEST_TIMEOUT_LONG,
  "file.open": REQUEST_TIMEOUT_LONG,
  "sink.close": REQUEST_TIMEOUT_LONG,
  "panel.set": REQUEST_TIMEOUT_LONG,
  "panel.action": REQUEST_TIMEOUT_LONG,
  "notify.action": REQUEST_TIMEOUT_LONG,
};

class Stop extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

export function isInt(value: unknown, minimum: number, maximum: number): value is number {
  return Number.isInteger(value) && (value as number) >= minimum && (value as number) <= maximum;
}

function isNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function loadMessage(raw: string): Message | null {
  try {
    const message = JSON.parse(raw);
    if (typeof message !== "object" || message === null || Array.isArray(message) || typeof message.type !== "string") return null;
    return message;
  } catch {
    return null;
  }
}

function validHelloShape(hello: Message): boolean {
  if (!isInt(hello.id, 1, 0x7fffffff)) return false;
  const versions = hello.versions;
  if (!Array.isArray(versions) || !versions.length || !versions.every((v) => isInt(v, 1, 1000))) return false;
  if (!isNonce(hello.nonce) || typeof hello.proof !== "string") return false;
  const app = hello.app;
  if (typeof app !== "object" || app === null || !["desk", "bridge-web"].includes(app.name)) return false;
  if (typeof app.version !== "string") return false;
  return isInt(hello.window, WINDOW_MIN, Number.MAX_SAFE_INTEGER);
}

export class Session {
  readonly runtime: PlotuneRuntime;
  private readonly ws: WebSocket;
  private readonly token: string;
  appName = "";
  features: string[];
  /** The app announced panels (settings may use switch, choice, slider). */
  appPanels = false;
  /** Both sides speak panels. */
  panels = false;
  private components = new Set<string>();
  readonly views = new Map<number, View>();
  private readonly usedViews = new Set<number>();
  private readonly notices = new Map<string, Message>();
  private window = WINDOW_MIN;

  readonly subscribedKeys = new Set<string>();
  private readonly known = new Map<string, [Signal, number]>();
  private readonly idByKey = new Map<string, number>();
  private readonly keyById = new Map<number, string>();
  private nextSignalId = 1;
  private signalVersion = -1;

  private readonly backlog = new Map<string, SampleBuffer>();
  private seq = 0;
  private dropped = 0;
  private unacked = 0;
  private readonly sentFrames: [number, number][] = [];

  private readonly appOpen = new Map<number, (reason: Stop) => void>();
  private readonly appUsed = new Set<number>();
  private readonly answered = new Set<number>();
  private nextRequestId = 1;
  private readonly pending = new Map<number, { resolve: (value: any) => void; reject: (error: Error) => void }>();

  private readonly files = new Map<number, OpenedFile>();
  private readonly sinks = new Map<number, Sink>();
  private sinkLimit = MAX_SINKS;
  private readonly lastSinkTime = new Map<string, number>();
  private readonly sinkLastSeq = new Map<number, number>();

  closed = false;
  private welcomeSent = false;
  private statusReady = false;
  private extNonce = "";
  private inbox: Promise<void> = Promise.resolve();
  private sender: NodeJS.Timeout | null = null;
  private handshakeTimer: NodeJS.Timeout | null = null;
  private handshakeDone = false;

  constructor(runtime: PlotuneRuntime, ws: WebSocket, token: string) {
    this.runtime = runtime;
    this.ws = ws;
    this.token = token;
    this.features = [...runtime.features];
  }

  // ---------------------------------------------------------------- run
  start(): void {
    this.ws.on("message", (data: Buffer, isBinary: boolean) => {
      this.inbox = this.inbox.then(() => this.onFrame(data, isBinary)).catch((error) => {
        this.runtime.log("a message failed", error);
        this.close(CLOSE_BROKEN);
      });
    });
    this.ws.on("close", () => this.cleanup());
    this.ws.on("error", () => this.cleanup());
    this.extNonce = newNonce();
    this.sendJson({ type: "challenge", nonce: this.extNonce });
    this.handshakeTimer = setTimeout(() => {
      if (!this.handshakeDone) this.close(CLOSE_BROKEN);
    }, HANDSHAKE_TIMEOUT * 1000);
  }

  private async onFrame(data: Buffer, isBinary: boolean): Promise<void> {
    if (this.closed) return;
    if (!this.handshakeDone) {
      this.handshakeDone = true;
      clearTimeout(this.handshakeTimer!);
      if (await this.handshake(isBinary ? null : data.toString("utf8"))) await this.afterHandshake();
      return;
    }
    if (isBinary) await this.onBinary(data);
    else await this.onText(data.toString("utf8"));
  }

  private async afterHandshake(): Promise<void> {
    await this.runtime.connected(this);
    this.syncSignals(true);
    if (this.panels) this.sendPanels();
    this.sendStatusNow();
    this.statusReady = true;
    const loop = () => {
      if (this.closed) return;
      const started = performance.now();
      try {
        this.pump();
      } catch (error) {
        this.runtime.log("the sample sender failed", error);
        return;
      }
      // One frame every 20 ms by default; 10 ms is the contract's fastest rate.
      this.sender = setTimeout(loop, Math.max(10, 20 - (performance.now() - started)));
    };
    this.sender = setTimeout(loop, 20);
  }

  cleanup(): void {
    if (this.closed && this.sender === null && !this.welcomeSent) {
      this.closed = true;
      this.runtime.releaseSession(this);
      return;
    }
    if (this.sender === null && this.closed && this.views.size === 0 && this.sinks.size === 0 && this.appOpen.size === 0) {
      this.runtime.releaseSession(this);
      return;
    }
    this.closed = true;
    if (this.sender !== null) clearTimeout(this.sender);
    this.sender = null;
    if (this.handshakeTimer !== null) clearTimeout(this.handshakeTimer);
    for (const cancel of this.appOpen.values()) cancel(new Stop("cancelled", "The connection is closed"));
    this.appOpen.clear();
    for (const waiter of this.pending.values()) waiter.reject(new Error("the connection is closed"));
    this.pending.clear();
    for (const opened of this.files.values()) opened.remote.closed = true;
    this.files.clear();
    for (const sink of this.sinks.values()) this.runClose(sink);
    this.sinks.clear();
    this.subscribedKeys.clear();
    this.backlog.clear();
    for (const view of this.views.values()) void this.closeView(view);
    this.views.clear();
    this.runtime.releaseSession(this);
  }

  // ----------------------------------------------------------- handshake
  private async handshake(raw: string | null): Promise<boolean> {
    const hello = raw === null ? null : loadMessage(raw);
    if (hello === null || hello.type !== "hello" || !validHelloShape(hello)) {
      this.close(CLOSE_BROKEN);
      return false;
    }
    if (!hello.versions.includes(CONTRACT_VERSION)) {
      this.close(CLOSE_NO_VERSION);
      return false;
    }
    if (!proofMatches(proof(this.token, "app", this.extNonce, hello.nonce), hello.proof)) {
      this.close(CLOSE_BAD_PROOF);
      return false;
    }
    this.appName = hello.app.name;
    this.window = Math.max(hello.window, WINDOW_MIN);
    this.agreeFeatures(hello);
    if (!this.runtime.claimSession(this)) {
      this.close(CLOSE_BUSY);
      return false;
    }
    this.sendJson({
      type: "welcome",
      re: hello.id,
      version: CONTRACT_VERSION,
      proof: proof(this.token, "extension", this.extNonce, hello.nonce),
      extension: this.runtime.extensionInfo,
      features: this.features,
      epoch: this.runtime.epoch,
    });
    this.welcomeSent = true;
    return true;
  }

  /** Section 4.1 and 14.1: panels only when the app sent it. */
  private agreeFeatures(hello: Message): void {
    this.appPanels = Array.isArray(hello.features) && hello.features.includes("panels");
    this.panels = this.appPanels && this.features.includes("panels");
    if (!this.panels) {
      this.features = this.features.filter((feature) => feature !== "panels");
      return;
    }
    const components = hello.panels?.components;
    this.components = new Set(Array.isArray(components) ? components.filter((c: unknown) => typeof c === "string") : []);
    this.sinkLimit = MAX_SINKS_PANELS;
    if (!this.features.includes("sinks") && this.runtime.panels.some((panel) => panel.zones.size)) {
      this.features.splice(this.features.indexOf("panels"), 0, "sinks");
    }
  }

  // --------------------------------------------------------- main input
  private async onText(raw: string): Promise<void> {
    const message = loadMessage(raw);
    if (message === null) return this.close(CLOSE_BROKEN);
    if ("re" in message && !("id" in message) && (message.type === "ok" || message.type === "error")) {
      return this.resolveAnswer(message);
    }
    if ("id" in message) return this.onRequest(message);
    await this.onNotice(message);
  }

  private async onNotice(message: Message): Promise<void> {
    switch (message.type) {
      case "bye":
        this.close(CLOSE_NORMAL);
        break;
      case "cancel":
        this.appOpen.get(message.re)?.(new Stop("cancelled", "The request was cancelled"));
        break;
      case "ack":
        this.onAck(message);
        break;
      case "file.close": {
        const opened = this.files.get(message.file);
        if (opened && this.features.includes("files")) {
          opened.remote.closed = true;
          this.files.delete(message.file);
        }
        break;
      }
      case "sink.event":
        await this.onSinkEvent(message);
        break;
      case "panel.close": {
        const view = this.panels && isInt(message.view, 1, 0xffffffff) ? this.views.get(message.view) : undefined;
        if (view) {
          this.views.delete(view.id);
          await this.closeView(view);
        }
        break;
      }
      // Unknown notices are ignored.
    }
  }

  private onRequest(message: Message): void {
    const id = message.id;
    if (!isInt(id, 1, 0x7fffffff) || this.appUsed.has(id) || this.appOpen.has(id)) return this.close(CLOSE_BROKEN);
    const type = message.type;
    if (!(type in KNOWN_REQUESTS)) return this.answerError(id, "unknown_type", "This request is not known");
    const feature = KNOWN_REQUESTS[type];
    if (feature !== null && !this.features.includes(feature)) return this.answerError(id, "not_supported", "This feature is not offered");
    if (this.appOpen.size >= MAX_OPEN_REQUESTS) return this.answerError(id, "too_large", "At most 32 open requests");
    this.appUsed.add(id);
    void this.runRequest(message);
  }

  private async runRequest(message: Message): Promise<void> {
    const id: number = message.id;
    const seconds = REQUEST_TIMEOUTS[message.type] ?? REQUEST_TIMEOUT;
    let timer: NodeJS.Timeout | undefined;
    const stopped = new Promise<never>((_, reject) => {
      this.appOpen.set(id, reject);
      timer = setTimeout(() => reject(new Stop("timeout", "The answer took too long")), seconds * 1000);
    });
    try {
      await Promise.race([this.dispatch(message), stopped]);
    } catch (error) {
      if (!this.answered.has(id) && !this.closed) {
        if (error instanceof Stop || error instanceof RequestError) {
          this.answerError(id, error.code, error.message, (error as RequestError).fields);
        } else if (error instanceof ProtocolViolation) {
          this.close(CLOSE_BROKEN);
        } else {
          this.runtime.log(`request ${message.type} failed`, error);
          this.answerError(id, "internal", "The extension failed");
        }
      }
    } finally {
      clearTimeout(timer);
      this.appOpen.delete(id);
      this.answered.delete(id);
    }
  }

  private async dispatch(message: Message): Promise<void> {
    const id: number = message.id;
    switch (message.type) {
      case "ping":
        return this.answerOk(id);
      case "subscribe": {
        const signals = message.signals;
        if (!Array.isArray(signals) || !signals.every((item) => isInt(item, 1, 0xffffffff))) {
          throw new RequestError("bad_request", "signals is a list of ids");
        }
        this.subscribedKeys.clear();
        for (const signalId of signals) {
          const key = this.keyById.get(signalId);
          if (key !== undefined) this.subscribedKeys.add(key);
        }
        for (const signal of this.runtime.signalList()) {
          this.runtime.tookPending(signal.pending.length);
          signal.pending.clear();
        }
        this.backlog.clear();
        return this.answerOk(id);
      }
      case "settings.get": {
        const [schema, values] = await this.runtime.settingsPayload(this);
        return this.answerOk(id, { schema, values });
      }
      case "settings.apply":
      case "settings.action": {
        const button = message.type === "settings.action" ? message.button : null;
        if (button !== null && (typeof button !== "string" || !button)) throw new RequestError("bad_request", "button is a key");
        if (typeof message.values !== "object" || message.values === null || Array.isArray(message.values)) {
          throw new RequestError("bad_request", "values is an object");
        }
        const [schema, values] = await this.runtime.applySettings(message.values, this, button);
        return this.answerOk(id, { schema, values });
      }
      case "file.open":
        return this.fileOpen(message);
      case "file.samples":
        return this.fileSamples(message);
      case "sink.open":
        return this.sinkOpen(message);
      case "sink.close": {
        if (!isInt(message.sink, 1, 0xffffffff)) throw new RequestError("bad_request", "sink is an id");
        const sink = this.sinks.get(message.sink);
        if (!sink) throw new RequestError("not_found", "No such sink");
        this.forgetSink(sink);
        try {
          await sink.onClose?.();
        } catch (error) {
          this.runtime.log("a sink close handler failed", error);
        }
        return this.answerOk(id);
      }
      case "panel.open":
        return this.panelOpen(message);
      case "panel.set":
        return this.panelSet(message);
      case "panel.action":
        return this.panelAction(message);
      case "notify.action":
        return this.notifyAction(message);
    }
  }

  // ------------------------------------------------------------- files
  private async fileOpen(message: Message): Promise<void> {
    const { id, file: handle, name, size } = message;
    if (!isInt(handle, 1, 0xffffffff) || typeof name !== "string") throw new RequestError("bad_request", "file and name are wrong");
    if (!isInt(size, 0, Number.MAX_SAFE_INTEGER)) throw new RequestError("bad_request", "size is wrong");
    if (this.files.size >= MAX_FILES) throw new RequestError("too_large", "At most 8 files are open");
    if (this.files.has(handle)) throw new RequestError("bad_request", "This file handle is in use");
    const remote = new RemoteFile(this, handle, name, size);
    const recording = await this.runtime.openFile(remote);
    const signals = describe(recording);
    this.files.set(handle, { remote, recording });
    const answer: Message = { signals };
    if (recording.startedAt !== undefined) answer.startedAt = recording.startedAt;
    if (recording.duration !== undefined) answer.duration = recording.duration;
    this.answerOk(id, answer);
  }

  private async fileSamples(message: Message): Promise<void> {
    const { id, file: handle, signal, from: start, to: end } = message;
    if (!isInt(handle, 1, 0xffffffff) || !isInt(signal, 1, 0xffffffff)) throw new RequestError("bad_request", "file and signal are ids");
    if (!isNumber(start) || !isNumber(end)) throw new RequestError("bad_request", "from and to are numbers");
    if (start > end) throw new RequestError("bad_request", "from is not after to");
    const max = checkMax(message.max);
    const opened = this.files.get(handle);
    if (!opened) throw new RequestError("not_found", "No such file");
    const rows = await collectSamples(opened, signal, start, end, max);
    this.sendBytes(protocol.encodeFileSamples(id, rows.map((row) => row[0]), rows.map((row) => row[1])));
    this.answered.add(id);
  }

  /** @internal file.read through the app. */
  async readFile(file: RemoteFile, offset: number, length: number): Promise<Buffer> {
    const reply = await this.requestApp("file.read", { file: file.handle, offset, length }, REQUEST_TIMEOUT);
    if (!(reply instanceof Object) || reply.kind !== KIND_FILE_BYTES) throw new RequestError("internal", "The app sent the wrong frame");
    if (reply.payload.length !== length) throw new RequestError("internal", "The app sent fewer bytes");
    return reply.payload;
  }

  private requestApp(type: string, fields: Message, seconds: number): Promise<any> {
    if (this.closed) return Promise.reject(new RequestError("internal", "The connection is closed"));
    const id = this.nextRequestId;
    this.nextRequestId = this.nextRequestId >= 0x7fffffff ? 1 : this.nextRequestId + 1;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new RequestError("timeout", "The app did not answer"));
      }, seconds * 1000);
      this.pending.set(id, {
        resolve: (value) => {
          clearTimeout(timer);
          this.pending.delete(id);
          resolve(value);
        },
        reject: (error) => {
          clearTimeout(timer);
          this.pending.delete(id);
          reject(error);
        },
      });
      this.sendJson({ ...fields, type, id });
    });
  }

  private resolveAnswer(message: Message): void {
    const waiter = this.pending.get(message.re);
    if (!waiter) return;
    if (message.type === "error") {
      waiter.reject(new RequestError(String(message.code ?? "internal"), String(message.message ?? "The app failed")));
    } else waiter.resolve(message);
  }

  // ------------------------------------------------------------- sinks
  private async sinkOpen(message: Message): Promise<void> {
    if (this.sinks.size >= this.sinkLimit) throw new RequestError("too_large", `At most ${this.sinkLimit} sinks are open`);
    const sink = parseOpenRequest(message);
    if (sink.mode === "events" && !this.features.includes("events")) {
      throw new RequestError("not_supported", "This extension does not offer events");
    }
    if (this.sinks.has(sink.id)) throw new RequestError("bad_request", "This sink is already open");
    sink.owner = this;
    if ("zone" in message) {
      const [view, zone] = this.zoneFor(message.zone, sink);
      sink.view = view;
      sink.zone = zone;
      view.sinks.set(zone, sink);
    }
    this.sinks.set(sink.id, sink);
    for (const key of [...this.lastSinkTime.keys()]) if (key.startsWith(`${sink.id}:`)) this.lastSinkTime.delete(key);
    this.sinkLastSeq.delete(sink.id);
    try {
      await this.runtime.openSink(sink);
    } catch (error) {
      this.forgetSink(sink);
      if (error instanceof RequestError) throw error;
      throw new RequestError("internal", "The sink could not be opened");
    }
    this.answerOk(message.id);
  }

  private forgetSink(sink: Sink): void {
    this.sinks.delete(sink.id);
    if (sink.view && sink.zone !== undefined && sink.view.sinks.get(sink.zone) === sink) sink.view.sinks.delete(sink.zone);
  }

  private zoneFor(zone: any, sink: Sink): [View, string] {
    if (!this.panels) throw new RequestError("bad_request", "zone needs panels");
    if (typeof zone !== "object" || zone === null || !isInt(zone.view, 1, 0xffffffff)) {
      throw new RequestError("bad_request", "zone has a view and a key");
    }
    const view = this.views.get(zone.view);
    if (!view) throw new RequestError("not_found", "No such view");
    const item = typeof zone.key === "string" ? view.panel.zones.get(zone.key) : undefined;
    if (!item) throw new RequestError("not_found", "No such zone");
    if (sink.mode !== "live") throw new RequestError("bad_request", "A zone sink is live");
    if (sink.signals.length > item.count || sink.signals.some((signal) => !item.kinds.includes(signal.kind))) {
      throw new RequestError("bad_request", "The signals do not fit the zone");
    }
    if (!view.panel.zoneHandler) throw new RequestError("not_supported", "This panel takes no signals");
    return [view, item.key];
  }

  /** @internal */
  sinkFailed(sink: Sink, message: string): void {
    this.forgetSink(sink);
    this.sendJson({ type: "sink.failed", sink: sink.id, message: clip(message, MESSAGE_MAX) });
  }

  private runClose(sink: Sink): void {
    try {
      const result = sink.onClose?.();
      if (result instanceof Promise) result.catch((error) => this.runtime.log("a sink close handler failed", error));
    } catch (error) {
      this.runtime.log("a sink close handler failed", error);
    }
  }

  private async onSinkEvent(message: Message): Promise<void> {
    if (!this.features.includes("events") || !isInt(message.sink, 1, 0xffffffff)) return this.close(CLOSE_BROKEN);
    const sink = this.sinks.get(message.sink);
    const { name, time, values: raw } = message;
    if (!sink || sink.mode !== "events" || typeof name !== "string" || name.length > 40 || !isNumber(time)) {
      return this.close(CLOSE_BROKEN);
    }
    if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return this.close(CLOSE_BROKEN);
    const values: Record<string, number> = {};
    const valuesById = new Map<number, number>();
    for (const [rawId, value] of Object.entries(raw)) {
      const signalId = Number(rawId);
      const signal = Number.isInteger(signalId) ? sink.signalById(signalId) : undefined;
      if (!signal || !isNumber(value)) return this.close(CLOSE_BROKEN);
      valuesById.set(signalId, value);
      values[signal.key] = value;
    }
    const event: PlotuneEvent = { sink: sink.id, name, time, values, valuesById };
    const handler = sink.onEvent ?? this.runtime.eventHandler;
    if (!handler) return;
    try {
      await handler(event);
    } catch (error) {
      this.runtime.log("an event handler failed", error);
      await sink.fail("The event handler failed").catch(() => undefined);
    }
  }

  private async onSinkFrame(frame: protocol.IncomingFrame): Promise<void> {
    const sink = this.sinks.get(frame.sink);
    if (!this.features.includes("sinks") || !sink || sink.mode !== "live") return this.close(CLOSE_BROKEN);
    const batch: [string, number[], number[]][] = [];
    for (const { id, times, values } of frame.blocks) {
      const signal = sink.signalById(id);
      if (!signal) return this.close(CLOSE_BROKEN);
      const key = `${sink.id}:${id}`;
      const last = this.lastSinkTime.get(key);
      if (last !== undefined && times[0] < last) return this.close(CLOSE_BROKEN);
      this.lastSinkTime.set(key, times[times.length - 1]);
      batch.push([signal.key, times, values]);
    }
    sink.dropped = frame.dropped;
    if (sink.onBatch) {
      try {
        await sink.onBatch(batch);
      } catch (error) {
        this.runtime.log("a sink handler failed", error);
        await sink.fail("The sink handler failed").catch(() => undefined);
      }
    }
    const lastSeq = this.sinkLastSeq.get(sink.id);
    if (lastSeq !== undefined && frame.seq <= lastSeq) return;
    this.sinkLastSeq.set(sink.id, frame.seq);
    this.sendJson({ type: "ack", stream: sink.id, seq: frame.seq });
  }

  private async onBinary(data: Buffer): Promise<void> {
    let frame: protocol.IncomingFrame;
    try {
      frame = protocol.decode(data);
    } catch {
      return this.close(CLOSE_BROKEN);
    }
    if (frame.kind === KIND_SINK) return this.onSinkFrame(frame);
    if (frame.kind === KIND_FILE_BYTES || frame.kind === KIND_FILE_SAMPLES) {
      this.pending.get(frame.seq)?.resolve(frame);
      return;
    }
    this.close(CLOSE_BROKEN);
  }

  // ------------------------------------------------------------ panels
  private async panelOpen(message: Message): Promise<void> {
    const { id, panel: key, view: viewId } = message;
    if (typeof key !== "string" || !isInt(viewId, 1, 0xffffffff)) throw new RequestError("bad_request", "panel and view are wrong");
    const panel = this.runtime.panels.find((entry) => entry.key === key);
    if (!panel) throw new RequestError("not_found", "No such panel");
    if (this.usedViews.has(viewId)) throw new RequestError("bad_request", "This view is in use");
    this.usedViews.add(viewId);
    const view = new View(panel, viewId, this);
    const missing = [...panel.components()].filter((component) => !this.components.has(component)).sort();
    if (missing.length) {
      // Section 14.1: say so instead of opening half working.
      this.views.set(viewId, view);
      view.closed = true;
      const text = clip("Needs a newer app: " + missing.join(", "), 64);
      return this.answerOk(id, { rev: panel.rev, layout: [{ type: "page", items: [] }], values: {}, message: text });
    }
    const layout = panel.layout();
    this.views.set(viewId, view);
    view.opening = true;
    try {
      if (panel.openHandler) {
        const result = await panel.openHandler(view);
        if (result && typeof result === "object") {
          for (const [valueKey, value] of Object.entries(result)) checkValue(valueKey, value);
          Object.assign(view.values, result);
        }
      }
      const fields: Message = { rev: panel.rev, layout, values: { ...view.values } };
      if (Object.keys(view.actions).length) fields.actions = { ...view.actions };
      if (view.message !== null) fields.message = view.message;
      this.answerOk(id, fields);
    } catch (error) {
      this.views.delete(viewId);
      view.closed = true;
      throw error;
    } finally {
      view.opening = false;
    }
  }

  private openView(message: Message): View {
    if (!isInt(message.view, 1, 0xffffffff)) throw new RequestError("bad_request", "view is 1 to 2^32-1");
    const view = this.views.get(message.view);
    if (!view || view.closed) throw new RequestError("not_found", "No such view");
    return view;
  }

  private async panelSet(message: Message): Promise<void> {
    const view = this.openView(message);
    const item = typeof message.field === "string" ? view.panel.inputs.get(message.field) : undefined;
    if (!item) throw new RequestError("not_found", "No such field");
    try {
      checkInput(item, message.value);
    } catch (error) {
      throw new RequestError("bad_request", (error as Error).message);
    }
    let result: PanelValue = message.value;
    if (view.panel.setHandler) {
      const returned = await view.panel.setHandler(view, item.key, message.value);
      if (returned !== undefined && returned !== null) result = returned;
    }
    view.values[item.key] = result;
    this.answerOk(message.id, { value: result });
  }

  private async panelAction(message: Message): Promise<void> {
    const view = this.openView(message);
    const action = message.action;
    if (typeof action !== "string" || !view.panel.buttons.has(action)) throw new RequestError("not_found", "No such button");
    const state = view.actions[action];
    if (state && !state.enabled) throw new Refused(state.reason || "Not available now");
    await view.panel.actionHandler?.(view, action);
    this.answerOk(message.id);
  }

  private async notifyAction(message: Message): Promise<void> {
    const shown = typeof message.key === "string" ? this.notices.get(message.key) : undefined;
    const actions: { key: string }[] = shown?.actions ?? [];
    if (!shown || typeof message.action !== "string" || !actions.some((entry) => entry.key === message.action)) {
      throw new RequestError("not_found", "No such warning action");
    }
    await this.runtime.notifyActionHandler?.(message.key, message.action);
    this.answerOk(message.id);
  }

  private async closeView(view: View): Promise<void> {
    if (view.closed) return;
    view.closed = true;
    try {
      await view.panel.closeHandler?.(view);
    } catch (error) {
      this.runtime.log("a panel close handler failed", error);
    }
  }

  private sendPanels(): void {
    this.sendJson({ type: "panels", panels: this.runtime.panels.map((panel) => panel.summary()) });
  }

  /** @internal */
  panelsChanged(): void {
    if (this.panels && this.welcomeSent && this.statusReady && !this.closed) this.sendPanels();
  }

  /** @internal */
  sendNotify(message: Message): void {
    if (!this.panels || !this.welcomeSent || this.closed) return;
    if (message.clear) this.notices.delete(message.key);
    else this.notices.set(message.key, message);
    this.sendJson(message);
  }

  /** @internal Used by views. */
  sendNotice(message: Message): void {
    if (!this.closed) this.sendJson(message);
  }

  // ------------------------------------------------------------ signals
  private syncSignals(force = false): void {
    const version = this.runtime.signalVersion;
    if (!force && version === this.signalVersion) return;
    const current = new Map(this.runtime.signalList().map((signal) => [signal.key, signal]));
    const removed: number[] = [];
    for (const [key, [signal, id]] of [...this.known]) {
      if (current.get(key) !== signal) {
        removed.push(id);
        this.known.delete(key);
        this.keyById.delete(id);
        this.idByKey.delete(key);
        this.subscribedKeys.delete(key);
        this.backlog.delete(key);
      }
    }
    const added: Message[] = [];
    for (const [key, signal] of current) {
      if (this.known.has(key)) continue;
      const id = this.nextSignalId++;
      if (id > 0xffffffff) throw new ProtocolViolation("out of signal ids");
      this.known.set(key, [signal, id]);
      this.idByKey.set(key, id);
      this.keyById.set(id, key);
      added.push(definitionMessage(signal.definition, id));
    }
    this.signalVersion = version;
    if (added.length || removed.length || force) this.sendJson({ type: "signals", add: added, remove: removed });
  }

  private sendStatusNow(): void {
    const status = this.runtime.status;
    const message: Message = { type: "status", state: status.state };
    if (status.message) message.message = clip(status.message, MESSAGE_MAX);
    this.sendJson(message);
  }

  /** @internal */
  sendStatus(): void {
    if (this.welcomeSent && this.statusReady && !this.closed) this.sendStatusNow();
  }

  private pump(): void {
    this.syncSignals();
    this.collect();
    if (!this.backlog.size) return;
    this.pruneOneSecond();
    if (!this.backlog.size) return;
    const available = this.window - this.unacked;
    if (available <= 0) return;
    if (this.worstSize() > available) this.pruneUntil(available);
    if (!this.backlog.size) return;
    const keys = [...this.backlog.keys()].sort((a, b) => (this.idByKey.get(a) ?? Infinity) - (this.idByKey.get(b) ?? Infinity));
    const budget = BINARY_FRAME_MAX - 16 - 16 * keys.length;
    const perSignal = budget > 0 ? Math.max(1, Math.floor(budget / (24 * keys.length))) : Infinity;
    const blocks: protocol.Block[] = [];
    const counts = new Map<string, number>();
    for (const key of keys) {
      const id = this.idByKey.get(key);
      const queue = this.backlog.get(key)!;
      const count = Math.min(queue.length, perSignal);
      if (id === undefined || count < 1) continue;
      blocks.push({ id, ...queue.head(count) });
      counts.set(key, count);
    }
    if (!blocks.length) return;
    const seq = this.seq + 1;
    const frame = protocol.encodeLive(seq, this.dropped, blocks, this.runtime.epoch);
    this.sendBytes(frame);
    this.seq = seq;
    this.unacked += frame.length;
    this.sentFrames.push([seq, frame.length]);
    this.dropped = 0;
    for (const [key, count] of counts) {
      const queue = this.backlog.get(key)!;
      queue.drop(count);
      if (!queue.length) this.backlog.delete(key);
    }
  }

  private collect(): void {
    let taken = 0;
    for (const key of this.subscribedKeys) {
      const entry = this.known.get(key);
      if (!entry || !entry[0].pending.length) continue;
      const { times, values } = entry[0].pending.take();
      taken += times.length;
      let queue = this.backlog.get(key);
      if (!queue) this.backlog.set(key, (queue = new SampleBuffer()));
      queue.extend(times, values);
    }
    this.runtime.tookPending(taken);
    this.dropped += this.runtime.takeOverflowDropped();
  }

  private worstSize(): number {
    let size = 16;
    for (const queue of this.backlog.values()) size += 16 + 24 * queue.length;
    return size;
  }

  /** Drop the oldest sample of all signals; false when nothing is left. */
  private dropOldest(): boolean {
    let oldestKey: string | null = null;
    let oldest = Infinity;
    for (const [key, queue] of this.backlog) {
      if (queue.length && queue.firstTime() < oldest) {
        oldest = queue.firstTime();
        oldestKey = key;
      }
    }
    if (oldestKey === null) return false;
    const queue = this.backlog.get(oldestKey)!;
    queue.drop(1);
    this.dropped++;
    if (!queue.length) this.backlog.delete(oldestKey);
    return true;
  }

  private oldestTime(): number {
    let oldest = Infinity;
    for (const queue of this.backlog.values()) if (queue.length) oldest = Math.min(oldest, queue.firstTime());
    return oldest;
  }

  /** Keep at most one second of samples. */
  private pruneOneSecond(): void {
    let newest = -Infinity;
    for (const queue of this.backlog.values()) if (queue.length) newest = Math.max(newest, queue.lastTime());
    while (this.backlog.size && newest - this.oldestTime() > 1.0) {
      if (!this.dropOldest()) break;
    }
  }

  /** The estimate is 16 bytes per signal plus 24 bytes per sample. */
  private pruneUntil(limit: number): void {
    let total = 0;
    for (const queue of this.backlog.values()) total += queue.length;
    const excess = 16 + 16 * this.backlog.size + 24 * total - limit;
    for (let count = Math.ceil(excess / 24); count > 0; count--) if (!this.dropOldest()) break;
  }

  private onAck(message: Message): void {
    if (message.stream !== 0 || !isInt(message.seq, 0, 0xffffffff)) return;
    while (this.sentFrames.length && this.sentFrames[0][0] <= message.seq) this.unacked -= this.sentFrames.shift()![1];
    this.unacked = Math.max(this.unacked, 0);
  }

  // ------------------------------------------------------------ answers
  private answerOk(id: number, fields: Message = {}): void {
    this.sendJson({ type: "ok", re: id, ...fields });
    this.answered.add(id);
  }

  private answerError(id: number, code: string, message: string, fields?: Record<string, string>): void {
    const payload: Message = { type: "error", re: id, code, message: clip(message, MESSAGE_MAX) };
    if (fields && Object.keys(fields).length) payload.fields = fields;
    this.sendJson(payload);
  }

  private sendJson(message: Message): void {
    const text = JSON.stringify(message);
    if (Buffer.byteLength(text, "utf8") > TEXT_FRAME_MAX) throw new Error("a text frame is over 8 MiB");
    if (this.ws.readyState === this.ws.OPEN) this.ws.send(text);
  }

  private sendBytes(data: Buffer): void {
    if (this.ws.readyState === this.ws.OPEN) this.ws.send(data);
  }

  close(code: number): void {
    if (this.closed) return;
    this.closed = true;
    try {
      this.ws.close(code);
    } catch {
      // Already gone.
    }
  }

  /** @internal Send bye and close with 1000. */
  closeGracefully(): void {
    if (this.closed) return;
    this.sendJson({ type: "bye" });
    this.close(CLOSE_NORMAL);
  }
}
