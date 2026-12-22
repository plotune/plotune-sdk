//! Live signals and the samples an extension pushes.  Pushing is safe from any thread;
//! the session batches samples into kind 1 frames every 20 ms.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};

use crate::contract::{GROUP_MAX, KEY_MAX, NAME_MAX, UNIT_MAX};

/// Unix time in seconds.
pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum SignalKind {
    #[default]
    Number,
    Boolean,
    Enum,
}

impl SignalKind {
    pub fn as_str(self) -> &'static str {
        match self {
            SignalKind::Number => "number",
            SignalKind::Boolean => "boolean",
            SignalKind::Enum => "enum",
        }
    }

    pub fn parse(text: &str) -> Option<Self> {
        match text {
            "number" => Some(SignalKind::Number),
            "boolean" => Some(SignalKind::Boolean),
            "enum" => Some(SignalKind::Enum),
            _ => None,
        }
    }
}

/// How a signal is shown.  `SignalOptions::default().unit("rpm").group("motor")`.
#[derive(Debug, Clone, Default)]
pub struct SignalOptions {
    pub name: Option<String>,
    pub group: Vec<String>,
    pub unit: String,
    pub kind: SignalKind,
    /// Labels of an enum signal by whole-number value.
    pub values: BTreeMap<i64, String>,
}

impl SignalOptions {
    pub fn name(mut self, name: &str) -> Self {
        self.name = Some(name.to_string());
        self
    }
    /// The group as "a/b".
    pub fn group(mut self, path: &str) -> Self {
        self.group = path.split('/').filter(|level| !level.is_empty()).map(String::from).collect();
        self
    }
    pub fn unit(mut self, unit: &str) -> Self {
        self.unit = unit.to_string();
        self
    }
    pub fn kind(mut self, kind: SignalKind) -> Self {
        self.kind = kind;
        self
    }
    /// An enum signal with these labels.
    pub fn labels<'a>(mut self, labels: impl IntoIterator<Item = (i64, &'a str)>) -> Self {
        self.kind = SignalKind::Enum;
        self.values = labels.into_iter().map(|(value, label)| (value, label.to_string())).collect();
        self
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct SignalDefinition {
    pub key: String,
    pub name: String,
    pub group: Vec<String>,
    pub unit: String,
    pub kind: SignalKind,
    pub values: BTreeMap<i64, String>,
}

impl SignalDefinition {
    /// Validate a definition; an error says what is wrong.
    pub fn new(key: &str, options: SignalOptions) -> Result<Self, String> {
        if key.is_empty() || key.chars().count() > KEY_MAX {
            return Err(format!("a signal key is 1 to {KEY_MAX} characters"));
        }
        let name = options.name.unwrap_or_else(|| key.to_string());
        if name.is_empty() || name.chars().count() > NAME_MAX {
            return Err(format!("a signal name is 1 to {NAME_MAX} characters"));
        }
        if options.unit.chars().count() > UNIT_MAX {
            return Err(format!("a signal unit is at most {UNIT_MAX} characters"));
        }
        if options.group.len() > GROUP_MAX || options.group.iter().any(|l| l.is_empty() || l.chars().count() > NAME_MAX) {
            return Err(format!("a signal group has at most {GROUP_MAX} levels of 1 to {NAME_MAX} characters"));
        }
        let values = if options.kind == SignalKind::Enum { options.values } else { BTreeMap::new() };
        Ok(Self { key: key.to_string(), name, group: options.group, unit: options.unit, kind: options.kind, values })
    }

    /// The entry of a `signals` message or file answer.
    pub fn message(&self, id: u32) -> Value {
        let mut message = json!({
            "id": id, "key": self.key, "name": self.name, "group": self.group, "unit": self.unit, "kind": self.kind.as_str(),
        });
        if self.kind == SignalKind::Enum {
            let labels: serde_json::Map<String, Value> = self.values.iter().map(|(k, v)| (k.to_string(), json!(v))).collect();
            message["values"] = Value::Object(labels);
        }
        message
    }
}

/// The runtime's count of samples waiting to be sent, across all signals.
#[derive(Debug)]
pub(crate) struct Pending {
    pub total: AtomicUsize,
    pub limit: usize,
    pub overflow: AtomicUsize,
}

impl Pending {
    pub fn new() -> Self {
        Self { total: AtomicUsize::new(0), limit: 1_000_000, overflow: AtomicUsize::new(0) }
    }
    pub fn took(&self, count: usize) {
        if count > 0 {
            #[allow(deprecated)] // try_update needs a newer Rust than our rust-version
            let _ = self.total.fetch_update(Ordering::SeqCst, Ordering::SeqCst, |t| Some(t.saturating_sub(count)));
        }
    }
}

#[derive(Debug, Default)]
pub(crate) struct Buffer {
    pub times: Vec<f64>,
    pub values: Vec<f64>,
    last_time: f64,
}

#[derive(Debug)]
pub(crate) struct SignalInner {
    pub definition: SignalDefinition,
    pub buffer: Mutex<Buffer>,
    pub subscribed: AtomicBool,
    pub alive: AtomicBool,
    pending: Arc<Pending>,
}

/// One live signal.  Create it with `Runtime::signal`; clones share the signal.
#[derive(Debug, Clone)]
pub struct Signal(pub(crate) Arc<SignalInner>);

impl Signal {
    pub(crate) fn new(definition: SignalDefinition, pending: Arc<Pending>) -> Self {
        Signal(Arc::new(SignalInner {
            definition,
            buffer: Mutex::new(Buffer { last_time: f64::NEG_INFINITY, ..Buffer::default() }),
            subscribed: AtomicBool::new(false),
            alive: AtomicBool::new(true),
            pending,
        }))
    }

    pub fn key(&self) -> &str {
        &self.0.definition.key
    }

    pub fn definition(&self) -> &SignalDefinition {
        &self.0.definition
    }

    /// True while the app shows this signal; pushes are dropped otherwise.
    pub fn is_subscribed(&self) -> bool {
        self.0.subscribed.load(Ordering::Relaxed) && self.0.alive.load(Ordering::Relaxed)
    }

    /// Push a value now.  NaN is a gap.
    pub fn push(&self, value: f64) {
        self.push_at(now(), value);
    }

    /// Push true or false now.
    pub fn push_bool(&self, value: bool) {
        self.push_at(now(), if value { 1.0 } else { 0.0 });
    }

    /// Push a value at *time*, Unix seconds.  A sample older than the previous one is dropped.
    pub fn push_at(&self, time: f64, value: f64) {
        self.push_many(&[time], &[value]);
    }

    /// Push a batch: times in Unix seconds, not going back.  Samples older than the previous push are dropped.
    pub fn push_many(&self, times: &[f64], values: &[f64]) {
        assert_eq!(times.len(), values.len(), "times and values have the same length");
        if times.is_empty() || !self.is_subscribed() {
            return;
        }
        if self.0.definition.kind == SignalKind::Boolean && values.iter().any(|v| !v.is_nan() && *v != 0.0 && *v != 1.0) {
            return;
        }
        let mut buffer = self.0.buffer.lock().unwrap();
        let mut count = 0;
        for (&time, &value) in times.iter().zip(values) {
            if !time.is_finite() || time < buffer.last_time {
                continue;
            }
            buffer.last_time = time;
            buffer.times.push(time);
            buffer.values.push(value);
            count += 1;
        }
        let pending = &self.0.pending;
        let total = pending.total.fetch_add(count, Ordering::SeqCst) + count;
        if total > pending.limit {
            let drop = (total - pending.limit).min(buffer.times.len());
            buffer.times.drain(..drop);
            buffer.values.drain(..drop);
            pending.took(drop);
            pending.overflow.fetch_add(drop, Ordering::SeqCst);
        }
    }

    /// @internal Take every pending sample.
    pub(crate) fn take(&self) -> (Vec<f64>, Vec<f64>) {
        let mut buffer = self.0.buffer.lock().unwrap();
        let taken = (std::mem::take(&mut buffer.times), std::mem::take(&mut buffer.values));
        self.0.pending.took(taken.0.len());
        taken
    }
}
