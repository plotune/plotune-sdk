/** The sinks feature: the app's Route sends signals (or events) to the extension. */

import { MESSAGE_MAX, WINDOW_MIN, type SignalKind } from "./contract.ts";
import { clip, RequestError } from "./errors.ts";
import { validateDefinition } from "./signals.ts";
import type { View } from "./panels.ts";

type Awaitable<T> = T | Promise<T>;

export interface SinkSignal {
  id: number;
  key: string;
  name: string;
  unit: string;
  kind: SignalKind;
}

/** One conditional event on an events sink. */
export interface PlotuneEvent {
  sink: number;
  name: string;
  /** Unix seconds. */
  time: number;
  /** Values by signal key. */
  values: Record<string, number>;
  /** Values by the sink's signal id. */
  valuesById: Map<number, number>;
}

/** [signal key, times (seconds in the sink's epoch), values]; a non-finite value is a gap. */
export type SinkBatch = [string, number[], number[]][];

/** @internal */
export interface SinkOwner {
  sinkFailed(sink: Sink, message: string): void;
}

/** A sink the app opened.  Set onBatch, onEvent and onClose in the sink handler. */
export class Sink {
  readonly id: number;
  readonly epoch: number;
  readonly window: number;
  readonly signals: SinkSignal[];
  readonly mode: "live" | "events";
  /** The dropped count of the last frame. */
  dropped = 0;
  onBatch?: (batch: SinkBatch) => Awaitable<void>;
  onEvent?: (event: PlotuneEvent) => Awaitable<void>;
  onClose?: () => Awaitable<void>;
  failed = false;
  /** The zone key when this sink feeds a panel's signal zone. */
  zone?: string;
  /** The view of a zone sink. */
  view?: View;
  /** @internal */ owner?: SinkOwner;

  constructor(id: number, epoch: number, window: number, signals: SinkSignal[], mode: "live" | "events") {
    this.id = id;
    this.epoch = epoch;
    this.window = window;
    this.signals = signals;
    this.mode = mode;
  }

  signalById(id: number): SinkSignal | undefined {
    return this.signals.find((signal) => signal.id === id);
  }

  /** Tell the app that this sink ended, with a short reason. */
  async fail(message: string): Promise<void> {
    this.failed = true;
    await this.onClose?.();
    this.owner?.sinkFailed(this, clip(message, MESSAGE_MAX));
  }
}

function isId(value: unknown): value is number {
  return Number.isInteger(value) && (value as number) >= 1 && (value as number) <= 0xffffffff;
}

/** @internal */
export function parseOpenRequest(request: Record<string, any>): Sink {
  const { sink: id, epoch, window, signals } = request;
  const mode = request.mode ?? "live";
  if (!isId(id)) throw new RequestError("bad_request", "sink is 1 to 2^32-1");
  if (mode !== "live" && mode !== "events") throw new RequestError("bad_request", "mode is live or events");
  if (typeof epoch !== "number" || !Number.isFinite(epoch)) throw new RequestError("bad_request", "epoch is a number");
  if (!Number.isInteger(window) || window < WINDOW_MIN) throw new RequestError("bad_request", "window is at least 8 MiB");
  if (!Array.isArray(signals) || !signals.length) throw new RequestError("bad_request", "a sink names at least one signal");
  const seen = new Set<number>();
  const parsed = signals.map((entry: any): SinkSignal => {
    if (typeof entry !== "object" || entry === null) throw new RequestError("bad_request", "a sink signal is an object");
    if (!isId(entry.id)) throw new RequestError("bad_request", "a sink signal id is 1 to 2^32-1");
    if (seen.has(entry.id)) throw new RequestError("bad_request", "a sink signal id is used once");
    seen.add(entry.id);
    try {
      const definition = validateDefinition(entry.key, {
        name: entry.name ?? entry.key, group: entry.group, unit: entry.unit, kind: entry.kind, values: entry.values,
      });
      return { id: entry.id, key: definition.key, name: definition.name, unit: definition.unit, kind: definition.kind };
    } catch (error) {
      throw new RequestError("bad_request", (error as Error).message);
    }
  });
  return new Sink(id, epoch, window, parsed, mode);
}
