//! Engine Protocol v1 implementation shared by the Python-mirrored host and Rust sidecar engines.
//!
//! Specification: `docs/protocol.md`. Every frame on the wire is:
//!
//! ```text
//! header_len: u32 LE | payload_len: u32 LE | header: UTF-8 JSON | payload: bytes
//! ```
//!
//! Module map:
//! - [`frame`]: framing limits, reading and writing frames.
//! - [`message`]: typed protocol messages (host->engine and engine->host).
//! - [`error`]: `error.code` values.
//! - [`manifest`]: `engine.json` manifest parsing/validation.

pub mod error;
pub mod frame;
pub mod manifest;
pub mod message;

pub use error::{ErrorCode, ProtocolError};
pub use frame::{Frame, FrameError, MAX_HEADER_BYTES, MAX_PAYLOAD_BYTES, read_frame, write_frame};
pub use manifest::{
    ApiModelConfig, EngineManifest, EngineModel, EngineParam, ManifestError, ModelFile,
    ParamChoicesFrom, ParamType,
};
pub use message::{Message, WireMessage};

/// Version of the Engine Protocol implemented by this crate.
pub const PROTOCOL_VERSION: u32 = 1;
