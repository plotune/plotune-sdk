/**
 * The public API of plotune-sdk for Node.js, the same shape as plotune_sdk/runtime.py.
 *
 * An extension creates a PlotuneRuntime, declares signals, panels and handlers,
 * and calls start().  Desk starts it with a token in the environment (method A);
 * a user starts it and pastes the address it prints (method B).
 */

import { chmodSync, existsSync, mkdirSync, openSync, readFileSync, writeSync, closeSync } from "node:fs";
import type { IncomingMessage } from "node:http";
import { join, resolve } from "node:path";
import { WebSocketServer, type WebSocket } from "ws";
import {
  ALLOWED_ORIGINS, CONTRACT_VERSION, FIELD_ERROR_MAX, MAX_PANELS, MESSAGE_MAX, STATUS_STATES, SUBPROTOCOL,
  TEXT_FRAME_MAX, WEBSOCKET_PATH, type StatusState,
} from "./contract.ts";
import { isToken } from "./crypto.ts";
import { clip, InvalidSettings, RequestError } from "./errors.ts";
import { FormFile, RemoteFile, type FileRecording } from "./files.ts";
import { downgradeSchema, FormLayout, validateSchema, type FieldDefinition, type SettingsSchema } from "./forms.ts";
import { notifyMessage, Panel, type NotifyAction, type View } from "./panels.ts";
import { Session } from "./session.ts";
import { Signal, SignalRegistry, validateDefinition, type SignalOptions } from "./signals.ts";
import type { PlotuneEvent, Sink, SinkBatch } from "./sinks.ts";
import { defaultDataDir, loadOrCreateToken } from "./tokenstore.ts";

type Awaitable<T> = T | Promise<T>;
type Values = Record<string, any>;
type Fields = Record<string, FieldDefinition>;

const ID_RE = /^[a-z0-9-]{3,64}$/;
const MISSING = Symbol("missing");

export interface RuntimeOptions {
  /** Defaults to plugin.json. */
  id?: string;
  name?: string;
  version?: string;
  host?: string;
  port?: number;
  dataDir?: string;
  /** Keep settings values (not passwords) in the data folder between starts. */
  persistSettings?: boolean;
  /** Where log lines go; defaults to stderr. */
  log?: (message: string, error?: unknown) => void;
}

/** What a sink handler may return instead of setting sink.onBatch itself. */
export type SinkResult =
  | void
  | ((batch: SinkBatch) => Awaitable<void>)
  | { onBatch?: (batch: SinkBatch) => Awaitable<void>; onEvent?: (event: PlotuneEvent) => Awaitable<void>; onClose?: () => Awaitable<void> };

/** Command line options the SDK owns; everything else is left for the extension. */
export interface CliOptions {
  host?: string;
  port?: number;
  newToken: boolean;
  allowOrigins: string[];
  dataDir?: string;
  rest: string[];
}

export function parseArgs(argv: string[]): CliOptions {
  const options: CliOptions = { newToken: false, allowOrigins: [], rest: [] };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    const [flag, inline] = arg.startsWith("--") && arg.includes("=") ? [arg.slice(0, arg.indexOf("=")), arg.slice(arg.indexOf("=") + 1)] : [arg, undefined];
    const value = () => inline ?? argv[++i];
    switch (flag) {
      case "--host": options.host = value(); break;
      case "--port": options.port = Number(value()); break;
      case "--new-token": options.newToken = true; break;
      case "--allow-origin": options.allowOrigins.push(value()); break;
      case "--data-dir": options.dataDir = value(); break;
      default: options.rest.push(arg);
    }
  }
  return options;
}

export class PlotuneRuntime {
  host: string;
  port?: number;
  dataDir?: string;
  persistSettings: boolean;
  /** Unix seconds; sample times on the wire are relative to it. */
  readonly epoch = Date.now() / 1000;

  private readonly explicit: { id?: string; name?: string; version?: string };
  private manifest: Record<string, any> | null = null;
  private readonly logLine: (message: string, error?: unknown) => void;

  private readonly registry = new SignalRegistry();
  /** @internal */ signalVersion = 0;
  private currentStatus: { state: StatusState; message?: string } = { state: "idle" };
  private pendingTotal = 0;
  private pendingLimit = 1_000_000;
  private overflowDropped = 0;

  private settingsHandler?: () => Awaitable<FormLayout | SettingsSchema>;
  private settingsApplyHandler?: (values: Values) => Awaitable<void>;
  private settingsActionHandler?: (values: Values, button: string) => Awaitable<Values | void>;
  private fileHandler?: (file: RemoteFile) => Awaitable<FileRecording>;
  private sinkHandler?: (sink: Sink) => Awaitable<SinkResult>;
  /** @internal */ eventHandler?: (event: PlotuneEvent) => Awaitable<void>;
  private connectHandler?: (session: Session) => Awaitable<void>;
  /** @internal */ notifyActionHandler?: (key: string, action: string) => Awaitable<void>;
  private readonly panelMap = new Map<string, Panel>();

  private settingsValues: Values = {};
  private settingsPasswords: Record<string, string | null> = {};
  private defaults: Values = {};
  private buttonKeys = new Set<string>();

  private session: Session | null = null;
  private server: WebSocketServer | null = null;
  private token = "";
  private methodA = false;
  private stopResolve: (() => void) | null = null;

  constructor(options: RuntimeOptions = {}) {
    this.explicit = { id: options.id, name: options.name, version: options.version };
    this.host = options.host ?? "127.0.0.1";
    this.port = options.port;
    this.dataDir = options.dataDir;
    this.persistSettings = options.persistSettings ?? false;
    this.logLine = options.log ?? ((message, error) => {
      process.stderr.write(`plotune: ${message}${error === undefined ? "" : `: ${error instanceof Error ? error.stack ?? error.message : String(error)}`}\n`);
    });
  }

  /** @internal */
  log(message: string, error?: unknown): void {
    this.logLine(message, error);
  }

  // ------------------------------------------------------------- handlers
  /** The function that returns the settings form (a FormLayout or a schema). */
  onSettings(handler: () => Awaitable<FormLayout | SettingsSchema>): void {
    this.settingsHandler = handler;
  }

  /** Receives submitted values; throw InvalidSettings to report field errors (nothing is applied). */
  onSettingsApply(handler: (values: Values) => Awaitable<void>): void {
    this.settingsApplyHandler = handler;
  }

  /** A settings button: handler(values, button) may return new values. */
  onSettingsAction(handler: (values: Values, button: string) => Awaitable<Values | void>): void {
    this.settingsActionHandler = handler;
  }

  /** Opens a file the app sent and returns a FileRecording. */
  onFile(handler: (file: RemoteFile) => Awaitable<FileRecording>): void {
    this.fileHandler = handler;
  }

  /** Opens a sink: set sink.onBatch, onEvent and onClose, or return them. */
  onSink(handler: (sink: Sink) => Awaitable<SinkResult>): void {
    this.sinkHandler = handler;
  }

  /** Receives conditional events of events sinks; a per-sink onEvent wins. */
  onEvent(handler: (event: PlotuneEvent) => Awaitable<void>): void {
    this.eventHandler = handler;
  }

  /** Called after a successful handshake. */
  onConnect(handler: (session: Session) => Awaitable<void>): void {
    this.connectHandler = handler;
  }

  /** A warning's action: handler(key, action); throw Refused when it is not done now. */
  onNotifyAction(handler: (key: string, action: string) => Awaitable<void>): void {
    this.notifyActionHandler = handler;
  }

  // --------------------------------------------------------------- panels
  /** Declare a panel; add pages with panel.addPage(). */
  panel(key: string, title: string, options: { description?: string; icon?: string } = {}): Panel {
    if (this.panelMap.has(key)) throw new Error(`panel ${key} is already declared`);
    if (this.panelMap.size >= MAX_PANELS) throw new Error(`at most ${MAX_PANELS} panels`);
    const panel = new Panel(key, title, options);
    panel.host = {
      panelsChanged: () => this.session?.panelsChanged(),
      views: (owner) => (this.session ? [...this.session.views.values()].filter((view) => view.panel === owner && !view.closed) : []),
    };
    this.panelMap.set(key, panel);
    this.session?.panelsChanged();
    return panel;
  }

  removePanel(key: string): void {
    const panel = this.panelMap.get(key);
    if (!panel) return;
    this.panelMap.delete(key);
    panel.host = null;
    this.session?.panelsChanged();
  }

  get panels(): Panel[] {
    return [...this.panelMap.values()];
  }

  /** Show a warning (section 14.7); one with the same key replaces it.  Only for an app with panels. */
  notify(key: string, title: string, text: string, options: { level?: "warning" | "critical"; actions?: NotifyAction[] } = {}): void {
    const message = notifyMessage(key, title, text, options.level ?? "warning", options.actions);
    this.session?.sendNotify(message);
  }

  clearNotify(key: string): void {
    this.session?.sendNotify({ type: "notify", key, clear: true });
  }

  // -------------------------------------------------------------- signals
  /** Declare a live signal; push values with signal.push(). */
  signal(key: string, options: SignalOptions = {}): Signal {
    const signal = this.registry.add(validateDefinition(key, options));
    signal.owner = this.signalOwner;
    this.signalVersion++;
    return signal;
  }

  /** Change a signal; the app sees a remove and an add with the same key. */
  updateSignal(key: string, changes: SignalOptions): Signal {
    const old = this.registry.signals.get(key);
    if (!old) throw new Error(`no signal ${key}`);
    const definition = validateDefinition(key, { ...old.definition, ...changes });
    this.dropSignal(old);
    const signal = this.registry.add(definition);
    signal.owner = this.signalOwner;
    this.signalVersion++;
    return signal;
  }

  removeSignal(key: string): void {
    const signal = this.registry.signals.get(key);
    if (!signal) return;
    this.dropSignal(signal);
    this.signalVersion++;
  }

  private dropSignal(signal: Signal): void {
    this.tookPending(signal.pending.length);
    signal.pending.clear();
    signal.owner = null;
    this.registry.signals.delete(signal.key);
  }

  signalList(): Signal[] {
    return [...this.registry.signals.values()];
  }

  signalGet(key: string): Signal | undefined {
    return this.registry.signals.get(key);
  }

  private readonly signalOwner = {
    isSubscribed: (signal: Signal) => this.session !== null && this.session.subscribedKeys.has(signal.key),
    pushed: (signal: Signal, count: number) => {
      this.pendingTotal += count;
      let overflow = this.pendingTotal - this.pendingLimit;
      if (overflow <= 0) return;
      const removed = Math.min(overflow, signal.pending.length);
      signal.pending.drop(removed);
      this.pendingTotal -= removed;
      this.overflowDropped += removed;
      overflow -= removed;
    },
  };

  /** @internal */
  tookPending(count: number): void {
    if (count > 0) this.pendingTotal = Math.max(0, this.pendingTotal - count);
  }

  /** @internal */
  takeOverflowDropped(): number {
    const dropped = this.overflowDropped;
    this.overflowDropped = 0;
    return dropped;
  }

  // --------------------------------------------------------------- status
  get status(): { state: StatusState; message?: string } {
    return { ...this.currentStatus };
  }

  /** The current settings values, for an extension that keeps its own state. */
  get settings(): Values {
    return { ...this.settingsValues };
  }

  /** Set the extension's own state: idle, connecting, running or error. */
  setStatus(state: StatusState, message?: string): void {
    if (!STATUS_STATES.includes(state)) throw new Error(`state is one of ${STATUS_STATES.join(", ")}`);
    this.currentStatus = message ? { state, message: clip(String(message), MESSAGE_MAX) } : { state };
    this.session?.sendStatus();
  }

  // -------------------------------------------------------------- session
  get extensionInfo(): { id: string; name: string; version: string } {
    const manifest = this.manifest ?? {};
    const id = this.explicit.id ?? manifest.id;
    if (typeof id !== "string" || !ID_RE.test(id)) {
      throw new Error(`the extension id is 3 to 64 characters of a-z, 0-9 and -; got ${JSON.stringify(id)}`);
    }
    return { id, name: String(this.explicit.name ?? manifest.name ?? id), version: String(this.explicit.version ?? manifest.version ?? "1.0.0") };
  }

  get features(): string[] {
    const features = ["signals"];
    if (this.settingsHandler) features.push("settings");
    if (this.fileHandler) features.push("files");
    if (this.sinkHandler || this.eventHandler) features.push("sinks");
    if (this.eventHandler) features.push("events");
    if (this.panelMap.size) features.push("panels");
    return features;
  }

  /** @internal */
  claimSession(session: Session): boolean {
    if (this.session !== null && !this.session.closed) return false;
    this.session = session;
    return true;
  }

  /** @internal */
  releaseSession(session: Session): void {
    if (this.session === session) this.session = null;
  }

  /** @internal */
  async connected(session: Session): Promise<void> {
    await this.connectHandler?.(session);
  }

  // ------------------------------------------------------------- settings
  /** @internal */
  async settingsPayload(session: Session): Promise<[SettingsSchema, Values]> {
    let [schema, fields] = await this.schema();
    let values = this.displayValues(fields);
    this.remember(fields, values);
    if (!session.appPanels) {
      schema = downgradeSchema(schema);
      values = choiceValuesAsLabels(fields, values);
    }
    return [schema, values];
  }

  /** @internal */
  async applySettings(incoming: Values, session: Session, button: string | null): Promise<[SettingsSchema, Values]> {
    const [, fields] = await this.schema();
    if (!session.appPanels) incoming = choiceLabelsAsValues(fields, incoming);
    if (button !== null) {
      if (!this.buttonKeys.has(button) || !this.settingsActionHandler) throw new RequestError("not_found", "No such button");
      // A button sees the values but they are not applied; only the values it returns become current.
      const { proposed, passwords, files } = this.translate(incoming, fields, session);
      try {
        const result = await this.settingsActionHandler(proposed, button);
        if (result && typeof result === "object") this.commit(fields, this.normalizeValues(result, fields), passwords, files);
      } finally {
        closeFiles(files);
      }
    } else {
      const { proposed, passwords, files, errors } = this.translate(incoming, fields, session);
      try {
        if (Object.keys(errors).length) throw new InvalidSettings(errors);
        await this.settingsApplyHandler?.(proposed);
        this.commit(fields, proposed, passwords, files);
      } finally {
        closeFiles(files);
      }
    }
    if (this.persistSettings) {
      try {
        this.saveSettings();
      } catch (error) {
        this.log("the settings could not be saved", error);
      }
    }
    return this.settingsPayload(session);
  }

  private async schema(): Promise<[SettingsSchema, Fields]> {
    if (!this.settingsHandler) throw new RequestError("not_supported", "This extension has no settings");
    const result = await this.settingsHandler();
    let schema: SettingsSchema;
    if (result instanceof FormLayout) {
      schema = result.toSchema();
      this.defaults = result.initialValues();
      this.buttonKeys = new Set(result.buttonKeys());
    } else if (result && typeof result === "object") {
      validateSchema(result);
      schema = result;
      this.defaults = Object.fromEntries(Object.entries(result.fields).map(([key, definition]) => [key, defaultFor(definition)]));
      this.buttonKeys = new Set(Object.keys(result.fields).filter((key) => result.fields[key].type === "button"));
    } else {
      throw new RequestError("internal", "The settings form is missing");
    }
    return [schema, schema.fields];
  }

  private displayValues(fields: Fields): Values {
    const values: Values = {};
    for (const [key, definition] of Object.entries(fields)) {
      if (definition.type === "button") continue;
      if (definition.type === "password") values[key] = this.settingsPasswords[key] != null;
      else if (key in this.settingsValues) values[key] = normalizeValue(this.settingsValues[key], definition, this.defaults[key]);
      else values[key] = key in this.defaults ? this.defaults[key] : defaultFor(definition);
    }
    return values;
  }

  private remember(fields: Fields, values: Values): void {
    const kept: Values = {};
    for (const [key, value] of Object.entries(values)) {
      const type = fields[key]?.type;
      if (type !== undefined && type !== "button" && type !== "password") kept[key] = value;
    }
    this.settingsValues = kept;
  }

  private translate(incoming: Values, fields: Fields, session: Session) {
    const proposed: Values = {};
    const passwords = { ...this.settingsPasswords };
    const files: Record<string, FormFile | null> = {};
    const errors: Record<string, string> = {};
    for (const [key, definition] of Object.entries(fields)) {
      const kind = definition.type;
      if (kind === "button") continue;
      const raw: any = key in incoming ? incoming[key] : MISSING;
      if (kind === "password") {
        if (raw === MISSING || raw === true) {
          if (definition.required && !passwords[key]) errors[key] = "Required";
        } else if (raw === false) {
          passwords[key] = null;
          if (definition.required) errors[key] = "Required";
        } else if (typeof raw === "string") {
          if (!raw && definition.required) errors[key] = "Required";
          else passwords[key] = raw;
        } else errors[key] = "A password";
        continue;
      }
      if (kind === "file") {
        if (raw === MISSING) {
          const kept = this.settingsValues[key];
          files[key] = kept && typeof kept.name === "string" ? new FormFile(kept.name) : null;
        } else if (raw === null) {
          files[key] = null;
        } else if (typeof raw === "object" && "file" in raw) {
          const { file: handle, name, size } = raw;
          if (!Number.isInteger(handle) || handle < 1 || handle > 0xffffffff || typeof name !== "string" || !Number.isInteger(size) || size < 0) {
            errors[key] = "A file";
            continue;
          }
          files[key] = new FormFile(name, size, new RemoteFile(session, handle, name, size));
        } else if (typeof raw === "object" && typeof raw.name === "string") {
          files[key] = new FormFile(raw.name);
        } else {
          errors[key] = "A file";
          continue;
        }
        if (definition.required && files[key] === null) errors[key] = "Required";
        continue;
      }
      const value = raw === MISSING ? (key in this.settingsValues ? this.settingsValues[key] : this.defaults[key]) : raw;
      if (kind === "text") {
        if (typeof value !== "string") errors[key] = "Text";
        else if (definition.required && !value) errors[key] = "Required";
      } else if (kind === "number" || kind === "slider") {
        if (typeof value !== "number" || !Number.isFinite(value)) errors[key] = "A number";
        else if (definition.min !== undefined && value < definition.min) errors[key] = `At least ${definition.min}`;
        else if (definition.max !== undefined && value > definition.max) errors[key] = `At most ${definition.max}`;
      } else if (kind === "checkbox" || kind === "switch") {
        if (typeof value !== "boolean") errors[key] = "On or off";
      } else if (kind === "choice") {
        if (!optionValues(definition).includes(value)) errors[key] = "Choose one";
      } else if (kind === "combobox") {
        if (typeof value !== "string" || !(definition.options ?? []).includes(value)) errors[key] = "Choose one";
      }
      proposed[key] = value;
    }
    for (const [key, definition] of Object.entries(fields)) {
      if (definition.type === "password") proposed[key] = passwords[key] ?? null;
      else if (definition.type === "file") proposed[key] = files[key] ?? null;
    }
    for (const key of Object.keys(errors)) errors[key] = clip(errors[key], FIELD_ERROR_MAX);
    return { proposed, passwords, files, errors };
  }

  private commit(fields: Fields, proposed: Values, passwords: Record<string, string | null>, files: Record<string, FormFile | null>): void {
    const kept: Values = {};
    for (const [key, definition] of Object.entries(fields)) {
      if (definition.type === "button" || definition.type === "password") continue;
      if (definition.type === "file") kept[key] = files[key] ? { name: files[key]!.name } : null;
      else if (key in proposed) kept[key] = proposed[key];
    }
    this.settingsValues = kept;
    this.settingsPasswords = passwords;
  }

  private normalizeValues(values: Values, fields: Fields): Values {
    const result: Values = {};
    for (const [key, definition] of Object.entries(fields)) {
      if (definition.type === "button") continue;
      result[key] = key in values ? normalizeValue(values[key], definition, this.defaults[key]) : this.settingsValues[key];
    }
    return result;
  }

  // ---------------------------------------------------------- files, sinks
  /** @internal */
  async openFile(remote: RemoteFile): Promise<FileRecording> {
    if (!this.fileHandler) throw new RequestError("not_supported", "This extension has no files");
    const recording = await this.fileHandler(remote);
    if (!recording || !Array.isArray(recording.signals)) throw new RequestError("bad_request", "The file reader returned no recording");
    return recording;
  }

  /** @internal */
  async openSink(sink: Sink): Promise<void> {
    let result: SinkResult;
    if (sink.zone !== undefined && sink.view) {
      await sink.view.panel.zoneHandler?.(sink.view, sink.zone, sink);
      return;
    }
    if (sink.mode === "events") {
      if (!this.eventHandler && !this.sinkHandler) throw new RequestError("not_supported", "This extension has no events");
      if (!this.sinkHandler) return;
    } else if (!this.sinkHandler) {
      throw new RequestError("not_supported", "This extension has no sinks");
    }
    result = await this.sinkHandler(sink);
    if (result === undefined || result === null) return;
    if (typeof result === "function") {
      if (sink.mode === "events") sink.onEvent = result as unknown as (event: PlotuneEvent) => Awaitable<void>;
      else sink.onBatch = result;
    } else if (typeof result === "object") {
      sink.onBatch = result.onBatch;
      sink.onEvent = result.onEvent;
      if (result.onClose) sink.onClose = result.onClose;
    } else {
      throw new RequestError("bad_request", "The sink handler returned no handler");
    }
  }

  // ------------------------------------------------------------ data files
  /** A path in the extension's own data folder (created, 0700). */
  dataPath(name: string): string {
    const root = this.dataDir ?? defaultDataDir(this.extensionInfo.id);
    mkdirSync(root, { recursive: true, mode: 0o700 });
    try {
      chmodSync(root, 0o700);
    } catch {
      // Not every file system keeps modes.
    }
    return join(root, name);
  }

  /** Write the current settings as JSON, readable only by the user. */
  saveSettings(path?: string, includePasswords = false): string {
    const target = path ?? this.dataPath("settings.json");
    const payload: Values = { ...this.settingsValues };
    if (includePasswords) for (const [key, value] of Object.entries(this.settingsPasswords)) if (value != null) payload[key] = value;
    const fd = openSync(target, "w", 0o600);
    try {
      writeSync(fd, JSON.stringify(payload));
    } finally {
      closeSync(fd);
    }
    try {
      chmodSync(target, 0o600);
    } catch {
      // Not every file system keeps modes.
    }
    return target;
  }

  loadSettings(path?: string): void {
    const target = path ?? this.dataPath("settings.json");
    try {
      const payload = JSON.parse(readFileSync(target, "utf8"));
      if (payload && typeof payload === "object" && !Array.isArray(payload)) Object.assign(this.settingsValues, payload);
    } catch {
      // No saved settings.
    }
  }

  // ----------------------------------------------------------------- start
  /**
   * Run the extension until stop() or, under Desk, until stdin ends.
   * Resolves with the port once the server listens; the returned `done` resolves when it stopped.
   */
  async start(argv: string[] = process.argv.slice(2)): Promise<{ port: number; done: Promise<void> }> {
    const options = parseArgs(argv);
    if (options.dataDir) this.dataDir = options.dataDir;
    this.manifest = readManifest(resolve(process.cwd(), "plugin.json"));
    const info = this.extensionInfo;
    const envToken = process.env.PLOTUNE_EXTENSION_TOKEN;
    if (envToken !== undefined) {
      if (!isToken(envToken)) throw new Error("PLOTUNE_EXTENSION_TOKEN is not a valid extension token");
      this.token = envToken;
      this.methodA = true;
    } else {
      this.token = loadOrCreateToken(this.dataDir ?? defaultDataDir(info.id), options.newToken);
    }
    if (this.persistSettings) this.loadSettings();

    const host = options.host ?? this.host;
    const port = this.methodA ? 0 : options.port ?? this.port ?? Number(this.manifest?.port ?? 0);
    if (!Number.isInteger(port) || port < 0 || port > 65535) throw new Error("the port is 0 to 65535");
    const origins = new Set([...ALLOWED_ORIGINS, ...options.allowOrigins]);

    const server = new WebSocketServer({
      host,
      port,
      maxPayload: TEXT_FRAME_MAX,
      perMessageDeflate: false,
      handleProtocols: (offered) => (offered.has(SUBPROTOCOL) ? SUBPROTOCOL : false),
      verifyClient: (info: { origin?: string; req: IncomingMessage }, done: (ok: boolean, code?: number, message?: string) => void) => {
        if (new URL(info.req.url ?? "/", "http://localhost").pathname !== WEBSOCKET_PATH) return done(false, 404, "not found");
        const origin = info.req.headers.origin;
        if (origin !== undefined && !origins.has(origin)) return done(false, 403, "origin not allowed");
        const offered = String(info.req.headers["sec-websocket-protocol"] ?? "").split(",").map((part) => part.trim());
        if (!offered.includes(SUBPROTOCOL)) return done(false, 400, "wrong subprotocol");
        done(true);
      },
    });
    this.server = server;
    server.on("connection", (ws: WebSocket) => {
      const session = new Session(this, ws, this.token);
      const alive = setInterval(() => ws.ping(), 10_000);
      ws.on("close", () => clearInterval(alive));
      session.start();
    });
    await new Promise<void>((ready, fail) => {
      server.once("listening", ready);
      server.once("error", fail);
    });
    const address = server.address();
    const actualPort = typeof address === "object" && address !== null ? address.port : port;

    const done = new Promise<void>((resolveStop) => {
      this.stopResolve = resolveStop;
    }).then(() => this.shutdown());
    if (this.methodA) {
      process.stdout.write(JSON.stringify({ plotune: "extension", contract: CONTRACT_VERSION, port: actualPort }) + "\n");
      process.stdin.on("end", () => this.stop());
      process.stdin.on("error", () => this.stop());
      process.stdin.resume();
    } else {
      process.stderr.write(`ws://${host}:${actualPort}${WEBSOCKET_PATH}#token=${this.token}\n`);
    }
    for (const signal of ["SIGINT", "SIGTERM"] as const) process.once(signal, () => this.stop());
    this.log(`extension ${info.id} ${info.version}`);
    return { port: actualPort, done };
  }

  /** Ask the runtime to stop: bye to the app, then the server closes. */
  stop(): void {
    const resolveStop = this.stopResolve;
    this.stopResolve = null;
    resolveStop?.();
  }

  private async shutdown(): Promise<void> {
    this.session?.closeGracefully();
    const server = this.server;
    this.server = null;
    process.stdin.pause();
    if (!server) return;
    for (const client of server.clients) client.terminate();
    await new Promise<void>((closed) => server.close(() => closed()));
  }
}

function readManifest(path: string): Record<string, any> | null {
  if (!existsSync(path)) return null;
  let data: unknown;
  try {
    data = JSON.parse(readFileSync(path, "utf8"));
  } catch (error) {
    throw new Error(`plugin.json cannot be read: ${(error as Error).message}`);
  }
  if (typeof data !== "object" || data === null || Array.isArray(data)) throw new Error("plugin.json is an object");
  if ((data as any).contract !== CONTRACT_VERSION) {
    throw new Error("this extension's plugin.json is not contract 2; version 1 extensions are not supported");
  }
  return data as Record<string, any>;
}

function closeFiles(files: Record<string, FormFile | null>): void {
  for (const file of Object.values(files)) file?.close();
}

function optionValues(definition: FieldDefinition): unknown[] {
  return (definition.options ?? []).map((option: { value: unknown }) => option.value);
}

function defaultFor(definition: FieldDefinition): unknown {
  switch (definition.type) {
    case "number":
    case "slider":
      return definition.min ?? 0;
    case "checkbox":
    case "switch":
    case "password":
      return false;
    case "choice":
      return optionValues(definition)[0];
    case "combobox":
      return (definition.options ?? [""])[0];
    case "file":
    case "button":
      return null;
    default:
      return "";
  }
}

function normalizeValue(value: any, definition: FieldDefinition, fallback: unknown): unknown {
  switch (definition.type) {
    case "number":
    case "slider": {
      if (typeof value === "number") return value;
      if (value === null || value === undefined || value === "") return fallback ?? 0;
      const number = Number(value);
      return Number.isFinite(number) ? number : value;
    }
    case "text":
      return value === null || value === undefined ? "" : String(value);
    case "checkbox":
    case "switch":
    case "password":
      return Boolean(value);
    case "choice": {
      const values = optionValues(definition);
      return values.includes(value) ? value : values[0];
    }
    case "combobox": {
      const options: string[] = definition.options ?? [];
      return options.includes(value) ? value : options[0] ?? "";
    }
    case "file":
      return value && typeof value.name === "string" ? { name: value.name } : value ?? null;
    default:
      return value;
  }
}

/** Values for an app without panels: a choice is sent as its label. */
function choiceValuesAsLabels(fields: Fields, values: Values): Values {
  const result = { ...values };
  for (const [key, definition] of Object.entries(fields)) {
    if (definition.type !== "choice" || !(key in result)) continue;
    const option = definition.options.find((entry: { value: unknown }) => entry.value === result[key]);
    if (option) result[key] = option.label;
  }
  return result;
}

function choiceLabelsAsValues(fields: Fields, values: Values): Values {
  const result = { ...values };
  for (const [key, definition] of Object.entries(fields)) {
    if (definition.type !== "choice" || !(key in result)) continue;
    const option = definition.options.find((entry: { label: unknown }) => entry.label === result[key]);
    if (option) result[key] = option.value;
  }
  return result;
}

export type { View };
