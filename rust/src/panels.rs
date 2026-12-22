//! Panels (contract section 14): live forms the extension describes and the app draws.
//!
//! Declare a panel with `Runtime::panel` and a [`PanelLayout`] builder.  Each copy the app
//! opens is a [`View`] with its own values; change them with [`View::update`] or
//! [`Panel::update`] (every open view).

use std::collections::{BTreeSet, HashMap};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Arc, Mutex, RwLock, Weak};

use serde_json::{json, Map, Value};

use crate::contract::{
    LABEL_MAX, NOTIFY_ACTIONS_MAX, NOTIFY_TEXT_MAX, PANEL_ITEMS_MAX, PANEL_PAGES_MAX, PANEL_SECTIONS_MAX, PANEL_TEXT_FIELD_MAX,
    PANEL_TEXT_MAX,
};
use crate::errors::{clip, HandlerResult};
use crate::forms::options_list;
use crate::runtime::Shared;
use crate::session::Outbox;
use crate::signals::SignalKind;
use crate::sinks::Sink;

const INPUT_TYPES: [&str; 5] = ["number", "slider", "switch", "choice", "text"];
const TONES: [&str; 4] = ["good", "warning", "bad", "neutral"];

fn check_key(key: &str, what: &str) -> String {
    let ok = (1..=40).contains(&key.len()) && key.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-');
    assert!(ok, "a {what} is 1 to 40 of a-z, 0-9 and -: {key:?}");
    key.to_string()
}

fn check_label(label: &str, maximum: usize) -> String {
    assert!(!label.is_empty() && label.chars().count() <= maximum, "a label is 1 to {maximum} characters: {label:?}");
    label.to_string()
}

/// How the app confirms an input or a button.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Confirm {
    None,
    Ask,
    Arm,
}

impl Confirm {
    fn as_str(self) -> &'static str {
        match self {
            Confirm::None => "none",
            Confirm::Ask => "ask",
            Confirm::Arm => "arm",
        }
    }
}

/// A value for an indicator: tone is good, warning, bad or neutral.
pub fn indicator(tone: &str, text: &str) -> Value {
    let value = json!({"tone": tone, "text": text});
    check_value("indicator", &value).expect("an indicator is {tone, text}");
    value
}

/// A value for a pie: (label, value) slices.
pub fn pie<'a>(slices: impl IntoIterator<Item = (&'a str, f64)>) -> Value {
    Value::Array(slices.into_iter().map(|(label, value)| json!({"label": label, "value": value})).collect())
}

/// Check a panel value (section 14.4).
pub fn check_value(key: &str, value: &Value) -> Result<(), String> {
    match value {
        Value::Bool(_) => Ok(()),
        Value::Number(n) if n.as_f64().is_some_and(f64::is_finite) => Ok(()),
        Value::String(s) if s.chars().count() <= PANEL_TEXT_FIELD_MAX => Ok(()),
        Value::Array(entries) => {
            for entry in entries {
                let ok = entry.as_object().is_some_and(|o| {
                    o.len() == 2
                        && o.get("label").and_then(Value::as_str).is_some_and(|l| !l.is_empty() && l.chars().count() <= LABEL_MAX)
                        && o.get("value").and_then(Value::as_f64).is_some_and(f64::is_finite)
                });
                if !ok {
                    return Err(format!("{key}: a pie is a list of {{label, value}}"));
                }
            }
            Ok(())
        }
        Value::Object(o) => {
            let tone = o.get("tone").and_then(Value::as_str).unwrap_or("");
            let text = o.get("text").and_then(Value::as_str);
            if o.len() == 2 && TONES.contains(&tone) && text.is_some_and(|t| t.chars().count() <= 64) {
                Ok(())
            } else {
                Err(format!("{key}: an indicator is {{tone: good|warning|bad|neutral, text}}"))
            }
        }
        _ => Err(format!("{key}: not a panel value")),
    }
}

/// Check a value the app set on input *item*.
pub(crate) fn check_input(item: &Value, value: &Value) -> Result<(), String> {
    match item["type"].as_str().unwrap_or("") {
        "number" | "slider" => {
            let number = value.as_f64().filter(|n| n.is_finite()).ok_or("A number")?;
            if item["min"].as_f64().is_some_and(|min| number < min) {
                return Err(format!("At least {}", item["min"]));
            }
            if item["max"].as_f64().is_some_and(|max| number > max) {
                return Err(format!("At most {}", item["max"]));
            }
            Ok(())
        }
        "switch" => value.is_boolean().then_some(()).ok_or_else(|| "On or off".into()),
        "choice" => item["options"]
            .as_array()
            .unwrap()
            .iter()
            .any(|o| &o["value"] == value)
            .then_some(())
            .ok_or_else(|| "Not one of the options".into()),
        "text" => {
            let limit = item["maxLength"].as_u64().unwrap_or(64) as usize;
            value.as_str().filter(|t| t.chars().count() <= limit).map(|_| ()).ok_or_else(|| "Text too long".into())
        }
        _ => Ok(()),
    }
}

/// A `notify` notice (section 14.7).  *actions*: (key, label, confirm).
pub(crate) fn notify_message(key: &str, title: &str, text: &str, critical: bool, actions: &[(&str, &str, Option<Confirm>)]) -> Value {
    assert!((1..=40).contains(&key.chars().count()), "a warning key is 1 to 40 characters");
    assert!(actions.len() <= NOTIFY_ACTIONS_MAX, "a warning has at most 3 actions");
    let mut message = json!({
        "type": "notify", "key": key, "level": if critical { "critical" } else { "warning" },
        "title": check_label(title, LABEL_MAX), "text": check_label(text, NOTIFY_TEXT_MAX),
    });
    if !actions.is_empty() {
        let list: Vec<Value> = actions
            .iter()
            .map(|(action, label, confirm)| {
                assert!((1..=40).contains(&action.chars().count()), "a warning action key is 1 to 40 characters");
                let mut entry = json!({"key": action, "label": check_label(label, LABEL_MAX)});
                if let Some(confirm) = confirm {
                    entry["confirm"] = json!(confirm.as_str());
                }
                entry
            })
            .collect();
        message["actions"] = Value::Array(list);
    }
    message
}

// ------------------------------------------------------------------- layout
#[derive(Debug, Clone, Copy)]
enum Last {
    Node,
    Item,
}

/// The description of a panel: pages, sections and items.
///
/// `page` and `section` start a container; items go into the current section (or the page
/// when it has none yet).  A modifier changes what was added last.  The builder panics on a
/// broken declaration: it is a programming error.
#[derive(Debug, Default, Clone)]
pub struct PanelLayout {
    description: Option<String>,
    icon: Option<String>,
    pages: Vec<Value>,
    in_section: bool,
    last: Option<Last>,
    keys: BTreeSet<String>,
    items: usize,
    sections: usize,
    pub(crate) defaults: Map<String, Value>,
    pub(crate) inputs: HashMap<String, Value>,
    pub(crate) buttons: BTreeSet<String>,
    pub(crate) zones: HashMap<String, Value>,
}

impl PanelLayout {
    pub fn description(mut self, text: &str) -> Self {
        self.description = Some(check_label(text, PANEL_TEXT_MAX));
        self
    }

    pub fn icon(mut self, icon: &str) -> Self {
        self.icon = Some(check_label(icon, LABEL_MAX));
        self
    }

    fn node(kind: &str, label: &str) -> Value {
        let mut node = json!({"type": kind, "items": []});
        if !label.is_empty() {
            node["label"] = json!(check_label(label, LABEL_MAX));
        }
        node
    }

    /// A new page; an empty label is none.
    pub fn page(mut self, label: &str) -> Self {
        assert!(self.pages.len() < PANEL_PAGES_MAX, "a panel has at most {PANEL_PAGES_MAX} pages");
        self.pages.push(Self::node("page", label));
        self.in_section = false;
        self.last = Some(Last::Node);
        self
    }

    /// A new section of the current page; an empty label is none.
    pub fn section(mut self, label: &str) -> Self {
        self.sections += 1;
        assert!(self.sections <= PANEL_SECTIONS_MAX, "a panel has at most {PANEL_SECTIONS_MAX} sections");
        let page = self.pages.last_mut().expect("add a page before its sections");
        page["items"].as_array_mut().unwrap().push(Self::node("section", label));
        self.in_section = true;
        self.last = Some(Last::Node);
        self
    }

    /// Columns (1 to 4) of the page or section added last.
    pub fn columns(mut self, columns: u32) -> Self {
        assert!((1..=4).contains(&columns), "columns is 1 to 4");
        assert!(matches!(self.last, Some(Last::Node)), "columns follows a page or a section");
        self.container()["columns"] = json!(columns);
        self
    }

    fn container(&mut self) -> &mut Value {
        let page = self.pages.last_mut().expect("add a page first");
        if self.in_section {
            page["items"].as_array_mut().unwrap().last_mut().unwrap()
        } else {
            page
        }
    }

    fn item(&mut self) -> &mut Value {
        assert!(matches!(self.last, Some(Last::Item)), "a modifier follows an item");
        self.container()["items"].as_array_mut().unwrap().last_mut().unwrap()
    }

    fn add(mut self, item: Value) -> Self {
        self.items += 1;
        assert!(self.items <= PANEL_ITEMS_MAX, "a panel has at most {PANEL_ITEMS_MAX} items");
        if let Some(name) = item.get("key").or_else(|| item.get("action")).and_then(Value::as_str) {
            assert!(self.keys.insert(name.to_string()), "{name} is used twice in this panel");
        }
        self.container()["items"].as_array_mut().unwrap().push(item);
        self.last = Some(Last::Item);
        self.sync();
        self
    }

    /// Keep the registries in step with the item added or changed last.
    fn sync(&mut self) {
        let item = self.item().clone();
        let kind = item["type"].as_str().unwrap_or("");
        if INPUT_TYPES.contains(&kind) {
            self.inputs.insert(item["key"].as_str().unwrap().to_string(), item);
        } else if kind == "button" {
            self.buttons.insert(item["action"].as_str().unwrap().to_string());
        } else if kind == "zone" {
            self.zones.insert(item["key"].as_str().unwrap().to_string(), item);
        }
    }

    fn set(mut self, field: &str, value: Value) -> Self {
        self.item()[field] = value;
        self.sync();
        self
    }

    fn display(label: &str, kind: &str, key: Option<&str>, signal: Option<&str>) -> Value {
        let mut item = json!({"type": kind});
        if let Some(key) = key {
            item["key"] = json!(check_key(key, "key"));
        }
        if let Some(signal) = signal {
            assert!((1..=256).contains(&signal.chars().count()), "a signal key is 1 to 256 characters");
            item["signal"] = json!(signal);
        }
        item["label"] = json!(check_label(label, LABEL_MAX));
        item
    }

    // inputs
    pub fn number(self, key: &str, label: &str) -> Self {
        self.add(json!({"type": "number", "key": check_key(key, "key"), "label": check_label(label, LABEL_MAX)}))
    }

    /// A slider from 0 to 100 unless `min`/`max` say otherwise.
    pub fn slider(self, key: &str, label: &str) -> Self {
        self.add(json!({"type": "slider", "key": check_key(key, "key"), "label": check_label(label, LABEL_MAX), "min": 0, "max": 100}))
    }

    pub fn switch(self, key: &str, label: &str) -> Self {
        self.add(json!({"type": "switch", "key": check_key(key, "key"), "label": check_label(label, LABEL_MAX)}))
    }

    pub fn choice<V: Into<Value> + Clone>(self, key: &str, label: &str, options: &[(V, &str)]) -> Self {
        self.add(json!({"type": "choice", "key": check_key(key, "key"), "label": check_label(label, LABEL_MAX), "options": options_list(options)}))
    }

    pub fn text(self, key: &str, label: &str) -> Self {
        self.add(json!({"type": "text", "key": check_key(key, "key"), "label": check_label(label, LABEL_MAX)}))
    }

    // displays
    /// Shows `values[key]`.
    pub fn value(self, label: &str, key: &str) -> Self {
        self.add(Self::display(label, "value", Some(key), None))
    }

    /// Shows the latest sample of one of the extension's own signals.
    pub fn value_of_signal(self, label: &str, signal: &str) -> Self {
        self.add(Self::display(label, "value", None, Some(signal)))
    }

    /// Shows `{tone, text}`; see [`indicator`].
    pub fn indicator(self, key: &str, label: &str) -> Self {
        self.add(Self::display(label, "indicator", Some(key), None))
    }

    pub fn meter(self, label: &str, key: &str) -> Self {
        self.add(Self::display(label, "meter", Some(key), None))
    }

    pub fn meter_of_signal(self, label: &str, signal: &str) -> Self {
        self.add(Self::display(label, "meter", None, Some(signal)))
    }

    /// Shows `[{label, value}, ...]`; see [`pie`].
    pub fn pie(self, key: &str, label: &str) -> Self {
        self.add(Self::display(label, "pie", Some(key), None))
    }

    pub fn button(self, action: &str, label: &str) -> Self {
        self.add(json!({"type": "button", "action": check_key(action, "button action"), "label": check_label(label, LABEL_MAX)}))
    }

    /// A link the app opens in the system browser after a warning.
    pub fn link(self, label: &str, url: &str) -> Self {
        assert!(url.starts_with("https://") && url.len() <= 2048, "a link is an https address: {url}");
        self.add(json!({"type": "link", "label": check_label(label, LABEL_MAX), "url": url}))
    }

    /// A drop target for the app's number signals; they arrive on a sink (`Panel::on_zone`).
    pub fn zone(self, key: &str, label: &str) -> Self {
        self.add(json!({"type": "zone", "key": check_key(key, "key"), "label": check_label(label, LABEL_MAX), "kinds": ["number"], "count": 1, "required": false}))
    }

    // modifiers
    /// The initial value of the last input.
    pub fn default(mut self, value: impl Into<Value>) -> Self {
        let value = value.into();
        let item = self.item().clone();
        assert!(INPUT_TYPES.contains(&item["type"].as_str().unwrap_or("")), "default follows an input");
        if let Err(error) = check_input(&item, &value) {
            panic!("{}: {error}", item["key"]);
        }
        self.defaults.insert(item["key"].as_str().unwrap().to_string(), value);
        self
    }

    pub fn min(self, value: f64) -> Self {
        assert!(value.is_finite(), "min is a finite number");
        self.set("min", json!(value))
    }

    pub fn max(self, value: f64) -> Self {
        assert!(value.is_finite(), "max is a finite number");
        self.set("max", json!(value))
    }

    pub fn step(self, value: f64) -> Self {
        assert!(value.is_finite() && value > 0.0, "step is above 0");
        self.set("step", json!(value))
    }

    pub fn unit(self, unit: &str) -> Self {
        self.set("unit", json!(check_label(unit, 32)))
    }

    /// Up to 8 preset values of a number input.
    pub fn presets(self, values: &[f64]) -> Self {
        assert!(values.len() <= 8 && values.iter().all(|v| v.is_finite()), "at most 8 finite presets");
        self.set("presets", json!(values))
    }

    /// The longest text of a text input (1 to 256).
    pub fn max_length(self, length: u32) -> Self {
        assert!((1..=256).contains(&length), "maxLength is 1 to 256");
        self.set("maxLength", json!(length))
    }

    pub fn confirm(self, confirm: Confirm) -> Self {
        self.set("confirm", json!(confirm.as_str()))
    }

    /// Columns (1 to 4) the last item spans.
    pub fn span(self, span: u32) -> Self {
        assert!((1..=4).contains(&span), "span is 1 to 4");
        self.set("span", json!(span))
    }

    /// Signal kinds a zone takes.
    pub fn kinds(self, kinds: &[SignalKind]) -> Self {
        assert!(!kinds.is_empty(), "a zone takes at least one kind");
        let list: Vec<&str> = kinds.iter().map(|k| k.as_str()).collect();
        self.set("kinds", json!(list))
    }

    /// How many signals a zone takes (1 to 8).
    pub fn count(self, count: u32) -> Self {
        assert!((1..=8).contains(&count), "count is 1 to 8");
        self.set("count", json!(count))
    }

    /// A zone the panel needs filled.
    pub fn required(self) -> Self {
        self.set("required", json!(true))
    }

    pub(crate) fn pages(&self) -> Value {
        Value::Array(self.pages.clone())
    }

    pub(crate) fn components(&self) -> BTreeSet<String> {
        fn walk(nodes: &[Value], used: &mut BTreeSet<String>) {
            for node in nodes {
                used.insert(node["type"].as_str().unwrap_or("").to_string());
                if let Some(items) = node["items"].as_array() {
                    walk(items, used);
                }
            }
        }
        let mut used = BTreeSet::new();
        walk(&self.pages, &mut used);
        used
    }
}

// -------------------------------------------------------------------- panel
type OpenHandler = dyn Fn(&View) -> HandlerResult<Map<String, Value>> + Send + Sync;
type SetHandler = dyn Fn(&View, &str, &Value) -> HandlerResult<Option<Value>> + Send + Sync;
type ActionHandler = dyn Fn(&View, &str) -> HandlerResult + Send + Sync;
type CloseHandler = dyn Fn(&View) + Send + Sync;
type ZoneHandler = dyn Fn(&View, &str, &mut Sink) -> HandlerResult + Send + Sync;

#[derive(Default)]
pub(crate) struct PanelHandlers {
    pub open: Option<Arc<OpenHandler>>,
    pub set: Option<Arc<SetHandler>>,
    pub action: Option<Arc<ActionHandler>>,
    pub close: Option<Arc<CloseHandler>>,
    pub zone: Option<Arc<ZoneHandler>>,
}

pub(crate) struct PanelInner {
    pub key: String,
    pub title: String,
    pub layout: RwLock<PanelLayout>,
    pub rev: AtomicU32,
    pub handlers: RwLock<PanelHandlers>,
    pub runtime: Weak<Shared>,
}

/// A panel: its description, handlers and open views.  Clones share the panel.
#[derive(Clone)]
pub struct Panel(pub(crate) Arc<PanelInner>);

impl Panel {
    pub(crate) fn new(key: &str, title: &str, layout: PanelLayout, runtime: Weak<Shared>) -> Self {
        assert!(!layout.pages.is_empty(), "panel {key} has no page");
        Panel(Arc::new(PanelInner {
            key: check_key(key, "panel key"),
            title: check_label(title, LABEL_MAX),
            layout: RwLock::new(layout),
            rev: AtomicU32::new(0),
            handlers: RwLock::new(PanelHandlers::default()),
            runtime,
        }))
    }

    pub fn key(&self) -> &str {
        &self.0.key
    }

    pub fn rev(&self) -> u32 {
        self.0.rev.load(Ordering::SeqCst)
    }

    /// Set the revision without telling the app (before the first connection).
    pub fn set_rev(&self, rev: u32) {
        self.0.rev.store(rev, Ordering::SeqCst);
    }

    /// Replace the description: the rev goes up and the app opens the panel again.
    pub fn relayout(&self, build: impl FnOnce(PanelLayout) -> PanelLayout) {
        let layout = build(<PanelLayout as Default>::default());
        assert!(!layout.pages.is_empty(), "panel {} has no page", self.0.key);
        *self.0.layout.write().unwrap() = layout;
        self.0.rev.fetch_add(1, Ordering::SeqCst);
        if let Some(shared) = self.0.runtime.upgrade() {
            shared.panels_changed();
        }
    }

    pub(crate) fn summary(&self) -> Value {
        let layout = self.0.layout.read().unwrap();
        let mut entry = json!({"key": self.0.key, "title": self.0.title});
        if let Some(description) = &layout.description {
            entry["description"] = json!(description);
        }
        if let Some(icon) = &layout.icon {
            entry["icon"] = json!(icon);
        }
        entry["rev"] = json!(self.rev());
        entry
    }

    /// handler(view) starts a view's work and returns its first values.
    pub fn on_open(&self, handler: impl Fn(&View) -> HandlerResult<Map<String, Value>> + Send + Sync + 'static) {
        self.0.handlers.write().unwrap().open = Some(Arc::new(handler));
    }

    /// handler(view, key, value) returns the value now in effect (None: value) or `RequestError::refused`.
    pub fn on_set(&self, handler: impl Fn(&View, &str, &Value) -> HandlerResult<Option<Value>> + Send + Sync + 'static) {
        self.0.handlers.write().unwrap().set = Some(Arc::new(handler));
    }

    /// handler(view, action) for a button.
    pub fn on_action(&self, handler: impl Fn(&View, &str) -> HandlerResult + Send + Sync + 'static) {
        self.0.handlers.write().unwrap().action = Some(Arc::new(handler));
    }

    /// handler(view) stops a view's work; also called when the connection ends.
    pub fn on_close(&self, handler: impl Fn(&View) + Send + Sync + 'static) {
        self.0.handlers.write().unwrap().close = Some(Arc::new(handler));
    }

    /// handler(view, zone key, sink) for signals dropped on a zone; set `sink.on_batch` in it.
    pub fn on_zone(&self, handler: impl Fn(&View, &str, &mut Sink) -> HandlerResult + Send + Sync + 'static) {
        self.0.handlers.write().unwrap().zone = Some(Arc::new(handler));
    }

    /// The open views of this panel.
    pub fn views(&self) -> Vec<View> {
        self.0.runtime.upgrade().map(|shared| shared.views_of(self)).unwrap_or_default()
    }

    /// `View::update` for every open view.
    pub fn update(&self, change: &Update) {
        for view in self.views() {
            view.update(change);
        }
    }
}

// --------------------------------------------------------------------- view
/// A change of a view: values, button states and the message.
#[derive(Debug, Clone, Default)]
pub struct Update {
    values: Map<String, Value>,
    actions: Map<String, Value>,
    message: Option<Option<String>>,
}

impl Update {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn value(mut self, key: &str, value: impl Into<Value>) -> Self {
        self.values.insert(key.to_string(), value.into());
        self
    }

    pub fn enable(mut self, action: &str) -> Self {
        self.actions.insert(action.to_string(), json!({"enabled": true}));
        self
    }

    /// Disable a button; the app shows *reason*.
    pub fn disable(mut self, action: &str, reason: &str) -> Self {
        let mut state = json!({"enabled": false});
        if !reason.is_empty() {
            state["reason"] = json!(clip(reason, PANEL_TEXT_MAX));
        }
        self.actions.insert(action.to_string(), state);
        self
    }

    pub fn message(mut self, text: &str) -> Self {
        self.message = Some(Some(clip(text, PANEL_TEXT_MAX)).filter(|t| !t.is_empty()));
        self
    }

    pub fn clear_message(mut self) -> Self {
        self.message = Some(None);
        self
    }
}

pub(crate) struct ViewInner {
    pub panel: Panel,
    pub id: u32,
    pub values: Mutex<Map<String, Value>>,
    pub actions: Mutex<Map<String, Value>>,
    pub message: Mutex<Option<String>>,
    pub closed: AtomicBool,
    pub opening: AtomicBool,
    pub out: Outbox,
}

/// One open copy of a panel.  Its values, actions and message belong to it alone.
#[derive(Clone)]
pub struct View(pub(crate) Arc<ViewInner>);

impl View {
    pub(crate) fn new(panel: Panel, id: u32, out: Outbox) -> Self {
        let defaults = panel.0.layout.read().unwrap().defaults.clone();
        View(Arc::new(ViewInner {
            panel,
            id,
            values: Mutex::new(defaults),
            actions: Mutex::new(Map::new()),
            message: Mutex::new(None),
            closed: AtomicBool::new(false),
            opening: AtomicBool::new(false),
            out,
        }))
    }

    pub fn id(&self) -> u32 {
        self.0.id
    }

    pub fn panel(&self) -> &Panel {
        &self.0.panel
    }

    pub fn is_closed(&self) -> bool {
        self.0.closed.load(Ordering::SeqCst)
    }

    /// The current value of *key*.
    pub fn value(&self, key: &str) -> Option<Value> {
        self.0.values.lock().unwrap().get(key).cloned()
    }

    /// Apply a change; the app gets only what changed.  Panics on a value that is not a panel value.
    pub fn update(&self, change: &Update) {
        let mut notice = json!({"type": "panel.update", "view": self.0.id});
        let mut changed = Map::new();
        {
            let mut values = self.0.values.lock().unwrap();
            for (key, value) in &change.values {
                if let Err(error) = check_value(key, value) {
                    panic!("{error}");
                }
                if values.get(key) != Some(value) {
                    values.insert(key.clone(), value.clone());
                    changed.insert(key.clone(), value.clone());
                }
            }
        }
        if !changed.is_empty() {
            notice["values"] = Value::Object(changed);
        }
        let mut changed = Map::new();
        {
            let buttons = &self.0.panel.0.layout.read().unwrap().buttons;
            let mut actions = self.0.actions.lock().unwrap();
            for (action, state) in &change.actions {
                assert!(buttons.contains(action), "panel {} has no button {action}", self.0.panel.0.key);
                if actions.get(action) != Some(state) {
                    actions.insert(action.clone(), state.clone());
                    changed.insert(action.clone(), state.clone());
                }
            }
        }
        if !changed.is_empty() {
            notice["actions"] = Value::Object(changed);
        }
        if let Some(message) = &change.message {
            let mut current = self.0.message.lock().unwrap();
            if current.as_ref() != message.as_ref() {
                current.clone_from(message);
                notice["message"] = json!(message);
            }
        }
        // While panel.open is answered, the answer carries the values.
        let opening = self.0.opening.load(Ordering::SeqCst);
        if notice.as_object().unwrap().len() > 2 && !self.is_closed() && !opening {
            self.0.out.json(&notice);
        }
    }
}
