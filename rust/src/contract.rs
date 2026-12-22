//! Constants of the Plotune extension contract, version 2 (the same values as the Python SDK).

pub const CONTRACT_VERSION: u32 = 2;
pub const WEBSOCKET_PATH: &str = "/plotune/v2";
pub const SUBPROTOCOL: &str = "plotune.extension.v2";
/// Origins an app sends.  A request without Origin is a program and passes to the token check.
pub const ALLOWED_ORIGINS: [&str; 3] = ["https://bridge.plotune.net", "tauri://localhost", "http://tauri.localhost"];

pub const TEXT_FRAME_MAX: usize = 8 * 1024 * 1024;
pub const BINARY_FRAME_MAX: usize = 4 * 1024 * 1024;
pub const BINARY_HEADER_SIZE: usize = 16;

pub const WINDOW_MIN: u64 = 8 * 1024 * 1024;
pub const MAX_SIGNALS: usize = 20_000;
pub const MAX_OPEN_REQUESTS: usize = 32;
pub const MAX_FILES: usize = 8;
pub const MAX_SINKS: usize = 8;
pub const MAX_SINKS_PANELS: usize = 64;
pub const MAX_FILE_SAMPLES: u64 = 250_000;
pub const FILE_READ_MAX: u64 = 4 * 1024 * 1024;

pub const REQUEST_TIMEOUT: u64 = 10;
pub const REQUEST_TIMEOUT_LONG: u64 = 30;
pub const HANDSHAKE_TIMEOUT: u64 = 5;

pub const CLOSE_NORMAL: u16 = 1000;
pub const CLOSE_BROKEN: u16 = 4400;
pub const CLOSE_BAD_PROOF: u16 = 4401;
pub const CLOSE_NO_VERSION: u16 = 4406;
pub const CLOSE_BUSY: u16 = 4409;

pub const KIND_LIVE: u8 = 1;
pub const KIND_FILE_BYTES: u8 = 2;
pub const KIND_FILE_SAMPLES: u8 = 3;
pub const KIND_SINK: u8 = 4;

pub const STATUS_STATES: [&str; 4] = ["idle", "connecting", "running", "error"];

pub const KEY_MAX: usize = 256;
pub const NAME_MAX: usize = 128;
pub const UNIT_MAX: usize = 32;
pub const GROUP_MAX: usize = 8;
pub const LABEL_MAX: usize = 40;
pub const MESSAGE_MAX: usize = 120;
pub const FIELD_ERROR_MAX: usize = 60;

pub const MAX_PANELS: usize = 32;
pub const PANEL_PAGES_MAX: usize = 8;
pub const PANEL_SECTIONS_MAX: usize = 24;
pub const PANEL_ITEMS_MAX: usize = 200;
pub const PANEL_TEXT_MAX: usize = 64;
pub const PANEL_TEXT_FIELD_MAX: usize = 256;
pub const NOTIFY_TEXT_MAX: usize = 120;
pub const NOTIFY_ACTIONS_MAX: usize = 3;
