//! Translate engine: tinytranslate (Engine Protocol v1).
//!
//! Models use the modular TinyTranslate `.ttpack` layout stored uncompressed in `model_dir`:
//! `core.ttpack` shared by all pairs, `<lang>.ttpack` embeddings per language,
//! `<lang>_in.ttpack` encoders and `<lang>_out.ttpack` decoders. The default model ships the
//! `fa`, `de` and `en` packs; other languages are downloadable manifest add-ons stored in the
//! same directory.
//!
//! Input: `text_in` payloads (concatenated in order).
//! Output: live `partial` messages with the translated text so far and a final `result` with
//! `{"text", "meta": {"source_lang", "target_lang", "beam", "threads", "model"}}`.
//! Cancel: the streaming loop checks the cancel flag at every decoding step.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use engine_sdk::engine::Result as EngineResult;
use engine_sdk::{Engine, EngineContext, EngineError, JobContext, run};
use serde_json::{Value, json};
use tinytranslate::{SharedCore, TranslateOptions, Translator};

const ENGINE_ID: &str = "tinytranslate";
const ENGINE_VERSION: &str = "0.1.0";
const CORE_FILE: &str = "core.ttpack";

const SPEAKER_FEMALE: u16 = 1 << 0;
const INFORMAL: u16 = 1 << 1;
const FORMAL: u16 = 1 << 2;
const PLURAL_YOU: u16 = 1 << 3;
const ADDRESSEE_FEMALE: u16 = 1 << 4;
const SPEAKER_MALE: u16 = 1 << 5;
const ADDRESSEE_MALE: u16 = 1 << 6;
const VARIANT_SHIFT: u16 = 7;

struct JobState {
    text: String,
    opts: TranslateOptions,
    source_lang: String,
    target_lang: String,
    beam: usize,
    threads: usize,
}

struct TinyTranslateEngine {
    model_id: Option<String>,
    model_dir: Option<PathBuf>,
    core: Option<Arc<SharedCore>>,
    lang_pair: Option<(String, String)>,
    translator: Option<Translator>,
    job: Option<JobState>,
}

impl Default for TinyTranslateEngine {
    fn default() -> Self {
        Self {
            model_id: None,
            model_dir: None,
            core: None,
            lang_pair: None,
            translator: None,
            job: None,
        }
    }
}

fn missing_language(lang: &str) -> EngineError {
    EngineError::new(
        "model_not_found",
        format!("بستهٔ زبان {lang} نصب نیست؛ از صفحه مدل‌ها دانلود کنید"),
    )
}

fn valid_lang_code(lang: &str) -> bool {
    !lang.is_empty()
        && lang.len() <= 32
        && lang
            .chars()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
}

fn string_param(params: &Value, key: &str, default: &str) -> String {
    params
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or(default)
        .trim()
        .to_string()
}

fn uint_param(params: &Value, key: &str, default: u64) -> u64 {
    params.get(key).and_then(Value::as_u64).unwrap_or(default)
}

fn number_param(params: &Value, key: &str, default: f64) -> f64 {
    params.get(key).and_then(Value::as_f64).unwrap_or(default)
}

fn bool_param(params: &Value, key: &str, default: bool) -> bool {
    params.get(key).and_then(Value::as_bool).unwrap_or(default)
}

fn language_pair(params: &Value) -> EngineResult<(String, String)> {
    let source = string_param(params, "source_lang", "fa").to_ascii_lowercase();
    let target = string_param(params, "target_lang", "en").to_ascii_lowercase();
    if !valid_lang_code(&source) {
        return Err(EngineError::new(
            "invalid_input",
            format!("invalid source_lang `{source}`"),
        ));
    }
    if !valid_lang_code(&target) {
        return Err(EngineError::new(
            "invalid_input",
            format!("invalid target_lang `{target}`"),
        ));
    }
    if source == target {
        return Err(EngineError::new(
            "invalid_input",
            "source_lang and target_lang must be different",
        ));
    }
    Ok((source, target))
}

fn threads_param(params: &Value) -> usize {
    uint_param(params, "threads", 4).clamp(1, 16) as usize
}

fn enum_param(params: &Value, key: &str, default: &str) -> String {
    string_param(params, key, default).to_ascii_lowercase()
}

fn translate_options(params: &Value) -> EngineResult<TranslateOptions> {
    let formality = match enum_param(params, "formality", "auto").as_str() {
        "auto" | "" => 0,
        "informal" => INFORMAL,
        "formal" => FORMAL,
        "plural_you" => PLURAL_YOU,
        other => {
            return Err(EngineError::new(
                "invalid_input",
                format!("unsupported formality `{other}`"),
            ));
        }
    };
    let speaker_gender = match enum_param(params, "speaker_gender", "auto").as_str() {
        "auto" | "" => 0,
        "female" => SPEAKER_FEMALE,
        "male" => SPEAKER_MALE,
        other => {
            return Err(EngineError::new(
                "invalid_input",
                format!("unsupported speaker_gender `{other}`"),
            ));
        }
    };
    let addressee_gender = match enum_param(params, "addressee_gender", "auto").as_str() {
        "auto" | "" => 0,
        "female" => ADDRESSEE_FEMALE,
        "male" => ADDRESSEE_MALE,
        other => {
            return Err(EngineError::new(
                "invalid_input",
                format!("unsupported addressee_gender `{other}`"),
            ));
        }
    };
    let variant = uint_param(params, "variant", 0).clamp(0, 7) as u16;
    let ctrl_mask =
        formality | speaker_gender | addressee_gender | ((variant & 0b111) << VARIANT_SHIFT);
    Ok(TranslateOptions {
        is_html: bool_param(params, "html", false),
        beam: uint_param(params, "beam", 4).clamp(1, 8) as usize,
        length_penalty: number_param(params, "length_penalty", 0.6).clamp(0.0, 2.0) as f32,
        max_tokens_per_chunk: uint_param(params, "max_tokens_per_chunk", 0).clamp(0, 512) as usize,
        ctrl_mask,
    })
}

fn check_language_files(dir: &Path, lang: &str, source: bool) -> EngineResult<()> {
    let part = if source {
        format!("{lang}_in.ttpack")
    } else {
        format!("{lang}_out.ttpack")
    };
    if !dir.join(format!("{lang}.ttpack")).is_file() || !dir.join(part).is_file() {
        return Err(missing_language(lang));
    }
    Ok(())
}

impl TinyTranslateEngine {
    fn ensure_translator(
        &mut self,
        source: &str,
        target: &str,
        threads: usize,
    ) -> EngineResult<()> {
        let dir = self
            .model_dir
            .clone()
            .ok_or_else(|| EngineError::new("invalid_state", "engine not loaded"))?;
        let core = self
            .core
            .clone()
            .ok_or_else(|| EngineError::new("invalid_state", "engine not loaded"))?;
        check_language_files(&dir, source, true)?;
        check_language_files(&dir, target, false)?;
        let pair = (source.to_string(), target.to_string());
        if self.lang_pair.as_ref() != Some(&pair) || self.translator.is_none() {
            let translator = Translator::load_with_core(
                core,
                dir.join(format!("{source}.ttpack")),
                dir.join(format!("{source}_in.ttpack")),
                dir.join(format!("{target}.ttpack")),
                dir.join(format!("{target}_out.ttpack")),
            )
            .map_err(|e| {
                EngineError::new(
                    "model_load_failed",
                    format!("could not load {source}->{target} language packs: {e}"),
                )
            })?;
            self.translator = Some(translator);
            self.lang_pair = Some(pair);
        }
        if let Some(translator) = &mut self.translator {
            translator.set_threads(threads.clamp(1, 16));
        }
        Ok(())
    }
}

impl Engine for TinyTranslateEngine {
    fn id(&self) -> &str {
        ENGINE_ID
    }

    fn version(&self) -> &str {
        ENGINE_VERSION
    }

    fn load(&mut self, ctx: &EngineContext) -> EngineResult<()> {
        let (source, target) = language_pair(ctx.params)?;
        let dir = Path::new(ctx.model_dir);
        if !dir.is_dir() {
            return Err(EngineError::new(
                "model_not_found",
                format!("model_dir not found: {}", ctx.model_dir),
            ));
        }
        let core_path = dir.join(CORE_FILE);
        if !core_path.is_file() {
            return Err(EngineError::new(
                "model_not_found",
                format!("{CORE_FILE} not found in {}", ctx.model_dir),
            ));
        }
        let same_dir = self.model_dir.as_deref() == Some(dir);
        if !same_dir || self.core.is_none() {
            let core = SharedCore::from_file(&core_path).map_err(|e| {
                EngineError::new("model_load_failed", format!("{CORE_FILE} load failed: {e}"))
            })?;
            self.core = Some(Arc::new(core));
            self.model_dir = Some(dir.to_path_buf());
            self.lang_pair = None;
            self.translator = None;
        }
        self.model_id = Some(ctx.model_id.to_string());
        let threads = threads_param(ctx.params);
        self.ensure_translator(&source, &target, threads)?;
        self.job = None;
        Ok(())
    }

    fn start(&mut self, _job: &JobContext, params: &Value) -> EngineResult<()> {
        // `load` may have been called with different params than the job: rebuild the pair
        // from the cached core and directory so start-time params are still honoured.
        let (source, target) = language_pair(params)?;
        let threads = threads_param(params);
        self.ensure_translator(&source, &target, threads)?;
        let opts = translate_options(params)?;
        let beam = opts.beam;
        self.job = Some(JobState {
            text: String::new(),
            opts,
            source_lang: source,
            target_lang: target,
            beam,
            threads,
        });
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
            "tinytranslate engine accepts text input only",
        ))
    }

    fn text(&mut self, _job: &JobContext, _lang: Option<&str>, text: &str) -> EngineResult<()> {
        let Some(state) = &mut self.job else {
            return Err(EngineError::new("invalid_state", "no active job"));
        };
        state.text.push_str(text);
        Ok(())
    }

    fn file(&mut self, _job: &JobContext, _path: &str, _mime: Option<&str>) -> EngineResult<()> {
        Err(EngineError::new(
            "invalid_input",
            "tinytranslate engine accepts text input only",
        ))
    }

    fn end(&mut self, job: &JobContext) -> EngineResult<()> {
        let Some(state) = self.job.take() else {
            return Err(EngineError::new("invalid_state", "no active job"));
        };
        let model = self.model_id.clone().unwrap_or_default();
        let Some(translator) = &self.translator else {
            return Err(EngineError::new("invalid_state", "engine not loaded"));
        };
        let mut session = translator.start_stream(&state.text, state.opts);
        let mut final_text = String::new();
        let mut last_partial = String::new();
        loop {
            if job.is_cancelled() {
                return Ok(());
            }
            let Some(current) = session.next_step() else {
                break;
            };
            final_text = current;
            if final_text != last_partial {
                if !job.partial("", &final_text) {
                    return Ok(());
                }
                last_partial = final_text.clone();
            }
        }
        if job.is_cancelled() {
            return Ok(());
        }
        job.progress(1.0, None);
        let result = json!({
            "text": final_text,
            "meta": {
                "source_lang": state.source_lang,
                "target_lang": state.target_lang,
                "beam": state.beam,
                "threads": state.threads,
                "model": model,
            }
        });
        job.result(&result.to_string());
        Ok(())
    }

    fn cancel(&mut self, _job: &JobContext) -> EngineResult<()> {
        self.job = None;
        Ok(())
    }
}

fn main() {
    std::process::exit(run(TinyTranslateEngine::default()));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn language_pair_defaults_and_validation() {
        assert_eq!(
            language_pair(&json!({})).unwrap(),
            ("fa".to_string(), "en".to_string())
        );
        assert_eq!(
            language_pair(&json!({"source_lang": "de", "target_lang": "fa"})).unwrap(),
            ("de".to_string(), "fa".to_string())
        );
        assert!(language_pair(&json!({"source_lang": "fa", "target_lang": "fa"})).is_err());
        assert!(language_pair(&json!({"source_lang": "../x"})).is_err());
        assert!(language_pair(&json!({"target_lang": "EN"})).is_err());
    }

    #[test]
    fn options_map_control_mask_and_decode_settings() {
        let opts = translate_options(&json!({
            "formality": "formal",
            "speaker_gender": "female",
            "addressee_gender": "male",
            "variant": 3,
            "beam": 2,
            "length_penalty": 1.25,
            "max_tokens_per_chunk": 64,
            "html": true
        }))
        .unwrap();
        assert!(opts.is_html);
        assert_eq!(opts.beam, 2);
        assert!((opts.length_penalty - 1.25).abs() < f32::EPSILON);
        assert_eq!(opts.max_tokens_per_chunk, 64);
        assert_eq!(opts.ctrl_mask & FORMAL, FORMAL);
        assert_eq!(opts.ctrl_mask & SPEAKER_FEMALE, SPEAKER_FEMALE);
        assert_eq!(opts.ctrl_mask & ADDRESSEE_MALE, ADDRESSEE_MALE);
        assert_eq!((opts.ctrl_mask >> VARIANT_SHIFT) & 0b111, 3);
        assert_eq!(opts.ctrl_mask & INFORMAL, 0);
    }

    #[test]
    fn rejects_unknown_enum_values() {
        assert!(translate_options(&json!({"formality": "bogus"})).is_err());
        assert!(translate_options(&json!({"speaker_gender": "bogus"})).is_err());
        assert!(translate_options(&json!({"addressee_gender": "bogus"})).is_err());
    }

    #[test]
    fn missing_language_error_mentions_models_page() {
        let err = missing_language("fr");
        assert_eq!(err.code, "model_not_found");
        assert!(err.message.contains("fr"));
        assert!(err.message.contains("مدل‌ها"));
    }

    #[test]
    fn checks_language_files_by_direction() {
        let dir = std::env::temp_dir().join(format!("tinytranslate-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("fa.ttpack"), b"x").unwrap();
        std::fs::write(dir.join("fa_in.ttpack"), b"x").unwrap();
        assert!(check_language_files(&dir, "fa", true).is_ok());
        assert!(check_language_files(&dir, "fa", false).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
