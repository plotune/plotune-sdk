//! Errors that become contract error answers.

use std::collections::BTreeMap;
use std::fmt;

use crate::contract::{FIELD_ERROR_MAX, MESSAGE_MAX};

/// Shorten *text* to *maximum* characters, ending with an ellipsis.
pub fn clip(text: &str, maximum: usize) -> String {
    if text.chars().count() <= maximum {
        return text.to_string();
    }
    let mut out: String = text.chars().take(maximum - 1).collect();
    out.push('\u{2026}');
    out
}

/// An answer of type `error` with a contract error code.  Return it from a handler.
#[derive(Debug, Clone, PartialEq)]
pub struct RequestError {
    pub code: String,
    pub message: String,
    /// Field errors of `invalid_settings`.
    pub fields: BTreeMap<String, String>,
}

impl RequestError {
    pub fn new(code: &str, message: impl AsRef<str>) -> Self {
        Self { code: code.to_string(), message: clip(message.as_ref(), MESSAGE_MAX), fields: BTreeMap::new() }
    }

    /// Field errors of a settings form; nothing is applied.
    pub fn invalid_settings<K: Into<String>, V: AsRef<str>>(fields: impl IntoIterator<Item = (K, V)>) -> Self {
        let mut error = Self::new("invalid_settings", "The settings were not applied");
        error.fields = fields.into_iter().map(|(k, v)| (k.into(), clip(v.as_ref(), FIELD_ERROR_MAX))).collect();
        error
    }

    /// Understood, and not done now; the app shows the message (panels and warnings).
    pub fn refused(message: impl AsRef<str>) -> Self {
        Self::new("refused", message)
    }
}

impl fmt::Display for RequestError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.code, self.message)
    }
}

impl std::error::Error for RequestError {}

/// The result type of every handler.
pub type HandlerResult<T = ()> = Result<T, RequestError>;
