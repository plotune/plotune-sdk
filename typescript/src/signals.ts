/**
 * Live signals and the samples an extension pushes.
 *
 * The session batches pushed values into kind 1 frames, every 20 ms by default
 * and never more often than every 10 ms.  Samples are kept in Float64Array
 * buffers, not as one object per sample.
 */

import { GROUP_MAX, KEY_MAX, MAX_SIGNALS, NAME_MAX, SIGNAL_KINDS, UNIT_MAX, type SignalKind } from "./contract.ts";

export interface SignalOptions {
  /** Shown in the app's signal tree; defaults to the key. */
  name?: string;
  /** Up to 8 levels, as a list or "a/b". */
  group?: string[] | string;
  unit?: string;
  kind?: SignalKind;
  /** Labels of an enum signal by whole-number value. */
  values?: Record<number | string, string>;
}

export interface SignalDefinition {
  key: string;
  name: string;
  group: string[];
  unit: string;
  kind: SignalKind;
  values: Record<string, string>;
}

function groupList(group: string[] | string | undefined | null): string[] {
  if (group === undefined || group === null) return [];
  const levels = typeof group === "string" ? group.split("/").filter(Boolean) : group.map(String);
  if (levels.length > GROUP_MAX) throw new Error(`a signal group has at most ${GROUP_MAX} levels`);
  for (const level of levels) {
    if (!level || level.length > NAME_MAX) throw new Error("a group level is 1 to 128 characters");
  }
  return levels;
}

/** Validate and normalize one signal definition; throw on a broken one. */
export function validateDefinition(key: unknown, options: SignalOptions = {}): SignalDefinition {
  if (typeof key !== "string" || !key) throw new Error("a signal key is a non-empty string");
  if (key.length > KEY_MAX) throw new Error(`a signal key is at most ${KEY_MAX} characters`);
  const name = options.name ?? key;
  if (typeof name !== "string" || !name || name.length > NAME_MAX) {
    throw new Error(`a signal name is 1 to ${NAME_MAX} characters`);
  }
  const unit = options.unit ?? "";
  if (typeof unit !== "string" || unit.length > UNIT_MAX) throw new Error(`a signal unit is at most ${UNIT_MAX} characters`);
  const kind = options.kind ?? "number";
  if (!SIGNAL_KINDS.includes(kind)) throw new Error(`a signal kind is one of ${SIGNAL_KINDS.join(", ")}`);
  const labels: Record<string, string> = {};
  if (options.values !== undefined && options.values !== null) {
    if (typeof options.values !== "object") throw new Error("a signal's values is an object");
    for (const [rawKey, label] of Object.entries(options.values)) {
      const number = Number(rawKey);
      if (!Number.isInteger(number)) throw new Error("a signal value key is a whole number");
      if (typeof label !== "string") throw new Error("a signal value label is a string");
      labels[String(number)] = label;
    }
  }
  return { key, name, group: groupList(options.group), unit, kind, values: kind === "enum" ? labels : {} };
}

export function definitionMessage(definition: SignalDefinition, id: number): Record<string, unknown> {
  const message: Record<string, unknown> = {
    id,
    key: definition.key,
    name: definition.name,
    group: definition.group,
    unit: definition.unit,
    kind: definition.kind,
  };
  if (definition.kind === "enum") message.values = definition.values;
  return message;
}

function coerce(value: number | boolean | null | undefined, kind: SignalKind): number {
  if (value === null || value === undefined) return NaN;
  const number = typeof value === "boolean" ? (value ? 1 : 0) : value;
  if (typeof number !== "number") throw new Error("a sample value is a number or null");
  if (kind === "boolean" && number !== 0 && number !== 1) throw new Error("a boolean signal's value is 0 or 1");
  return number;
}

/** Growable arrays of times and values with cheap removal from the front. */
export class SampleBuffer {
  times = new Float64Array(64);
  values = new Float64Array(64);
  start = 0;
  end = 0;

  get length(): number {
    return this.end - this.start;
  }

  private reserve(extra: number): void {
    if (this.end + extra <= this.times.length) return;
    const count = this.length;
    const capacity = Math.max(64, (count + extra) * 2);
    const times = new Float64Array(capacity);
    const values = new Float64Array(capacity);
    times.set(this.times.subarray(this.start, this.end));
    values.set(this.values.subarray(this.start, this.end));
    this.times = times;
    this.values = values;
    this.start = 0;
    this.end = count;
  }

  append(time: number, value: number): void {
    this.reserve(1);
    this.times[this.end] = time;
    this.values[this.end] = value;
    this.end++;
  }

  extend(times: ArrayLike<number>, values: ArrayLike<number>, from = 0): void {
    const count = times.length - from;
    this.reserve(count);
    for (let i = 0; i < count; i++) {
      this.times[this.end + i] = times[from + i];
      this.values[this.end + i] = values[from + i];
    }
    this.end += count;
  }

  firstTime(): number {
    return this.times[this.start];
  }

  lastTime(): number {
    return this.times[this.end - 1];
  }

  drop(count: number): void {
    this.start = Math.min(this.end, this.start + count);
    if (this.start === this.end) this.start = this.end = 0;
  }

  /** The first *count* samples as views (valid until the next change). */
  head(count: number): { times: Float64Array; values: Float64Array } {
    return {
      times: this.times.subarray(this.start, this.start + count),
      values: this.values.subarray(this.start, this.start + count),
    };
  }

  /** Take every sample and leave the buffer empty. */
  take(): { times: Float64Array; values: Float64Array } {
    const taken = { times: this.times.slice(this.start, this.end), values: this.values.slice(this.start, this.end) };
    this.clear();
    return taken;
  }

  clear(): void {
    this.start = this.end = 0;
  }
}

/** What a Signal needs from the runtime. */
export interface SignalOwner {
  pushed(signal: Signal, count: number): void;
  isSubscribed(signal: Signal): boolean;
}

/** One live signal of the extension.  Create it with runtime.signal(). */
export class Signal {
  readonly definition: SignalDefinition;
  readonly key: string;
  /** @internal */
  pending = new SampleBuffer();
  /** @internal */
  owner: SignalOwner | null = null;
  private lastTime = -Infinity;

  constructor(definition: SignalDefinition) {
    this.definition = definition;
    this.key = definition.key;
  }

  get name(): string {
    return this.definition.name;
  }

  get kind(): SignalKind {
    return this.definition.kind;
  }

  /** Push a value; without *time* the current Unix time is used.  null is a gap. */
  push(value: number | boolean | null, time?: number): void {
    this.pushAt(time ?? Date.now() / 1000, value);
  }

  /** Push a value at *time*, Unix seconds.  A sample older than the previous one is dropped. */
  pushAt(time: number, value: number | boolean | null): void {
    const owner = this.owner;
    if (owner === null || !Number.isFinite(time) || !owner.isSubscribed(this)) return;
    let number: number;
    try {
      number = coerce(value, this.definition.kind);
    } catch {
      return;
    }
    if (time < this.lastTime) return;
    this.lastTime = time;
    this.pending.append(time, number);
    owner.pushed(this, 1);
  }

  /**
   * Push a batch in one call: two equal-length sequences (arrays or typed arrays).
   * A time that is not finite or goes back inside the batch throws; samples
   * older than the previous push are dropped.
   */
  pushMany(times: ArrayLike<number>, values: ArrayLike<number | null>): void {
    if (times.length !== values.length) throw new Error("times and values have the same length");
    let previous = -Infinity;
    for (let i = 0; i < times.length; i++) {
      if (!Number.isFinite(times[i]) || times[i] < previous) throw new Error("a time is not finite or goes back");
      previous = times[i];
    }
    const numbers = new Float64Array(values.length);
    for (let i = 0; i < values.length; i++) numbers[i] = coerce(values[i], this.definition.kind);
    const owner = this.owner;
    if (owner === null || !times.length || !owner.isSubscribed(this)) return;
    let skip = 0;
    while (skip < times.length && times[skip] < this.lastTime) skip++;
    if (skip === times.length) return;
    this.pending.extend(times, numbers, skip);
    this.lastTime = times[times.length - 1];
    owner.pushed(this, times.length - skip);
  }
}

export class SignalRegistry {
  readonly signals = new Map<string, Signal>();

  add(definition: SignalDefinition): Signal {
    if (this.signals.has(definition.key)) throw new Error(`a signal with key ${definition.key} already exists`);
    if (this.signals.size >= MAX_SIGNALS) throw new Error(`at most ${MAX_SIGNALS} signals`);
    const signal = new Signal(definition);
    this.signals.set(definition.key, signal);
    return signal;
  }
}
