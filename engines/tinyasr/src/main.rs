//! STT engine: tinyasr (Engine Protocol v1).
//!
//! Models: `en-fa` (default) and `shenava-rizeh-v1.6` (both TZF3/5 `.tzf`) plus the shared
//! `silero_vad.onnx` (the tinyasr-compatible one, see docs/spikes.md).
//!
//! `load` expects `model_dir` to contain the `.tzf` file named `<model_id>.tzf` and
//! `silero_vad.onnx` (both are declared model files in `engine.json`).
//!
//! Input: `audio_in` frames of 16 kHz mono f32 (host decodes/resamples with ffmpeg).
//! Output: live `partial` messages (committed/provisional per docs/protocol.md §3.4) and a
//! final `result` with `text`, `segments` and `meta`.
//!
//! The `tinyasr::Session` borrows `&Models` for its lifetime, so each job runs it on a
//! dedicated worker thread that owns an `Arc<Models>` clone and receives audio chunks over a
//! channel; the engine-sdk inference thread stays responsive and joins the worker in `end`.

use std::sync::Arc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::thread::JoinHandle;

use engine_sdk::engine::Result as EngineResult;
use engine_sdk::{Engine, EngineContext, EngineError, JobContext, run};
use serde_json::{Value, json};
use tinyasr::{Event, Models, Options, SAMPLE_RATE, Session};

const DEFAULT_VAD_NAME: &str = "silero_vad.onnx";
const ENGINE_ID: &str = "tinyasr";
const ENGINE_VERSION: &str = "0.1.0";

enum WorkerMsg {
    Audio(Vec<f32>),
    End,
    /// Stop the job now (cancel): no final `finish()` decode is run.
    Cancel,
}

struct JobWorker {
    tx: Sender<WorkerMsg>,
    handle: JoinHandle<()>,
}

struct TinyasrEngine {
    models: Option<Arc<Models>>,
    threads: usize,
    beam: usize,
    worker: Option<JobWorker>,
}

impl Default for TinyasrEngine {
    fn default() -> Self {
        Self {
            models: None,
            threads: 4,
            beam: 4,
            worker: None,
        }
    }
}

impl TinyasrEngine {
    fn find_model_file(dir: &std::path::Path, model_id: &str) -> Option<std::path::PathBuf> {
        // Only the model's own file: falling back to the first `.tzf` in the directory used
        // to load a different model silently when the requested one was missing.
        let named = dir.join(format!("{model_id}.tzf"));
        named.is_file().then_some(named)
    }

    fn find_vad(dir: &std::path::Path) -> Option<std::path::PathBuf> {
        // `silero_vad.onnx` is a declared file of every tinyasr model and lives in `model_dir`.
        let p = dir.join(DEFAULT_VAD_NAME);
        p.is_file().then_some(p)
    }

    /// Text of a tinyasr word list with the tinyasr spacing rule (space unless `join`).
    fn words_text(words: &[tinyasr::Word]) -> String {
        let mut out = String::new();
        for (i, w) in words.iter().enumerate() {
            if i > 0 && !w.join {
                out.push(' ');
            }
            out.push_str(&w.text);
        }
        out
    }

    fn append_with_space(out: &mut String, addition: &str) {
        if addition.is_empty() {
            return;
        }
        if !out.is_empty() && !out.ends_with(' ') && !addition.starts_with(' ') {
            out.push(' ');
        }
        out.push_str(addition);
    }

    fn start_worker(
        models: Arc<Models>,
        langs: Vec<String>,
        beam: usize,
        decode_rtf: f32,
        job: JobContext,
    ) -> JobWorker {
        let (tx, rx): (Sender<WorkerMsg>, Receiver<WorkerMsg>) = channel();
        let handle = std::thread::Builder::new()
            .name("tinyasr-worker".into())
            .spawn(move || {
                let lang_refs: Vec<&str> = langs.iter().map(String::as_str).collect();
                let opt = Options {
                    start_lang: langs.first().cloned().unwrap_or_default(),
                    clock: None,
                    decode_rtf,
                    beam: beam.max(1),
                };
                let mut session = Session::new(&models, &lang_refs, opt);
                let mut committed = String::new();
                let mut segments: Vec<Value> = Vec::new();
                let handling =
                    |ev: &Event, committed: &mut String, segments: &mut Vec<Value>| match ev {
                        Event::Commit(words) => {
                            if words.is_empty() {
                                return;
                            }
                            let text = TinyasrEngine::words_text(words);
                            let start = words.first().map(|w| w.start).unwrap_or(0.0);
                            let end = words.last().map(|w| w.end).unwrap_or(start);
                            TinyasrEngine::append_with_space(committed, &text);
                            segments
                                .push(json!({"start": start, "end": end, "text": text.clone()}));
                            job.partial(&text, "");
                        }
                        Event::Partial { open, tail } => {
                            let mut provisional = TinyasrEngine::words_text(open);
                            let tail_s = TinyasrEngine::words_text(tail);
                            if !provisional.is_empty()
                                && !tail_s.is_empty()
                                && !tail_s.starts_with(' ')
                            {
                                provisional.push(' ');
                            }
                            provisional.push_str(&tail_s);
                            if !committed.is_empty()
                                && !provisional.is_empty()
                                && !committed.ends_with(' ')
                                && !provisional.starts_with(' ')
                            {
                                provisional.insert(0, ' ');
                            }
                            job.partial("", &provisional);
                        }
                        Event::Language(_) | Event::Eou { .. } => {}
                    };
                let mut finished = false;
                while let Ok(msg) = rx.recv() {
                    match msg {
                        WorkerMsg::Audio(pcm) => {
                            if job.is_cancelled() {
                                continue;
                            }
                            let events = session.push(&pcm);
                            for ev in &events {
                                if job.is_cancelled() {
                                    break;
                                }
                                handling(ev, &mut committed, &mut segments);
                            }
                        }
                        WorkerMsg::End => {
                            let events = session.finish();
                            for ev in &events {
                                handling(ev, &mut committed, &mut segments);
                            }
                            finished = true;
                            break;
                        }
                        WorkerMsg::Cancel => {
                            // Cancelled: skip the final `finish()` decode so the runtime can emit
                            // `cancelled` well within the 5 s cancel deadline.
                            break;
                        }
                    }
                }
                let lang = session.lang().to_string();
                if finished && !job.is_cancelled() {
                    let result = json!({
                        "text": committed,
                        "segments": segments,
                        "lines": [],
                        "meta": {"language": lang, "languages": langs, "sample_rate": SAMPLE_RATE}
                    });
                    job.progress(1.0, None);
                    job.result(&result.to_string());
                }
            })
            .expect("spawn tinyasr worker");
        JobWorker { tx, handle }
    }
}

impl Engine for TinyasrEngine {
    fn id(&self) -> &str {
        ENGINE_ID
    }

    fn version(&self) -> &str {
        ENGINE_VERSION
    }

    fn load(&mut self, ctx: &EngineContext) -> EngineResult<()> {
        let dir = std::path::Path::new(ctx.model_dir);
        if !dir.is_dir() {
            return Err(EngineError::new(
                "model_not_found",
                format!("model_dir not found: {}", ctx.model_dir),
            ));
        }
        let threads = ctx
            .params
            .get("threads")
            .and_then(Value::as_u64)
            .map(|v| v.clamp(1, 16) as usize)
            .unwrap_or(4);
        let beam = ctx
            .params
            .get("beam")
            .and_then(Value::as_u64)
            .map(|v| v.clamp(1, 8) as usize)
            .unwrap_or(4);
        let model_file = Self::find_model_file(dir, ctx.model_id).ok_or_else(|| {
            EngineError::new(
                "model_not_found",
                format!("no .tzf model for `{}` in {}", ctx.model_id, ctx.model_dir),
            )
        })?;
        let vad_file = Self::find_vad(dir).ok_or_else(|| {
            EngineError::new(
                "model_not_found",
                format!("{DEFAULT_VAD_NAME} not found in {}", ctx.model_dir),
            )
        })?;
        let asr = std::fs::read(&model_file).map_err(|e| {
            EngineError::new(
                "model_load_failed",
                format!("read {}: {e}", model_file.display()),
            )
        })?;
        let vad = std::fs::read(&vad_file).map_err(|e| {
            EngineError::new(
                "model_load_failed",
                format!("read {}: {e}", vad_file.display()),
            )
        })?;
        let mut models = Models::load(tinyasr::Files {
            asr: &asr,
            vad: &vad,
        })
        .map_err(|e| EngineError::new("model_load_failed", format!("model load failed: {e}")))?;
        models.set_threads(threads);
        self.models = Some(Arc::new(models));
        self.threads = threads;
        self.beam = beam;
        Ok(())
    }

    fn start(&mut self, job: &JobContext, params: &Value) -> EngineResult<()> {
        let Some(models) = &self.models else {
            return Err(EngineError::new("invalid_state", "engine not loaded"));
        };
        if let Some(b) = params.get("beam").and_then(Value::as_u64) {
            self.beam = (b as usize).clamp(1, 8);
        }
        let lang = params
            .get("language")
            .and_then(Value::as_str)
            .unwrap_or("fa");
        if !matches!(lang, "fa" | "en") {
            return Err(EngineError::new(
                "invalid_input",
                format!("unsupported language `{lang}`"),
            ));
        }
        let decode_rtf = match params.get("decode_rtf").and_then(Value::as_f64) {
            Some(v) if (0.01..=1.0).contains(&v) => v as f32,
            Some(_) => {
                return Err(EngineError::new(
                    "invalid_input",
                    "decode_rtf must be in 0.01..=1.0",
                ));
            }
            None => 0.1,
        };
        let worker = Self::start_worker(
            Arc::clone(models),
            vec![lang.to_string()],
            self.beam,
            decode_rtf,
            job.clone(),
        );
        self.worker = Some(worker);
        Ok(())
    }

    fn audio(
        &mut self,
        job: &JobContext,
        pcm: &[f32],
        rate: u32,
        channels: u32,
    ) -> EngineResult<()> {
        if rate != SAMPLE_RATE {
            return Err(EngineError::new(
                "invalid_input",
                format!("tinyasr expects {SAMPLE_RATE} Hz, got {rate}"),
            ));
        }
        if channels != 1 {
            return Err(EngineError::new(
                "invalid_input",
                format!("tinyasr expects mono audio, got {channels} channels"),
            ));
        }
        let Some(worker) = &self.worker else {
            return Err(EngineError::new("invalid_state", "no active job"));
        };
        if job.is_cancelled() {
            return Ok(());
        }
        worker
            .tx
            .send(WorkerMsg::Audio(pcm.to_vec()))
            .map_err(|_| EngineError::new("internal", "tinyasr worker stopped unexpectedly"))?;
        Ok(())
    }

    fn text(&mut self, _job: &JobContext, _lang: Option<&str>, _text: &str) -> EngineResult<()> {
        Err(EngineError::new(
            "invalid_input",
            "tinyasr engine accepts audio input only",
        ))
    }

    fn file(&mut self, _job: &JobContext, _path: &str, _mime: Option<&str>) -> EngineResult<()> {
        Err(EngineError::new(
            "invalid_input",
            "tinyasr engine accepts audio input only",
        ))
    }

    fn end(&mut self, _job: &JobContext) -> EngineResult<()> {
        let Some(worker) = self.worker.take() else {
            return Err(EngineError::new("invalid_state", "no active job"));
        };
        let _ = worker.tx.send(WorkerMsg::End);
        drop(worker.tx);
        worker
            .handle
            .join()
            .map_err(|_| EngineError::new("internal", "tinyasr worker panicked"))?;
        Ok(())
    }

    fn cancel(&mut self, _job: &JobContext) -> EngineResult<()> {
        // Stop the worker without a final decode (it checks the job's cancel flag between audio
        // chunks and skips events), then join it so the next job starts clean.
        if let Some(worker) = self.worker.take() {
            let _ = worker.tx.send(WorkerMsg::Cancel);
            drop(worker.tx);
            let _ = worker.handle.join();
        }
        Ok(())
    }
}

fn main() {
    std::process::exit(run(TinyasrEngine::default()));
}
