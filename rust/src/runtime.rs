//! The public API: a [`Runtime`] with signals, settings, files, sinks, panels and the server.
//!
//! Desk starts the extension with a token in `PLOTUNE_EXTENSION_TOKEN` (method A); a user
//! starts it and pastes the address it prints (method B).

use std::collections::{BTreeSet, HashMap};
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, RwLock};

use serde_json::{json, Map, Value};
use tokio::net::TcpListener;
use tokio::sync::watch;

use crate::contract::{CONTRACT_VERSION, FIELD_ERROR_MAX, MAX_PANELS, MAX_SIGNALS, MESSAGE_MAX, STATUS_STATES, WEBSOCKET_PATH};
use crate::crypto::is_token;
use crate::errors::{clip, HandlerResult, RequestError};
use crate::files::{FileRecording, FormFile, RemoteFile};
use crate::forms::{downgrade_schema, FormLayout};
use crate::panels::{notify_message, Confirm, Panel, PanelLayout, View};
use crate::session::{self, AppLink, SessionState};
use crate::signals::{now, Pending, Signal, SignalDefinition, SignalOptions};
use crate::sinks::{Event, Sink, SinkMode};
use crate::tokenstore::{default_data_dir, load_or_create_token, private_dir, private_write};

/// Settings values given to the apply and button handlers.
///
/// Passwords are text or null; a file field's value is `{name}` or null, and the file
/// itself is in [`Settings::file`].
#[derive(Clone, Default)]
pub struct Settings {
    pub values: Map<String, Value>,
    pub files: HashMap<String, FormFile>,
}

impl Settings {
    pub fn get(&self, key: &str) -> Option<&Value> {
        self.values.get(key)
    }
    pub fn str(&self, key: &str) -> &str {
        self.values.get(key).and_then(Value::as_str).unwrap_or("")
    }
    pub fn f64(&self, key: &str) -> f64 {
        self.values.get(key).and_then(Value::as_f64).unwrap_or(0.0)
    }
    pub fn bool(&self, key: &str) -> bool {
        self.values.get(key).and_then(Value::as_bool).unwrap_or(false)
    }
    pub fn file(&self, key: &str) -> Option<&FormFile> {
        self.files.get(key)
    }
}

type SettingsHandler = dyn Fn() -> FormLayout + Send + Sync;
type ApplyHandler = dyn Fn(&Settings) -> HandlerResult + Send + Sync;
type ButtonHandler = dyn Fn(&Settings, &str) -> HandlerResult<Option<Map<String, Value>>> + Send + Sync;
type FileHandler = dyn Fn(RemoteFile) -> HandlerResult<FileRecording> + Send + Sync;
type SinkHandler = dyn Fn(&mut Sink) -> HandlerResult + Send + Sync;
type EventHandler = dyn Fn(&Event) -> HandlerResult + Send + Sync;
type ConnectHandler = dyn Fn() + Send + Sync;
type NotifyHandler = dyn Fn(&str, &str) -> HandlerResult + Send + Sync;

#[derive(Default, Clone)]
pub(crate) struct Handlers {
    pub settings: Option<Arc<SettingsHandler>>,
    pub apply: Option<Arc<ApplyHandler>>,
    pub button: Option<Arc<ButtonHandler>>,
    pub file: Option<Arc<FileHandler>>,
    pub sink: Option<Arc<SinkHandler>>,
    pub event: Option<Arc<EventHandler>>,
    pub connect: Option<Arc<ConnectHandler>>,
    pub notify: Option<Arc<NotifyHandler>>,
}

#[derive(Default)]
struct SettingsState {
    values: Map<String, Value>,
    passwords: HashMap<String, Option<String>>,
    defaults: Map<String, Value>,
    buttons: BTreeSet<String>,
}

#[derive(Default)]
struct Config {
    id: Option<String>,
    name: Option<String>,
    version: Option<String>,
    host: Option<String>,
    port: Option<u16>,
    data_dir: Option<PathBuf>,
    persist: bool,
    manifest: Option<Value>,
}

pub(crate) struct Shared {
    config: RwLock<Config>,
    pub epoch: f64,
    signals: Mutex<Vec<Signal>>,
    pub signal_version: AtomicU64,
    pub pending: Arc<Pending>,
    status: Mutex<(String, Option<String>)>,
    pub handlers: RwLock<Handlers>,
    panels: RwLock<Vec<Panel>>,
    settings: Mutex<SettingsState>,
    pub session: Mutex<Option<Arc<SessionState>>>,
    stop: watch::Sender<bool>,
}

impl Shared {
    pub fn log(&self, message: &str) {
        eprintln!("plotune: {message}");
    }

    pub fn panels(&self) -> Vec<Panel> {
        self.panels.read().unwrap().clone()
    }

    pub fn signals(&self) -> Vec<Signal> {
        self.signals.lock().unwrap().clone()
    }

    pub fn status(&self) -> (String, Option<String>) {
        self.status.lock().unwrap().clone()
    }

    fn current(&self) -> Option<Arc<SessionState>> {
        self.session.lock().unwrap().clone()
    }

    pub fn panels_changed(&self) {
        if let Some(session) = self.current() {
            session.panels_changed();
        }
    }

    pub fn views_of(&self, panel: &Panel) -> Vec<View> {
        self.current().map(|session| session.views_of(panel)).unwrap_or_default()
    }

    pub fn extension_info(&self) -> Value {
        let config = self.config.read().unwrap();
        let manifest = config.manifest.clone().unwrap_or(Value::Null);
        let id = config.id.clone().or_else(|| manifest["id"].as_str().map(String::from)).unwrap_or_default();
        let name = config.name.clone().or_else(|| manifest["name"].as_str().map(String::from)).unwrap_or_else(|| id.clone());
        let version = config.version.clone().or_else(|| manifest["version"].as_str().map(String::from)).unwrap_or_else(|| "1.0.0".into());
        json!({"id": id, "name": name, "version": version})
    }

    pub fn features(&self) -> Vec<String> {
        let handlers = self.handlers.read().unwrap();
        let mut features = vec!["signals"];
        if handlers.settings.is_some() {
            features.push("settings");
        }
        if handlers.file.is_some() {
            features.push("files");
        }
        if handlers.sink.is_some() || handlers.event.is_some() {
            features.push("sinks");
        }
        if handlers.event.is_some() {
            features.push("events");
        }
        if !self.panels.read().unwrap().is_empty() {
            features.push("panels");
        }
        features.into_iter().map(String::from).collect()
    }

    // ---------------------------------------------------------------- settings
    fn form(&self) -> HandlerResult<FormLayout> {
        let handler = self.handlers.read().unwrap().settings.clone();
        let handler = handler.ok_or_else(|| RequestError::new("not_supported", "This extension has no settings"))?;
        let form = handler();
        let mut state = self.settings.lock().unwrap();
        state.defaults = form.defaults().clone();
        state.buttons = form.fields().iter().filter(|(_, d)| d["type"] == "button").map(|(k, _)| k.clone()).collect();
        Ok(form)
    }

    /// The schema and values of `settings.get` (and every settings answer).
    pub fn settings_payload(&self, app_panels: bool) -> HandlerResult<Value> {
        let form = self.form()?;
        let fields = form.fields();
        let mut state = self.settings.lock().unwrap();
        let mut values = Map::new();
        for (key, definition) in fields {
            let kind = definition["type"].as_str().unwrap_or("");
            match kind {
                "button" => continue,
                "password" => values.insert(key.clone(), json!(state.passwords.get(key).is_some_and(|p| p.is_some()))),
                _ => {
                    let value = state.values.get(key).map(|v| normalize(v, definition, state.defaults.get(key)));
                    values.insert(
                        key.clone(),
                        value.unwrap_or_else(|| state.defaults.get(key).cloned().unwrap_or_else(|| default_for(definition))),
                    )
                }
            };
        }
        state.values = values.iter().filter(|(k, _)| fields[*k]["type"] != "password").map(|(k, v)| (k.clone(), v.clone())).collect();
        let mut schema = form.to_schema();
        if !app_panels {
            schema = downgrade_schema(&schema);
            choices_as(&mut values, fields, "value", "label");
        }
        Ok(json!({"schema": schema, "values": values}))
    }

    /// `settings.apply` (*button* None) and `settings.action`.
    pub fn apply_settings(
        &self,
        mut incoming: Map<String, Value>,
        button: Option<&str>,
        app_panels: bool,
        link: &Arc<AppLink>,
    ) -> HandlerResult<Value> {
        let form = self.form()?;
        let fields = form.fields();
        if !app_panels {
            choices_as(&mut incoming, fields, "label", "value");
        }
        let handlers = self.handlers.read().unwrap().clone();
        let (proposed, passwords, files, errors) = self.translate(&incoming, fields, link);
        let result = match button {
            Some(button) => {
                let handler = handlers.button.filter(|_| self.settings.lock().unwrap().buttons.contains(button));
                let handler = handler.ok_or_else(|| RequestError::new("not_found", "No such button"))?;
                // A button sees the values; only the values it returns become current.
                let settings =
                    Settings { values: proposed, files: files.iter().filter_map(|(k, f)| f.clone().map(|f| (k.clone(), f))).collect() };
                handler(&settings, button).map(|returned| {
                    if let Some(returned) = returned {
                        let defaults = self.settings.lock().unwrap().defaults.clone();
                        let current = self.settings.lock().unwrap().values.clone();
                        let normalized = fields
                            .iter()
                            .filter(|(_, d)| d["type"] != "button")
                            .map(|(k, d)| {
                                (
                                    k.clone(),
                                    returned
                                        .get(k)
                                        .map(|v| normalize(v, d, defaults.get(k)))
                                        .or_else(|| current.get(k).cloned())
                                        .unwrap_or(Value::Null),
                                )
                            })
                            .collect();
                        self.commit(fields, &normalized, passwords, &files);
                    }
                })
            }
            None if !errors.is_empty() => Err(RequestError::invalid_settings(errors)),
            None => {
                let settings = Settings {
                    values: proposed.clone(),
                    files: files.iter().filter_map(|(k, f)| f.clone().map(|f| (k.clone(), f))).collect(),
                };
                let applied = match &handlers.apply {
                    Some(handler) => handler(&settings),
                    None => Ok(()),
                };
                applied.map(|_| self.commit(fields, &proposed, passwords, &files))
            }
        };
        for file in files.values().flatten() {
            if let Some(remote) = &file.remote {
                remote.closed.store(true, Ordering::SeqCst);
            }
        }
        result?;
        if self.config.read().unwrap().persist {
            if let Err(error) = self.save_settings() {
                self.log(&format!("the settings could not be saved: {error}"));
            }
        }
        self.settings_payload(app_panels)
    }

    #[allow(clippy::type_complexity)]
    fn translate(
        &self,
        incoming: &Map<String, Value>,
        fields: &Map<String, Value>,
        link: &Arc<AppLink>,
    ) -> (Map<String, Value>, HashMap<String, Option<String>>, HashMap<String, Option<FormFile>>, Vec<(String, String)>) {
        let state = self.settings.lock().unwrap();
        let mut proposed = Map::new();
        let mut passwords = state.passwords.clone();
        let mut files = HashMap::new();
        let mut errors: Vec<(String, String)> = Vec::new();
        for (key, definition) in fields {
            let kind = definition["type"].as_str().unwrap_or("");
            let required = definition["required"].as_bool().unwrap_or(false);
            let raw = incoming.get(key);
            let mut error = |text: String| errors.push((key.clone(), clip(&text, FIELD_ERROR_MAX)));
            match kind {
                "button" => continue,
                "password" => {
                    match raw {
                        None | Some(Value::Bool(true)) => {
                            if required && passwords.get(key).cloned().flatten().is_none_or(|p| p.is_empty()) {
                                error("Required".into());
                            }
                        }
                        Some(Value::Bool(false)) => {
                            passwords.insert(key.clone(), None);
                            if required {
                                error("Required".into());
                            }
                        }
                        Some(Value::String(text)) if text.is_empty() && required => error("Required".into()),
                        Some(Value::String(text)) => {
                            passwords.insert(key.clone(), Some(text.clone()));
                        }
                        _ => error("A password".into()),
                    }
                    continue;
                }
                "file" => {
                    let file = match raw {
                        None => state.values.get(key).and_then(|v| v["name"].as_str()).map(|name| FormFile {
                            name: name.into(),
                            size: None,
                            remote: None,
                        }),
                        Some(Value::Null) => None,
                        Some(value) if value.get("file").is_some() => {
                            let handle = value["file"].as_u64().filter(|h| (1..=0xffff_ffff).contains(h));
                            match (handle, value["name"].as_str(), value["size"].as_u64()) {
                                (Some(handle), Some(name), Some(size)) => Some(FormFile {
                                    name: name.into(),
                                    size: Some(size),
                                    remote: Some(RemoteFile {
                                        handle: handle as u32,
                                        name: name.into(),
                                        size,
                                        closed: Default::default(),
                                        link: link.clone(),
                                    }),
                                }),
                                _ => {
                                    error("A file".into());
                                    continue;
                                }
                            }
                        }
                        Some(value) if value["name"].is_string() => {
                            Some(FormFile { name: value["name"].as_str().unwrap().into(), size: None, remote: None })
                        }
                        Some(_) => {
                            error("A file".into());
                            continue;
                        }
                    };
                    if required && file.is_none() {
                        error("Required".into());
                    }
                    files.insert(key.clone(), file);
                    continue;
                }
                _ => {}
            }
            let value =
                raw.cloned().or_else(|| state.values.get(key).cloned()).or_else(|| state.defaults.get(key).cloned()).unwrap_or(Value::Null);
            match kind {
                "text" if !value.is_string() => error("Text".into()),
                "text" if required && value.as_str() == Some("") => error("Required".into()),
                "number" | "slider" => match value.as_f64() {
                    None => error("A number".into()),
                    Some(n) if definition["min"].as_f64().is_some_and(|m| n < m) => error(format!("At least {}", definition["min"])),
                    Some(n) if definition["max"].as_f64().is_some_and(|m| n > m) => error(format!("At most {}", definition["max"])),
                    _ => {}
                },
                "checkbox" | "switch" if !value.is_boolean() => error("On or off".into()),
                "choice" if !definition["options"].as_array().unwrap().iter().any(|o| o["value"] == value) => error("Choose one".into()),
                "combobox" if !definition["options"].as_array().unwrap().contains(&value) => error("Choose one".into()),
                _ => {}
            }
            proposed.insert(key.clone(), value);
        }
        for (key, definition) in fields {
            match definition["type"].as_str() {
                Some("password") => {
                    proposed.insert(key.clone(), passwords.get(key).cloned().flatten().map(Value::String).unwrap_or(Value::Null));
                }
                Some("file") => {
                    let file = files.get(key).cloned().flatten();
                    proposed.insert(key.clone(), file.map(|f| json!({"name": f.name})).unwrap_or(Value::Null));
                }
                _ => {}
            }
        }
        (proposed, passwords, files, errors)
    }

    fn commit(
        &self,
        fields: &Map<String, Value>,
        proposed: &Map<String, Value>,
        passwords: HashMap<String, Option<String>>,
        files: &HashMap<String, Option<FormFile>>,
    ) {
        let mut state = self.settings.lock().unwrap();
        let mut kept = Map::new();
        for (key, definition) in fields {
            match definition["type"].as_str() {
                Some("button" | "password") => {}
                Some("file") => {
                    kept.insert(key.clone(), files.get(key).cloned().flatten().map(|f| json!({"name": f.name})).unwrap_or(Value::Null));
                }
                _ => {
                    if let Some(value) = proposed.get(key) {
                        kept.insert(key.clone(), value.clone());
                    }
                }
            }
        }
        state.values = kept;
        state.passwords = passwords;
    }

    fn data_dir(&self) -> PathBuf {
        let config = self.config.read().unwrap();
        config.data_dir.clone().unwrap_or_else(|| default_data_dir(self.extension_info()["id"].as_str().unwrap_or("plotune")))
    }

    fn save_settings(&self) -> std::io::Result<PathBuf> {
        let directory = self.data_dir();
        private_dir(&directory)?;
        let path = directory.join("settings.json");
        let values = Value::Object(self.settings.lock().unwrap().values.clone());
        private_write(&path, values.to_string().as_bytes())?;
        Ok(path)
    }

    fn load_settings(&self) {
        let path = self.data_dir().join("settings.json");
        if let Some(Value::Object(values)) = std::fs::read_to_string(path).ok().and_then(|text| serde_json::from_str(&text).ok()) {
            self.settings.lock().unwrap().values.extend(values);
        }
    }

    // ------------------------------------------------------------------ sinks
    /// Run the sink (or zone) handler for a new sink.
    pub fn open_sink(&self, sink: &mut Sink) -> HandlerResult {
        if let (Some(view), Some(zone)) = (sink.view.clone(), sink.zone.clone()) {
            let handler = view.panel().0.handlers.read().unwrap().zone.clone();
            return match handler {
                Some(handler) => handler(&view, &zone, sink),
                None => Err(RequestError::new("not_supported", "This panel takes no signals")),
            };
        }
        let handlers = self.handlers.read().unwrap().clone();
        match (&handlers.sink, sink.mode) {
            (Some(handler), _) => handler(sink),
            (None, SinkMode::Events) if handlers.event.is_some() => Ok(()),
            (None, SinkMode::Events) => Err(RequestError::new("not_supported", "This extension has no events")),
            (None, SinkMode::Live) => Err(RequestError::new("not_supported", "This extension has no sinks")),
        }
    }
}

fn option_values(definition: &Value) -> Vec<Value> {
    definition["options"].as_array().map(|o| o.iter().map(|x| x["value"].clone()).collect()).unwrap_or_default()
}

fn default_for(definition: &Value) -> Value {
    match definition["type"].as_str().unwrap_or("") {
        "number" | "slider" => definition.get("min").cloned().unwrap_or(json!(0)),
        "checkbox" | "switch" | "password" => json!(false),
        "choice" => option_values(definition).first().cloned().unwrap_or(Value::Null),
        "combobox" => definition["options"][0].clone(),
        "file" | "button" => Value::Null,
        _ => json!(""),
    }
}

fn normalize(value: &Value, definition: &Value, fallback: Option<&Value>) -> Value {
    match definition["type"].as_str().unwrap_or("") {
        "number" | "slider" => match value {
            Value::Number(_) => value.clone(),
            Value::String(text) => text.parse::<f64>().map(|n| json!(n)).unwrap_or_else(|_| fallback.cloned().unwrap_or(json!(0))),
            _ => fallback.cloned().unwrap_or(json!(0)),
        },
        "text" => match value {
            Value::String(_) => value.clone(),
            Value::Null => json!(""),
            other => json!(other.to_string()),
        },
        "checkbox" | "switch" => json!(value.as_bool().unwrap_or(false)),
        "choice" => {
            let values = option_values(definition);
            if values.contains(value) {
                value.clone()
            } else {
                values.first().cloned().unwrap_or(Value::Null)
            }
        }
        "combobox" => {
            let options = definition["options"].as_array().cloned().unwrap_or_default();
            if options.contains(value) {
                value.clone()
            } else {
                options.first().cloned().unwrap_or(json!(""))
            }
        }
        "file" => value.get("name").filter(|n| n.is_string()).map(|n| json!({"name": n})).unwrap_or(Value::Null),
        _ => value.clone(),
    }
}

/// For an app without panels a choice travels as its label.
fn choices_as(values: &mut Map<String, Value>, fields: &Map<String, Value>, from: &str, to: &str) {
    for (key, definition) in fields {
        if definition["type"] != "choice" {
            continue;
        }
        if let Some(current) = values.get(key).cloned() {
            if let Some(option) = definition["options"].as_array().unwrap().iter().find(|o| o[from] == current) {
                values.insert(key.clone(), option[to].clone());
            }
        }
    }
}

// -------------------------------------------------------------------- runtime
/// The extension's runtime.  Clones share it; every method is safe from any thread.
#[derive(Clone)]
pub struct Runtime {
    pub(crate) shared: Arc<Shared>,
}

/// Stops a running [`Runtime`] from anywhere.
#[derive(Clone)]
pub struct Stopper(watch::Sender<bool>);

impl Stopper {
    pub fn stop(&self) {
        let _ = self.0.send(true);
    }
}

impl Default for Runtime {
    fn default() -> Self {
        Self::from_manifest()
    }
}

impl Runtime {
    /// A runtime with an explicit id (3 to 64 of a-z, 0-9 and -); name and version come from plugin.json.
    pub fn new(id: &str) -> Self {
        let runtime = Self::from_manifest();
        runtime.shared.config.write().unwrap().id = Some(id.to_string());
        runtime
    }

    /// A runtime whose id, name and version come from plugin.json in the working folder.
    pub fn from_manifest() -> Self {
        let (stop, _) = watch::channel(false);
        Runtime {
            shared: Arc::new(Shared {
                config: RwLock::new(Config::default()),
                epoch: now(),
                signals: Mutex::new(Vec::new()),
                signal_version: AtomicU64::new(0),
                pending: Arc::new(Pending::new()),
                status: Mutex::new(("idle".into(), None)),
                handlers: RwLock::new(Handlers::default()),
                panels: RwLock::new(Vec::new()),
                settings: Mutex::new(SettingsState::default()),
                session: Mutex::new(None),
                stop,
            }),
        }
    }

    pub fn name(self, name: &str) -> Self {
        self.shared.config.write().unwrap().name = Some(name.into());
        self
    }

    pub fn version(self, version: &str) -> Self {
        self.shared.config.write().unwrap().version = Some(version.into());
        self
    }

    /// The address to listen on (default 127.0.0.1); `--host` wins.
    pub fn host(self, host: &str) -> Self {
        self.shared.config.write().unwrap().host = Some(host.into());
        self
    }

    /// The port of method B; `--port` and plugin.json's port win in that order.
    pub fn port(self, port: u16) -> Self {
        self.shared.config.write().unwrap().port = Some(port);
        self
    }

    pub fn data_dir(self, directory: impl AsRef<Path>) -> Self {
        self.shared.config.write().unwrap().data_dir = Some(directory.as_ref().to_path_buf());
        self
    }

    /// Keep settings values (not passwords) in the data folder between starts.
    pub fn persist_settings(self) -> Self {
        self.shared.config.write().unwrap().persist = true;
        self
    }

    // ---------------------------------------------------------------- signals
    /// Declare a live signal.  Panics on a broken definition or a key in use.
    pub fn signal(&self, key: &str, options: SignalOptions) -> Signal {
        let definition = SignalDefinition::new(key, options).unwrap_or_else(|e| panic!("signal {key}: {e}"));
        let mut signals = self.shared.signals.lock().unwrap();
        assert!(!signals.iter().any(|s| s.key() == key), "a signal with key {key} already exists");
        assert!(signals.len() < MAX_SIGNALS, "at most {MAX_SIGNALS} signals");
        let signal = Signal::new(definition, self.shared.pending.clone());
        signals.push(signal.clone());
        self.shared.signal_version.fetch_add(1, Ordering::SeqCst);
        signal
    }

    /// Remove a signal; the app sees it go.
    pub fn remove_signal(&self, key: &str) {
        let mut signals = self.shared.signals.lock().unwrap();
        if let Some(index) = signals.iter().position(|s| s.key() == key) {
            let signal = signals.remove(index);
            signal.0.alive.store(false, Ordering::SeqCst);
            signal.take();
            self.shared.signal_version.fetch_add(1, Ordering::SeqCst);
        }
    }

    /// Change a signal: the app sees a remove and an add with the same key.
    pub fn update_signal(&self, key: &str, options: SignalOptions) -> Signal {
        self.remove_signal(key);
        self.signal(key, options)
    }

    pub fn signals(&self) -> Vec<Signal> {
        self.shared.signals()
    }

    pub fn signal_get(&self, key: &str) -> Option<Signal> {
        self.shared.signals.lock().unwrap().iter().find(|s| s.key() == key).cloned()
    }

    // ----------------------------------------------------------------- status
    /// The extension's own state: idle, connecting, running or error.
    pub fn set_status(&self, state: &str, message: Option<&str>) {
        assert!(STATUS_STATES.contains(&state), "state is one of {STATUS_STATES:?}");
        *self.shared.status.lock().unwrap() = (state.into(), message.filter(|m| !m.is_empty()).map(|m| clip(m, MESSAGE_MAX)));
        if let Some(session) = self.shared.current() {
            session.send_status();
        }
    }

    // --------------------------------------------------------------- handlers
    /// The settings form.
    pub fn on_settings(&self, handler: impl Fn() -> FormLayout + Send + Sync + 'static) {
        self.shared.handlers.write().unwrap().settings = Some(Arc::new(handler));
    }

    /// Submitted values; return `RequestError::invalid_settings` to report field errors (nothing is applied).
    pub fn on_settings_apply(&self, handler: impl Fn(&Settings) -> HandlerResult + Send + Sync + 'static) {
        self.shared.handlers.write().unwrap().apply = Some(Arc::new(handler));
    }

    /// A settings button: handler(values, button) may return new values.
    pub fn on_settings_action(
        &self,
        handler: impl Fn(&Settings, &str) -> HandlerResult<Option<Map<String, Value>>> + Send + Sync + 'static,
    ) {
        self.shared.handlers.write().unwrap().button = Some(Arc::new(handler));
    }

    /// Opens a file the app sent.
    pub fn on_file(&self, handler: impl Fn(RemoteFile) -> HandlerResult<FileRecording> + Send + Sync + 'static) {
        self.shared.handlers.write().unwrap().file = Some(Arc::new(handler));
    }

    /// Opens a sink: set `sink.on_batch`, `on_event` and `on_close` in it.
    pub fn on_sink(&self, handler: impl Fn(&mut Sink) -> HandlerResult + Send + Sync + 'static) {
        self.shared.handlers.write().unwrap().sink = Some(Arc::new(handler));
    }

    /// Conditional events of events sinks; a sink's own `on_event` wins.
    pub fn on_event(&self, handler: impl Fn(&Event) -> HandlerResult + Send + Sync + 'static) {
        self.shared.handlers.write().unwrap().event = Some(Arc::new(handler));
    }

    /// Called after a successful handshake.
    pub fn on_connect(&self, handler: impl Fn() + Send + Sync + 'static) {
        self.shared.handlers.write().unwrap().connect = Some(Arc::new(handler));
    }

    /// A warning's action: handler(key, action).
    pub fn on_notify_action(&self, handler: impl Fn(&str, &str) -> HandlerResult + Send + Sync + 'static) {
        self.shared.handlers.write().unwrap().notify = Some(Arc::new(handler));
    }

    // ----------------------------------------------------------------- panels
    /// Declare a panel with a layout builder.
    pub fn panel(&self, key: &str, title: &str, build: impl FnOnce(PanelLayout) -> PanelLayout) -> Panel {
        let panel = Panel::new(key, title, build(<PanelLayout as Default>::default()), Arc::downgrade(&self.shared));
        {
            let mut panels = self.shared.panels.write().unwrap();
            assert!(!panels.iter().any(|p| p.key() == key), "panel {key} is already declared");
            assert!(panels.len() < MAX_PANELS, "at most {MAX_PANELS} panels");
            panels.push(panel.clone());
        }
        self.shared.panels_changed();
        panel
    }

    pub fn remove_panel(&self, key: &str) {
        self.shared.panels.write().unwrap().retain(|p| p.key() != key);
        self.shared.panels_changed();
    }

    pub fn panels(&self) -> Vec<Panel> {
        self.shared.panels()
    }

    /// Show a warning (section 14.7); one with the same key replaces it.  Only for an app with panels.
    pub fn notify(&self, key: &str, title: &str, text: &str, critical: bool, actions: &[(&str, &str, Option<Confirm>)]) {
        let message = notify_message(key, title, text, critical, actions);
        if let Some(session) = self.shared.current() {
            session.send_notify(message);
        }
    }

    pub fn clear_notify(&self, key: &str) {
        if let Some(session) = self.shared.current() {
            session.send_notify(json!({"type": "notify", "key": key, "clear": true}));
        }
    }

    // --------------------------------------------------------------- settings
    /// The current settings values (passwords left out).
    pub fn settings(&self) -> Map<String, Value> {
        self.shared.settings.lock().unwrap().values.clone()
    }

    /// A path in the extension's own data folder (created, readable only by the user).
    pub fn data_path(&self, name: &str) -> std::io::Result<PathBuf> {
        let directory = self.shared.data_dir();
        private_dir(&directory)?;
        Ok(directory.join(name))
    }

    // ------------------------------------------------------------------ start
    /// A handle that stops [`Runtime::run`] from any thread.
    pub fn stopper(&self) -> Stopper {
        Stopper(self.shared.stop.clone())
    }

    /// Run until stopped, Ctrl-C, or (under Desk) the end of stdin.  Blocks the calling thread.
    pub fn run(&self) -> std::io::Result<()> {
        tokio::runtime::Builder::new_multi_thread().enable_all().build()?.block_on(self.serve(std::env::args().skip(1).collect()))
    }

    /// The async form of [`Runtime::run`], for an extension that has its own tokio runtime.
    pub async fn serve(&self, args: Vec<String>) -> std::io::Result<()> {
        let options = parse_args(&args);
        let invalid = |text: String| std::io::Error::new(std::io::ErrorKind::InvalidInput, text);
        {
            let mut config = self.shared.config.write().unwrap();
            if let Some(directory) = &options.data_dir {
                config.data_dir = Some(directory.into());
            }
            config.manifest = read_manifest(Path::new("plugin.json")).map_err(invalid)?;
        }
        let info = self.shared.extension_info();
        let id = info["id"].as_str().unwrap_or("");
        let id_ok = (3..=64).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-');
        if !id_ok {
            return Err(invalid(format!("the extension id is 3 to 64 characters of a-z, 0-9 and -; got {id:?}")));
        }
        let (token, method_a) = match std::env::var("PLOTUNE_EXTENSION_TOKEN") {
            Ok(token) if is_token(&token) => (token, true),
            Ok(_) => return Err(invalid("PLOTUNE_EXTENSION_TOKEN is not a valid extension token".into())),
            Err(_) => (load_or_create_token(&self.shared.data_dir(), options.new_token)?, false),
        };
        if self.shared.config.read().unwrap().persist {
            self.shared.load_settings();
        }
        let (host, port) = {
            let config = self.shared.config.read().unwrap();
            let host = options.host.clone().or(config.host.clone()).unwrap_or_else(|| "127.0.0.1".into());
            let manifest_port = config.manifest.as_ref().and_then(|m| m["port"].as_u64()).map(|p| p as u16);
            let port = if method_a { 0 } else { options.port.or(config.port).or(manifest_port).unwrap_or(0) };
            (host, port)
        };
        let listener = TcpListener::bind((host.as_str(), port)).await?;
        let actual: SocketAddr = listener.local_addr()?;
        let mut stop = self.shared.stop.subscribe();
        if method_a {
            println!("{}", json!({"plotune": "extension", "contract": CONTRACT_VERSION, "port": actual.port()}));
            let stopper = self.stopper();
            std::thread::spawn(move || {
                let mut sink = [0u8; 4096];
                while matches!(std::io::Read::read(&mut std::io::stdin(), &mut sink), Ok(n) if n > 0) {}
                stopper.stop();
            });
        } else {
            eprintln!("ws://{host}:{}{WEBSOCKET_PATH}#token={token}", actual.port());
        }
        self.shared.log(&format!("extension {} {}", id, info["version"].as_str().unwrap_or("")));
        let origins: Arc<Vec<String>> = Arc::new(options.allow_origins.clone());
        loop {
            tokio::select! {
                accepted = listener.accept() => {
                    if let Ok((stream, _)) = accepted {
                        let _ = stream.set_nodelay(true);
                        tokio::spawn(session::serve(self.shared.clone(), stream, token.clone(), origins.clone()));
                    }
                }
                _ = stop.changed() => break,
                _ = tokio::signal::ctrl_c() => break,
            }
        }
        if let Some(session) = self.shared.current() {
            session.close_gracefully();
            tokio::time::sleep(std::time::Duration::from_millis(100)).await;
        }
        Ok(())
    }
}

struct Options {
    host: Option<String>,
    port: Option<u16>,
    new_token: bool,
    allow_origins: Vec<String>,
    data_dir: Option<String>,
}

/// The options the SDK owns; other arguments are left for the extension.
fn parse_args(args: &[String]) -> Options {
    let mut options = Options { host: None, port: None, new_token: false, allow_origins: Vec::new(), data_dir: None };
    let mut iter = args.iter();
    while let Some(arg) = iter.next() {
        let (flag, inline) = match arg.split_once('=') {
            Some((flag, value)) if flag.starts_with("--") => (flag, Some(value.to_string())),
            _ => (arg.as_str(), None),
        };
        let mut value = || inline.clone().or_else(|| iter.next().cloned());
        match flag {
            "--host" => options.host = value(),
            "--port" => options.port = value().and_then(|v| v.parse().ok()),
            "--new-token" => options.new_token = true,
            "--allow-origin" => options.allow_origins.extend(value()),
            "--data-dir" => options.data_dir = value(),
            _ => {}
        }
    }
    options
}

fn read_manifest(path: &Path) -> Result<Option<Value>, String> {
    let text = match std::fs::read_to_string(path) {
        Ok(text) => text,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(format!("plugin.json cannot be read: {error}")),
    };
    let data: Value = serde_json::from_str(&text).map_err(|e| format!("plugin.json cannot be read: {e}"))?;
    if !data.is_object() {
        return Err("plugin.json is an object".into());
    }
    if data["contract"] != json!(CONTRACT_VERSION) {
        return Err("this extension's plugin.json is not contract 2; version 1 extensions are not supported".into());
    }
    Ok(Some(data))
}
