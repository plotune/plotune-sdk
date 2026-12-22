//! The sinks feature: the app's Route sends signals (or conditional events) to the extension.

use std::collections::BTreeMap;

use serde_json::Value;

use crate::contract::{MESSAGE_MAX, WINDOW_MIN};
use crate::errors::{clip, HandlerResult, RequestError};
use crate::panels::View;
use crate::session::Outbox;
use crate::signals::{SignalDefinition, SignalKind, SignalOptions};

/// A signal the app routes to a sink.
#[derive(Debug, Clone, PartialEq)]
pub struct SinkSignal {
    pub id: u32,
    pub key: String,
    pub name: String,
    pub unit: String,
    pub kind: SignalKind,
}

/// One signal's samples of a sink frame.  Times are seconds in the sink's epoch; NaN is a gap.
#[derive(Debug, Clone, PartialEq)]
pub struct SinkBlock {
    pub id: u32,
    pub key: String,
    pub times: Vec<f64>,
    pub values: Vec<f64>,
}

/// One conditional event on an events sink.
#[derive(Debug, Clone, PartialEq)]
pub struct Event {
    pub sink: u32,
    pub name: String,
    /// Unix seconds.
    pub time: f64,
    /// Values by signal key.
    pub values: BTreeMap<String, f64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SinkMode {
    Live,
    Events,
}

type BatchHandler = Box<dyn FnMut(&[SinkBlock]) -> HandlerResult + Send>;
type EventHandler = Box<dyn FnMut(&Event) -> HandlerResult + Send>;
type CloseHandler = Box<dyn FnMut() + Send>;

/// A sink the app opened.  Set `on_batch`, `on_event` and `on_close` in the sink handler.
pub struct Sink {
    pub id: u32,
    /// Unix seconds; sample times are relative to it.
    pub epoch: f64,
    pub window: u64,
    pub signals: Vec<SinkSignal>,
    pub mode: SinkMode,
    /// The dropped count of the last frame.
    pub dropped: u32,
    /// The zone key when this sink feeds a panel's signal zone.
    pub zone: Option<String>,
    /// The view of a zone sink.
    pub view: Option<View>,
    pub(crate) on_batch: Option<BatchHandler>,
    pub(crate) on_event: Option<EventHandler>,
    pub(crate) on_close: Option<CloseHandler>,
    pub(crate) out: Outbox,
}

impl Sink {
    /// Receives each frame's samples.  An error ends the sink (`sink.failed`).
    pub fn on_batch(&mut self, handler: impl FnMut(&[SinkBlock]) -> HandlerResult + Send + 'static) {
        self.on_batch = Some(Box::new(handler));
    }

    /// Receives each event of an events sink.
    pub fn on_event(&mut self, handler: impl FnMut(&Event) -> HandlerResult + Send + 'static) {
        self.on_event = Some(Box::new(handler));
    }

    /// Called once when the sink ends.
    pub fn on_close(&mut self, handler: impl FnMut() + Send + 'static) {
        self.on_close = Some(Box::new(handler));
    }

    pub fn signal_by_id(&self, id: u32) -> Option<&SinkSignal> {
        self.signals.iter().find(|s| s.id == id)
    }

    /// A handle that ends this sink from anywhere, with a short reason for the app.
    pub fn failer(&self) -> SinkFailer {
        SinkFailer { id: self.id, out: self.out.clone() }
    }
}

/// Ends a sink: the app gets `sink.failed` with the reason.
#[derive(Clone)]
pub struct SinkFailer {
    id: u32,
    out: Outbox,
}

impl SinkFailer {
    pub fn fail(&self, message: &str) {
        self.out.fail_sink(self.id, clip(message, MESSAGE_MAX));
    }
}

fn id_of(value: &Value) -> Option<u32> {
    value.as_u64().filter(|v| (1..=0xffff_ffff).contains(v)).map(|v| v as u32)
}

/// Parse a `sink.open` request.
pub(crate) fn parse_open(request: &Value, out: Outbox) -> Result<Sink, RequestError> {
    let bad = |text: &str| RequestError::new("bad_request", text);
    let id = id_of(&request["sink"]).ok_or_else(|| bad("sink is 1 to 2^32-1"))?;
    let mode = match request.get("mode").map(|m| m.as_str()) {
        None | Some(Some("live")) => SinkMode::Live,
        Some(Some("events")) => SinkMode::Events,
        _ => return Err(bad("mode is live or events")),
    };
    let epoch = request["epoch"].as_f64().filter(|e| e.is_finite()).ok_or_else(|| bad("epoch is a number"))?;
    let window = request["window"].as_u64().filter(|w| *w >= WINDOW_MIN).ok_or_else(|| bad("window is at least 8 MiB"))?;
    let entries = request["signals"].as_array().filter(|s| !s.is_empty()).ok_or_else(|| bad("a sink names at least one signal"))?;
    let mut signals: Vec<SinkSignal> = Vec::new();
    for entry in entries {
        let signal_id = id_of(&entry["id"]).ok_or_else(|| bad("a sink signal id is 1 to 2^32-1"))?;
        if signals.iter().any(|s| s.id == signal_id) {
            return Err(bad("a sink signal id is used once"));
        }
        let key = entry["key"].as_str().ok_or_else(|| bad("a sink signal has a key"))?;
        let kind = match entry.get("kind") {
            None => SignalKind::Number,
            Some(kind) => kind.as_str().and_then(SignalKind::parse).ok_or_else(|| bad("a sink signal kind is number, boolean or enum"))?,
        };
        let mut options = SignalOptions::default().kind(kind);
        options.name = entry["name"].as_str().map(String::from);
        options.unit = entry["unit"].as_str().unwrap_or("").to_string();
        let definition = SignalDefinition::new(key, options).map_err(|e| bad(&e))?;
        signals.push(SinkSignal { id: signal_id, key: definition.key, name: definition.name, unit: definition.unit, kind });
    }
    Ok(Sink { id, epoch, window, signals, mode, dropped: 0, zone: None, view: None, on_batch: None, on_event: None, on_close: None, out })
}
