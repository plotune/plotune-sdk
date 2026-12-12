/**
 * Binary frames of contract version 2.
 *
 * Little-endian, a 16-byte header (kind u8, 3 reserved bytes, seq u32,
 * dropped u32, sink u32), then blocks.  The decoder is strict: any violation
 * is a FrameError, which the session turns into close code 4400.
 */

import {
  BINARY_FRAME_MAX, BINARY_HEADER_SIZE, KIND_FILE_BYTES, KIND_FILE_SAMPLES, KIND_LIVE, KIND_SINK,
} from "./contract.ts";

export class FrameError extends Error {}

export interface Block {
  id: number;
  times: ArrayLike<number>;
  values: ArrayLike<number>;
}

export interface IncomingFrame {
  kind: number;
  seq: number;
  dropped: number;
  sink: number;
  payload: Buffer;
  blocks: { id: number; times: number[]; values: number[] }[];
  times: number[];
  values: number[];
}

function sameTimes(left: ArrayLike<number>, right: ArrayLike<number>): boolean {
  if (left.length !== right.length) return false;
  for (let index = 0; index < left.length; index++) {
    if (left[index] !== right[index]) return false;
  }
  return true;
}

/** A kind 1 frame.  Times are Unix seconds; *epoch* is subtracted. */
export function encodeLive(seq: number, dropped: number, blocks: Block[], epoch = 0): Buffer {
  return encodeBlocks(KIND_LIVE, seq, dropped, 0, blocks, epoch);
}

/** A kind 4 frame (the app's side; used by tests). */
export function encodeSink(sink: number, seq: number, dropped: number, blocks: Block[]): Buffer {
  return encodeBlocks(KIND_SINK, seq, dropped, sink, blocks, 0);
}

function encodeBlocks(kind: number, seq: number, dropped: number, sink: number, blocks: Block[], epoch: number): Buffer {
  if (!blocks.length) throw new Error("a frame has at least one block");
  let size = 16;
  let previous: ArrayLike<number> | null = null;
  const shared: boolean[] = [];
  for (const block of blocks) {
    const count = block.times.length;
    if (count < 1 || block.values.length !== count) throw new Error("a block needs n times and n values");
    const isShared = previous !== null && sameTimes(previous, block.times);
    shared.push(isShared);
    size += 16 + (isShared ? 0 : 8 * count) + 8 * count;
    previous = block.times;
  }
  const buffer = Buffer.alloc(size);
  writeHeader(buffer, kind, seq, dropped, sink);
  let offset = 16;
  blocks.forEach((block, index) => {
    const count = block.times.length;
    buffer.writeUInt32LE(block.id >>> 0, offset);
    buffer.writeUInt32LE(count, offset + 4);
    buffer.writeUInt32LE(shared[index] ? 1 : 0, offset + 8);
    buffer.writeUInt32LE(0, offset + 12);
    offset += 16;
    if (!shared[index]) {
      for (let i = 0; i < count; i++, offset += 8) buffer.writeDoubleLE(block.times[i] - epoch, offset);
    }
    for (let i = 0; i < count; i++, offset += 8) buffer.writeDoubleLE(block.values[i], offset);
  });
  return buffer;
}

function writeHeader(buffer: Buffer, kind: number, seq: number, dropped: number, sink: number): void {
  buffer.writeUInt8(kind, 0);
  buffer.writeUInt32LE(seq >>> 0, 4);
  buffer.writeUInt32LE(dropped >>> 0, 8);
  buffer.writeUInt32LE(sink >>> 0, 12);
}

/** A kind 3 frame: the answer to file.samples. */
export function encodeFileSamples(requestId: number, times: number[], values: number[]): Buffer {
  if (times.length !== values.length) throw new Error("file samples need one value per time");
  const body = 16 * times.length;
  if (body > BINARY_FRAME_MAX) throw new Error("file samples are over the binary limit");
  const buffer = Buffer.alloc(16 + body);
  writeHeader(buffer, KIND_FILE_SAMPLES, requestId, 0, 0);
  times.forEach((time, index) => buffer.writeDoubleLE(time, 16 + 8 * index));
  values.forEach((value, index) => buffer.writeDoubleLE(value, 16 + 8 * (times.length + index)));
  return buffer;
}

function checkTimes(times: number[], what: string): void {
  let previous = -Infinity;
  for (const time of times) {
    if (!Number.isFinite(time)) throw new FrameError(`${what} has a time that is not finite`);
    if (time < previous) throw new FrameError(`${what} has a time that goes back`);
    previous = time;
  }
}

function readDoubles(data: Buffer, offset: number, count: number): number[] {
  const result = new Array<number>(count);
  for (let i = 0; i < count; i++) result[i] = data.readDoubleLE(offset + 8 * i);
  return result;
}

/** Parse and validate one frame.  Throw FrameError on any violation. */
export function decode(data: Buffer): IncomingFrame {
  if (data.length < BINARY_HEADER_SIZE) throw new FrameError("a frame is shorter than its header");
  if (data.length > BINARY_FRAME_MAX + BINARY_HEADER_SIZE) throw new FrameError("a frame is over its limit");
  const kind = data.readUInt8(0);
  const seq = data.readUInt32LE(4);
  const dropped = data.readUInt32LE(8);
  const sink = data.readUInt32LE(12);
  if (![KIND_LIVE, KIND_FILE_BYTES, KIND_FILE_SAMPLES, KIND_SINK].includes(kind)) {
    throw new FrameError("unknown frame kind");
  }
  const frame: IncomingFrame = { kind, seq, dropped, sink, payload: Buffer.alloc(0), blocks: [], times: [], values: [] };
  const body = data.subarray(BINARY_HEADER_SIZE);
  if ((kind === KIND_FILE_BYTES || kind === KIND_FILE_SAMPLES) && (dropped !== 0 || sink !== 0)) {
    throw new FrameError("file frames have no dropped or sink field");
  }
  if (kind === KIND_LIVE && sink !== 0) throw new FrameError("only sink frames name a sink");
  if (kind === KIND_FILE_BYTES) {
    frame.payload = Buffer.from(body);
    return frame;
  }
  if (kind === KIND_FILE_SAMPLES) {
    if (body.length === 0 || body.length % 16) throw new FrameError("file samples need whole f64 pairs");
    const count = body.length / 16;
    frame.times = readDoubles(body, 0, count);
    frame.values = readDoubles(body, count * 8, count);
    checkTimes(frame.times, "file samples");
    return frame;
  }
  let offset = 0;
  let previous: number[] | null = null;
  while (offset < body.length) {
    if (body.length - offset < 16) throw new FrameError("a block header is cut off");
    const id = body.readUInt32LE(offset);
    const count = body.readUInt32LE(offset + 4);
    const sharesTimes = body.readUInt32LE(offset + 8);
    const reserved = body.readUInt32LE(offset + 12);
    offset += 16;
    if (reserved !== 0) throw new FrameError("a reserved block field is not zero");
    if (count < 1) throw new FrameError("a block has at least one sample");
    if (sharesTimes !== 0 && sharesTimes !== 1) throw new FrameError("a block's times field is 0 or 1");
    let times: number[];
    if (sharesTimes) {
      if (previous === null || previous.length !== count) {
        throw new FrameError("a block shares times with no matching block before it");
      }
      times = previous.slice();
    } else {
      if (body.length - offset < count * 8) throw new FrameError("a block's times are cut off");
      times = readDoubles(body, offset, count);
      offset += count * 8;
      checkTimes(times, "a block");
    }
    if (body.length - offset < count * 8) throw new FrameError("a block's values are cut off");
    const values = readDoubles(body, offset, count);
    offset += count * 8;
    frame.blocks.push({ id, times, values });
    previous = times;
  }
  if (!frame.blocks.length) throw new FrameError("a sample frame has at least one block");
  return frame;
}
