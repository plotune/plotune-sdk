//! The files feature: the extension asks the app for bytes, never for a path.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use crate::contract::FILE_READ_MAX;
use crate::errors::{HandlerResult, RequestError};
use crate::session::AppLink;
use crate::signals::SignalOptions;

/// A signal of an opened file.
#[derive(Debug, Clone)]
pub struct FileSignal {
    pub key: String,
    pub options: SignalOptions,
    /// The number of samples, when known.
    pub count: Option<u64>,
}

impl FileSignal {
    pub fn new(key: &str, options: SignalOptions) -> Self {
        Self { key: key.to_string(), options, count: None }
    }

    pub fn count(mut self, count: u64) -> Self {
        self.count = Some(count);
        self
    }
}

/// Samples of one signal in `[start, end]` (seconds from the start of the file), at most `max`.
pub type SampleReader = Box<dyn Fn(&FileSignal, f64, f64, usize) -> HandlerResult<Vec<(f64, f64)>> + Send + Sync>;

/// What an extension knows about an opened file.
pub struct FileRecording {
    pub signals: Vec<FileSignal>,
    /// Unix seconds of the first sample.
    pub started_at: Option<f64>,
    pub duration: Option<f64>,
    pub samples: Option<SampleReader>,
}

/// A file the app opened.  Read it in parts; the calls block until the app answers.
#[derive(Clone)]
pub struct RemoteFile {
    pub handle: u32,
    pub name: String,
    pub size: u64,
    pub(crate) closed: Arc<AtomicBool>,
    pub(crate) link: Arc<AppLink>,
}

impl RemoteFile {
    /// Read *length* bytes (4 MiB at most) at *offset*.
    pub fn read(&self, offset: u64, length: u64) -> Result<Vec<u8>, RequestError> {
        if self.closed.load(Ordering::SeqCst) {
            return Err(RequestError::new("not_found", "The file is closed"));
        }
        if !(1..=FILE_READ_MAX).contains(&length) || offset.checked_add(length).is_none_or(|end| end > self.size) {
            return Err(RequestError::new("bad_request", "The range is not inside the file"));
        }
        self.link.read_file(self.handle, offset, length)
    }

    /// Read the whole file in 1 MiB parts.
    pub fn read_all(&self) -> Result<Vec<u8>, RequestError> {
        let mut data = Vec::with_capacity(self.size as usize);
        let mut offset = 0;
        while offset < self.size {
            let length = (self.size - offset).min(1024 * 1024);
            data.extend(self.read(offset, length)?);
            offset += length;
        }
        Ok(data)
    }
}

/// A file value of a settings form.  A new file can be read until the settings answer;
/// a file the user kept has only its name.
#[derive(Clone)]
pub struct FormFile {
    pub name: String,
    pub size: Option<u64>,
    pub remote: Option<RemoteFile>,
}

impl FormFile {
    pub fn read_all(&self) -> Result<Vec<u8>, RequestError> {
        match &self.remote {
            Some(remote) => remote.read_all(),
            None => Err(RequestError::new("not_found", "The file was not sent again")),
        }
    }
}
