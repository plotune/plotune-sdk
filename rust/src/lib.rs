//! plotune-sdk for Rust: extensions for Plotune, contract version 2.
//!
//! An extension creates a [`Runtime`], declares signals, settings, sinks and panels, and
//! calls [`Runtime::run`].  Handlers are plain closures; they run on a blocking thread
//! pool, so they may block (for example on [`RemoteFile::read`]).

pub mod contract;
pub mod crypto;
mod errors;
mod files;
mod forms;
mod panels;
pub mod protocol;
mod runtime;
mod session;
mod signals;
mod sinks;
mod tokenstore;

pub use errors::{HandlerResult, RequestError};
pub use files::{FileRecording, FileSignal, FormFile, RemoteFile, SampleReader};
pub use forms::FormLayout;
pub use panels::{indicator, pie, Confirm, Panel, PanelLayout, Update, View};
pub use runtime::{Runtime, Settings, Stopper};
pub use serde_json::{json, Map, Value};
pub use signals::{now, Signal, SignalDefinition, SignalKind, SignalOptions};
pub use sinks::{Event, Sink, SinkBlock, SinkFailer, SinkMode, SinkSignal};
