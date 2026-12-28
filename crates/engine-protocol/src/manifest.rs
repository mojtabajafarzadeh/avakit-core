//! `engine.json` manifest model (`docs/architecture.md` §۹، `docs/add-engine.md` §۱).

use serde::{Deserialize, Serialize};

/// Top-level engine manifest.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EngineManifest {
    pub protocol: u32,
    pub id: String,
    pub version: String,
    pub kind: String,
    pub exec: String,
    #[serde(default)]
    pub accepts: Vec<serde_json::Value>,
    #[serde(default)]
    pub produces: Vec<String>,
    #[serde(default)]
    pub streaming: bool,
    #[serde(default)]
    pub languages: Vec<String>,
    #[serde(default)]
    pub models: Vec<EngineModel>,
    #[serde(default)]
    pub params: std::collections::BTreeMap<String, EngineParam>,
    /// Optional declarative support for user-defined API models (no files on disk).
    #[serde(default)]
    pub api_model: Option<ApiModelConfig>,
}

/// Declarative support for user-defined API models: the listed manifest params configure one
/// model (for example `base_url`, `model_name`, `api_key`), stored per model and merged into the
/// job params when that model is selected.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ApiModelConfig {
    pub params: Vec<String>,
    #[serde(default)]
    pub required: Vec<String>,
    #[serde(default)]
    pub id_from: Option<String>,
    #[serde(default)]
    pub url_param: Option<String>,
}

/// One model entry in a manifest.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EngineModel {
    pub id: String,
    #[serde(default)]
    pub default: bool,
    #[serde(default)]
    pub files: Vec<ModelFile>,
    #[serde(default)]
    pub license: Option<String>,
    #[serde(default)]
    pub commercial_use: Option<bool>,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub description: Option<String>,
}

/// One downloadable/importable model file.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ModelFile {
    pub name: String,
    #[serde(default)]
    pub url: Option<String>,
    #[serde(default)]
    pub sha256: Option<String>,
    #[serde(default)]
    pub size: Option<u64>,
    #[serde(default)]
    pub uncompressed_sha256: Option<String>,
    #[serde(default)]
    pub uncompressed_size: Option<u64>,
    /// Git blob sha1 for small non-LFS files (Hugging Face tree API); optional, host-only.
    #[serde(default)]
    pub git_sha1: Option<String>,
}

/// Type of a parameter in `manifest.params`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ParamType {
    Integer,
    Number,
    String,
    Boolean,
    Enum,
}

/// Suggestion source for a string param: values extracted from the selected model's file names
/// (`{"from":"model_files","prefix":"voices/presets/","suffix":".safetensors"}`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ParamChoicesFrom {
    pub from: String,
    #[serde(default)]
    pub prefix: Option<String>,
    #[serde(default)]
    pub suffix: Option<String>,
}

/// One parameter schema entry. UI builds the form from this.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EngineParam {
    #[serde(rename = "type")]
    pub param_type: ParamType,
    #[serde(default)]
    pub default: Option<serde_json::Value>,
    #[serde(default)]
    pub min: Option<f64>,
    #[serde(default)]
    pub max: Option<f64>,
    #[serde(default)]
    pub options: Option<Vec<serde_json::Value>>,
    /// Human label for the UI (`label` is preferred over the host/UI fallback map).
    #[serde(default)]
    pub label: Option<String>,
    #[serde(default)]
    pub description: Option<String>,
    /// Specialized tuning knobs are shown under a collapsed "more settings" section.
    #[serde(default)]
    pub advanced: bool,
    /// Multi-line string params are rendered as a textarea in the UI.
    #[serde(default)]
    pub multiline: bool,
    /// Secret string params are rendered as password inputs and masked in job/artifact output.
    #[serde(default)]
    pub secret: bool,
    /// Optional suggestions derived from the selected model's files.
    #[serde(default)]
    pub choices_from: Option<ParamChoicesFrom>,
}

/// True for a non-empty relative path using `/` separators with no `.`, `..`, `\\`, `:` or
/// control characters (model file names may contain subdirectories such as `voices/voices.json`).
pub fn is_safe_relative_name(name: &str) -> bool {
    if name.is_empty() || name.len() > 512 {
        return false;
    }
    if name.starts_with('/')
        || name.contains('\\')
        || name.contains(':')
        || name.chars().any(|c| (c as u32) < 0x20)
    {
        return false;
    }
    name.split('/').all(|p| !matches!(p, "" | "." | ".."))
}

#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum ManifestError {
    #[error("invalid JSON: {0}")]
    Json(String),
    #[error("unsupported protocol version: {0} (expected 1)")]
    Protocol(u32),
    #[error("invalid field: {0}")]
    Invalid(String),
}

impl EngineManifest {
    /// Parse and validate an `engine.json` document.
    pub fn from_json_str(s: &str) -> Result<EngineManifest, ManifestError> {
        let m: EngineManifest =
            serde_json::from_str(s).map_err(|e| ManifestError::Json(e.to_string()))?;
        m.validate()?;
        Ok(m)
    }

    /// Validate manifest rules: protocol == 1, id `[a-z0-9-]+`, kind in
    /// `stt|tts|denoise|ocr|summarize`, exec relative file name (no path separators).
    pub fn validate(&self) -> Result<(), ManifestError> {
        if self.protocol != 1 {
            return Err(ManifestError::Protocol(self.protocol));
        }
        if self.id.is_empty()
            || !self
                .id
                .chars()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
        {
            return Err(ManifestError::Invalid(format!("bad id `{}`", self.id)));
        }
        if !matches!(
            self.kind.as_str(),
            "stt" | "tts" | "denoise" | "ocr" | "summarize"
        ) {
            return Err(ManifestError::Invalid(format!("bad kind `{}`", self.kind)));
        }
        if self.exec.is_empty()
            || self.exec.contains('/')
            || self.exec.contains('\\')
            || self.exec == ".."
            || self.exec == "."
        {
            return Err(ManifestError::Invalid(format!(
                "exec must be a file name inside the engine directory: `{}`",
                self.exec
            )));
        }
        if self.version.is_empty() {
            return Err(ManifestError::Invalid("empty version".into()));
        }
        for m in &self.models {
            if m.id.is_empty() {
                return Err(ManifestError::Invalid("model with empty id".into()));
            }
            for f in &m.files {
                if !is_safe_relative_name(&f.name) {
                    return Err(ManifestError::Invalid(format!(
                        "bad model file name `{}`",
                        f.name
                    )));
                }
            }
        }
        for (name, p) in &self.params {
            if p.param_type == ParamType::Enum && p.options.as_ref().is_none_or(|o| o.is_empty()) {
                return Err(ManifestError::Invalid(format!(
                    "enum param `{name}` has no options"
                )));
            }
        }
        if let Some(api) = &self.api_model {
            if api.params.is_empty() {
                return Err(ManifestError::Invalid(
                    "api_model.params must not be empty".into(),
                ));
            }
            for name in &api.params {
                if !self.params.contains_key(name) {
                    return Err(ManifestError::Invalid(format!(
                        "api_model refers to unknown param `{name}`"
                    )));
                }
            }
            for (i, name) in api.params.iter().enumerate() {
                if api.params[..i].contains(name) {
                    return Err(ManifestError::Invalid(format!(
                        "api_model.params contains duplicate `{name}`"
                    )));
                }
            }
            for name in &api.required {
                if !api.params.contains(name) {
                    return Err(ManifestError::Invalid(format!(
                        "api_model.required refers to `{name}`, which is not in api_model.params"
                    )));
                }
            }
            if let Some(name) = &api.id_from {
                if !api.params.contains(name) {
                    return Err(ManifestError::Invalid(format!(
                        "api_model.id_from `{name}` is not in api_model.params"
                    )));
                }
            }
            if let Some(name) = &api.url_param {
                if !api.params.contains(name) {
                    return Err(ManifestError::Invalid(format!(
                        "api_model.url_param `{name}` is not in api_model.params"
                    )));
                }
            }
        }
        Ok(())
    }

    /// The artifact types this engine accepts (from `accepts[].type`), e.g. `audio`, `image`.
    pub fn accept_types(&self) -> Vec<&str> {
        self.accepts
            .iter()
            .filter_map(|a| a.get("type").and_then(serde_json::Value::as_str))
            .collect()
    }

    /// The default model id, if any (first with `default: true`, else the first model).
    pub fn default_model_id(&self) -> Option<&str> {
        self.models
            .iter()
            .find(|m| m.default)
            .or_else(|| self.models.first())
            .map(|m| m.id.as_str())
    }
}
