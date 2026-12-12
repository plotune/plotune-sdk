//! One connection of an app: the handshake, requests, notices and the sample sender.
//! The same structure as plotune_sdk/server.py.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, AtomicUsize, Ordering};
use std::sync::{mpsc as std_mpsc, Arc, Mutex};
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Map, Value};
use tokio::net::TcpStream;
use tokio::sync::{mpsc, oneshot};
use tokio_tungstenite::tungstenite::handshake::server::{ErrorResponse, Request, Response};
use tokio_tungstenite::tungstenite::http::{HeaderValue, StatusCode};
use tokio_tungstenite::tungstenite::protocol::frame::coding::CloseCode;
use tokio_tungstenite::tungstenite::protocol::{CloseFrame, WebSocketConfig};
use tokio_tungstenite::tungstenite::Message;

use crate::contract::*;
use crate::crypto::{is_nonce, new_nonce, proof, proof_matches};
use crate::errors::{clip, HandlerResult, RequestError};
use crate::files::{FileRecording, RemoteFile};
use crate::panels::{check_input, check_value, Panel, View};
use crate::protocol::{self, Block, Frame};
use crate::runtime::Shared;
use crate::signals::{Signal, SignalDefinition};
use crate::sinks::{parse_open, Event, Sink, SinkBlock, SinkMode};

// ---------------------------------------------------------------- outbox
pub(crate) enum Out {
    Text(String),
    Binary(Vec<u8>),
    Close(u16),
    FailSink(u32, String),
}

/// Messages to the app, from any thread.
#[derive(Clone)]
pub struct Outbox(mpsc::UnboundedSender<Out>);

impl Outbox {
    pub(crate) fn json(&self, message: &Value) {
        let _ = self.0.send(Out::Text(message.to_string()));
    }
    pub(crate) fn bytes(&self, data: Vec<u8>) {
        let _ = self.0.send(Out::Binary(data));
    }
    pub(crate) fn close(&self, code: u16) {
        let _ = self.0.send(Out::Close(code));
    }
    pub(crate) fn fail_sink(&self, id: u32, message: String) {
        let _ = self.0.send(Out::FailSink(id, message));
    }
}

/// Requests from the extension to the app (`file.read`); answered from the reader loop.
pub struct AppLink {
    out: Outbox,
    next_id: AtomicU32,
    waiting: Mutex<HashMap<u32, std_mpsc::Sender<Result<Frame, RequestError>>>>,
}

impl AppLink {
    /// Blocks until the app answers; called from handlers, never from the reader loop.
    pub(crate) fn read_file(&self, handle: u32, offset: u64, length: u64) -> Result<Vec<u8>, RequestError> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst) % 0x7fff_ffff + 1;
        let (tx, rx) = std_mpsc::channel();
        self.waiting.lock().unwrap().insert(id, tx);
        self.out.json(&json!({"type": "file.read", "id": id, "file": handle, "offset": offset, "length": length}));
        let reply = rx.recv_timeout(Duration::from_secs(REQUEST_TIMEOUT));
        self.waiting.lock().unwrap().remove(&id);
        let frame = reply.map_err(|_| RequestError::new("timeout", "The app did not answer"))??;
        if frame.kind != KIND_FILE_BYTES || frame.payload.len() as u64 != length {
            return Err(RequestError::new("internal", "The app sent the wrong bytes"));
        }
        Ok(frame.payload)
    }

    fn answer(&self, id: u32, reply: Result<Frame, RequestError>) {
        if let Some(waiter) = self.waiting.lock().unwrap().remove(&id) {
            let _ = waiter.send(reply);
        }
    }

    fn cancel_all(&self) {
        for (_, waiter) in self.waiting.lock().unwrap().drain() {
            let _ = waiter.send(Err(RequestError::new("internal", "The connection is closed")));
        }
    }
}

// ----------------------------------------------------------------- live
#[derive(Default)]
struct Live {
    known: HashMap<String, (Signal, u32)>,
    key_by_id: HashMap<u32, String>,
    next_id: u32,
    version: u64,
    subscribed: BTreeSet<u32>,
    backlog: BTreeMap<u32, (VecDeque<f64>, VecDeque<f64>)>,
    seq: u32,
    dropped: u32,
    unacked: u64,
    sent: VecDeque<(u32, u64)>,
}

struct OpenedFile {
    remote: RemoteFile,
    recording: Arc<FileRecording>,
}

// --------------------------------------------------------------- session
pub(crate) struct SessionState {
    shared: Arc<Shared>,
    out: Outbox,
    link: Arc<AppLink>,
    closed: AtomicBool,
    ready: AtomicBool,
    app_panels: AtomicBool,
    panels: AtomicBool,
    features: Mutex<Vec<String>>,
    components: Mutex<BTreeSet<String>>,
    window: AtomicU64,
    views: Mutex<HashMap<u32, View>>,
    used_views: Mutex<HashSet<u32>>,
    notices: Mutex<HashMap<String, Value>>,
    live: Mutex<Live>,
    open: Mutex<HashMap<u32, oneshot::Sender<RequestError>>>,
    used: Mutex<HashSet<u32>>,
    files: Mutex<HashMap<u32, Arc<OpenedFile>>>,
    sinks: Mutex<HashMap<u32, Arc<Mutex<Sink>>>>,
    sink_limit: AtomicUsize,
    sink_times: Mutex<HashMap<(u32, u32), f64>>,
    sink_seq: Mutex<HashMap<u32, u32>>,
}

fn has(features: &Mutex<Vec<String>>, feature: &str) -> bool {
    features.lock().unwrap().iter().any(|f| f == feature)
}

fn id_of(value: &Value) -> Option<u32> {
    value.as_u64().filter(|v| (1..=0xffff_ffff).contains(v)).map(|v| v as u32)
}

fn request_id(value: &Value) -> Option<u32> {
    value.as_u64().filter(|v| (1..=0x7fff_ffff).contains(v)).map(|v| v as u32)
}

enum Fail {
    Error(RequestError),
}

impl From<RequestError> for Fail {
    fn from(error: RequestError) -> Self {
        Fail::Error(error)
    }
}

fn bad(text: &str) -> Fail {
    Fail::Error(RequestError::new("bad_request", text))
}

/// Run a handler off the async threads: it may block (file reads) and may panic.
async fn blocking<T: Send + 'static>(work: impl FnOnce() -> HandlerResult<T> + Send + 'static) -> HandlerResult<T> {
    match tokio::task::spawn_blocking(work).await {
        Ok(result) => result,
        Err(_) => Err(RequestError::new("internal", "The extension failed")),
    }
}

impl SessionState {
    fn feature(&self, name: &str) -> bool {
        has(&self.features, name)
    }

    pub fn panels_changed(&self) {
        if self.panels.load(Ordering::SeqCst) && self.ready.load(Ordering::SeqCst) && !self.closed.load(Ordering::SeqCst) {
            self.send_panels();
        }
    }

    fn send_panels(&self) {
        let list: Vec<Value> = self.shared.panels().iter().map(Panel::summary).collect();
        self.out.json(&json!({"type": "panels", "panels": list}));
    }

    pub fn views_of(&self, panel: &Panel) -> Vec<View> {
        self.views.lock().unwrap().values().filter(|v| Arc::ptr_eq(&v.panel().0, &panel.0) && !v.is_closed()).cloned().collect()
    }

    pub fn send_notify(&self, message: Value) {
        if !self.panels.load(Ordering::SeqCst) || self.closed.load(Ordering::SeqCst) {
            return;
        }
        let key = message["key"].as_str().unwrap_or("").to_string();
        if message.get("clear").is_some() {
            self.notices.lock().unwrap().remove(&key);
        } else {
            self.notices.lock().unwrap().insert(key, message.clone());
        }
        self.out.json(&message);
    }

    pub fn send_status(&self) {
        if self.ready.load(Ordering::SeqCst) && !self.closed.load(Ordering::SeqCst) {
            self.send_status_now();
        }
    }

    fn send_status_now(&self) {
        let (state, message) = self.shared.status();
        let mut notice = json!({"type": "status", "state": state});
        if let Some(message) = message {
            notice["message"] = json!(message);
        }
        self.out.json(&notice);
    }

    pub fn close_gracefully(&self) {
        if !self.closed.load(Ordering::SeqCst) {
            self.out.json(&json!({"type": "bye"}));
            self.out.close(CLOSE_NORMAL);
        }
    }

    fn answer_ok(&self, id: u32, fields: Value) {
        let mut message = json!({"type": "ok", "re": id});
        if let Value::Object(fields) = fields {
            message.as_object_mut().unwrap().extend(fields);
        }
        self.out.json(&message);
    }

    fn answer_error(&self, id: u32, error: &RequestError) {
        let mut message = json!({"type": "error", "re": id, "code": error.code, "message": clip(&error.message, MESSAGE_MAX)});
        if !error.fields.is_empty() {
            message["fields"] = json!(error.fields);
        }
        self.out.json(&message);
    }

    // ------------------------------------------------------------ handshake
    fn agree_features(&self, hello: &Value) {
        let app_panels = hello["features"].as_array().is_some_and(|f| f.contains(&json!("panels")));
        self.app_panels.store(app_panels, Ordering::SeqCst);
        let mut features = self.features.lock().unwrap();
        let panels = app_panels && features.iter().any(|f| f == "panels");
        self.panels.store(panels, Ordering::SeqCst);
        if !panels {
            features.retain(|f| f != "panels");
            return;
        }
        let components = hello["panels"]["components"]
            .as_array()
            .map(|c| c.iter().filter_map(|x| x.as_str().map(String::from)).collect())
            .unwrap_or_default();
        *self.components.lock().unwrap() = components;
        self.sink_limit.store(MAX_SINKS_PANELS, Ordering::SeqCst);
        let zones = self.shared.panels().iter().any(|p| !p.0.layout.read().unwrap().zones.is_empty());
        if !features.iter().any(|f| f == "sinks") && zones {
            let at = features.iter().position(|f| f == "panels").unwrap();
            features.insert(at, "sinks".into());
        }
    }

    // --------------------------------------------------------------- live
    fn sync_signals(&self, live: &mut Live, force: bool) {
        let version = self.shared.signal_version.load(Ordering::SeqCst);
        if !force && version == live.version {
            return;
        }
        let current = self.shared.signals();
        let mut removed = Vec::new();
        live.known.retain(|key, (signal, id)| {
            let keep = current.iter().any(|s| s.key() == key && Arc::ptr_eq(&s.0, &signal.0));
            if !keep {
                removed.push(*id);
            }
            keep
        });
        for id in &removed {
            live.key_by_id.remove(id);
            live.subscribed.remove(id);
            live.backlog.remove(id);
        }
        let mut added = Vec::new();
        for signal in current {
            if live.known.contains_key(signal.key()) {
                continue;
            }
            live.next_id += 1;
            let id = live.next_id;
            live.key_by_id.insert(id, signal.key().to_string());
            added.push(signal.definition().message(id));
            live.known.insert(signal.key().to_string(), (signal, id));
        }
        live.version = version;
        if !added.is_empty() || !removed.is_empty() || force {
            self.out.json(&json!({"type": "signals", "add": added, "remove": removed}));
        }
    }

    fn pump(&self) {
        let mut guard = self.live.lock().unwrap();
        let live = &mut *guard;
        self.sync_signals(live, false);
        for id in live.subscribed.clone() {
            let Some(key) = live.key_by_id.get(&id) else { continue };
            let (times, values) = live.known[key].0.take();
            if times.is_empty() {
                continue;
            }
            let queue = live.backlog.entry(id).or_default();
            queue.0.extend(times);
            queue.1.extend(values);
        }
        live.dropped = live.dropped.saturating_add(self.shared.pending.overflow.swap(0, Ordering::SeqCst) as u32);
        live.backlog.retain(|_, q| !q.0.is_empty());
        if live.backlog.is_empty() {
            return;
        }
        // Keep at most one second of samples.
        let newest = live.backlog.values().map(|q| *q.0.back().unwrap()).fold(f64::NEG_INFINITY, f64::max);
        while drop_oldest_if(live, |oldest| newest - oldest > 1.0) {}
        let window = self.window.load(Ordering::SeqCst);
        if live.unacked >= window {
            return;
        }
        let available = window - live.unacked;
        let total: usize = live.backlog.values().map(|q| q.0.len()).sum();
        let worst = 16 + 16 * live.backlog.len() as u64 + 24 * total as u64;
        if worst > available {
            for _ in 0..(worst - available).div_ceil(24) {
                if !drop_oldest_if(live, |_| true) {
                    break;
                }
            }
        }
        if live.backlog.is_empty() {
            return;
        }
        let count = live.backlog.len();
        let budget = BINARY_FRAME_MAX.saturating_sub(16 + 16 * count);
        let per_signal = (budget / (24 * count)).max(1);
        let blocks: Vec<Block> = live
            .backlog
            .iter()
            .map(|(id, q)| {
                let n = q.0.len().min(per_signal);
                Block { id: *id, times: q.0.iter().take(n).copied().collect(), values: q.1.iter().take(n).copied().collect() }
            })
            .collect();
        let seq = live.seq.wrapping_add(1);
        let frame = protocol::encode_live(seq, live.dropped, &blocks, self.shared.epoch);
        live.seq = seq;
        live.unacked += frame.len() as u64;
        live.sent.push_back((seq, frame.len() as u64));
        live.dropped = 0;
        for block in &blocks {
            let queue = live.backlog.get_mut(&block.id).unwrap();
            queue.0.drain(..block.times.len());
            queue.1.drain(..block.times.len());
        }
        live.backlog.retain(|_, q| !q.0.is_empty());
        drop(guard);
        self.out.bytes(frame);
    }

    fn on_ack(&self, message: &Value) {
        if message["stream"] != json!(0) {
            return;
        }
        let Some(seq) = message["seq"].as_u64().filter(|s| *s <= 0xffff_ffff) else { return };
        let mut live = self.live.lock().unwrap();
        while live.sent.front().is_some_and(|(sent, _)| u64::from(*sent) <= seq) {
            let (_, size) = live.sent.pop_front().unwrap();
            live.unacked = live.unacked.saturating_sub(size);
        }
    }

    // ------------------------------------------------------------ requests
    async fn dispatch(self: &Arc<Self>, message: Value) -> Result<Option<Value>, Fail> {
        let id = request_id(&message["id"]).unwrap();
        match message["type"].as_str().unwrap() {
            "ping" => Ok(Some(json!({}))),
            "subscribe" => {
                let ids = message["signals"].as_array().ok_or_else(|| bad("signals is a list of ids"))?;
                let ids: Option<Vec<u32>> = ids.iter().map(id_of).collect();
                let ids = ids.ok_or_else(|| bad("signals is a list of ids"))?;
                let mut live = self.live.lock().unwrap();
                live.subscribed = ids.into_iter().filter(|id| live.key_by_id.contains_key(id)).collect();
                for (signal, signal_id) in live.known.values() {
                    signal.0.subscribed.store(live.subscribed.contains(signal_id), Ordering::SeqCst);
                    signal.take();
                }
                live.backlog.clear();
                Ok(Some(json!({})))
            }
            "settings.get" => {
                let (shared, app_panels) = (self.shared.clone(), self.app_panels.load(Ordering::SeqCst));
                Ok(Some(blocking(move || shared.settings_payload(app_panels)).await?))
            }
            kind @ ("settings.apply" | "settings.action") => {
                let button = if kind == "settings.action" {
                    Some(message["button"].as_str().filter(|b| !b.is_empty()).ok_or_else(|| bad("button is a key"))?.to_string())
                } else {
                    None
                };
                let values = message["values"].as_object().cloned().ok_or_else(|| bad("values is an object"))?;
                let (shared, app_panels, link) = (self.shared.clone(), self.app_panels.load(Ordering::SeqCst), self.link.clone());
                Ok(Some(blocking(move || shared.apply_settings(values, button.as_deref(), app_panels, &link)).await?))
            }
            "file.open" => self.file_open(&message).await.map(Some),
            "file.samples" => self.file_samples(id, &message).await.map(|_| None),
            "sink.open" => self.sink_open(&message).await.map(|_| Some(json!({}))),
            "sink.close" => {
                let sink_id = id_of(&message["sink"]).ok_or_else(|| bad("sink is an id"))?;
                let sink = self.forget_sink(sink_id).ok_or_else(|| RequestError::new("not_found", "No such sink"))?;
                let _ = blocking(move || {
                    if let Some(close) = sink.lock().unwrap().on_close.as_mut() {
                        close();
                    }
                    Ok(())
                })
                .await;
                Ok(Some(json!({})))
            }
            "panel.open" => self.panel_open(&message).await.map(Some),
            "panel.set" => self.panel_set(&message).await.map(Some),
            "panel.action" => self.panel_action(&message).await.map(|_| Some(json!({}))),
            "notify.action" => {
                let key = message["key"].as_str().unwrap_or("").to_string();
                let action = message["action"].as_str().unwrap_or("").to_string();
                let shown = self.notices.lock().unwrap().get(&key).cloned();
                let known = shown.is_some_and(|n| n["actions"].as_array().is_some_and(|a| a.iter().any(|x| x["key"] == json!(action))));
                if !known {
                    return Err(RequestError::new("not_found", "No such warning action").into());
                }
                let handler = self.shared.handlers.read().unwrap().notify.clone();
                if let Some(handler) = handler {
                    blocking(move || handler(&key, &action)).await?;
                }
                Ok(Some(json!({})))
            }
            _ => Err(RequestError::new("unknown_type", "This request is not known").into()),
        }
    }

    async fn file_open(self: &Arc<Self>, message: &Value) -> Result<Value, Fail> {
        let handle = id_of(&message["file"]).ok_or_else(|| bad("file and name are wrong"))?;
        let name = message["name"].as_str().ok_or_else(|| bad("file and name are wrong"))?.to_string();
        let size = message["size"].as_u64().ok_or_else(|| bad("size is wrong"))?;
        {
            let files = self.files.lock().unwrap();
            if files.len() >= MAX_FILES {
                return Err(RequestError::new("too_large", "At most 8 files are open").into());
            }
            if files.contains_key(&handle) {
                return Err(bad("This file handle is in use"));
            }
        }
        let handler = self
            .shared
            .handlers
            .read()
            .unwrap()
            .file
            .clone()
            .ok_or_else(|| RequestError::new("not_supported", "This extension has no files"))?;
        let remote = RemoteFile { handle, name, size, closed: Default::default(), link: self.link.clone() };
        let given = remote.clone();
        let recording = blocking(move || handler(given)).await?;
        if recording.signals.is_empty() {
            return Err(bad("The file has no signals"));
        }
        if recording.signals.len() > MAX_SIGNALS {
            return Err(RequestError::new("too_large", "A file has too many signals").into());
        }
        if recording.duration.is_some_and(|d| !d.is_finite() || d < 0.0) {
            return Err(bad("The file duration is wrong"));
        }
        let mut signals = Vec::new();
        for (index, signal) in recording.signals.iter().enumerate() {
            let definition = SignalDefinition::new(&signal.key, signal.options.clone()).map_err(|_| bad("A file signal is wrong"))?;
            let mut entry = definition.message(index as u32 + 1);
            if let Some(count) = signal.count {
                entry["count"] = json!(count);
            }
            signals.push(entry);
        }
        let mut answer = json!({"signals": signals});
        if let Some(started) = recording.started_at {
            answer["startedAt"] = json!(started);
        }
        if let Some(duration) = recording.duration {
            answer["duration"] = json!(duration);
        }
        self.files.lock().unwrap().insert(handle, Arc::new(OpenedFile { remote, recording: Arc::new(recording) }));
        Ok(answer)
    }

    async fn file_samples(self: &Arc<Self>, id: u32, message: &Value) -> Result<(), Fail> {
        let (handle, signal_id) = match (id_of(&message["file"]), id_of(&message["signal"])) {
            (Some(h), Some(s)) => (h, s),
            _ => return Err(bad("file and signal are ids")),
        };
        let (start, end) = match (message["from"].as_f64(), message["to"].as_f64()) {
            (Some(s), Some(e)) if s.is_finite() && e.is_finite() => (s, e),
            _ => return Err(bad("from and to are numbers")),
        };
        if start > end {
            return Err(bad("from is not after to"));
        }
        let max = message["max"].as_u64().filter(|_| message["max"].is_u64()).ok_or_else(|| bad("max is a whole number"))?;
        if max < 1 {
            return Err(bad("max is at least 1"));
        }
        if max > MAX_FILE_SAMPLES {
            return Err(RequestError::new("too_large", format!("max is at most {MAX_FILE_SAMPLES}")).into());
        }
        let opened = self.files.lock().unwrap().get(&handle).cloned().ok_or_else(|| RequestError::new("not_found", "No such file"))?;
        let recording = opened.recording.clone();
        let index = signal_id as usize - 1;
        if recording.signals.get(index).is_none() {
            return Err(RequestError::new("not_found", "No such signal").into());
        }
        if recording.samples.is_none() {
            return Err(RequestError::new("not_found", "This file has no samples").into());
        }
        let rows = blocking(move || {
            let reader = recording.samples.as_ref().unwrap();
            let rows = reader(&recording.signals[index], start, end, max as usize)?;
            let includes_end = recording.duration == Some(end);
            let mut kept: Vec<(f64, f64)> =
                rows.into_iter().filter(|(t, _)| t.is_finite() && *t >= start && (*t < end || (*t == end && includes_end))).collect();
            if kept.len() > max as usize {
                return Err(RequestError::new("too_many", "Ask for a smaller range"));
            }
            kept.sort_by(|a, b| a.0.total_cmp(&b.0));
            Ok(kept)
        })
        .await?;
        self.out.bytes(protocol::encode_file_samples(id, &rows));
        Ok(())
    }

    async fn sink_open(self: &Arc<Self>, message: &Value) -> Result<(), Fail> {
        if self.sinks.lock().unwrap().len() >= self.sink_limit.load(Ordering::SeqCst) {
            return Err(RequestError::new("too_large", "Too many sinks are open").into());
        }
        let mut sink = parse_open(message, self.out.clone())?;
        if sink.mode == SinkMode::Events && !self.feature("events") {
            return Err(RequestError::new("not_supported", "This extension does not offer events").into());
        }
        if self.sinks.lock().unwrap().contains_key(&sink.id) {
            return Err(bad("This sink is already open"));
        }
        if let Some(zone) = message.get("zone") {
            if !self.panels.load(Ordering::SeqCst) {
                return Err(bad("zone needs panels"));
            }
            let view_id = id_of(&zone["view"]).ok_or_else(|| bad("zone has a view and a key"))?;
            let view = self.views.lock().unwrap().get(&view_id).cloned().ok_or_else(|| RequestError::new("not_found", "No such view"))?;
            let key = zone["key"].as_str().unwrap_or("");
            let item = view
                .panel()
                .0
                .layout
                .read()
                .unwrap()
                .zones
                .get(key)
                .cloned()
                .ok_or_else(|| RequestError::new("not_found", "No such zone"))?;
            if sink.mode != SinkMode::Live {
                return Err(bad("A zone sink is live"));
            }
            let kinds = item["kinds"].as_array().cloned().unwrap_or_default();
            if sink.signals.len() as u64 > item["count"].as_u64().unwrap_or(1)
                || sink.signals.iter().any(|s| !kinds.contains(&json!(s.kind.as_str())))
            {
                return Err(bad("The signals do not fit the zone"));
            }
            if view.panel().0.handlers.read().unwrap().zone.is_none() {
                return Err(RequestError::new("not_supported", "This panel takes no signals").into());
            }
            sink.zone = Some(key.to_string());
            sink.view = Some(view);
        }
        let id = sink.id;
        self.sink_times.lock().unwrap().retain(|(sink_id, _), _| *sink_id != id);
        self.sink_seq.lock().unwrap().remove(&id);
        let shared = self.shared.clone();
        let sink = blocking(move || shared.open_sink(&mut sink).map(|_| sink)).await?;
        self.sinks.lock().unwrap().insert(id, Arc::new(Mutex::new(sink)));
        Ok(())
    }

    fn forget_sink(&self, id: u32) -> Option<Arc<Mutex<Sink>>> {
        self.sinks.lock().unwrap().remove(&id)
    }

    async fn panel_open(self: &Arc<Self>, message: &Value) -> Result<Value, Fail> {
        let key = message["panel"].as_str().ok_or_else(|| bad("panel and view are wrong"))?;
        let view_id = id_of(&message["view"]).ok_or_else(|| bad("panel and view are wrong"))?;
        let panel =
            self.shared.panels().into_iter().find(|p| p.key() == key).ok_or_else(|| RequestError::new("not_found", "No such panel"))?;
        if !self.used_views.lock().unwrap().insert(view_id) {
            return Err(bad("This view is in use"));
        }
        let view = View::new(panel.clone(), view_id, self.out.clone());
        let (layout, missing) = {
            let layout = panel.0.layout.read().unwrap();
            let components = self.components.lock().unwrap();
            let missing: Vec<String> = layout.components().into_iter().filter(|c| !components.contains(c)).collect();
            (layout.pages(), missing)
        };
        self.views.lock().unwrap().insert(view_id, view.clone());
        if !missing.is_empty() {
            // Section 14.1: say so instead of opening half working.
            view.0.closed.store(true, Ordering::SeqCst);
            let text = clip(&format!("Needs a newer app: {}", missing.join(", ")), PANEL_TEXT_MAX);
            return Ok(json!({"rev": panel.rev(), "layout": [{"type": "page", "items": []}], "values": {}, "message": text}));
        }
        view.0.opening.store(true, Ordering::SeqCst);
        let handler = panel.0.handlers.read().unwrap().open.clone();
        let opened = match handler {
            Some(handler) => {
                let given = view.clone();
                blocking(move || handler(&given)).await
            }
            None => Ok(Map::new()),
        };
        view.0.opening.store(false, Ordering::SeqCst);
        let values = match opened.and_then(|values| {
            for (key, value) in &values {
                check_value(key, value).map_err(|e| RequestError::new("internal", e))?;
            }
            Ok(values)
        }) {
            Ok(values) => values,
            Err(error) => {
                self.views.lock().unwrap().remove(&view_id);
                view.0.closed.store(true, Ordering::SeqCst);
                return Err(error.into());
            }
        };
        view.0.values.lock().unwrap().extend(values);
        let mut answer = json!({"rev": panel.rev(), "layout": layout, "values": Value::Object(view.0.values.lock().unwrap().clone())});
        let actions = view.0.actions.lock().unwrap().clone();
        if !actions.is_empty() {
            answer["actions"] = Value::Object(actions);
        }
        if let Some(message) = view.0.message.lock().unwrap().clone() {
            answer["message"] = json!(message);
        }
        Ok(answer)
    }

    fn open_view(&self, message: &Value) -> Result<View, Fail> {
        let id = id_of(&message["view"]).ok_or_else(|| bad("view is 1 to 2^32-1"))?;
        self.views
            .lock()
            .unwrap()
            .get(&id)
            .filter(|v| !v.is_closed())
            .cloned()
            .ok_or_else(|| RequestError::new("not_found", "No such view").into())
    }

    async fn panel_set(self: &Arc<Self>, message: &Value) -> Result<Value, Fail> {
        let view = self.open_view(message)?;
        let field = message["field"].as_str().unwrap_or("").to_string();
        let item = view
            .panel()
            .0
            .layout
            .read()
            .unwrap()
            .inputs
            .get(&field)
            .cloned()
            .ok_or_else(|| RequestError::new("not_found", "No such field"))?;
        let value = message["value"].clone();
        check_input(&item, &value).map_err(|e| bad(&e))?;
        let handler = view.panel().0.handlers.read().unwrap().set.clone();
        let result = match handler {
            Some(handler) => {
                let (given, key, proposed) = (view.clone(), field.clone(), value.clone());
                blocking(move || handler(&given, &key, &proposed)).await?.unwrap_or(value)
            }
            None => value,
        };
        view.0.values.lock().unwrap().insert(field, result.clone());
        Ok(json!({"value": result}))
    }

    async fn panel_action(self: &Arc<Self>, message: &Value) -> Result<(), Fail> {
        let view = self.open_view(message)?;
        let action = message["action"].as_str().unwrap_or("").to_string();
        if !view.panel().0.layout.read().unwrap().buttons.contains(&action) {
            return Err(RequestError::new("not_found", "No such button").into());
        }
        let state = view.0.actions.lock().unwrap().get(&action).cloned();
        if let Some(state) = state.filter(|s| s["enabled"] == json!(false)) {
            return Err(RequestError::refused(state["reason"].as_str().unwrap_or("Not available now")).into());
        }
        let handler = view.panel().0.handlers.read().unwrap().action.clone();
        if let Some(handler) = handler {
            blocking(move || handler(&view, &action)).await?;
        }
        Ok(())
    }

    async fn close_view(&self, view: View) {
        if view.0.closed.swap(true, Ordering::SeqCst) {
            return;
        }
        let handler = view.panel().0.handlers.read().unwrap().close.clone();
        if let Some(handler) = handler {
            let _ = blocking(move || {
                handler(&view);
                Ok(())
            })
            .await;
        }
    }

    // ------------------------------------------------------------- notices
    async fn on_notice(self: &Arc<Self>, message: Value) -> bool {
        match message["type"].as_str().unwrap_or("") {
            "bye" => {
                self.out.close(CLOSE_NORMAL);
            }
            "cancel" => {
                if let Some(id) = request_id(&message["re"]) {
                    if let Some(cancel) = self.open.lock().unwrap().remove(&id) {
                        let _ = cancel.send(RequestError::new("cancelled", "The request was cancelled"));
                    }
                }
            }
            "ack" => self.on_ack(&message),
            "file.close" => {
                if let Some(handle) = id_of(&message["file"]) {
                    if let Some(opened) = self.files.lock().unwrap().remove(&handle) {
                        opened.remote.closed.store(true, Ordering::SeqCst);
                    }
                }
            }
            "sink.event" => return self.on_sink_event(message).await,
            "panel.close" if self.panels.load(Ordering::SeqCst) => {
                let view = id_of(&message["view"]).and_then(|id| self.views.lock().unwrap().remove(&id));
                if let Some(view) = view {
                    self.close_view(view).await;
                }
            }
            _ => {} // Unknown notices are ignored.
        }
        true
    }

    async fn on_sink_event(&self, message: Value) -> bool {
        if !self.feature("events") {
            return false;
        }
        let Some(sink) = id_of(&message["sink"]).and_then(|id| self.sinks.lock().unwrap().get(&id).cloned()) else { return false };
        let name = message["name"].as_str().filter(|n| n.chars().count() <= 40);
        let time = message["time"].as_f64().filter(|t| t.is_finite());
        let (Some(name), Some(time), Some(raw)) = (name, time, message["values"].as_object()) else { return false };
        let mut values = BTreeMap::new();
        {
            let guard = sink.lock().unwrap();
            if guard.mode != SinkMode::Events {
                return false;
            }
            for (raw_id, value) in raw {
                let signal = raw_id.parse::<u32>().ok().and_then(|id| guard.signal_by_id(id));
                match (signal, value.as_f64().filter(|v| v.is_finite())) {
                    (Some(signal), Some(value)) => values.insert(signal.key.clone(), value),
                    _ => return false,
                };
            }
        }
        let event = Event { sink: sink.lock().unwrap().id, name: name.to_string(), time, values };
        let fallback = self.shared.handlers.read().unwrap().event.clone();
        let failed = blocking(move || {
            let mut guard = sink.lock().unwrap();
            let result = match guard.on_event.as_mut() {
                Some(handler) => handler(&event),
                None => fallback.map(|h| h(&event)).unwrap_or(Ok(())),
            };
            Ok(result.err().map(|_| guard.id))
        })
        .await;
        if let Ok(Some(id)) = failed {
            self.out.fail_sink(id, "The event handler failed".into());
        }
        true
    }

    async fn on_binary(&self, data: &[u8]) -> bool {
        let Ok(frame) = protocol::decode(data) else { return false };
        match frame.kind {
            KIND_SINK => self.on_sink_frame(frame).await,
            KIND_FILE_BYTES | KIND_FILE_SAMPLES => {
                self.link.answer(frame.seq, Ok(frame));
                true
            }
            _ => false,
        }
    }

    async fn on_sink_frame(&self, frame: Frame) -> bool {
        if !self.feature("sinks") {
            return false;
        }
        let Some(sink) = self.sinks.lock().unwrap().get(&frame.sink).cloned() else { return false };
        let mut batch = Vec::new();
        {
            let guard = sink.lock().unwrap();
            if guard.mode != SinkMode::Live {
                return false;
            }
            let mut times = self.sink_times.lock().unwrap();
            for block in frame.blocks {
                let Some(signal) = guard.signal_by_id(block.id) else { return false };
                let last = times.get(&(frame.sink, block.id)).copied();
                if last.is_some_and(|last| block.times[0] < last) {
                    return false;
                }
                times.insert((frame.sink, block.id), *block.times.last().unwrap());
                batch.push(SinkBlock { id: block.id, key: signal.key.clone(), times: block.times, values: block.values });
            }
        }
        let dropped = frame.dropped;
        let failed = blocking(move || {
            let mut guard = sink.lock().unwrap();
            guard.dropped = dropped;
            let result = guard.on_batch.as_mut().map(|handler| handler(&batch)).unwrap_or(Ok(()));
            Ok(result.err().map(|_| guard.id))
        })
        .await;
        if let Ok(Some(id)) = failed {
            self.out.fail_sink(id, "The sink handler failed".into());
        }
        let mut seqs = self.sink_seq.lock().unwrap();
        if seqs.get(&frame.sink).is_some_and(|last| frame.seq <= *last) {
            return true;
        }
        seqs.insert(frame.sink, frame.seq);
        self.out.json(&json!({"type": "ack", "stream": frame.sink, "seq": frame.seq}));
        true
    }

    /// Start one request; false breaks the protocol.
    fn on_request(self: &Arc<Self>, message: Value) -> bool {
        let Some(id) = request_id(&message["id"]) else { return false };
        if !self.used.lock().unwrap().insert(id) {
            return false;
        }
        let kind = message["type"].as_str().unwrap_or("").to_string();
        let feature = match kind.as_str() {
            "ping" => None,
            "subscribe" => Some("signals"),
            "settings.get" | "settings.apply" | "settings.action" => Some("settings"),
            "file.open" | "file.samples" => Some("files"),
            "sink.open" | "sink.close" => Some("sinks"),
            "panel.open" | "panel.set" | "panel.action" | "notify.action" => Some("panels"),
            _ => {
                self.answer_error(id, &RequestError::new("unknown_type", "This request is not known"));
                return true;
            }
        };
        if feature.is_some_and(|f| !self.feature(f)) {
            self.answer_error(id, &RequestError::new("not_supported", "This feature is not offered"));
            return true;
        }
        let (cancel_tx, cancel_rx) = oneshot::channel();
        {
            let mut open = self.open.lock().unwrap();
            if open.len() >= MAX_OPEN_REQUESTS {
                self.answer_error(id, &RequestError::new("too_large", "At most 32 open requests"));
                return true;
            }
            open.insert(id, cancel_tx);
        }
        let seconds = match kind.as_str() {
            "ping" => 20,
            "settings.apply" | "settings.action" | "file.open" | "sink.close" | "panel.set" | "panel.action" | "notify.action" => {
                REQUEST_TIMEOUT_LONG
            }
            _ => REQUEST_TIMEOUT,
        };
        let state = self.clone();
        tokio::spawn(async move {
            let outcome = tokio::select! {
                result = state.dispatch(message) => result,
                Ok(error) = cancel_rx => Err(Fail::Error(error)),
                _ = tokio::time::sleep(Duration::from_secs(seconds)) => Err(Fail::Error(RequestError::new("timeout", "The answer took too long"))),
            };
            state.open.lock().unwrap().remove(&id);
            if state.closed.load(Ordering::SeqCst) {
                return;
            }
            match outcome {
                Ok(Some(fields)) => state.answer_ok(id, fields),
                Ok(None) => {}
                Err(Fail::Error(error)) => state.answer_error(id, &error),
            }
        });
        true
    }

    async fn on_text(self: &Arc<Self>, raw: &str) -> bool {
        let Some(message) = load(raw) else { return false };
        let kind = message["type"].as_str().unwrap_or("");
        if message.get("re").is_some() && message.get("id").is_none() && (kind == "ok" || kind == "error") {
            if let Some(id) = request_id(&message["re"]) {
                if kind == "error" {
                    let error = RequestError::new(
                        message["code"].as_str().unwrap_or("internal"),
                        message["message"].as_str().unwrap_or("The app failed"),
                    );
                    self.link.answer(id, Err(error));
                }
            }
            return true;
        }
        if message.get("id").is_some() {
            return self.on_request(message);
        }
        self.on_notice(message).await
    }

    async fn cleanup(&self) {
        self.closed.store(true, Ordering::SeqCst);
        for (_, cancel) in self.open.lock().unwrap().drain() {
            let _ = cancel.send(RequestError::new("cancelled", "The connection is closed"));
        }
        self.link.cancel_all();
        for (_, opened) in self.files.lock().unwrap().drain() {
            opened.remote.closed.store(true, Ordering::SeqCst);
        }
        let sinks: Vec<_> = self.sinks.lock().unwrap().drain().map(|(_, s)| s).collect();
        for sink in sinks {
            let _ = blocking(move || {
                if let Some(close) = sink.lock().unwrap().on_close.as_mut() {
                    close();
                }
                Ok(())
            })
            .await;
        }
        for signal in self.shared.signals() {
            signal.0.subscribed.store(false, Ordering::SeqCst);
            signal.take();
        }
        let views: Vec<View> = self.views.lock().unwrap().drain().map(|(_, v)| v).collect();
        for view in views {
            self.close_view(view).await;
        }
    }
}

fn drop_oldest_if(live: &mut Live, condition: impl Fn(f64) -> bool) -> bool {
    let oldest =
        live.backlog.iter().filter(|(_, q)| !q.0.is_empty()).min_by(|a, b| a.1 .0[0].total_cmp(&b.1 .0[0])).map(|(id, q)| (*id, q.0[0]));
    let Some((id, time)) = oldest else { return false };
    if !condition(time) {
        return false;
    }
    let queue = live.backlog.get_mut(&id).unwrap();
    queue.0.pop_front();
    queue.1.pop_front();
    if queue.0.is_empty() {
        live.backlog.remove(&id);
    }
    live.dropped = live.dropped.saturating_add(1);
    true
}

fn load(raw: &str) -> Option<Value> {
    let message: Value = serde_json::from_str(raw).ok()?;
    message.get("type").filter(|t| t.is_string())?;
    message.is_object().then_some(message)
}

fn valid_hello(hello: &Value) -> bool {
    let versions_ok = hello["versions"]
        .as_array()
        .is_some_and(|v| !v.is_empty() && v.iter().all(|x| x.as_u64().is_some_and(|n| (1..=1000).contains(&n))));
    request_id(&hello["id"]).is_some()
        && versions_ok
        && hello["nonce"].as_str().is_some_and(is_nonce)
        && hello["proof"].is_string()
        && matches!(hello["app"]["name"].as_str(), Some("desk" | "bridge-web"))
        && hello["app"]["version"].is_string()
        && hello["window"].as_u64().is_some_and(|w| w >= WINDOW_MIN)
}

fn reject(status: StatusCode, text: &str) -> ErrorResponse {
    let mut response = ErrorResponse::new(Some(text.to_string()));
    *response.status_mut() = status;
    response
}

/// Serve one TCP connection until it closes.
pub(crate) async fn serve(shared: Arc<Shared>, stream: TcpStream, token: String, extra_origins: Arc<Vec<String>>) {
    let check = |request: &Request, mut response: Response| -> Result<Response, ErrorResponse> {
        if request.uri().path() != WEBSOCKET_PATH {
            return Err(reject(StatusCode::NOT_FOUND, "not found"));
        }
        if let Some(origin) = request.headers().get("Origin") {
            let origin = origin.to_str().unwrap_or("");
            if !ALLOWED_ORIGINS.contains(&origin) && !extra_origins.iter().any(|o| o == origin) {
                return Err(reject(StatusCode::FORBIDDEN, "origin not allowed"));
            }
        }
        let offered = request.headers().get("Sec-WebSocket-Protocol").and_then(|v| v.to_str().ok()).unwrap_or("");
        if !offered.split(',').any(|p| p.trim() == SUBPROTOCOL) {
            return Err(reject(StatusCode::BAD_REQUEST, "wrong subprotocol"));
        }
        response.headers_mut().insert("Sec-WebSocket-Protocol", HeaderValue::from_static(SUBPROTOCOL));
        Ok(response)
    };
    let mut config = WebSocketConfig::default();
    config.max_message_size = Some(TEXT_FRAME_MAX);
    config.max_frame_size = Some(TEXT_FRAME_MAX);
    let Ok(ws) = tokio_tungstenite::accept_hdr_async_with_config(stream, check, Some(config)).await else { return };
    let (mut write, mut read) = ws.split();
    let (tx, mut rx) = mpsc::unbounded_channel();
    let out = Outbox(tx);
    let state = Arc::new(SessionState {
        features: Mutex::new(shared.features()),
        link: Arc::new(AppLink { out: out.clone(), next_id: AtomicU32::new(0), waiting: Mutex::new(HashMap::new()) }),
        shared: shared.clone(),
        out: out.clone(),
        closed: AtomicBool::new(false),
        ready: AtomicBool::new(false),
        app_panels: AtomicBool::new(false),
        panels: AtomicBool::new(false),
        components: Mutex::new(BTreeSet::new()),
        window: AtomicU64::new(WINDOW_MIN),
        views: Mutex::new(HashMap::new()),
        used_views: Mutex::new(HashSet::new()),
        notices: Mutex::new(HashMap::new()),
        live: Mutex::new(Live::default()),
        open: Mutex::new(HashMap::new()),
        used: Mutex::new(HashSet::new()),
        files: Mutex::new(HashMap::new()),
        sinks: Mutex::new(HashMap::new()),
        sink_limit: AtomicUsize::new(MAX_SINKS),
        sink_times: Mutex::new(HashMap::new()),
        sink_seq: Mutex::new(HashMap::new()),
    });
    let close = |code: u16| Message::Close(Some(CloseFrame { code: CloseCode::from(code), reason: "".into() }));

    // Handshake: challenge, then the first frame must be a valid hello.
    let nonce = new_nonce();
    if write.send(Message::text(json!({"type": "challenge", "nonce": nonce}).to_string())).await.is_err() {
        return;
    }
    let first = loop {
        match tokio::time::timeout(Duration::from_secs(HANDSHAKE_TIMEOUT), read.next()).await {
            Ok(Some(Ok(Message::Ping(_) | Message::Pong(_)))) => continue,
            Ok(Some(Ok(message))) => break Some(message),
            Ok(_) => return,
            Err(_) => break None,
        }
    };
    let hello = match first {
        Some(Message::Text(text)) => load(&text).filter(|h| h["type"] == "hello" && valid_hello(h)),
        _ => None,
    };
    let code = match &hello {
        None => Some(CLOSE_BROKEN),
        Some(hello) if !hello["versions"].as_array().unwrap().contains(&json!(CONTRACT_VERSION)) => Some(CLOSE_NO_VERSION),
        Some(hello)
            if !proof_matches(&proof(&token, "app", &nonce, hello["nonce"].as_str().unwrap()), hello["proof"].as_str().unwrap()) =>
        {
            Some(CLOSE_BAD_PROOF)
        }
        Some(_) => None,
    };
    if let Some(code) = code {
        let _ = write.send(close(code)).await;
        return;
    }
    let hello = hello.unwrap();
    state.window.store(hello["window"].as_u64().unwrap().max(WINDOW_MIN), Ordering::SeqCst);
    state.agree_features(&hello);
    let claimed = {
        let mut current = shared.session.lock().unwrap();
        let busy = current.as_ref().is_some_and(|s| !s.closed.load(Ordering::SeqCst));
        if !busy {
            *current = Some(state.clone());
        }
        !busy
    };
    if !claimed {
        let _ = write.send(close(CLOSE_BUSY)).await;
        return;
    }
    let welcome = json!({
        "type": "welcome", "re": hello["id"], "version": CONTRACT_VERSION,
        "proof": proof(&token, "extension", &nonce, hello["nonce"].as_str().unwrap()),
        "extension": shared.extension_info(), "features": *state.features.lock().unwrap(), "epoch": shared.epoch,
    });
    if write.send(Message::text(welcome.to_string())).await.is_ok() {
        let connect = shared.handlers.read().unwrap().connect.clone();
        if let Some(connect) = connect {
            let _ = blocking(move || {
                connect();
                Ok(())
            })
            .await;
        }
        state.sync_signals(&mut state.live.lock().unwrap(), true);
        if state.panels.load(Ordering::SeqCst) {
            state.send_panels();
        }
        state.send_status_now();
        state.ready.store(true, Ordering::SeqCst);
        run(&state, &mut write, &mut read, &mut rx).await;
    }
    state.cleanup().await;
    let mut current = shared.session.lock().unwrap();
    if current.as_ref().is_some_and(|s| Arc::ptr_eq(s, &state)) {
        *current = None;
    }
    drop(current);
}

type Writer = futures_util::stream::SplitSink<tokio_tungstenite::WebSocketStream<TcpStream>, Message>;
type Reader = futures_util::stream::SplitStream<tokio_tungstenite::WebSocketStream<TcpStream>>;

async fn run(state: &Arc<SessionState>, write: &mut Writer, read: &mut Reader, rx: &mut mpsc::UnboundedReceiver<Out>) {
    let mut tick = tokio::time::interval(Duration::from_millis(20));
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    let mut ping = tokio::time::interval(Duration::from_secs(10));
    loop {
        let close_with = tokio::select! {
            incoming = read.next() => match incoming {
                Some(Ok(Message::Text(text))) => (!state.on_text(&text).await).then_some(CLOSE_BROKEN),
                Some(Ok(Message::Binary(data))) => (!state.on_binary(&data).await).then_some(CLOSE_BROKEN),
                Some(Ok(Message::Close(_))) | None => return,
                Some(Ok(_)) => None,
                Some(Err(_)) => Some(CLOSE_BROKEN),
            },
            outgoing = rx.recv() => match outgoing {
                Some(Out::Text(text)) => {
                    if text.len() > TEXT_FRAME_MAX || write.send(Message::text(text)).await.is_err() { return; }
                    None
                }
                Some(Out::Binary(data)) => {
                    if write.send(Message::binary(data)).await.is_err() { return; }
                    None
                }
                Some(Out::FailSink(id, message)) => {
                    if let Some(sink) = state.forget_sink(id) {
                        let _ = blocking(move || {
                            if let Some(close) = sink.lock().unwrap().on_close.as_mut() { close(); }
                            Ok(())
                        }).await;
                        state.out.json(&json!({"type": "sink.failed", "sink": id, "message": message}));
                    }
                    None
                }
                Some(Out::Close(code)) => Some(code),
                None => return,
            },
            _ = tick.tick() => {
                if !state.closed.load(Ordering::SeqCst) { state.pump(); }
                None
            }
            _ = ping.tick() => {
                let _ = write.send(Message::Ping(Vec::new().into())).await;
                None
            }
        };
        if let Some(code) = close_with {
            // Flush what is queued (bye, last answers), then close.
            while let Ok(Out::Text(text)) = rx.try_recv() {
                let _ = write.send(Message::text(text)).await;
            }
            state.closed.store(true, Ordering::SeqCst);
            let _ = write.send(Message::Close(Some(CloseFrame { code: CloseCode::from(code), reason: "".into() }))).await;
            let _ = tokio::time::timeout(Duration::from_secs(3), async { while let Some(Ok(_)) = read.next().await {} }).await;
            return;
        }
    }
}
