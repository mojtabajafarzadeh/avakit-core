//! Denoise engine: DPDFNet via `sherpa-onnx` 2.0.4 (Engine Protocol v1).
//!
//! `load`: `model_dir` must contain the DPDFNet ONNX model (`dpdfnet_baseline.onnx`, or any
//! `.onnx` file in the directory). load params:
//! - `threads` -> `num_threads` (default 4)
//! - `attenuation_limit_db` -> `dpdfnet.attenuation_limit_db` (default 0 disables it)
//! - `mode`: `"offline"` (default) uses `OfflineSpeechDenoiser` (best quality, needs the whole
//!   waveform); `"streaming"` uses `OnlineSpeechDenoiser` which denoises chunk by chunk and
//!   emits `audio_out` while audio is still arriving (PLAN card 12: live processing faster than
//!   real time) and flushes internal state in `end`.
//!
//! Input: `audio_in` frames of mono f32 PCM. The host decodes/resamples with ffmpeg.
//! Output: `audio_out` frame(s) of the denoised audio (f32 LE, sample rate from sherpa-onnx,
//! 16000 for dpdfnet_16khz) followed by a `result` with `meta.sample_rate`.

use std::path::Path;

use engine_sdk::engine::Result as EngineResult;
use engine_sdk::{Engine, EngineContext, EngineError, JobContext, run};
use serde_json::{Value, json};
use sherpa_onnx::{
    OfflineSpeechDenoiser, OfflineSpeechDenoiserConfig, OfflineSpeechDenoiserDpdfNetModelConfig,
    OfflineSpeechDenoiserModelConfig, OnlineSpeechDenoiser, OnlineSpeechDenoiserConfig,
};

const ENGINE_ID: &str = "dpdfnet";
const ENGINE_VERSION: &str = "0.1.0";
/// Maximum audio_out payload per frame: keep well below 8MB (2,000,000 samples ~ 8MB);
/// use 1,000,000 samples per frame (~4 MB, ~62.5 s at 16 kHz).
const AUDIO_OUT_CHUNK: usize = 1_000_000;

#[derive(Default, Clone, Copy, PartialEq, Eq)]
enum DenoiseMode {
    #[default]
    Offline,
    Streaming,
}

struct DpdfnetEngine {
    denoiser: Option<OfflineSpeechDenoiser>,
    online: Option<OnlineSpeechDenoiser>,
    mode: DenoiseMode,
    sample_rate: i32,
    audio: Vec<f32>,
    input_rate: u32,
    expected_rate: Option<u32>,
    out_samples: usize,
}

impl Default for DpdfnetEngine {
    fn default() -> Self {
        Self {
            denoiser: None,
            online: None,
            mode: DenoiseMode::Offline,
            sample_rate: 16000,
            audio: Vec::new(),
            input_rate: 0,
            expected_rate: None,
            out_samples: 0,
        }
    }
}

fn find_model(dir: &Path, model_id: &str) -> Option<std::path::PathBuf> {
    // Only the declared names are accepted: falling back to "any .onnx in the directory"
    // could silently load the wrong model. `dpdfnet_baseline.onnx` is the file of the manifest
    // model `baseline` only; any other model id must provide `<model_id>.onnx`.
    let candidate = dir.join(format!("{model_id}.onnx"));
    if candidate.is_file() {
        return Some(candidate);
    }
    if model_id == "baseline" {
        let baseline = dir.join("dpdfnet_baseline.onnx");
        if baseline.is_file() {
            return Some(baseline);
        }
    }
    None
}

impl Engine for DpdfnetEngine {
    fn id(&self) -> &str {
        ENGINE_ID
    }
    fn version(&self) -> &str {
        ENGINE_VERSION
    }
    fn output_rate(&self) -> Option<u32> {
        Some(self.sample_rate as u32)
    }
    fn load(&mut self, ctx: &EngineContext) -> EngineResult<()> {
        let dir = Path::new(ctx.model_dir);
        if !dir.is_dir() {
            return Err(EngineError::new(
                "model_not_found",
                format!("model_dir not found: {}", ctx.model_dir),
            ));
        }
        let model_path = find_model(dir, ctx.model_id).ok_or_else(|| {
            let expected = if ctx.model_id == "baseline" {
                "dpdfnet_baseline.onnx".to_string()
            } else {
                format!("{}.onnx", ctx.model_id)
            };
            EngineError::new(
                "model_not_found",
                format!("no `{expected}` in {}", ctx.model_dir),
            )
        })?;
        let threads = ctx
            .params
            .get("threads")
            .and_then(Value::as_u64)
            .map(|v| v.clamp(1, 16) as i32)
            .unwrap_or(4);
        let attenuation = ctx
            .params
            .get("attenuation_limit_db")
            .and_then(Value::as_f64)
            .unwrap_or(0.0)
            .clamp(0.0, 60.0) as f32;
        let mode = match ctx
            .params
            .get("mode")
            .and_then(Value::as_str)
            .unwrap_or("offline")
        {
            "offline" => DenoiseMode::Offline,
            "streaming" | "online" => DenoiseMode::Streaming,
            other => {
                return Err(EngineError::new(
                    "invalid_input",
                    format!("unknown denoise mode `{other}` (use `offline` or `streaming`)"),
                ));
            }
        };

        let model_cfg = OfflineSpeechDenoiserModelConfig {
            dpdfnet: OfflineSpeechDenoiserDpdfNetModelConfig {
                model: Some(model_path.display().to_string()),
                attenuation_limit_db: attenuation,
            },
            num_threads: threads,
            provider: Some("cpu".to_string()),
            ..Default::default()
        };

        // Build the new denoiser into locals and only replace the current one after it loaded:
        // a failed reload must keep the previously loaded model (the runtime stays in Loaded
        // state on a failed `load`, so dropping the old model here would desync it from host).
        let mut new_offline: Option<OfflineSpeechDenoiser> = None;
        let mut new_online: Option<OnlineSpeechDenoiser> = None;
        let new_rate: i32;
        match mode {
            DenoiseMode::Offline => {
                let config = OfflineSpeechDenoiserConfig { model: model_cfg };
                let denoiser = OfflineSpeechDenoiser::create(&config).ok_or_else(|| {
                    EngineError::new(
                        "model_load_failed",
                        format!(
                            "sherpa-onnx failed to load DPDFNet model {}",
                            model_path.display()
                        ),
                    )
                })?;
                let sr = denoiser.sample_rate();
                if sr <= 0 {
                    return Err(EngineError::new(
                        "model_load_failed",
                        format!("invalid sample rate reported by sherpa-onnx: {sr}"),
                    ));
                }
                new_rate = sr;
                new_offline = Some(denoiser);
            }
            DenoiseMode::Streaming => {
                let config = OnlineSpeechDenoiserConfig { model: model_cfg };
                let online = OnlineSpeechDenoiser::create(&config).ok_or_else(|| {
                    EngineError::new(
                        "model_load_failed",
                        format!(
                            "sherpa-onnx failed to load online DPDFNet model {}",
                            model_path.display()
                        ),
                    )
                })?;
                let sr = online.sample_rate();
                if sr <= 0 {
                    return Err(EngineError::new(
                        "model_load_failed",
                        format!("invalid sample rate reported by sherpa-onnx: {sr}"),
                    ));
                }
                new_rate = sr;
                new_online = Some(online);
            }
        }
        self.denoiser = new_offline;
        self.online = new_online;
        self.sample_rate = new_rate;
        self.mode = mode;
        Ok(())
    }
    fn start(&mut self, job: &JobContext, params: &Value) -> EngineResult<()> {
        if self.denoiser.is_none() && self.online.is_none() {
            return Err(EngineError::new("invalid_state", "engine not loaded"));
        }
        if job.is_cancelled() {
            return Ok(());
        }
        self.audio.clear();
        self.input_rate = 0;
        self.out_samples = 0;
        self.expected_rate = params.get("rate").and_then(Value::as_u64).map(|v| v as u32);
        if self.mode == DenoiseMode::Streaming
            && let Some(online) = &self.online
        {
            online.reset();
        }
        Ok(())
    }
    fn audio(
        &mut self,
        job: &JobContext,
        pcm: &[f32],
        rate: u32,
        channels: u32,
    ) -> EngineResult<()> {
        if self.denoiser.is_none() && self.online.is_none() {
            return Err(EngineError::new("invalid_state", "engine not loaded"));
        }
        if channels != 1 {
            return Err(EngineError::new(
                "invalid_input",
                format!("dpdfnet expects mono audio, got {channels} channels"),
            ));
        }
        // DPDFNet 16k model accepts exactly 16000 Hz input (sherpa-onnx checks the rate).
        if rate != self.sample_rate as u32 {
            return Err(EngineError::new(
                "invalid_input",
                format!("dpdfnet expects {} Hz input, got {rate}", self.sample_rate),
            ));
        }
        if let Some(exp) = self.expected_rate
            && exp != rate
        {
            return Err(EngineError::new(
                "invalid_input",
                format!("audio rate {rate} != job rate {exp}"),
            ));
        }
        self.input_rate = rate;
        if self.mode == DenoiseMode::Streaming {
            let Some(online) = &self.online else {
                return Err(EngineError::new(
                    "invalid_state",
                    "online denoiser not loaded",
                ));
            };
            if job.is_cancelled() {
                return Ok(());
            }
            let denoised = online.run(pcm, rate as i32);
            self.out_samples += denoised.samples.len();
            let out_rate = if denoised.sample_rate > 0 {
                denoised.sample_rate as u32
            } else {
                self.sample_rate as u32
            };
            for chunk in denoised.samples.chunks(AUDIO_OUT_CHUNK) {
                if job.is_cancelled() {
                    return Ok(());
                }
                job.audio_out(out_rate, 1, chunk);
            }
            return Ok(());
        }
        self.audio.extend_from_slice(pcm);
        // Hard cap to protect RAM: 30 minutes of 16 kHz audio = 28.8M samples (~115 MB f32).
        if self.audio.len() > 16_000 * 60 * 30 {
            return Err(EngineError::new(
                "invalid_input",
                "audio is longer than the 30 minute limit",
            ));
        }
        Ok(())
    }
    fn text(&mut self, _job: &JobContext, _lang: Option<&str>, _text: &str) -> EngineResult<()> {
        Err(EngineError::new(
            "invalid_input",
            "dpdfnet engine accepts audio input only",
        ))
    }
    fn file(&mut self, _job: &JobContext, _path: &str, _mime: Option<&str>) -> EngineResult<()> {
        Err(EngineError::new(
            "invalid_input",
            "dpdfnet engine accepts audio input only",
        ))
    }
    fn end(&mut self, job: &JobContext) -> EngineResult<()> {
        if job.is_cancelled() {
            return Ok(());
        }
        let rate = if self.input_rate == 0 {
            self.sample_rate as u32
        } else {
            self.input_rate
        };
        if self.mode == DenoiseMode::Streaming {
            let Some(online) = &self.online else {
                return Err(EngineError::new("invalid_state", "engine not loaded"));
            };
            let denoised = online.flush();
            if job.is_cancelled() {
                return Ok(());
            }
            let out_rate = if denoised.sample_rate > 0 {
                denoised.sample_rate as u32
            } else {
                self.sample_rate as u32
            };
            for chunk in denoised.samples.chunks(AUDIO_OUT_CHUNK) {
                if job.is_cancelled() {
                    return Ok(());
                }
                job.audio_out(out_rate, 1, chunk);
            }
            self.out_samples += denoised.samples.len();
            if self.out_samples == 0 {
                return Err(EngineError::new("invalid_input", "no audio received"));
            }
            let result = json!({
                "text": "",
                "segments": [],
                "lines": [],
                "meta": {
                    "sample_rate": out_rate,
                    "output_samples": self.out_samples,
                    "input_rate": rate,
                    "mode": "streaming",
                }
            });
            job.result(&result.to_string());
            return Ok(());
        }
        let Some(denoiser) = &self.denoiser else {
            return Err(EngineError::new("invalid_state", "engine not loaded"));
        };
        if self.audio.is_empty() {
            return Err(EngineError::new("invalid_input", "no audio received"));
        }
        let audio = std::mem::take(&mut self.audio);
        let denoised = denoiser.run(&audio, rate as i32);
        if job.is_cancelled() {
            return Ok(());
        }
        let out_rate = if denoised.sample_rate > 0 {
            denoised.sample_rate as u32
        } else {
            self.sample_rate as u32
        };
        for chunk in denoised.samples.chunks(AUDIO_OUT_CHUNK) {
            if job.is_cancelled() {
                return Ok(());
            }
            job.audio_out(out_rate, 1, chunk);
        }
        let result = json!({
            "text": "",
            "segments": [],
            "lines": [],
            "meta": {
                "sample_rate": out_rate,
                "input_samples": audio.len(),
                "output_samples": denoised.samples.len(),
                "input_rate": rate,
                "mode": "offline",
            }
        });
        job.result(&result.to_string());
        Ok(())
    }
}
fn main() {
    std::process::exit(run(DpdfnetEngine::default()));
}
