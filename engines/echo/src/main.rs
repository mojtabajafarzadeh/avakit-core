//! Reference engine implementing Engine Protocol v1.
//!
//! Modes (selected per job with `params.mode`):
//! - `echo` (default): echoes everything received: `text_in` text and `audio_in` summaries.
//! - `letters`: returns the input text reversed (used to test >64KB results with text).
//! - `big64k`: returns a result JSON larger than 64KB (test 7 of docs/protocol.md §14).
//! - `big8m`: returns a result JSON larger than 8MB split into `result` chunks (test 8).
//!
//! Per-job params:
//! - `mode`: string (above)
//! - `delay_ms`: per-input delay to keep a job running while `cancel` is tested (test 9)

use engine_protocol::frame::MAX_PAYLOAD_BYTES;
use engine_sdk::engine::Result as EngineResult;
use engine_sdk::{Engine, EngineContext, EngineError, JobContext, run};
use serde_json::Value;

#[derive(Default)]
struct EchoEngine {
    loaded: bool,
    mode: String,
    delay_ms: u64,
    text: String,
    audio_frames: usize,
    audio_samples: usize,
    text_in_calls: usize,
    file_calls: usize,
}

// Jobs are tracked only by the SDK runtime; the engine keeps no per-job resources.

impl EchoEngine {
    /// Returns `Ok(())` always: when the job is cancelled the callback returns early and the
    /// SDK runtime emits the single `cancelled` terminal message (never an `error`).
    fn check_cancel(job: &JobContext) -> EngineResult<()> {
        let _ = job.is_cancelled();
        Ok(())
    }
}

/// Split a JSON `result` payload into chunks each <= MAX_PAYLOAD_BYTES, following
/// docs/protocol.md §3.3: `text` may be split on UTF-8 char boundaries, `segments`/`lines`
/// never split between chunks, `meta` only in the final chunk.
fn send_chunked_result(job: &JobContext, text: &str, meta: Value) {
    let meta_s = meta.to_string();
    // Fast path: whole result fits.
    let whole =
        serde_json::json!({"text": text, "segments": [], "lines": [], "meta": meta}).to_string();
    if whole.len() <= MAX_PAYLOAD_BYTES {
        job.result(&whole);
        return;
    }
    let overhead = 64 + meta_s.len();
    let budget = MAX_PAYLOAD_BYTES - overhead;
    let chars: Vec<char> = text.chars().collect();
    let mut chunk_idx: u32 = 0;
    let mut pos = 0usize;
    while pos < chars.len() {
        let mut piece = String::new();
        let mut next = pos;
        while next < chars.len() {
            let mut tmp = [0u8; 4];
            let ch_s = chars[next].encode_utf8(&mut tmp);
            let esc_len = serde_json::to_string(ch_s)
                .map(|s| s.len() - 2)
                .unwrap_or(ch_s.len());
            if piece.len() + esc_len > budget {
                break;
            }
            piece.push(chars[next]);
            next += 1;
        }
        if next == pos {
            break; // cannot fit a single char (impossible with an 8MB budget)
        }
        let is_last = next == chars.len();
        let payload = if is_last {
            serde_json::json!({"text": piece, "segments": [], "lines": [], "meta": meta})
                .to_string()
        } else {
            serde_json::json!({"text": piece, "segments": [], "lines": []}).to_string()
        };
        job.result_chunk(chunk_idx, is_last, payload.as_bytes());
        chunk_idx += 1;
        pos = next;
    }
}

impl Engine for EchoEngine {
    fn id(&self) -> &str {
        "echo"
    }
    fn version(&self) -> &str {
        "0.1.0"
    }

    fn load(&mut self, ctx: &EngineContext) -> EngineResult<()> {
        if ctx.model_dir.is_empty() {
            return Err(EngineError::new("model_not_found", "model_dir is empty"));
        }
        self.loaded = true;
        Ok(())
    }

    fn start(&mut self, job: &JobContext, params: &Value) -> EngineResult<()> {
        if !self.loaded {
            return Err(EngineError::new("invalid_state", "engine not loaded"));
        }
        let mode = params.get("mode").and_then(Value::as_str).unwrap_or("echo");
        if !matches!(mode, "echo" | "letters" | "big64k" | "big8m") {
            return Err(EngineError::new(
                "invalid_input",
                format!("unknown mode `{mode}`"),
            ));
        }
        self.mode = mode.to_string();
        self.delay_ms = params.get("delay_ms").and_then(Value::as_u64).unwrap_or(0);
        self.text.clear();
        self.audio_frames = 0;
        self.audio_samples = 0;
        self.text_in_calls = 0;
        self.file_calls = 0;
        Self::check_cancel(job)
    }

    fn audio(
        &mut self,
        job: &JobContext,
        pcm: &[f32],
        rate: u32,
        channels: u32,
    ) -> EngineResult<()> {
        Self::check_cancel(job)?;
        self.audio_frames += 1;
        self.audio_samples += pcm.len();
        job.progress(
            0.5,
            Some(&format!(
                "audio_frames={} rate={rate} ch={channels}",
                self.audio_frames
            )),
        );
        job.partial("", &format!("audio:{}", self.audio_samples));
        if self.delay_ms > 0 {
            std::thread::sleep(std::time::Duration::from_millis(self.delay_ms));
        }
        Ok(())
    }

    fn text(&mut self, job: &JobContext, _lang: Option<&str>, text: &str) -> EngineResult<()> {
        Self::check_cancel(job)?;
        self.text.push_str(text);
        self.text_in_calls += 1;
        job.partial(&self.text, "");
        Ok(())
    }

    fn file(&mut self, job: &JobContext, path: &str, _mime: Option<&str>) -> EngineResult<()> {
        Self::check_cancel(job)?;
        let len = std::fs::metadata(path).map(|m| m.len()).unwrap_or(0);
        self.file_calls += 1;
        self.text.push_str(&format!("[file:{path}:{len}]"));
        Ok(())
    }

    fn end(&mut self, job: &JobContext) -> EngineResult<()> {
        Self::check_cancel(job)?;
        match self.mode.as_str() {
            "letters" => {
                let reversed: String = self.text.chars().rev().collect();
                job.result(
                    &serde_json::json!({
                        "text": reversed,
                        "segments": [{"start": 0.0, "end": 1.0, "text": reversed}],
                        "lines": [],
                        "meta": {"mode": "letters"}
                    })
                    .to_string(),
                );
            }
            "big64k" => {
                let long = "ا".repeat(40_000); // 80,000 bytes UTF-8
                job.result(
                    &serde_json::json!({
                        "text": long,
                        "segments": [],
                        "lines": [],
                        "meta": {"mode": "big64k", "chars": 40_000}
                    })
                    .to_string(),
                );
            }
            "big8m" => {
                let long = "ب".repeat(4_500_000); // 9,000,000 bytes UTF-8 > 8MB
                send_chunked_result(
                    job,
                    &long,
                    serde_json::json!({"mode": "big8m", "chars": 4_500_000}),
                );
            }
            _ => {
                let text = if self.text.is_empty() {
                    format!(
                        "audio_frames={} audio_samples={} file_calls={}",
                        self.audio_frames, self.audio_samples, self.file_calls
                    )
                } else {
                    self.text.clone()
                };
                job.result(
                    &serde_json::json!({
                        "text": text,
                        "segments": [],
                        "lines": [],
                        "meta": {
                            "audio_frames": self.audio_frames,
                            "audio_samples": self.audio_samples,
                            "text_in_calls": self.text_in_calls,
                            "file_calls": self.file_calls
                        }
                    })
                    .to_string(),
                );
            }
        }
        Ok(())
    }
}

fn main() {
    std::process::exit(run(EchoEngine::default()));
}
