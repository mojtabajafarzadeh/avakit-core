//! `error.code` values of Engine Protocol v1 (`docs/protocol.md` §۶) and host-level error categories.

use serde::{Deserialize, Serialize};

/// Error codes carried in the `code` field of an `error` message.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    ProtocolError,
    ProtocolMismatch,
    UnknownType,
    InvalidState,
    ModelNotFound,
    ModelLoadFailed,
    InvalidInput,
    Busy,
    AudioOverflow,
    EngineCrashed,
    Timeout,
    Unsupported,
    Internal,
}

impl ErrorCode {
    /// The wire string for this code.
    pub fn as_str(&self) -> &'static str {
        match self {
            ErrorCode::ProtocolError => "protocol_error",
            ErrorCode::ProtocolMismatch => "protocol_mismatch",
            ErrorCode::UnknownType => "unknown_type",
            ErrorCode::InvalidState => "invalid_state",
            ErrorCode::ModelNotFound => "model_not_found",
            ErrorCode::ModelLoadFailed => "model_load_failed",
            ErrorCode::InvalidInput => "invalid_input",
            ErrorCode::Busy => "busy",
            ErrorCode::AudioOverflow => "audio_overflow",
            ErrorCode::EngineCrashed => "engine_crashed",
            ErrorCode::Timeout => "timeout",
            ErrorCode::Unsupported => "unsupported",
            ErrorCode::Internal => "internal",
        }
    }

    /// Parse a wire string; unknown codes map to `None`.
    pub fn from_code(s: &str) -> Option<ErrorCode> {
        let code = match s {
            "protocol_error" => ErrorCode::ProtocolError,
            "protocol_mismatch" => ErrorCode::ProtocolMismatch,
            "unknown_type" => ErrorCode::UnknownType,
            "invalid_state" => ErrorCode::InvalidState,
            "model_not_found" => ErrorCode::ModelNotFound,
            "model_load_failed" => ErrorCode::ModelLoadFailed,
            "invalid_input" => ErrorCode::InvalidInput,
            "busy" => ErrorCode::Busy,
            "audio_overflow" => ErrorCode::AudioOverflow,
            "engine_crashed" => ErrorCode::EngineCrashed,
            "timeout" => ErrorCode::Timeout,
            "unsupported" => ErrorCode::Unsupported,
            "internal" => ErrorCode::Internal,
            _ => return None,
        };
        Some(code)
    }
}

impl std::fmt::Display for ErrorCode {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Protocol-layer error with an `ErrorCode` and a human message.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("{code}: {message}")]
pub struct ProtocolError {
    pub code: ErrorCode,
    pub message: String,
}

impl ProtocolError {
    pub fn new(code: ErrorCode, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }
}
