/**
 * Panels (contract section 14): live forms the extension describes and the app draws.
 *
 * A Panel has pages, sections and items.  Each copy the app opens is a View
 * with its own values; change them with view.update() (or panel.update() for
 * every open view of the panel).
 */

import {
  LABEL_MAX, NOTIFY_ACTIONS_MAX, NOTIFY_TEXT_MAX, PANEL_ITEMS_MAX, PANEL_PAGES_MAX, PANEL_SECTIONS_MAX,
  PANEL_TEXT_FIELD_MAX, PANEL_TEXT_MAX, SIGNAL_KINDS, type SignalKind,
} from "./contract.ts";
import { clip } from "./errors.ts";
import { checkLabel, normalizeOptions, type OptionInput, type OptionValue } from "./forms.ts";
import type { Sink } from "./sinks.ts";

const KEY = /^[a-z0-9-]{1,40}$/;
const CONFIRM = ["none", "ask", "arm"];
const TONES = ["good", "warning", "bad", "neutral"];
const INPUT_TYPES = ["number", "slider", "switch", "choice", "text"];

export type Confirm = "none" | "ask" | "arm";
export type Tone = "good" | "warning" | "bad" | "neutral";
export type PanelValue = number | boolean | string | { tone: Tone; text: string } | { label: string; value: number }[];
export type ActionState = boolean | { enabled: boolean; reason?: string };
type Item = Record<string, any> & { type: string };
type Awaitable<T> = T | Promise<T>;

export function checkKey(key: unknown, what = "key"): string {
  if (typeof key !== "string" || !KEY.test(key)) throw new Error(`a ${what} is 1 to 40 of a-z, 0-9 and -: ${String(key)}`);
  return key;
}

function finite(value: unknown, what: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new Error(`${what} is a finite number: ${String(value)}`);
  return value;
}

function common(item: Item, options: { confirm?: Confirm; span?: number }): Item {
  if (options.confirm !== undefined) {
    if (!CONFIRM.includes(options.confirm)) throw new Error("confirm is none, ask or arm");
    item.confirm = options.confirm;
  }
  if (options.span !== undefined) {
    if (!Number.isInteger(options.span) || options.span < 1 || options.span > 4) throw new Error("span is 1 to 4");
    item.span = options.span;
  }
  return item;
}

function range(item: Item, min?: number, max?: number, step?: number): Item {
  if (min !== undefined) item.min = finite(min, "min");
  if (max !== undefined) item.max = finite(max, "max");
  if (min !== undefined && max !== undefined && min > max) throw new Error(`${item.key ?? item.label}: min is larger than max`);
  if (step !== undefined) {
    if (finite(step, "step") <= 0) throw new Error("step is above 0");
    item.step = step;
  }
  return item;
}

function display(type: string, label: string, key?: string, signal?: string): Item {
  const item: Item = { type };
  if ((key === undefined) === (signal === undefined)) throw new Error(`a ${type} display has a key or a signal, not both`);
  if (key !== undefined) item.key = checkKey(key);
  else {
    if (type !== "value" && type !== "meter") throw new Error(`a ${type} display takes no signal`);
    if (typeof signal !== "string" || signal.length < 1 || signal.length > 256) throw new Error("a signal key is 1 to 256 characters");
    item.signal = signal;
  }
  item.label = checkLabel(label);
  return item;
}

interface Layout {
  confirm?: Confirm;
  span?: number;
}

/** Items shared by pages and sections.  Every add* returns this. */
class Items {
  protected readonly panel: Panel;
  protected readonly node: Item;

  constructor(panel: Panel, node: Item) {
    this.panel = panel;
    this.node = node;
  }

  protected add(item: Item, initial?: unknown): this {
    this.panel.register(item, initial);
    this.node.items.push(item);
    return this;
  }

  addNumber(key: string, label: string, options: Layout & { default?: number; min?: number; max?: number; step?: number; unit?: string; presets?: number[] } = {}): this {
    const item = range({ type: "number", key: checkKey(key), label: checkLabel(label) }, options.min, options.max, options.step);
    if (options.unit !== undefined) item.unit = checkLabel(options.unit, 32);
    if (options.presets !== undefined) {
      if (options.presets.length > 8) throw new Error("at most 8 presets");
      item.presets = options.presets.map((value) => finite(value, "a preset"));
    }
    return this.add(common(item, options), options.default);
  }

  addSlider(key: string, label: string, options: Layout & { default?: number; min?: number; max?: number; step?: number; unit?: string } = {}): this {
    const item = range({ type: "slider", key: checkKey(key), label: checkLabel(label) }, options.min ?? 0, options.max ?? 100, options.step);
    if (options.unit !== undefined) item.unit = checkLabel(options.unit, 32);
    return this.add(common(item, options), options.default);
  }

  addSwitch(key: string, label: string, options: Layout & { default?: boolean } = {}): this {
    return this.add(common({ type: "switch", key: checkKey(key), label: checkLabel(label) }, options), options.default);
  }

  /** options: [value, label] pairs, {value, label} objects or plain values. */
  addChoice(key: string, label: string, choices: Iterable<OptionInput>, options: Layout & { default?: OptionValue } = {}): this {
    const item = { type: "choice", key: checkKey(key), label: checkLabel(label), options: normalizeOptions(choices) };
    return this.add(common(item, options), options.default);
  }

  addText(key: string, label: string, options: Layout & { default?: string; maxLength?: number } = {}): this {
    const item: Item = { type: "text", key: checkKey(key), label: checkLabel(label) };
    if (options.maxLength !== undefined) {
      if (!Number.isInteger(options.maxLength) || options.maxLength < 1 || options.maxLength > 256) throw new Error("maxLength is 1 to 256");
      item.maxLength = options.maxLength;
    }
    return this.add(common(item, options), options.default);
  }

  /** A value from values[key], or the latest sample of one of the extension's own signals. */
  addValue(label: string, source: { key?: string; signal?: string; span?: number }): this {
    return this.add(common(display("value", label, source.key, source.signal), source));
  }

  /** Shows {tone, text}; see indicator(). */
  addIndicator(key: string, label: string, options: { span?: number } = {}): this {
    return this.add(common(display("indicator", label, key), options));
  }

  addMeter(label: string, source: { key?: string; signal?: string; min?: number; max?: number; span?: number }): this {
    return this.add(common(range(display("meter", label, source.key, source.signal), source.min, source.max), source));
  }

  /** Shows [{label, value}, ...]. */
  addPie(key: string, label: string, options: { span?: number } = {}): this {
    return this.add(common(display("pie", label, key), options));
  }

  addButton(action: string, label: string, options: Layout = {}): this {
    return this.add(common({ type: "button", action: checkKey(action, "button action"), label: checkLabel(label) }, options));
  }

  addLink(label: string, url: string, options: { span?: number } = {}): this {
    if (typeof url !== "string" || !url.startsWith("https://") || url.length > 2048) throw new Error(`a link is an https address: ${url}`);
    return this.add(common({ type: "link", label: checkLabel(label), url }, options));
  }

  /** A drop target for the app's signals; they arrive on a sink (see panel.onZone). */
  addZone(key: string, label: string, options: { kinds?: SignalKind[]; count?: number; required?: boolean; span?: number } = {}): this {
    const kinds = [...new Set<SignalKind>(options.kinds ?? ["number"])];
    if (!kinds.length || kinds.some((kind) => !SIGNAL_KINDS.includes(kind))) throw new Error("kinds are some of number, boolean, enum");
    const count = options.count ?? 1;
    if (!Number.isInteger(count) || count < 1 || count > 8) throw new Error("count is 1 to 8");
    const item = { type: "zone", key: checkKey(key), label: checkLabel(label), kinds, count, required: Boolean(options.required) };
    return this.add(common(item, options));
  }
}

export class Section extends Items {}

export class Page extends Items {
  addSection(label?: string, options: { columns?: number } = {}): Section {
    const node = makeNode("section", label, options.columns);
    this.node.items.push(node);
    if (++this.panel.sectionCount > PANEL_SECTIONS_MAX) throw new Error(`a panel has at most ${PANEL_SECTIONS_MAX} sections`);
    return new Section(this.panel, node);
  }
}

function makeNode(type: string, label?: string, columns?: number): Item {
  const node: Item = { type };
  if (label !== undefined) node.label = checkLabel(label);
  if (columns !== undefined) {
    if (!Number.isInteger(columns) || columns < 1 || columns > 4) throw new Error("columns is 1 to 4");
    node.columns = columns;
  }
  node.items = [];
  return node;
}

/** What a panel needs from the runtime and the session. */
export interface PanelHost {
  panelsChanged(): void;
  views(panel: Panel): View[];
}

export interface ViewSender {
  sendNotice(message: Record<string, unknown>): void;
}

/** A panel: its description, handlers and open views.  Create it with runtime.panel(). */
export class Panel {
  readonly key: string;
  readonly title: string;
  readonly description?: string;
  readonly icon?: string;
  /** Goes up with changed(); the app opens the panel again. */
  rev = 0;
  readonly pages: Item[] = [];
  /** @internal */ readonly defaults: Record<string, PanelValue> = {};
  /** @internal */ readonly inputs = new Map<string, Item>();
  /** @internal */ readonly buttons = new Set<string>();
  /** @internal */ readonly zones = new Map<string, Item>();
  /** @internal */ sectionCount = 0;
  /** @internal */ host: PanelHost | null = null;
  private readonly keys = new Set<string>();
  private itemCount = 0;

  /** @internal */ openHandler?: (view: View) => Awaitable<Record<string, PanelValue> | void>;
  /** @internal */ setHandler?: (view: View, key: string, value: PanelValue) => Awaitable<PanelValue | void>;
  /** @internal */ actionHandler?: (view: View, action: string) => Awaitable<void>;
  /** @internal */ closeHandler?: (view: View) => Awaitable<void>;
  /** @internal */ zoneHandler?: (view: View, key: string, sink: Sink) => Awaitable<void>;

  constructor(key: string, title: string, options: { description?: string; icon?: string } = {}) {
    this.key = checkKey(key, "panel key");
    this.title = checkLabel(title);
    if (options.description !== undefined) this.description = checkLabel(options.description, PANEL_TEXT_MAX);
    if (options.icon !== undefined) this.icon = checkLabel(options.icon);
  }

  addPage(label?: string, options: { columns?: number } = {}): Page {
    if (this.pages.length >= PANEL_PAGES_MAX) throw new Error(`a panel has at most ${PANEL_PAGES_MAX} pages`);
    const node = makeNode("page", label, options.columns);
    this.pages.push(node);
    return new Page(this, node);
  }

  /** @internal */
  register(item: Item, initial: unknown): void {
    if (++this.itemCount > PANEL_ITEMS_MAX) throw new Error(`a panel has at most ${PANEL_ITEMS_MAX} items`);
    const name: string | undefined = item.key ?? item.action;
    if (name !== undefined) {
      if (this.keys.has(name)) throw new Error(`${name} is used twice in panel ${this.key}`);
      this.keys.add(name);
    }
    if (INPUT_TYPES.includes(item.type)) {
      this.inputs.set(name!, item);
      if (initial !== undefined && initial !== null) {
        checkInput(item, initial);
        this.defaults[name!] = initial as PanelValue;
      }
    } else if (item.type === "button") this.buttons.add(name!);
    else if (item.type === "zone") this.zones.set(name!, item);
  }

  /** @internal The description sent in the answer to panel.open. */
  layout(): Item[] {
    if (!this.pages.length) throw new Error(`panel ${this.key} has no page`);
    return JSON.parse(JSON.stringify(this.pages));
  }

  /** @internal Every component the description uses. */
  components(): Set<string> {
    const used = new Set<string>();
    const walk = (nodes: Item[]) => {
      for (const node of nodes) {
        used.add(node.type);
        if (node.items) walk(node.items);
      }
    };
    walk(this.pages);
    return used;
  }

  /** @internal */
  summary(): Record<string, unknown> {
    const entry: Record<string, unknown> = { key: this.key, title: this.title };
    if (this.description !== undefined) entry.description = this.description;
    if (this.icon !== undefined) entry.icon = this.icon;
    entry.rev = this.rev;
    return entry;
  }

  /** Call after changing the description: the rev goes up and the app opens the panel again. */
  changed(): void {
    this.rev = (this.rev + 1) >>> 0;
    this.host?.panelsChanged();
  }

  /** handler(view) starts a view's work; it may return values. */
  onOpen(handler: (view: View) => Awaitable<Record<string, PanelValue> | void>): void {
    this.openHandler = handler;
  }

  /** handler(view, key, value) returns the value now in effect (undefined: value) or throws Refused. */
  onSet(handler: (view: View, key: string, value: PanelValue) => Awaitable<PanelValue | void>): void {
    this.setHandler = handler;
  }

  /** handler(view, action) for a button; may throw Refused. */
  onAction(handler: (view: View, action: string) => Awaitable<void>): void {
    this.actionHandler = handler;
  }

  /** handler(view) stops a view's work; also called when the connection ends. */
  onClose(handler: (view: View) => Awaitable<void>): void {
    this.closeHandler = handler;
  }

  /** handler(view, key, sink) for signals dropped on zone key; set sink.onBatch in it. */
  onZone(handler: (view: View, key: string, sink: Sink) => Awaitable<void>): void {
    this.zoneHandler = handler;
  }

  /** The open views of this panel. */
  get views(): View[] {
    return this.host?.views(this) ?? [];
  }

  /** view.update() for every open view. */
  update(change: ViewChange): void {
    for (const view of this.views) view.update(change);
  }
}

export interface ViewChange {
  values?: Record<string, PanelValue>;
  actions?: Record<string, ActionState>;
  /** null clears the message. */
  message?: string | null;
}

/** One open copy of a panel.  Its values, actions and message belong to it alone. */
export class View {
  readonly panel: Panel;
  readonly id: number;
  readonly values: Record<string, PanelValue>;
  readonly actions: Record<string, { enabled: boolean; reason?: string }> = {};
  message: string | null = null;
  /** @internal */ readonly sinks = new Map<string, Sink>();
  closed = false;
  /** @internal */ opening = false;
  private readonly sender: ViewSender;

  constructor(panel: Panel, id: number, sender: ViewSender) {
    this.panel = panel;
    this.id = id;
    this.values = { ...panel.defaults };
    this.sender = sender;
  }

  /** Change values, button states or the message; the app gets only what changed. */
  update(change: ViewChange): void {
    const notice: Record<string, unknown> = { type: "panel.update", view: this.id };
    if (change.values) {
      const changed: Record<string, PanelValue> = {};
      for (const [key, value] of Object.entries(change.values)) {
        checkValue(key, value);
        if (!(key in this.values) || JSON.stringify(this.values[key]) !== JSON.stringify(value)) changed[key] = value;
      }
      Object.assign(this.values, changed);
      if (Object.keys(changed).length) notice.values = changed;
    }
    if (change.actions) {
      const changed: Record<string, { enabled: boolean; reason?: string }> = {};
      for (const [action, raw] of Object.entries(change.actions)) {
        const state = actionState(this.panel, action, raw);
        if (JSON.stringify(this.actions[action]) !== JSON.stringify(state)) changed[action] = state;
      }
      Object.assign(this.actions, changed);
      if (Object.keys(changed).length) notice.actions = changed;
    }
    if (change.message !== undefined) {
      const message = change.message === null ? null : clip(String(change.message), PANEL_TEXT_MAX) || null;
      if (message !== this.message) {
        this.message = message;
        notice.message = message;
      }
    }
    // While panel.open is answered, the answer carries the values.
    if (Object.keys(notice).length > 2 && !this.closed && !this.opening) this.sender.sendNotice(notice);
  }
}

function actionState(panel: Panel, action: string, state: ActionState): { enabled: boolean; reason?: string } {
  if (!panel.buttons.has(action)) throw new Error(`panel ${panel.key} has no button ${action}`);
  if (typeof state === "boolean") return { enabled: state };
  if (typeof state?.enabled !== "boolean") throw new Error("an action state is true, false or {enabled, reason}");
  const result: { enabled: boolean; reason?: string } = { enabled: state.enabled };
  if (state.reason) result.reason = clip(String(state.reason), PANEL_TEXT_MAX);
  return result;
}

/** A value for an indicator: tone is good, warning, bad or neutral. */
export function indicator(tone: Tone, text: string): { tone: Tone; text: string } {
  return checkValue("indicator", { tone, text }) as { tone: Tone; text: string };
}

/** Throw when *value* is not a panel value (section 14.4). */
export function checkValue(key: string, value: unknown): PanelValue {
  checkKey(key);
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return finite(value, key);
  if (typeof value === "string") {
    if (value.length > PANEL_TEXT_FIELD_MAX) throw new Error(`${key}: a text value is at most 256 characters`);
    return value;
  }
  if (Array.isArray(value)) {
    for (const entry of value) {
      if (typeof entry !== "object" || entry === null || Object.keys(entry).sort().join() !== "label,value") {
        throw new Error(`${key}: a pie is a list of {label, value}`);
      }
      checkLabel(entry.label);
      finite(entry.value, key);
    }
    return value as PanelValue;
  }
  if (typeof value === "object" && value !== null) {
    const { tone, text } = value as { tone?: unknown; text?: unknown };
    if (!TONES.includes(tone as string) || typeof text !== "string" || text.length > 64) {
      throw new Error(`${key}: an indicator is {tone: good|warning|bad|neutral, text}`);
    }
    return value as PanelValue;
  }
  throw new Error(`${key}: not a panel value`);
}

/** Throw when *value* is not valid for input *item*. */
export function checkInput(item: Item, value: unknown): void {
  switch (item.type) {
    case "number":
    case "slider":
      finite(value, item.key);
      if (item.min !== undefined && (value as number) < item.min) throw new Error(`At least ${item.min}`);
      if (item.max !== undefined && (value as number) > item.max) throw new Error(`At most ${item.max}`);
      break;
    case "switch":
      if (typeof value !== "boolean") throw new Error("On or off");
      break;
    case "choice":
      if (!item.options.some((option: { value: unknown }) => option.value === value)) throw new Error("Not one of the options");
      break;
    case "text":
      if (typeof value !== "string" || value.length > (item.maxLength ?? 64)) throw new Error("Text too long");
      break;
  }
}

/** A warning action: [key, label] or [key, label, confirm]. */
export type NotifyAction = [string, string] | [string, string, Confirm];

/** @internal A notify notice (section 14.7). */
export function notifyMessage(key: string, title: string, text: string, level: "warning" | "critical", actions?: NotifyAction[]): Record<string, unknown> {
  if (typeof key !== "string" || key.length < 1 || key.length > 40) throw new Error("a warning key is 1 to 40 characters");
  if (level !== "warning" && level !== "critical") throw new Error("level is warning or critical");
  const message: Record<string, unknown> = {
    type: "notify", key, level, title: checkLabel(title), text: checkLabel(text, NOTIFY_TEXT_MAX),
  };
  if (actions?.length) {
    if (actions.length > NOTIFY_ACTIONS_MAX) throw new Error("a warning has at most 3 actions");
    message.actions = actions.map(([actionKey, label, confirm]) => {
      if (typeof actionKey !== "string" || actionKey.length < 1 || actionKey.length > 40) {
        throw new Error("a warning action key is 1 to 40 characters");
      }
      return common({ type: "", key: actionKey, label: checkLabel(label, LABEL_MAX) }, { confirm });
    }).map(({ type: _type, ...rest }) => rest);
  }
  return message;
}
