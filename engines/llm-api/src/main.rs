//! Summarize engine backed by any OpenAI-compatible `/chat/completions` API (`Engine Protocol v1`).
//!
//! Works with a local OpenAI-compatible server (Ollama, llama.cpp server, LM Studio, …) and with
//! remote OpenAI-compatible APIs alike: `base_url`, `model_name` and an optional `api_key` are
//! job params (usually saved as this engine's defaults), together with the initial system prompt
//! (`system_prompt`) and generation settings.
//!
//! Input: `text_in` payloads (concatenated in order; the host splits texts over 8MB).
//! Output: one `result` with `{"text": summary, "meta": {"backend", "model", "chunks", "base_url"}}`.
//! The HTTP request runs in a worker thread while the inference thread waits on a channel with a
//! 100ms timeout, so `cancel` is acknowledged well within the protocol's 5 second limit.

use std::sync::mpsc;
use std::time::Duration;

use engine_sdk::engine::{EngineError, Result as EngineResult};
use engine_sdk::{Engine, EngineContext, JobContext, run};
use serde_json::{Value, json};

const ENGINE_ID: &str = "llm-api";
const ENGINE_VERSION: &str = "0.1.0";
const DEFAULT_BASE_URL: &str = "http://127.0.0.1:11434/v1";
const DEFAULT_CHUNK_CHARS: u64 = 6000;

#[derive(Clone, Debug)]
struct Config {
    base_url: String,
    model_name: String,
    api_key: String,
    system_prompt: String,
    temperature: f64,
    top_p: f64,
    max_tokens: u64,
    chunk_chars: usize,
    timeout: Duration,
}

impl Config {
    fn from_params(params: &Value) -> EngineResult<Self> {
        let raw_base =
            str_param(params, "base_url").unwrap_or_else(|| DEFAULT_BASE_URL.to_string());
        let base_url = raw_base.trim().trim_end_matches('/').to_string();
        let has_scheme = base_url.starts_with("http://") || base_url.starts_with("https://");
        if !has_scheme || base_url.len() <= 7 {
            return Err(EngineError::new(
                "invalid_input",
                "base_url must start with http:// or https://",
            ));
        }
        let model_name = str_param(params, "model_name")
            .unwrap_or_default()
            .trim()
            .to_string();
        if model_name.is_empty() {
            return Err(EngineError::new(
                "invalid_input",
                "model_name is empty; set the model name in the summarize settings (and save it as default)",
            ));
        }
        let temperature = number_param(params, "temperature")
            .unwrap_or(0.3)
            .clamp(0.0, 2.0);
        let top_p = number_param(params, "top_p").unwrap_or(0.9).clamp(0.0, 1.0);
        let max_tokens = uint_param(params, "max_tokens")
            .unwrap_or(1024)
            .clamp(16, 8192);
        let chunk_chars = uint_param(params, "chunk_chars")
            .unwrap_or(DEFAULT_CHUNK_CHARS)
            .clamp(500, 64_000) as usize;
        let timeout_s = uint_param(params, "timeout_seconds")
            .unwrap_or(120)
            .clamp(5, 1800);
        Ok(Self {
            base_url,
            model_name,
            api_key: str_param(params, "api_key").unwrap_or_default(),
            system_prompt: str_param(params, "system_prompt").unwrap_or_default(),
            temperature,
            top_p,
            max_tokens,
            chunk_chars,
            timeout: Duration::from_secs(timeout_s),
        })
    }

    fn request_body(&self, user_prompt: &str) -> Value {
        let mut messages = Vec::new();
        if !self.system_prompt.trim().is_empty() {
            messages.push(json!({"role": "system", "content": self.system_prompt}));
        }
        messages.push(json!({"role": "user", "content": user_prompt}));
        json!({
            "model": self.model_name,
            "messages": messages,
            "temperature": self.temperature,
            "top_p": self.top_p,
            "max_tokens": self.max_tokens,
            "stream": false,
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

fn parse_response(body: &str) -> EngineResult<String> {
    let value: Value = serde_json::from_str(body)
        .map_err(|e| EngineError::new("internal", format!("API response is not JSON: {e}")))?;
    if let Some(err) = value.get("error") {
        let message = err
            .get("message")
            .and_then(Value::as_str)
            .unwrap_or("API error");
        return Err(EngineError::new(
            "internal",
            format!("API error: {message}"),
        ));
    }
    let content = value
        .get("choices")
        .and_then(Value::as_array)
        .and_then(|choices| choices.first())
        .and_then(|choice| choice.get("message"))
        .and_then(|message| message.get("content"))
        .and_then(Value::as_str)
        .ok_or_else(|| {
            EngineError::new("internal", "API response has no choices[0].message.content")
        })?;
    let content = content.trim();
    if content.is_empty() {
        return Err(EngineError::new(
            "internal",
            "API returned an empty summary",
        ));
    }
    Ok(content.to_string())
}

fn http_chat(config: &Config, user_prompt: &str) -> EngineResult<String> {
    let url = format!("{}/chat/completions", config.base_url);
    let body = config.request_body(user_prompt).to_string();
    let ureq_config = ureq::Agent::config_builder()
        .timeout_global(Some(config.timeout))
        .http_status_as_error(false)
        .build();
    let agent: ureq::Agent = ureq_config.into();
    let mut request = agent
        .post(url.as_str())
        .header("Content-Type", "application/json");
    if !config.api_key.trim().is_empty() {
        let auth = format!("Bearer {}", config.api_key.trim());
        request = request.header("Authorization", auth.as_str());
    }
    let mut response = request.send(body).map_err(|e| {
        let message = e.to_string();
        if matches!(e, ureq::Error::Timeout(_)) {
            EngineError::new("timeout", format!("API request timed out: {message}"))
        } else {
            EngineError::new("internal", format!("API request failed: {message}"))
        }
    })?;
    let status = response.status().as_u16();
    let text = response
        .body_mut()
        .read_to_string()
        .map_err(|e| EngineError::new("internal", format!("could not read API response: {e}")))?;
    if !(200..300).contains(&status) {
        let snippet: String = text.chars().take(400).collect();
        return Err(EngineError::new(
            "internal",
            format!("API returned HTTP {status}: {snippet}"),
        ));
    }
    parse_response(&text)
}

/// Run one HTTP request on a worker thread and wait for it while polling the cancel flag.
fn request_cancellable(
    config: &Config,
    user_prompt: &str,
    job: &JobContext,
) -> EngineResult<Option<String>> {
    let (tx, rx) = mpsc::channel::<EngineResult<String>>();
    let config = config.clone();
    let prompt = user_prompt.to_string();
    std::thread::spawn(move || {
        let _ = tx.send(http_chat(&config, &prompt));
    });
    loop {
        if job.is_cancelled() {
            return Ok(None);
        }
        match rx.recv_timeout(Duration::from_millis(100)) {
            Ok(result) => return result.map(Some),
            Err(mpsc::RecvTimeoutError::Timeout) => continue,
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                return Err(EngineError::new(
                    "internal",
                    "request thread ended without a result",
                ));
            }
        }
    }
}

#[derive(Default)]
struct LlmApiEngine {
    config: Option<Config>,
    text: String,
}

impl Engine for LlmApiEngine {
    fn id(&self) -> &str {
        ENGINE_ID
    }

    fn version(&self) -> &str {
        ENGINE_VERSION
    }

    fn load(&mut self, ctx: &EngineContext) -> EngineResult<()> {
        self.config = Some(Config::from_params(ctx.params)?);
        Ok(())
    }

    fn start(&mut self, _job: &JobContext, params: &Value) -> EngineResult<()> {
        self.config = Some(Config::from_params(params)?);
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
            "llm-api engine accepts text input only",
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
            "llm-api engine accepts text input only",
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
        let chunks = summarize_common::chunk_text(&text, config.chunk_chars).len();
        let result = summarize_common::summarize_text(
            &text,
            config.chunk_chars,
            |prompt| request_cancellable(&config, prompt, job),
            |done, total| {
                if total > 0 {
                    job.progress(
                        done as f32 / total as f32,
                        Some(&format!("درخواست {done} از {total}")),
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
                "backend": "openai-compatible",
                "model": config.model_name,
                "chunks": chunks,
                "base_url": config.base_url,
            }
        });
        job.result(&payload.to_string());
        Ok(())
    }

    fn cancel(&mut self, _job: &JobContext) -> EngineResult<()> {
        Ok(())
    }
}

fn main() {
    std::process::exit(run(LlmApiEngine::default()));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn config_requires_model_name() {
        let err =
            Config::from_params(&json!({"base_url": "http://127.0.0.1:11434/v1"})).unwrap_err();
        assert_eq!(err.code, "invalid_input");
        let err =
            Config::from_params(&json!({"base_url": "ftp://x", "model_name": "m"})).unwrap_err();
        assert_eq!(err.code, "invalid_input");
    }

    #[test]
    fn request_body_has_system_and_user_messages() {
        let config = Config::from_params(&json!({
            "model_name": "qwen2.5:1.5b",
            "system_prompt": "خلاصه کن",
            "temperature": 0.2,
            "max_tokens": 256
        }))
        .unwrap();
        let body = config.request_body("متن ورودی");
        assert_eq!(body["model"], "qwen2.5:1.5b");
        assert_eq!(body["messages"][0]["role"], "system");
        assert_eq!(body["messages"][0]["content"], "خلاصه کن");
        assert_eq!(body["messages"][1]["role"], "user");
        assert_eq!(body["messages"][1]["content"], "متن ورودی");
        assert_eq!(body["temperature"], 0.2);
        assert_eq!(body["max_tokens"], 256);
        assert_eq!(body["stream"], json!(false));
    }

    #[test]
    fn request_body_omits_empty_system_prompt() {
        let config =
            Config::from_params(&json!({"model_name": "m", "system_prompt": "  "})).unwrap();
        let body = config.request_body("x");
        assert_eq!(body["messages"].as_array().unwrap().len(), 1);
        assert_eq!(body["messages"][0]["role"], "user");
    }

    #[test]
    fn parse_response_reads_content_and_errors() {
        let body = r#"{"choices":[{"message":{"role":"assistant","content":"  خلاصه  "}}]}"#;
        assert_eq!(parse_response(body).unwrap(), "خلاصه");
        let api_err = r#"{"error":{"message":"bad model"}}"#;
        let err = parse_response(api_err).unwrap_err();
        assert!(err.message.contains("bad model"));
        let empty = r#"{"choices":[]}"#;
        assert_eq!(parse_response(empty).unwrap_err().code, "internal");
        assert_eq!(parse_response("not json").unwrap_err().code, "internal");
    }
}
