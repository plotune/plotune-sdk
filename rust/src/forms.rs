//! Settings forms: a builder with the field set of contract version 2.
//!
//! ```
//! use plotune_sdk::FormLayout;
//! let form = FormLayout::new()
//!     .tab("Source")
//!     .text("host", "Host").default("127.0.0.1")
//!     .number("port", "Port").min(1.0).max(65535.0).default(9000);
//! ```
//!
//! A modifier (`default`, `min`, `required`, ...) changes the field added last.
//! The builder panics on a broken declaration: it is a programming error.

use serde_json::{json, Map, Value};

use crate::contract::LABEL_MAX;

fn check_label(label: &str, maximum: usize) -> String {
    assert!(!label.is_empty() && label.chars().count() <= maximum, "a label is 1 to {maximum} characters: {label:?}");
    label.to_string()
}

/// Choice options as `[{value, label}]`: 1 to 64, values and labels unique.
pub(crate) fn options_list<V: Into<Value> + Clone>(options: &[(V, &str)]) -> Value {
    assert!(!options.is_empty() && options.len() <= 64, "a choice has 1 to 64 options");
    let list: Vec<Value> = options
        .iter()
        .map(|(value, label)| {
            let value: Value = value.clone().into();
            assert!(value.is_string() || value.is_number(), "an option value is a string or a number");
            json!({"value": value, "label": check_label(label, LABEL_MAX)})
        })
        .collect();
    for (i, a) in list.iter().enumerate() {
        for b in &list[i + 1..] {
            assert!(a["value"] != b["value"] && a["label"] != b["label"], "choice values and labels are unique");
        }
    }
    Value::Array(list)
}

/// A settings form: tabs and groups of fields, and their defaults.
#[derive(Debug, Clone, Default)]
pub struct FormLayout {
    sections: Vec<Value>,
    fields: Map<String, Value>,
    defaults: Map<String, Value>,
    last: Option<String>,
}

impl FormLayout {
    pub fn new() -> Self {
        <Self as Default>::default()
    }

    /// Start a tab; the fields added next belong to it.
    pub fn tab(self, label: &str) -> Self {
        self.section("tab", label)
    }

    /// Start a group; the fields added next belong to it.
    pub fn group(self, label: &str) -> Self {
        self.section("group", label)
    }

    fn section(mut self, kind: &str, label: &str) -> Self {
        self.sections.push(json!({"type": kind, "label": check_label(label, LABEL_MAX), "fields": []}));
        self.last = None;
        self
    }

    fn add(mut self, key: &str, mut definition: Value, initial: Value) -> Self {
        assert!(!key.is_empty(), "a field key is a non-empty string");
        assert!(!self.fields.contains_key(key), "field {key} is already defined");
        assert!(!["id", "type", "re"].contains(&key), "field key {key} is reserved");
        let section = self.sections.last_mut().expect("add a tab or a group before its fields");
        section["fields"].as_array_mut().unwrap().push(json!(key));
        definition["label"] = json!(check_label(definition["label"].as_str().unwrap_or(""), LABEL_MAX));
        self.fields.insert(key.to_string(), definition);
        self.defaults.insert(key.to_string(), initial);
        self.last = Some(key.to_string());
        self
    }

    fn last_mut(&mut self) -> (&str, &mut Value) {
        let key = self.last.as_deref().expect("a modifier follows a field");
        (key, self.fields.get_mut(key).unwrap())
    }

    pub fn text(self, key: &str, label: &str) -> Self {
        self.add(key, json!({"type": "text", "label": label, "required": false}), json!(""))
    }

    /// A password; the extension never sends its value back.
    pub fn password(self, key: &str, label: &str) -> Self {
        self.add(key, json!({"type": "password", "label": label, "required": false}), json!(false))
    }

    pub fn number(self, key: &str, label: &str) -> Self {
        self.add(key, json!({"type": "number", "label": label, "required": false}), json!(0))
    }

    /// A slider from 0 to 100 unless `min`/`max` say otherwise.  Apps without panels draw a number field.
    pub fn slider(self, key: &str, label: &str) -> Self {
        self.add(key, json!({"type": "slider", "label": label, "min": 0, "max": 100, "required": false}), json!(0))
    }

    pub fn checkbox(self, key: &str, label: &str) -> Self {
        self.add(key, json!({"type": "checkbox", "label": label}), json!(false))
    }

    /// An on/off switch.  Apps without panels draw a checkbox.
    pub fn switch(self, key: &str, label: &str) -> Self {
        self.add(key, json!({"type": "switch", "label": label}), json!(false))
    }

    pub fn combobox(self, key: &str, label: &str, options: &[&str]) -> Self {
        assert!(!options.is_empty(), "field {key}: a combobox needs options");
        self.add(key, json!({"type": "combobox", "label": label, "options": options, "required": false}), json!(options[0]))
    }

    /// One of *options* (value, label).  Apps without panels draw a combobox of the labels.
    pub fn choice<V: Into<Value> + Clone>(self, key: &str, label: &str, options: &[(V, &str)]) -> Self {
        let list = options_list(options);
        let first = list[0]["value"].clone();
        self.add(key, json!({"type": "choice", "label": label, "options": list, "required": false}), first)
    }

    /// A file the user picks; the handler reads it through the app.
    pub fn file(self, key: &str, label: &str) -> Self {
        self.add(key, json!({"type": "file", "label": label, "required": false}), Value::Null)
    }

    /// A button; the app sends `settings.action` with its key.
    pub fn button(self, key: &str, label: &str) -> Self {
        self.add(key, json!({"type": "button", "label": label}), Value::Null)
    }

    /// The initial value of the last field.
    pub fn default(mut self, value: impl Into<Value>) -> Self {
        let value = value.into();
        let (key, definition) = self.last_mut();
        let key = key.to_string();
        match definition["type"].as_str().unwrap() {
            "number" | "slider" => assert!(value.is_number(), "field {key}: the default is a number"),
            "text" => assert!(value.is_string(), "field {key}: the default is text"),
            "checkbox" | "switch" => assert!(value.is_boolean(), "field {key}: the default is true or false"),
            "combobox" => assert!(definition["options"].as_array().unwrap().contains(&value), "field {key}: the default is an option"),
            "choice" => assert!(
                definition["options"].as_array().unwrap().iter().any(|o| o["value"] == value),
                "field {key}: the default is an option"
            ),
            other => panic!("field {key}: a {other} has no default"),
        }
        self.defaults.insert(key, value);
        self
    }

    fn number_field(&mut self, name: &str, value: f64) {
        assert!(value.is_finite(), "{name} is a finite number");
        let (key, definition) = self.last_mut();
        assert!(matches!(definition["type"].as_str(), Some("number" | "slider")), "field {key}: {name} is for numbers");
        definition[name] = json!(value);
        if let (Some(min), Some(max)) = (definition["min"].as_f64(), definition["max"].as_f64()) {
            assert!(min <= max, "field {key}: min is larger than max");
        }
    }

    pub fn min(mut self, value: f64) -> Self {
        self.number_field("min", value);
        if self.defaults[self.last.as_ref().unwrap()].as_f64().is_some_and(|d| d < value) {
            self.defaults.insert(self.last.clone().unwrap(), json!(value));
        }
        self
    }

    pub fn max(mut self, value: f64) -> Self {
        self.number_field("max", value);
        self
    }

    pub fn step(mut self, value: f64) -> Self {
        assert!(value > 0.0, "step is above 0");
        self.number_field("step", value);
        self
    }

    pub fn unit(mut self, unit: &str) -> Self {
        assert!(unit.chars().count() <= 32, "a unit is at most 32 characters");
        self.last_mut().1["unit"] = json!(unit);
        self
    }

    /// The last field must be filled in.
    pub fn required(mut self) -> Self {
        let (key, definition) = self.last_mut();
        assert!(definition.get("required").is_some(), "field {key}: required is not allowed here");
        definition["required"] = json!(true);
        self
    }

    /// File formats of the last file field, without the dot.
    pub fn accept(mut self, formats: &[&str]) -> Self {
        let (key, definition) = self.last_mut();
        assert_eq!(definition["type"], "file", "field {key}: accept is for files");
        let list: Vec<String> = formats
            .iter()
            .map(|f| {
                let text = f.trim_start_matches('.').to_lowercase();
                assert!(!text.is_empty() && !text.contains('.'), "field {key}: a file format has no dot");
                text
            })
            .collect();
        definition["accept"] = json!(list);
        self
    }

    /// The schema sent in answers.
    pub fn to_schema(&self) -> Value {
        for (key, _) in &self.fields {
            assert!(self.sections.iter().any(|s| s["fields"].as_array().unwrap().contains(&json!(key))), "field {key} is not in a section");
        }
        json!({"layout": self.sections, "fields": self.fields})
    }

    pub(crate) fn defaults(&self) -> &Map<String, Value> {
        &self.defaults
    }

    pub(crate) fn fields(&self) -> &Map<String, Value> {
        &self.fields
    }
}

/// The schema for an app without panels: switch, slider and choice become checkbox, number and combobox.
pub(crate) fn downgrade_schema(schema: &Value) -> Value {
    let mut schema = schema.clone();
    for (_, definition) in schema["fields"].as_object_mut().unwrap() {
        match definition["type"].as_str() {
            Some("switch") => definition["type"] = json!("checkbox"),
            Some("slider") => definition["type"] = json!("number"),
            Some("choice") => {
                let labels: Vec<Value> = definition["options"].as_array().unwrap().iter().map(|o| o["label"].clone()).collect();
                definition["type"] = json!("combobox");
                definition["options"] = Value::Array(labels);
            }
            _ => {}
        }
    }
    schema
}
