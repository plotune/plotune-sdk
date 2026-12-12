//! Binary frames: a 16-byte little-endian header (kind u8, 3 reserved bytes, seq u32,
//! dropped u32, sink u32), then blocks.  The decoder is strict.

use crate::contract::{BINARY_FRAME_MAX, BINARY_HEADER_SIZE, KIND_FILE_BYTES, KIND_FILE_SAMPLES, KIND_LIVE, KIND_SINK};

/// One signal's samples in a frame.
#[derive(Debug, Clone, PartialEq)]
pub struct Block {
    pub id: u32,
    pub times: Vec<f64>,
    pub values: Vec<f64>,
}

#[derive(Debug, Clone, Default)]
pub struct Frame {
    pub kind: u8,
    pub seq: u32,
    pub dropped: u32,
    pub sink: u32,
    pub payload: Vec<u8>,
    pub blocks: Vec<Block>,
    pub times: Vec<f64>,
    pub values: Vec<f64>,
}

fn header(buffer: &mut Vec<u8>, kind: u8, seq: u32, dropped: u32, sink: u32) {
    buffer.extend_from_slice(&[kind, 0, 0, 0]);
    buffer.extend_from_slice(&seq.to_le_bytes());
    buffer.extend_from_slice(&dropped.to_le_bytes());
    buffer.extend_from_slice(&sink.to_le_bytes());
}

fn encode_blocks(kind: u8, seq: u32, dropped: u32, sink: u32, blocks: &[Block], epoch: f64) -> Vec<u8> {
    let mut buffer = Vec::with_capacity(16 + blocks.iter().map(|b| 16 + 16 * b.times.len()).sum::<usize>());
    header(&mut buffer, kind, seq, dropped, sink);
    let mut previous: Option<&Vec<f64>> = None;
    for block in blocks {
        assert!(!block.times.is_empty() && block.times.len() == block.values.len(), "a block needs n times and n values");
        let shared = previous == Some(&block.times);
        buffer.extend_from_slice(&block.id.to_le_bytes());
        buffer.extend_from_slice(&(block.times.len() as u32).to_le_bytes());
        buffer.extend_from_slice(&(shared as u32).to_le_bytes());
        buffer.extend_from_slice(&0u32.to_le_bytes());
        if !shared {
            for time in &block.times {
                buffer.extend_from_slice(&(time - epoch).to_le_bytes());
            }
        }
        for value in &block.values {
            buffer.extend_from_slice(&value.to_le_bytes());
        }
        previous = Some(&block.times);
    }
    buffer
}

/// A kind 1 frame.  Times are Unix seconds; *epoch* is subtracted.
pub fn encode_live(seq: u32, dropped: u32, blocks: &[Block], epoch: f64) -> Vec<u8> {
    encode_blocks(KIND_LIVE, seq, dropped, 0, blocks, epoch)
}

/// A kind 4 frame (the app's side; used by tests).
pub fn encode_sink(sink: u32, seq: u32, dropped: u32, blocks: &[Block]) -> Vec<u8> {
    encode_blocks(KIND_SINK, seq, dropped, sink, blocks, 0.0)
}

/// A kind 3 frame: the answer to `file.samples`.
pub fn encode_file_samples(request_id: u32, rows: &[(f64, f64)]) -> Vec<u8> {
    let mut buffer = Vec::with_capacity(16 + 16 * rows.len());
    header(&mut buffer, KIND_FILE_SAMPLES, request_id, 0, 0);
    for (time, _) in rows {
        buffer.extend_from_slice(&time.to_le_bytes());
    }
    for (_, value) in rows {
        buffer.extend_from_slice(&value.to_le_bytes());
    }
    buffer
}

fn u32_at(data: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes(data[offset..offset + 4].try_into().unwrap())
}

fn doubles(data: &[u8], offset: usize, count: usize) -> Vec<f64> {
    (0..count).map(|i| f64::from_le_bytes(data[offset + 8 * i..offset + 8 * i + 8].try_into().unwrap())).collect()
}

fn check_times(times: &[f64]) -> Result<(), &'static str> {
    let mut previous = f64::NEG_INFINITY;
    for &time in times {
        if !time.is_finite() {
            return Err("a time is not finite");
        }
        if time < previous {
            return Err("a time goes back");
        }
        previous = time;
    }
    Ok(())
}

/// Parse and validate one frame.
pub fn decode(data: &[u8]) -> Result<Frame, &'static str> {
    if data.len() < BINARY_HEADER_SIZE {
        return Err("a frame is shorter than its header");
    }
    if data.len() > BINARY_FRAME_MAX + BINARY_HEADER_SIZE {
        return Err("a frame is over its limit");
    }
    let mut frame = Frame { kind: data[0], seq: u32_at(data, 4), dropped: u32_at(data, 8), sink: u32_at(data, 12), ..Frame::default() };
    let body = &data[BINARY_HEADER_SIZE..];
    match frame.kind {
        KIND_FILE_BYTES | KIND_FILE_SAMPLES if frame.dropped != 0 || frame.sink != 0 => {
            return Err("file frames have no dropped or sink field")
        }
        KIND_LIVE if frame.sink != 0 => return Err("only sink frames name a sink"),
        KIND_FILE_BYTES => {
            frame.payload = body.to_vec();
            return Ok(frame);
        }
        KIND_FILE_SAMPLES => {
            if body.is_empty() || body.len() % 16 != 0 {
                return Err("file samples need whole f64 pairs");
            }
            let count = body.len() / 16;
            frame.times = doubles(body, 0, count);
            frame.values = doubles(body, count * 8, count);
            check_times(&frame.times)?;
            return Ok(frame);
        }
        KIND_LIVE | KIND_SINK => {}
        _ => return Err("unknown frame kind"),
    }
    let mut offset = 0;
    while offset < body.len() {
        if body.len() - offset < 16 {
            return Err("a block header is cut off");
        }
        let id = u32_at(body, offset);
        let count = u32_at(body, offset + 4) as usize;
        let shares = u32_at(body, offset + 8);
        if u32_at(body, offset + 12) != 0 {
            return Err("a reserved block field is not zero");
        }
        offset += 16;
        if count < 1 {
            return Err("a block has at least one sample");
        }
        let times = match shares {
            1 => match frame.blocks.last() {
                Some(previous) if previous.times.len() == count => previous.times.clone(),
                _ => return Err("a block shares times with no matching block before it"),
            },
            0 => {
                if (body.len() - offset) / 8 < count {
                    return Err("a block's times are cut off");
                }
                let times = doubles(body, offset, count);
                offset += count * 8;
                check_times(&times)?;
                times
            }
            _ => return Err("a block's times field is 0 or 1"),
        };
        if (body.len() - offset) / 8 < count {
            return Err("a block's values are cut off");
        }
        let values = doubles(body, offset, count);
        offset += count * 8;
        frame.blocks.push(Block { id, times, values });
    }
    if frame.blocks.is_empty() {
        return Err("a sample frame has at least one block");
    }
    Ok(frame)
}
