//! TTS engine: pokka (Engine Protocol v1) based on `pokka-core` 1.0.5.
//!
//! Models: `pokka-mini-q8` (default) / `pokka-q8` bundle directory. `model_dir` must be the
//! bundle root containing `config.json`, `model.safetensors`, `tokenizer-v5.json`,
//! `frontend-pin.json`, `assets/` and `voices/`. If `model_dir` itself is not a bundle, the
//! engine looks for `<model_dir>/<model_id>`.
//!
//! Input: `text_in` payloads (concatenated in order) and, for voice cloning, `audio_in` frames
//! of a short 24 kHz mono reference clip (`params.voice_clone` + `params.voice_consent`).
//! Output: `audio_out` frames (24 kHz mono f32 LE, chunked by pokka), then one `result` with
//! `text` and `meta.sample_rate = 24000`.
//!
//! Tuning: all `GenParams` fields (`temp`, `seed`, `eos_threshold`, `steps_after_eos`,
//! `min_steps_before_eos`, `max_steps`, `chunk_frames`) are read from the job params; `language`,
//! `voice` + `voice_variety` (voice preset/language + accent/variety for voice and the frontend
//! lexicon), `normalize` and `voice_clone`/`voice_consent` control the text and voice. `load`
//! reads `threads` and `q8_flow` (quantize dense flow matmuls to q8 in memory).
//!
//! Threads: pokka-core's global CPU pool (`rust/pokka-core/src/pool.rs::desired_workers`) reads
//! the `RAYON_NUM_THREADS` environment variable on first use (clamped 1..=64); there is no
//! public thread-count API. `load` sets it from `params.threads` (default 4) BEFORE any model
//! call, which is process-global and accepted because each engine is a separate process.
//! Cancellation: `stream_until` stops as soon as the on_chunk callback returns false, which it
//! does when the job's cancel flag is set.

use std::env;
use std::path::{Path, PathBuf};

use engine_sdk::engine::Result as EngineResult;
use engine_sdk::{Engine, EngineContext, EngineError, JobContext, run};
use pokka_core::mimi::MimiEncoder;
use pokka_core::{GenParams, PokkaFrontend, PokkaModel};
use serde_json::{Value, json};

const ENGINE_ID: &str = "pokka";
const ENGINE_VERSION: &str = "0.1.0";
const OUTPUT_RATE: u32 = 24_000;
const DEFAULT_THREADS: usize = 4;
const MAX_THREADS: usize = 16;
/// Reference clip limit (pokka/inference/tts.py: max_seconds = 5.0; one frame = 1920 samples).
const MAX_REFERENCE_SAMPLES: usize = 5 * 24_000;

struct PokkaEngine {
    model: Option<PokkaModel>,
    frontend: Option<PokkaFrontend>,
    bundle_dir: PathBuf,
    threads: usize,
    q8_flow: bool,
    text: String,
    lang: String,
    voice: String,
    voice_variety: String,
    params: GenParams,
    normalize: bool,
    voice_clone: bool,
    reference: Vec<f32>,
    mimi: Option<MimiEncoder>,
}

impl Default for PokkaEngine {
    fn default() -> Self {
        Self {
            model: None,
            frontend: None,
            bundle_dir: PathBuf::new(),
            threads: DEFAULT_THREADS,
            q8_flow: false,
            text: String::new(),
            lang: "fa".into(),
            voice: "fa".into(),
            voice_variety: String::new(),
            params: GenParams::default(),
            normalize: true,
            voice_clone: false,
            reference: Vec::new(),
            mimi: None,
        }
    }
}

fn set_pokka_threads(threads: usize) {
    let n = threads.clamp(1, MAX_THREADS);
    // pokka-core pool.rs reads RAYON_NUM_THREADS on first use. This process only runs one
    // engine, and no threads exist yet at load time, so changing the environment here is safe.
    unsafe {
        env::set_var("RAYON_NUM_THREADS", n.to_string());
    }
}

fn resolve_bundle_dir(model_dir: &Path, model_id: &str) -> Option<PathBuf> {
    if model_dir.join("model.safetensors").is_file() && model_dir.join("config.json").is_file() {
        return Some(model_dir.to_path_buf());
    }
    let nested = model_dir.join(model_id);
    if nested.join("model.safetensors").is_file() && nested.join("config.json").is_file() {
        return Some(nested);
    }
    None
}

impl Engine for PokkaEngine {
    fn id(&self) -> &str {
        ENGINE_ID
    }

    fn version(&self) -> &str {
        ENGINE_VERSION
    }

    fn output_rate(&self) -> Option<u32> {
        Some(OUTPUT_RATE)
    }

    fn load(&mut self, ctx: &EngineContext) -> EngineResult<()> {
        let threads = ctx
            .params
            .get("threads")
            .and_then(Value::as_u64)
            .map(|v| (v as usize).clamp(1, MAX_THREADS))
            .unwrap_or(DEFAULT_THREADS);
        // Must be set before the first pokka-core call (the pool is initialized lazily on first use,
        // but setting it first is the only guaranteed ordering).
        set_pokka_threads(threads);

        let model_dir = Path::new(ctx.model_dir);
        if !model_dir.is_dir() {
            return Err(EngineError::new(
                "model_not_found",
                format!("model_dir not found: {}", ctx.model_dir),
            ));
        }
        let bundle = resolve_bundle_dir(model_dir, ctx.model_id).ok_or_else(|| {
            EngineError::new(
                "model_not_found",
                format!(
                    "no pokka bundle (config.json + model.safetensors) in {} or {}/{}",
                    ctx.model_dir, ctx.model_dir, ctx.model_id
                ),
            )
        })?;
        let q8_flow = ctx
            .params
            .get("q8_flow")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let model = PokkaModel::from_dir(&bundle, q8_flow)
            .map_err(|e| EngineError::new("model_load_failed", e))?;
        let frontend = PokkaFrontend::from_bundle_dir(&bundle)
            .map_err(|e| EngineError::new("model_load_failed", e))?;
        self.model = Some(model);
        self.frontend = Some(frontend);
        self.bundle_dir = bundle;
        // The Mimi encoder is tied to the previous bundle's weights; reload it lazily on the
        // next voice-cloning job instead of reusing it with the new model.
        self.mimi = None;
        self.threads = threads;
        self.q8_flow = q8_flow;
        Ok(())
    }

    fn start(&mut self, _job: &JobContext, params: &Value) -> EngineResult<()> {
        if self.model.is_none() || self.frontend.is_none() {
            return Err(EngineError::new("invalid_state", "engine not loaded"));
        }
        let lang = params
            .get("language")
            .and_then(Value::as_str)
            .unwrap_or("fa")
            .to_string();
        if !matches!(lang.as_str(), "fa" | "en") {
            return Err(EngineError::new(
                "invalid_input",
                format!("unsupported language `{lang}`"),
            ));
        }
        let voice = params
            .get("voice")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|v| !v.is_empty())
            .unwrap_or("fa")
            .to_string();
        let mut gp = GenParams::default();
        if let Some(t) = params.get("temp").and_then(Value::as_f64) {
            if !(0.0..=1.5).contains(&t) {
                return Err(EngineError::new("invalid_input", "temp must be in 0..=1.5"));
            }
            gp.temp = t as f32;
        }
        if let Some(v) = params.get("eos_threshold").and_then(Value::as_f64) {
            if !(-10.0..=0.0).contains(&v) {
                return Err(EngineError::new(
                    "invalid_input",
                    "eos_threshold must be in -10..=0",
                ));
            }
            gp.eos_threshold = v as f32;
        }
        if let Some(v) = params.get("steps_after_eos").and_then(Value::as_u64) {
            if v > 16 {
                return Err(EngineError::new(
                    "invalid_input",
                    "steps_after_eos must be in 0..=16",
                ));
            }
            gp.steps_after_eos = v as usize;
        }
        if let Some(v) = params.get("min_steps_before_eos").and_then(Value::as_u64) {
            if v > 128 {
                return Err(EngineError::new(
                    "invalid_input",
                    "min_steps_before_eos must be in 0..=128",
                ));
            }
            gp.min_steps_before_eos = v as usize;
        }
        if let Some(v) = params.get("max_steps").and_then(Value::as_u64) {
            if !(16..=2000).contains(&v) {
                return Err(EngineError::new(
                    "invalid_input",
                    "max_steps must be in 16..=2000",
                ));
            }
            gp.max_steps = v as usize;
        }
        if let Some(v) = params.get("chunk_frames").and_then(Value::as_u64) {
            if !(1..=64).contains(&v) {
                return Err(EngineError::new(
                    "invalid_input",
                    "chunk_frames must be in 1..=64",
                ));
            }
            gp.chunk_frames = v as usize;
        }
        if let Some(seed) = params.get("seed").and_then(Value::as_u64) {
            gp.seed = seed;
        }
        let voice_variety = params
            .get("voice_variety")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        self.normalize = params
            .get("normalize")
            .and_then(Value::as_bool)
            .unwrap_or(true);
        let voice_clone = params
            .get("voice_clone")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let voice_consent = params
            .get("voice_consent")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        if voice_clone && !voice_consent {
            return Err(EngineError::new(
                "invalid_input",
                "voice cloning requires params.voice_consent=true (permission from the speaker)",
            ));
        }
        self.voice_clone = voice_clone;
        self.reference.clear();
        self.lang = lang;
        self.voice = voice;
        self.voice_variety = voice_variety;
        self.params = gp;
        self.text.clear();
        Ok(())
    }

    fn audio(
        &mut self,
        job: &JobContext,
        pcm: &[f32],
        rate: u32,
        channels: u32,
    ) -> EngineResult<()> {
        if !self.voice_clone {
            return Err(EngineError::new(
                "invalid_input",
                "audio input is only used as a voice reference when params.voice_clone=true",
            ));
        }
        if channels != 1 {
            return Err(EngineError::new(
                "invalid_input",
                format!("voice reference must be mono, got {channels} channels"),
            ));
        }
        if rate != OUTPUT_RATE {
            return Err(EngineError::new(
                "invalid_input",
                format!("voice reference must be {OUTPUT_RATE} Hz, got {rate} Hz"),
            ));
        }
        // Keep at most 5 seconds (the reference implementation truncates to max_seconds).
        if self.reference.len() < MAX_REFERENCE_SAMPLES {
            let remaining = MAX_REFERENCE_SAMPLES - self.reference.len();
            self.reference
                .extend_from_slice(&pcm[..pcm.len().min(remaining)]);
        }
        if job.is_cancelled() {
            return Ok(());
        }
        Ok(())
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
            "pokka engine accepts text input or audio (voice reference) input only",
        ))
    }

    fn end(&mut self, job: &JobContext) -> EngineResult<()> {
        let (Some(model), Some(frontend)) = (&self.model, &self.frontend) else {
            return Err(EngineError::new("invalid_state", "engine not loaded"));
        };
        if job.is_cancelled() {
            return Ok(());
        }
        let raw_text = self.text.trim().to_string();
        if raw_text.is_empty() {
            return Err(EngineError::new("invalid_input", "no text received"));
        }
        let spoken_text = if self.lang == "fa" && self.normalize {
            fa_text::normalize_for_tts(&raw_text)
        } else {
            raw_text.clone()
        };
        let variety = if self.voice_variety.is_empty() {
            None
        } else {
            Some(self.voice_variety.as_str())
        };
        let tokens = frontend.encode(&self.lang, &spoken_text, variety);
        if tokens.is_empty() {
            return Err(EngineError::new(
                "invalid_input",
                "text produced no tokens after normalization",
            ));
        }
        // Voice source: either a cloned voice encoded from the reference clip (MimiEncoder ->
        // one 32-dim latent per 80 ms frame) or a bundled preset resolved by id/language.
        let cloned: Option<(usize, Vec<f32>)> = if self.voice_clone {
            if self.reference.is_empty() {
                return Err(EngineError::new(
                    "invalid_input",
                    "voice_clone=true requires a 24 kHz mono audio reference clip",
                ));
            }
            if self.mimi.is_none() {
                let encoder = MimiEncoder::from_file(self.bundle_dir.join("model.safetensors"))
                    .map_err(|e| {
                        EngineError::new(
                            "model_load_failed",
                            format!("could not load Mimi encoder: {e}"),
                        )
                    })?;
                self.mimi = Some(encoder);
            }
            let encoder = self.mimi.as_ref().expect("mimi encoder was just loaded");
            let latents = encoder.encode(&self.reference).map_err(|e| {
                EngineError::new("invalid_input", format!("voice reference rejected: {e}"))
            })?;
            if latents.is_empty() || latents.len() % 32 != 0 {
                return Err(EngineError::new(
                    "model_load_failed",
                    "Mimi encoder returned an invalid latent shape",
                ));
            }
            Some((latents.len() / 32, latents))
        } else {
            None
        };
        let (voice_frames, voice_latents): (usize, &[f32]) = match &cloned {
            Some((frames, latents)) => (*frames, latents.as_slice()),
            None => model.resolve_voice(&self.voice, variety).map_err(|e| {
                EngineError::new(
                    "invalid_model",
                    format!("voice `{}` not available: {e}", self.voice),
                )
            })?,
        };

        let mut samples_total: usize = 0;
        {
            let out = &job;
            model.stream_until(
                &tokens,
                voice_latents,
                voice_frames,
                &self.params,
                None,
                |pcm: &[f32]| {
                    if out.is_cancelled() {
                        return false;
                    }
                    if !out.audio_out(OUTPUT_RATE, 1, pcm) {
                        return false;
                    }
                    samples_total += pcm.len();
                    true
                },
            );
        }
        if job.is_cancelled() {
            // runtime will emit the single `cancelled` terminal; no result is sent.
            return Ok(());
        }
        let result = json!({
            "text": spoken_text,
            "segments": [],
            "lines": [],
            "meta": {
                "sample_rate": OUTPUT_RATE,
                "language": self.lang,
                "voice": if self.voice_clone { "clone" } else { self.voice.as_str() },
                "voice_variety": self.voice_variety,
                "voice_clone": self.voice_clone,
                "voice_frames": voice_frames,
                "reference_samples": self.reference.len(),
                "samples": samples_total,
                "threads": self.threads,
                "q8_flow": self.q8_flow,
                "bundle": self.bundle_dir.display().to_string(),
            }
        });
        job.result(&result.to_string());
        Ok(())
    }
}

fn main() {
    std::process::exit(run(PokkaEngine::default()));
}
