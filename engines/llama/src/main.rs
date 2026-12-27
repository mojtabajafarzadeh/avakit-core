//! Summarize engine backed by built-in llama.cpp (`Engine Protocol v1`).
//!
//! Runs GGUF chat models locally through `llama-cpp-2` (the model is downloaded on demand from
//! the Models page and stored in `model_dir`). The initial prompt (`system_prompt`), generation
//! settings and attention budget are job params, usually saved as this engine's defaults.
//!
//! `load`: `model_dir` contains the GGUF file (`<model_id>.gguf` or the first `*.gguf`).
//! Input: `text_in` payloads (concatenated in order; the host splits texts over 8MB).
//! Output: one `result` with `{"text": summary, "meta": {"backend": "llama.cpp", ...}}`.
//! Live text: `partial` messages carry the tokens generated so far as provisional text.
//! Cancel: the token loop checks the cancel flag on every token, so cancel is acknowledged well
//! within the protocol's 5 second limit.

use std::num::NonZeroU32;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use engine_sdk::engine::{EngineError, Result as EngineResult};
use engine_sdk::{Engine, EngineContext, JobContext, run};
use llama_cpp_2::context::params::LlamaContextParams;
use llama_cpp_2::llama_backend::LlamaBackend;
use llama_cpp_2::llama_batch::LlamaBatch;
use llama_cpp_2::model::params::LlamaModelParams;
use llama_cpp_2::model::{LlamaChatMessage, LlamaChatTemplate, LlamaModel};
use llama_cpp_2::sampling::LlamaSampler;
use serde_json::{Value, json};

const ENGINE_ID: &str = "llama";
const ENGINE_VERSION: &str = "0.1.0";
const DEFAULT_CHUNK_CHARS: u64 = 4000;
/// Max tokens fed per decode call; prompts are fed in batches of this size.
const N_BATCH: usize = 512;
/// Minimum interval between live `partial` messages while generating.
const PARTIAL_INTERVAL: Duration = Duration::from_millis(200);

#[derive(Clone, Debug)]
struct Config {
    system_prompt: String,
    temperature: f64,
    top_p: f64,
    top_k: i32,
    repeat_penalty: f32,
    seed: u32,
    max_tokens: u64,
    chunk_chars: usize,
    context_size: u32,
    threads: i32,
    gpu_layers: u32,
}

impl Config {
    fn from_params(params: &Value) -> EngineResult<Self> {
        Ok(Self {
            system_prompt: str_param(params, "system_prompt").unwrap_or_default(),
            temperature: number_param(params, "temperature")
                .unwrap_or(0.3)
                .clamp(0.0, 2.0),
            top_p: number_param(params, "top_p").unwrap_or(0.9).clamp(0.0, 1.0),
            top_k: uint_param(params, "top_k").unwrap_or(40).min(1000) as i32,
            repeat_penalty: number_param(params, "repeat_penalty")
                .unwrap_or(1.1)
                .clamp(0.5, 2.0) as f32,
            seed: uint_param(params, "seed").unwrap_or(0).min(u32::MAX as u64) as u32,
            max_tokens: uint_param(params, "max_tokens")
                .unwrap_or(1024)
                .clamp(32, 8192),
            chunk_chars: uint_param(params, "chunk_chars")
                .unwrap_or(DEFAULT_CHUNK_CHARS)
                .clamp(500, 64_000) as usize,
            context_size: uint_param(params, "context_size")
                .unwrap_or(4096)
                .clamp(512, 32768) as u32,
            threads: uint_param(params, "threads").unwrap_or(4).clamp(1, 64) as i32,
            gpu_layers: uint_param(params, "gpu_layers").unwrap_or(0).min(999) as u32,
        })
    }
}

fn str_param(params: &Value, key: &str) -> Option<String> {
    params.get(key).and_then(Value::as_str).map(str::to_string)
}

fn number_param(params: &Value, key: &str) -> Option<f64> {
    params.get(key).and_then(Value::as_f64)
}

fn uint_param(params: &Value, key: &str) -> Option<u64> {
    params.get(key).and_then(Value::as_u64)
}

/// Find the GGUF model file inside `model_dir`: `<model_id>.gguf` when present, else the first
/// `*.gguf` file (sorted) — the manifest file name or an imported model's file.
fn resolve_model_file(dir: &Path, model_id: &str) -> Result<PathBuf, String> {
    if !dir.is_dir() {
        return Err(format!("model_dir not found: {}", dir.display()));
    }
    let exact = dir.join(format!("{model_id}.gguf"));
    if exact.is_file() {
        return Ok(exact);
    }
    let mut candidates: Vec<PathBuf> = std::fs::read_dir(dir)
        .map_err(|e| format!("could not read model_dir {}: {e}", dir.display()))?
        .filter_map(|entry| entry.ok().map(|e| e.path()))
        .filter(|p| {
            p.is_file()
                && p.extension()
                    .and_then(|e| e.to_str())
                    .is_some_and(|e| e.eq_ignore_ascii_case("gguf"))
        })
        .collect();
    candidates.sort();
    candidates.into_iter().next().ok_or_else(|| {
        format!(
            "no .gguf model file in {}; download the model on the Models page",
            dir.display()
        )
    })
}

/// Append token bytes to `out`, decoding valid UTF-8 and keeping an incomplete trailing sequence
/// in `pending` until the next token completes it.
fn append_utf8(pending: &mut Vec<u8>, piece: &[u8], out: &mut String) {
    pending.extend_from_slice(piece);
    loop {
        match std::str::from_utf8(pending) {
            Ok(text) => {
                out.push_str(text);
                pending.clear();
                return;
            }
            Err(e) => {
                let valid = e.valid_up_to();
                let error_len = e.error_len();
                if valid > 0 {
                    out.push_str(std::str::from_utf8(&pending[..valid]).expect("valid prefix"));
                    pending.drain(..valid);
                }
                match error_len {
                    None => return,
                    Some(invalid) => {
                        out.push('\u{FFFD}');
                        pending.drain(..invalid);
                    }
                }
            }
        }
    }
}

/// Holds the backend and the loaded model. Field order matters: the model must be dropped
/// before the backend it was loaded with.
struct LoadedModel {
    model: LlamaModel,
    backend: LlamaBackend,
    template: LlamaChatTemplate,
    path: PathBuf,
    context_size: u32,
    threads: i32,
    gpu_layers: u32,
}

impl LoadedModel {
    fn matches(&self, path: &Path, context_size: u32, threads: i32, gpu_layers: u32) -> bool {
        self.path == path
            && self.context_size == context_size
            && self.threads == threads
            && self.gpu_layers == gpu_layers
    }

    /// Run one chat completion for `user_prompt`, streaming provisional text via `partial`.
    /// Returns `Ok(None)` when the job was cancelled.
    fn generate(
        &self,
        config: &Config,
        user_prompt: &str,
        job: &JobContext,
    ) -> EngineResult<Option<String>> {
        let mut messages: Vec<LlamaChatMessage> = Vec::new();
        if !config.system_prompt.trim().is_empty() {
            messages.push(
                LlamaChatMessage::new("system".to_string(), config.system_prompt.clone()).map_err(
                    |e| EngineError::new("invalid_input", format!("invalid system prompt: {e}")),
                )?,
            );
        }
        messages.push(
            LlamaChatMessage::new("user".to_string(), user_prompt.to_string()).map_err(|e| {
                EngineError::new("invalid_input", format!("invalid input text: {e}"))
            })?,
        );
        let chat_prompt = self
            .model
            .apply_chat_template(&self.template, &messages, true)
            .map_err(|e| EngineError::new("internal", format!("chat template failed: {e}")))?;

        let vocab = self.model.vocab();
        let tokens = vocab.tokenize(chat_prompt.as_bytes(), true, true);
        let n_ctx = self.context_size;
        if tokens.is_empty() {
            return Err(EngineError::new("invalid_input", "no text received"));
        }
        if tokens.len() as u32 >= n_ctx {
            return Err(EngineError::new(
                "invalid_input",
                format!(
                    "input is longer than the model context ({} tokens > {n_ctx}); shorten the text or raise context_size / lower chunk_chars",
                    tokens.len()
                ),
            ));
        }
        let budget = n_ctx - tokens.len() as u32;
        let max_gen = (config.max_tokens as u32).min(budget);

        let ctx_params = LlamaContextParams::default()
            .with_n_ctx(NonZeroU32::new(n_ctx))
            .with_n_threads(self.threads)
            .with_n_threads_batch(self.threads)
            .with_n_batch(N_BATCH as u32)
            .with_n_ubatch(N_BATCH as u32);
        let mut ctx = self
            .model
            .new_context(&self.backend, ctx_params)
            .map_err(|e| EngineError::new("internal", format!("could not create context: {e}")))?;

        let mut batch = LlamaBatch::new(N_BATCH, 1);
        let mut pos = 0i32;
        let total_prompt = tokens.len();
        for (i, token) in tokens.iter().enumerate() {
            if job.is_cancelled() {
                return Ok(None);
            }
            let is_last = i == total_prompt - 1;
            batch
                .add(*token, pos, &[0], is_last)
                .map_err(|e| EngineError::new("internal", format!("batch add failed: {e}")))?;
            pos += 1;
            if batch.n_tokens() as usize == N_BATCH || is_last {
                ctx.decode(&mut batch).map_err(|e| {
                    EngineError::new("internal", format!("prompt decode failed: {e}"))
                })?;
                batch.clear();
            }
        }

        let mut samplers = vec![LlamaSampler::penalties(
            vocab.n_tokens(),
            64,
            config.repeat_penalty,
            0.0,
            0.0,
        )];
        if config.top_k > 0 {
            samplers.push(LlamaSampler::top_k(config.top_k));
        }
        if config.top_p < 1.0 {
            samplers.push(LlamaSampler::top_p(config.top_p as f32, 1));
        }
        if config.temperature <= 0.0 {
            samplers.push(LlamaSampler::greedy());
        } else {
            samplers.push(LlamaSampler::temp(config.temperature as f32));
            samplers.push(LlamaSampler::dist(config.seed));
        }
        let mut sampler = LlamaSampler::chain_simple(samplers);

        let mut generated = String::new();
        let mut pending: Vec<u8> = Vec::new();
        let mut last_partial = Instant::now();
        for _ in 0..max_gen {
            if job.is_cancelled() {
                return Ok(None);
            }
            let token = sampler.sample(&ctx, -1);
            if vocab.is_eog(token) {
                break;
            }
            sampler.accept(token);
            append_utf8(
                &mut pending,
                &vocab.token_to_piece(token, false, None),
                &mut generated,
            );
            batch
                .add(token, pos, &[0], true)
                .map_err(|e| EngineError::new("internal", format!("batch add failed: {e}")))?;
            pos += 1;
            ctx.decode(&mut batch)
                .map_err(|e| EngineError::new("internal", format!("decode failed: {e}")))?;
            batch.clear();
            if last_partial.elapsed() >= PARTIAL_INTERVAL {
                let provisional = generated.trim();
                if !provisional.is_empty() && !job.partial("", provisional) {
                    return Ok(None);
                }
                last_partial = Instant::now();
            }
        }
        if !pending.is_empty() {
            generated.push_str(&String::from_utf8_lossy(&pending));
        }
        Ok(Some(generated))
    }
}

#[derive(Default)]
struct LlamaEngine {
    loaded: Option<LoadedModel>,
    model_path: Option<PathBuf>,
    model_id: String,
    config: Option<Config>,
    text: String,
}

impl LlamaEngine {
    /// Load (or reuse) the GGUF model at `path` for the given load-time settings.
    fn ensure_model(
        &mut self,
        path: &Path,
        context_size: u32,
        threads: i32,
        gpu_layers: u32,
    ) -> EngineResult<()> {
        if let Some(loaded) = &self.loaded
            && loaded.matches(path, context_size, threads, gpu_layers)
        {
            return Ok(());
        }
        // Drop the previous model (and its backend) before initializing a new backend.
        self.loaded = None;
        let mut backend = LlamaBackend::init().map_err(|e| {
            EngineError::new(
                "model_load_failed",
                format!("llama backend init failed: {e}"),
            )
        })?;
        backend.void_logs();
        let model_params = LlamaModelParams::default().with_n_gpu_layers(gpu_layers);
        let model = LlamaModel::load_from_file(&backend, path, &model_params).map_err(|e| {
            EngineError::new(
                "model_load_failed",
                format!("could not load {}: {e}", path.display()),
            )
        })?;
        let template = match model.chat_template(None) {
            Ok(t) => t,
            Err(_) => LlamaChatTemplate::new("chatml").map_err(|e| {
                EngineError::new("model_load_failed", format!("invalid chat template: {e}"))
            })?,
        };
        self.loaded = Some(LoadedModel {
            model,
            backend,
            template,
            path: path.to_path_buf(),
            context_size,
            threads,
            gpu_layers,
        });
        Ok(())
    }
}

impl Engine for LlamaEngine {
    fn id(&self) -> &str {
        ENGINE_ID
    }

    fn version(&self) -> &str {
        ENGINE_VERSION
    }

    fn load(&mut self, ctx: &EngineContext) -> EngineResult<()> {
        let path = resolve_model_file(Path::new(ctx.model_dir), ctx.model_id)
            .map_err(|msg| EngineError::new("model_not_found", msg))?;
        let config = Config::from_params(ctx.params)?;
        self.ensure_model(
            &path,
            config.context_size,
            config.threads,
            config.gpu_layers,
        )?;
        self.model_path = Some(path);
        self.model_id = ctx.model_id.to_string();
        self.text.clear();
        Ok(())
    }

    fn start(&mut self, _job: &JobContext, params: &Value) -> EngineResult<()> {
        let config = Config::from_params(params)?;
        let Some(path) = self.model_path.clone() else {
            return Err(EngineError::new("invalid_state", "engine not loaded"));
        };
        self.ensure_model(
            &path,
            config.context_size,
            config.threads,
            config.gpu_layers,
        )?;
        self.config = Some(config);
        self.text.clear();
        Ok(())
    }

    fn audio(
        &mut self,
        _job: &JobContext,
        _pcm: &[f32],
        _rate: u32,
        _channels: u32,
    ) -> EngineResult<()> {
        Err(EngineError::new(
            "invalid_input",
            "llama engine accepts text input only",
        ))
    }

    fn text(&mut self, job: &JobContext, _lang: Option<&str>, text: &str) -> EngineResult<()> {
        if job.is_cancelled() {
            return Ok(());
        }
        self.text.push_str(text);
        Ok(())
    }

    fn file(&mut self, _job: &JobContext, _path: &str, _mime: Option<&str>) -> EngineResult<()> {
        Err(EngineError::new(
            "invalid_input",
            "llama engine accepts text input only",
        ))
    }

    fn end(&mut self, job: &JobContext) -> EngineResult<()> {
        let config = self
            .config
            .clone()
            .ok_or_else(|| EngineError::new("invalid_state", "engine not loaded"))?;
        let text = std::mem::take(&mut self.text);
        if text.trim().is_empty() {
            return Err(EngineError::new("invalid_input", "no text received"));
        }
        if job.is_cancelled() {
            return Ok(());
        }
        let loaded = self
            .loaded
            .as_ref()
            .ok_or_else(|| EngineError::new("invalid_state", "engine not loaded"))?;
        let chunks = summarize_common::chunk_text(&text, config.chunk_chars).len();
        let result = summarize_common::summarize_text(
            &text,
            config.chunk_chars,
            |prompt| loaded.generate(&config, prompt, job),
            |done, total| {
                if total > 0 {
                    job.progress(
                        done as f32 / total as f32,
                        Some(&format!("بخش {done} از {total}")),
                    );
                }
            },
        )?;
        let Some(summary) = result else {
            // Cancelled: the runtime emits the single `cancelled` terminal message.
            return Ok(());
        };
        if job.is_cancelled() {
            return Ok(());
        }
        let payload = json!({
            "text": summary,
            "segments": [],
            "lines": [],
            "meta": {
                "backend": "llama.cpp",
                "model_id": self.model_id,
                "model_file": loaded
                    .path
                    .file_name()
                    .and_then(|n| n.to_str())
                    .unwrap_or(""),
                "chunks": chunks,
                "context_size": loaded.context_size,
                "threads": loaded.threads,
                "gpu_layers": loaded.gpu_layers,
            }
        });
        job.progress(1.0, None);
        job.result(&payload.to_string());
        Ok(())
    }

    fn cancel(&mut self, _job: &JobContext) -> EngineResult<()> {
        Ok(())
    }
}

fn main() {
    std::process::exit(run(LlamaEngine::default()));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_defaults_and_clamps() {
        let c = Config::from_params(&json!({})).unwrap();
        assert_eq!(c.temperature, 0.3);
        assert_eq!(c.top_p, 0.9);
        assert_eq!(c.top_k, 40);
        assert_eq!(c.max_tokens, 1024);
        assert_eq!(c.chunk_chars, 4000);
        assert_eq!(c.context_size, 4096);
        assert_eq!(c.threads, 4);
        assert_eq!(c.gpu_layers, 0);
        assert_eq!(c.seed, 0);
        let c = Config::from_params(&json!({
            "temperature": 5.0,
            "threads": 0,
            "context_size": 100,
            "max_tokens": 1,
            "chunk_chars": 10,
            "gpu_layers": 5000
        }))
        .unwrap();
        assert_eq!(c.temperature, 2.0);
        assert_eq!(c.threads, 1);
        assert_eq!(c.context_size, 512);
        assert_eq!(c.max_tokens, 32);
        assert_eq!(c.chunk_chars, 500);
        assert_eq!(c.gpu_layers, 999);
    }

    #[test]
    fn resolve_model_file_prefers_named_and_falls_back() {
        let dir = std::env::temp_dir().join(format!(
            "avakit-llama-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let err = resolve_model_file(&dir, "m").unwrap_err();
        assert!(err.contains("no .gguf"), "{err}");
        let other = dir.join("b.gguf");
        std::fs::write(&other, b"not a real model").unwrap();
        assert_eq!(resolve_model_file(&dir, "m").unwrap(), other);
        let named = dir.join("m.gguf");
        std::fs::write(&named, b"not a real model").unwrap();
        assert_eq!(resolve_model_file(&dir, "m").unwrap(), named);
        let missing = resolve_model_file(&dir.join("nope"), "m").unwrap_err();
        assert!(missing.contains("model_dir not found"), "{missing}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn append_utf8_handles_split_multibyte_tokens() {
        let mut out = String::new();
        let mut pending = Vec::new();
        let bytes = "سلام".as_bytes();
        append_utf8(&mut pending, &bytes[..1], &mut out);
        assert_eq!(out, "");
        append_utf8(&mut pending, &bytes[1..4], &mut out);
        assert_eq!(out, "سل");
        append_utf8(&mut pending, &bytes[4..7], &mut out);
        assert_eq!(out, "سلا");
        append_utf8(&mut pending, &bytes[7..], &mut out);
        assert_eq!(out, "سلام");
        assert!(pending.is_empty());
        append_utf8(&mut pending, &[0xff], &mut out);
        assert!(out.ends_with('\u{FFFD}'));
    }
}
