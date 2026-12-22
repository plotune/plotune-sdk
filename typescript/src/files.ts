/**
 * The files feature: the extension asks the app for bytes, never for a path.
 * The app opens a file; the extension reads it with file.read requests and
 * answers file.samples from its own parsed copy.
 */

import { FILE_READ_MAX, MAX_FILE_SAMPLES, MAX_SIGNALS } from "./contract.ts";
import { RequestError } from "./errors.ts";
import { definitionMessage, validateDefinition, type SignalOptions } from "./signals.ts";

type Awaitable<T> = T | Promise<T>;

/** A signal of an opened file. */
export interface FileSignal extends SignalOptions {
  key: string;
  /** The number of samples, when known. */
  count?: number;
}

/** What an extension knows about an opened file. */
export interface FileRecording {
  signals: FileSignal[];
  /** Unix seconds of the first sample. */
  startedAt?: number;
  duration?: number;
  /** Samples of one signal in [start, end], seconds from the start; at most *max*. */
  sampleReader?: (signal: FileSignal, start: number, end: number, max: number) => Awaitable<Iterable<[number, number]>>;
}

/** @internal How a RemoteFile reaches the app. */
export interface FileReader {
  readFile(file: RemoteFile, offset: number, length: number): Promise<Buffer>;
}

/** A file the app opened.  Read it in parts with read(). */
export class RemoteFile {
  readonly handle: number;
  readonly name: string;
  readonly size: number;
  closed = false;
  private readonly reader: FileReader;

  constructor(reader: FileReader, handle: number, name: string, size: number) {
    this.reader = reader;
    this.handle = handle;
    this.name = name;
    this.size = size;
  }

  /** Read *length* bytes (4 MiB at most) at *offset*. */
  async read(offset = 0, length?: number): Promise<Buffer> {
    if (this.closed) throw new RequestError("not_found", "The file is closed");
    const count = length ?? this.size - offset;
    if (!Number.isInteger(offset) || !Number.isInteger(count)) throw new Error("offset and length are integers");
    if (offset < 0 || count < 1 || offset + count > this.size) throw new Error("the range is not inside the file");
    if (count > FILE_READ_MAX) throw new Error("one file.read is at most 4 MiB");
    return this.reader.readFile(this, offset, count);
  }

  /** Read the whole file in parts. */
  async readAll(chunk = 1024 * 1024): Promise<Buffer> {
    const parts: Buffer[] = [];
    for (let offset = 0; offset < this.size; offset += chunk) {
      parts.push(await this.read(offset, Math.min(chunk, this.size - offset)));
    }
    return Buffer.concat(parts);
  }
}

/**
 * A file value of a settings form.  A new file has a remote handle that is
 * valid until the settings answer; a file the user kept has only a name.
 */
export class FormFile {
  readonly name: string;
  readonly size?: number;
  readonly remote?: RemoteFile;

  constructor(name: string, size?: number, remote?: RemoteFile) {
    this.name = name;
    this.size = size;
    this.remote = remote;
  }

  read(offset = 0, length?: number): Promise<Buffer> {
    if (!this.remote) throw new RequestError("not_found", "The file was not sent again");
    return this.remote.read(offset, length);
  }

  readAll(chunk?: number): Promise<Buffer> {
    if (!this.remote) throw new RequestError("not_found", "The file was not sent again");
    return this.remote.readAll(chunk);
  }

  /** @internal */
  close(): void {
    if (this.remote) this.remote.closed = true;
  }
}

/** @internal */
export interface OpenedFile {
  remote: RemoteFile;
  recording: FileRecording;
}

/** @internal Validate a recording and build the signal entries of the ok answer. */
export function describe(recording: FileRecording): Record<string, unknown>[] {
  if (!recording || !Array.isArray(recording.signals)) throw new RequestError("bad_request", "The file reader returned no recording");
  if (!recording.signals.length) throw new RequestError("bad_request", "The file has no signals");
  if (recording.signals.length > MAX_SIGNALS) throw new RequestError("too_large", `A file has at most ${MAX_SIGNALS} signals`);
  if (recording.duration !== undefined && (!Number.isFinite(recording.duration) || recording.duration < 0)) {
    throw new RequestError("bad_request", "The file duration is wrong");
  }
  return recording.signals.map((signal, index) => {
    let entry: Record<string, unknown>;
    try {
      entry = definitionMessage(validateDefinition(signal.key, signal), index + 1);
    } catch {
      throw new RequestError("bad_request", "A file signal is wrong");
    }
    if (signal.count !== undefined) {
      if (!Number.isInteger(signal.count) || signal.count < 0) throw new RequestError("bad_request", "A signal count is wrong");
      entry.count = signal.count;
    }
    return entry;
  });
}

/** @internal The samples of one range, sorted by time. */
export async function collectSamples(opened: OpenedFile, signalId: number, start: number, end: number, max: number): Promise<[number, number][]> {
  const { recording } = opened;
  if (!recording.sampleReader) throw new RequestError("not_found", "This file has no samples");
  const signal = recording.signals[signalId - 1];
  if (signal === undefined) throw new RequestError("not_found", "No such signal");
  let result: Iterable<[number, number]>;
  try {
    result = await recording.sampleReader(signal, start, end, max);
  } catch (error) {
    if (error instanceof RequestError) throw error;
    throw new RequestError("internal", "Reading the file failed");
  }
  const rows: [number, number][] = [];
  const includesEnd = recording.duration !== undefined && end === recording.duration;
  for (const row of result) {
    const [when, value] = row.map(Number);
    if (!Number.isFinite(when)) throw new RequestError("internal", "The file reader returned a wrong time");
    if (when < start || when > end || (when === end && !includesEnd)) continue;
    rows.push([when, value]);
    if (rows.length > max) throw new RequestError("too_many", "Ask for a smaller range");
  }
  return rows.sort((left, right) => left[0] - right[0]);
}

/** @internal */
export function checkMax(max: unknown): number {
  if (!Number.isInteger(max)) throw new RequestError("bad_request", "max is a whole number");
  if ((max as number) < 1) throw new RequestError("bad_request", "max is at least 1");
  if ((max as number) > MAX_FILE_SAMPLES) throw new RequestError("too_large", `max is at most ${MAX_FILE_SAMPLES}`);
  return max as number;
}
