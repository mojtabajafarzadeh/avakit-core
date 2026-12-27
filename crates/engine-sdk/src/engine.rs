//! The `Engine` trait implemented by each sidecar engine (see `docs/add-engine.md` §۲).
//!
//! The runtime calls these callbacks on the single inference thread; every callback receives a
//! [`JobContext`] carrying the cancel flag and the message output handle.

use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

use engine_protocol::message::Message;

use crate::channel::Sender;

/// Error type returned by engine callbacks: a protocol error code, a message and a `fatal` flag.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EngineError {
    pub code: String,
    pub message: String,
    pub fatal: bool,
}

impl EngineError {
    pub fn new(code: &str, message: impl Into<String>) -> Self {
        Self {
            code: code.to_string(),
            message: message.into(),
            fatal: false,
        }
    }
    pub fn fatal(code: &str, message: impl Into<String>) -> Self {
        Self {
            code: code.to_string(),
            message: message.into(),
            fatal: true,
        }
    }
}

impl std::fmt::Display for EngineError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.code, self.message)
    }
}

impl std::error::Error for EngineError {}

/// Result alias used by [`Engine`] callbacks.
pub type Result<T> = std::result::Result<T, EngineError>;

/// Sender used by an engine to emit protocol messages to the host (writer thread).
#[derive(Clone)]
pub struct Output {
    tx: Sender<Message>,
}

impl Output {
    pub(crate) fn new(tx: Sender<Message>) -> Self {
        Self { tx }
    }

    /// Blocking send (used for `result` and terminal messages: `done`, `cancelled`, `error`).
    pub fn send(&self, msg: Message) -> bool {
        self.tx.send(msg).is_ok()
    }

    /// Send a streaming message (`partial`, `audio_out`, `progress`) with a 50 ms timeout,
    /// checking the cancel flag between attempts. Returns `false` if cancelled or disconnected.
    /// The message is dropped only when cancelled (per docs/protocol.md §5.2).
    pub fn send_streaming(&self, msg: Message, cancelled: &AtomicBool) -> bool {
        let mut pending = msg;
        loop {
            if cancelled.load(Ordering::SeqCst) {
                return false;
            }
            match self
                .tx
                .send_timeout(pending, std::time::Duration::from_millis(50))
            {
                Ok(()) => return true,
                Err(crate::channel::SendTimeoutError::Timeout(m)) => pending = m,
                Err(crate::channel::SendTimeoutError::Disconnected(_)) => return false,
            }
        }
    }
}

/// Per-job context passed to engine callbacks.
#[derive(Clone)]
pub struct JobContext {
    pub job_id: String,
    cancel_flag: Arc<AtomicBool>,
    out: Output,
}

impl JobContext {
    pub(crate) fn new(job_id: String, cancel_flag: Arc<AtomicBool>, out: Output) -> Self {
        Self {
            job_id,
            cancel_flag,
            out,
        }
    }

    /// True when the host sent `cancel` for this job (atomic flag set by the reader thread).
    pub fn is_cancelled(&self) -> bool {
        self.cancel_flag.load(Ordering::SeqCst)
    }

    /// Set the cancel flag from inside the runtime (race: cancel arrived before the flag was
    /// installed for the job).
    pub(crate) fn mark_cancelled(&self) {
        self.cancel_flag.store(true, Ordering::SeqCst);
    }

    fn cancel_flag(&self) -> &AtomicBool {
        &self.cancel_flag
    }

    /// Emit a `partial` message (payload JSON `{"committed": "...", "provisional": "..."}`).
    /// Returns `false` if the job was cancelled before the message could be sent.
    pub fn partial(&self, committed: &str, provisional: &str) -> bool {
        let payload = serde_json::json!({"committed": committed, "provisional": provisional})
            .to_string()
            .into_bytes();
        self.out.send_streaming(
            Message::Partial {
                job_id: self.job_id.clone(),
                payload,
            },
            self.cancel_flag(),
        )
    }

    /// Emit an `audio_out` chunk (PCM f32 samples are serialized little-endian).
    pub fn audio_out(&self, rate: u32, channels: u32, samples: &[f32]) -> bool {
        let payload: Vec<u8> = samples.iter().flat_map(|s| s.to_le_bytes()).collect();
        self.out.send_streaming(
            Message::AudioOut {
                job_id: self.job_id.clone(),
                rate,
                channels,
                format: "f32le".into(),
                payload,
            },
            self.cancel_flag(),
        )
    }

    /// Emit a `progress` message.
    pub fn progress(&self, fraction: f32, message: Option<&str>) -> bool {
        self.out.send_streaming(
            Message::Progress {
                job_id: self.job_id.clone(),
                fraction,
                current_ms: None,
                total_ms: None,
                message: message.map(str::to_string),
            },
            self.cancel_flag(),
        )
    }

    /// Emit a single `result` frame (`chunk: 0, final: true`). Use for payloads <= 8MB.
    pub fn result(&self, payload: &str) -> bool {
        self.out.send(Message::Result {
            job_id: self.job_id.clone(),
            chunk: 0,
            final_chunk: true,
            payload: payload.as_bytes().to_vec(),
        })
    }

    /// Emit one pre-built `result` chunk (`final` only on the last one). Use for payloads > 8MB.
    pub fn result_chunk(&self, chunk: u32, final_chunk: bool, payload: &[u8]) -> bool {
        self.out.send(Message::Result {
            job_id: self.job_id.clone(),
            chunk,
            final_chunk,
            payload: payload.to_vec(),
        })
    }
}

/// Load-time context: the `load` message's fields.
pub struct EngineContext<'a> {
    pub model_id: &'a str,
    pub model_dir: &'a str,
    pub params: &'a serde_json::Value,
}

/// Trait implemented by sidecar engines.
///
/// Callback order per job: `start` → zero or more `audio` / `text` / `file` → `end`.
/// When `end` returns `Ok(())` the runtime sends `done` (or `cancelled` if the job was
/// cancelled). When any callback returns `Err`, the runtime sends `error` with that code and
/// the job is closed; `fatal: true` also stops the engine process.
///
/// Callbacks must check `ctx.is_cancelled()` at processing-unit boundaries and return promptly
/// so that cancel completes well within 5 seconds.
pub trait Engine: Send {
    /// Engine id as reported in `hello` (must match `engine.json.id`).
    fn id(&self) -> &str;
    /// Engine version as reported in `hello` (must match `engine.json.version`).
    fn version(&self) -> &str;

    /// Called for each `load` message. Return `Ok(())` on success.
    fn load(&mut self, ctx: &EngineContext) -> Result<()>;

    /// Optional `output_rate` reported in `ready`.
    fn output_rate(&self) -> Option<u32> {
        None
    }

    /// Called for `start`.
    fn start(&mut self, job: &JobContext, params: &serde_json::Value) -> Result<()>;

    /// Called for `audio_in` (PCM f32 LE decoded into `pcm`).
    fn audio(&mut self, job: &JobContext, pcm: &[f32], rate: u32, channels: u32) -> Result<()>;

    /// Called for `text_in` (payload JSON `{"text": "..."}` decoded).
    fn text(&mut self, job: &JobContext, lang: Option<&str>, text: &str) -> Result<()>;

    /// Called for `file_in`.
    fn file(&mut self, job: &JobContext, path: &str, mime: Option<&str>) -> Result<()>;

    /// Called for `end`. Implementations emit `result` frames via `job` before returning.
    fn end(&mut self, job: &JobContext) -> Result<()>;

    /// Called when a job is cancelled, just before the runtime emits the single `cancelled`
    /// terminal message. Engines may release per-job resources here. Optional; default no-op.
    fn cancel(&mut self, _job: &JobContext) -> Result<()> {
        Ok(())
    }
}

/// Shared state used by the runtime.
pub(crate) struct RuntimeShared {
    pub out: Output,
    /// The active job's id and its cancel flag (set by the inference thread when a job starts).
    pub current_cancel: std::sync::Mutex<Option<(String, Arc<AtomicBool>)>>,
}
