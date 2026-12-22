/**
 * Constants of the Plotune extension contract, version 2.
 *
 * The extension is the WebSocket server; the app is the client.  Every number
 * here comes from the contract (the same values as plotune_sdk/contract.py).
 */

export const CONTRACT_VERSION = 2;

export const WEBSOCKET_PATH = "/plotune/v2";
export const SUBPROTOCOL = "plotune.extension.v2";

/** Origin values an app sends.  A request without Origin is a program and passes to the token check. */
export const ALLOWED_ORIGINS = ["https://bridge.plotune.net", "tauri://localhost", "http://tauri.localhost"];

export const TEXT_FRAME_MAX = 8 * 1024 * 1024;
export const BINARY_FRAME_MAX = 4 * 1024 * 1024;
export const BINARY_HEADER_SIZE = 16;

export const WINDOW_MIN = 8 * 1024 * 1024;
export const MAX_SIGNALS = 20_000;
export const MAX_OPEN_REQUESTS = 32;
export const MAX_FILES = 8;
export const MAX_SINKS = 8;
export const MAX_SINKS_PANELS = 64;
export const MAX_FILE_SAMPLES = 250_000;
export const FILE_READ_MAX = 4 * 1024 * 1024;

export const REQUEST_TIMEOUT = 10;
export const REQUEST_TIMEOUT_LONG = 30;
export const HANDSHAKE_TIMEOUT = 5;

export const CLOSE_NORMAL = 1000;
export const CLOSE_BROKEN = 4400;
export const CLOSE_BAD_PROOF = 4401;
export const CLOSE_NO_VERSION = 4406;
export const CLOSE_BUSY = 4409;

export const KIND_LIVE = 1;
export const KIND_FILE_BYTES = 2;
export const KIND_FILE_SAMPLES = 3;
export const KIND_SINK = 4;

export const SIGNAL_KINDS = ["number", "boolean", "enum"] as const;
export type SignalKind = (typeof SIGNAL_KINDS)[number];
export const STATUS_STATES = ["idle", "connecting", "running", "error"] as const;
export type StatusState = (typeof STATUS_STATES)[number];

export const KEY_MAX = 256;
export const NAME_MAX = 128;
export const UNIT_MAX = 32;
export const GROUP_MAX = 8;
export const LABEL_MAX = 40;
export const MESSAGE_MAX = 120;
export const FIELD_ERROR_MAX = 60;

export const PANEL_COMPONENTS = [
  "page", "section", "number", "slider", "switch", "choice", "text",
  "button", "link", "value", "indicator", "meter", "pie", "zone",
];
export const MAX_PANELS = 32;
export const PANEL_PAGES_MAX = 8;
export const PANEL_SECTIONS_MAX = 24;
export const PANEL_ITEMS_MAX = 200;
export const PANEL_TEXT_MAX = 64;
export const PANEL_TEXT_FIELD_MAX = 256;
export const NOTIFY_TEXT_MAX = 120;
export const NOTIFY_ACTIONS_MAX = 3;
