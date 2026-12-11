"""Constants of the Plotune extension contract, version 2.

The extension is the WebSocket server; the app is the client.  Every number in
this module comes from the contract.  Keeping them in one place makes it easy to
audit the implementation against the document.
"""

CONTRACT_VERSION = 2

WEBSOCKET_PATH = "/plotune/v2"
SUBPROTOCOL = "plotune.extension.v2"

# Origin header values an app sends.  A request without an Origin header is a
# program, not a web page, and passes to the token check.
ALLOWED_ORIGINS = (
    "https://bridge.plotune.net",
    "tauri://localhost",
    "http://tauri.localhost",
)

TEXT_FRAME_MAX = 8 * 1024 * 1024
BINARY_FRAME_MAX = 4 * 1024 * 1024
BINARY_HEADER_SIZE = 16

WINDOW_MIN = 8 * 1024 * 1024
MAX_SIGNALS = 20_000
MAX_OPEN_REQUESTS = 32
MAX_FILES = 8
MAX_FILE_READS = 8
MAX_SINKS = 8
MAX_FILE_SAMPLES = 250_000
FILE_READ_MAX = 4 * 1024 * 1024

REQUEST_TIMEOUT = 10.0
REQUEST_TIMEOUT_LONG = 30.0
PING_ANSWER_TIMEOUT = 20.0

HANDSHAKE_TIMEOUT = 5.0
CONNECT_TIMEOUT = 15.0

# Close codes.
CLOSE_NORMAL = 1000
CLOSE_TOO_LARGE = 1009
CLOSE_BROKEN = 4400
CLOSE_BAD_PROOF = 4401
CLOSE_NO_VERSION = 4406
CLOSE_BUSY = 4409

# Binary frame kinds.
KIND_LIVE = 1
KIND_FILE_BYTES = 2
KIND_FILE_SAMPLES = 3
KIND_SINK = 4

SIGNAL_KINDS = ("number", "boolean", "enum")
STATUS_STATES = ("idle", "connecting", "running", "error")

ERROR_CODES = (
    "bad_request",
    "unknown_type",
    "not_supported",
    "not_found",
    "too_many",
    "too_large",
    "invalid_settings",
    "cancelled",
    "timeout",
    "internal",
)

KEY_MAX = 256
NAME_MAX = 128
UNIT_MAX = 32
GROUP_MAX = 8
LABEL_MAX = 40
MESSAGE_MAX = 120
FIELD_ERROR_MAX = 60
