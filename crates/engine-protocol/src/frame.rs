//! Framing: `u32 LE header_len` + `u32 LE payload_len` + header JSON (UTF-8) + payload bytes.

use std::io::{self, Read, Write};

use serde::{Deserialize, Serialize};
use serde_json::Value;

/// Maximum header size in bytes (64 KB) — `MAX_HEADER_BYTES`.
pub const MAX_HEADER_BYTES: usize = 65_536;
/// Maximum payload size in bytes (8 MB) — `MAX_PAYLOAD_BYTES`.
pub const MAX_PAYLOAD_BYTES: usize = 8_388_608;

/// The parsed header of a frame: a small JSON object with a `type` field.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Frame {
    /// The message type (`type` field in JSON).
    #[serde(rename = "type")]
    pub msg_type: String,
    /// All other header fields, kept verbatim so unknown fields are preserved (forward-compatible).
    #[serde(flatten)]
    pub fields: serde_json::Map<String, Value>,
    /// Raw payload bytes (never part of JSON).
    #[serde(skip)]
    pub payload: Vec<u8>,
}

impl Frame {
    /// Build a frame from a header object plus payload.
    pub fn from_header(header: &Value, payload: Vec<u8>) -> Result<Frame, FrameError> {
        let obj = header
            .as_object()
            .ok_or_else(|| FrameError::InvalidHeader("header must be a JSON object".into()))?;
        let msg_type = obj
            .get("type")
            .and_then(Value::as_str)
            .ok_or_else(|| FrameError::InvalidHeader("header must have a string `type`".into()))?
            .to_string();
        let mut fields = obj.clone();
        fields.remove("type");
        Ok(Frame {
            msg_type,
            fields,
            payload,
        })
    }

    /// Serialize the header to a JSON object.
    pub fn header(&self) -> Value {
        let mut obj = self.fields.clone();
        obj.insert("type".to_string(), Value::String(self.msg_type.clone()));
        Value::Object(obj)
    }
}

#[derive(Debug, thiserror::Error)]
pub enum FrameError {
    #[error("io error: {0}")]
    Io(#[from] io::Error),
    #[error("header too large: {0} bytes > {MAX_HEADER_BYTES}")]
    HeaderTooLarge(usize),
    #[error("payload too large: {0} bytes > {MAX_PAYLOAD_BYTES}")]
    PayloadTooLarge(usize),
    #[error("invalid header: {0}")]
    InvalidHeader(String),
    #[error("connection closed before a complete frame was read")]
    UnexpectedEof,
}

/// Read exactly `buf.len()` bytes; returns `Ok(false)` on a clean EOF before the first byte.
fn read_exact_or_eof(r: &mut impl Read, buf: &mut [u8]) -> Result<bool, FrameError> {
    let mut read = 0;
    while read < buf.len() {
        match r.read(&mut buf[read..])? {
            0 => {
                if read == 0 {
                    return Ok(false);
                }
                return Err(FrameError::UnexpectedEof);
            }
            n => read += n,
        }
    }
    Ok(true)
}

/// Read one frame. Returns `Ok(None)` on a clean EOF at a frame boundary.
pub fn read_frame(r: &mut impl Read) -> Result<Option<Frame>, FrameError> {
    let mut prefix = [0u8; 8];
    if !read_exact_or_eof(r, &mut prefix)? {
        return Ok(None);
    }
    let header_len = u32::from_le_bytes([prefix[0], prefix[1], prefix[2], prefix[3]]) as usize;
    let payload_len = u32::from_le_bytes([prefix[4], prefix[5], prefix[6], prefix[7]]) as usize;
    if header_len > MAX_HEADER_BYTES {
        return Err(FrameError::HeaderTooLarge(header_len));
    }
    if payload_len > MAX_PAYLOAD_BYTES {
        return Err(FrameError::PayloadTooLarge(payload_len));
    }
    let mut header_bytes = vec![0u8; header_len];
    if header_len > 0 && !read_exact_or_eof(r, &mut header_bytes)? {
        return Err(FrameError::UnexpectedEof);
    }
    let header: Value = serde_json::from_slice(&header_bytes)
        .map_err(|e| FrameError::InvalidHeader(format!("invalid JSON: {e}")))?;
    let mut payload = vec![0u8; payload_len];
    if payload_len > 0 && !read_exact_or_eof(r, &mut payload)? {
        return Err(FrameError::UnexpectedEof);
    }
    Frame::from_header(&header, payload)
        .map(Some)
        .map_err(|e| match e {
            FrameError::InvalidHeader(m) => FrameError::InvalidHeader(m),
            other => other,
        })
}

/// Write one frame and flush. The header is serialized compactly as UTF-8 JSON.
pub fn write_frame(w: &mut impl Write, frame: &Frame) -> Result<(), FrameError> {
    let header = frame.header();
    let header_bytes = serde_json::to_vec(&header)
        .map_err(|e| FrameError::InvalidHeader(format!("cannot serialize header: {e}")))?;
    let header_len = header_bytes.len();
    let payload_len = frame.payload.len();
    if header_len > MAX_HEADER_BYTES {
        return Err(FrameError::HeaderTooLarge(header_len));
    }
    if payload_len > MAX_PAYLOAD_BYTES {
        return Err(FrameError::PayloadTooLarge(payload_len));
    }
    w.write_all(&(header_len as u32).to_le_bytes())?;
    w.write_all(&(payload_len as u32).to_le_bytes())?;
    w.write_all(&header_bytes)?;
    w.write_all(&frame.payload)?;
    w.flush()?;
    Ok(())
}
