"""Engine Protocol v1 constants and error codes (docs/protocol.md)."""
from __future__ import annotations

PROTOCOL_VERSION = 1
MAX_HEADER_BYTES = 64 * 1024          # 65,536
MAX_PAYLOAD_BYTES = 8 * 1024 * 1024   # 8,388,608

HELLO_TIMEOUT_S = 10.0
LOAD_TIMEOUT_S = 60.0
CANCEL_TIMEOUT_S = 5.0
SEND_TIMEOUT_S = 5.0
SHUTDOWN_TIMEOUT_S = 3.0

DATA_CHANNEL_CAPACITY = 256
CONTROL_CHANNEL_CAPACITY = 16

ERROR_CODES = frozenset({
    "protocol_error", "protocol_mismatch", "unknown_type", "invalid_state",
    "model_not_found", "model_load_failed", "invalid_input", "busy",
    "audio_overflow", "engine_crashed", "timeout", "unsupported", "internal",
})
