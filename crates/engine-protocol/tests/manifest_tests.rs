//! Manifest (`engine.json`) parsing and validation tests.
use engine_protocol::manifest::{EngineManifest, ManifestError, ParamType};

const GOOD: &str = r#"{
  "protocol": 1,
  "id": "tinyasr",
  "version": "0.1.0",
  "kind": "stt",
  "exec": "engine-tinyasr",
  "accepts": [{"type": "audio", "rate": 16000, "channels": 1}],
  "produces": ["text"],
  "streaming": true,
  "languages": ["fa", "en"],
  "models": [{
    "id": "en-fa", "default": true,
    "files": [{"name": "en-fa.tzf", "url": "https://example.invalid/en-fa.tzf", "sha256": "abc", "size": 34619127}],
    "license": "GPL-3.0-or-later", "commercial_use": true
  }],
  "params": {"threads": {"type": "integer", "default": 4, "min": 1, "max": 16}}
}"#;

#[test]
fn parses_plan_example() {
    let m = EngineManifest::from_json_str(GOOD).unwrap();
    assert_eq!(m.protocol, 1);
    assert_eq!(m.id, "tinyasr");
    assert_eq!(m.kind, "stt");
    assert_eq!(m.exec, "engine-tinyasr");
    assert_eq!(m.accepts.len(), 1);
    assert_eq!(m.models.len(), 1);
    assert_eq!(m.default_model_id(), Some("en-fa"));
    assert_eq!(m.params["threads"].param_type, ParamType::Integer);
    assert!(m.models[0].commercial_use.unwrap());
}

#[test]
fn parses_param_label_and_advanced() {
    let s = GOOD.replace(
        "\"threads\": {\"type\": \"integer\", \"default\": 4, \"min\": 1, \"max\": 16}",
        "\"threads\": {\"type\": \"integer\", \"default\": 4, \"label\": \"تعداد thread\", \"advanced\": true}",
    );
    let m = EngineManifest::from_json_str(&s).unwrap();
    assert_eq!(m.params["threads"].label.as_deref(), Some("تعداد thread"));
    assert!(m.params["threads"].advanced);
    assert!(!m.params["threads"].multiline);
    assert!(!m.params["threads"].secret);
}

#[test]
fn parses_summarize_kind_and_multiline_secret_params() {
    let s = GOOD
        .replace("\"kind\": \"stt\"", "\"kind\": \"summarize\"")
        .replace(
            "\"threads\": {\"type\": \"integer\", \"default\": 4, \"min\": 1, \"max\": 16}",
            "\"system_prompt\": {\"type\": \"string\", \"multiline\": true}, \"api_key\": {\"type\": \"string\", \"secret\": true}",
        );
    let m = EngineManifest::from_json_str(&s).unwrap();
    assert_eq!(m.kind, "summarize");
    assert!(m.params["system_prompt"].multiline);
    assert!(m.params["api_key"].secret);
}

#[test]
fn parses_param_choices_from() {
    let s = GOOD.replace(
        "\"threads\": {\"type\": \"integer\", \"default\": 4, \"min\": 1, \"max\": 16}",
        "\"voice\": {\"type\": \"string\", \"choices_from\": {\"from\": \"model_files\", \"prefix\": \"voices/presets/\", \"suffix\": \".safetensors\"}}",
    );
    let m = EngineManifest::from_json_str(&s).unwrap();
    let cf = m.params["voice"].choices_from.as_ref().unwrap();
    assert_eq!(cf.from, "model_files");
    assert_eq!(cf.prefix.as_deref(), Some("voices/presets/"));
    assert_eq!(cf.suffix.as_deref(), Some(".safetensors"));
}

#[test]
fn rejects_bad_protocol() {
    let s = GOOD.replace("\"protocol\": 1", "\"protocol\": 2");
    assert!(matches!(
        EngineManifest::from_json_str(&s),
        Err(ManifestError::Protocol(2))
    ));
}

#[test]
fn rejects_bad_id_kind_exec_and_file() {
    for (from, to) in [
        ("\"id\": \"tinyasr\"", "\"id\": \"Tiny ASR\""),
        ("\"kind\": \"stt\"", "\"kind\": \"video\""),
        (
            "\"exec\": \"engine-tinyasr\"",
            "\"exec\": \"../bin/engine-tinyasr\"",
        ),
        ("\"name\": \"en-fa.tzf\"", "\"name\": \"../en-fa.tzf\""),
    ] {
        let s = GOOD.replace(from, to);
        assert!(
            matches!(
                EngineManifest::from_json_str(&s),
                Err(ManifestError::Invalid(_))
            ),
            "expected invalid for {to}"
        );
    }
}

#[test]
fn parses_and_validates_api_model_config() {
    let with_api = GOOD
        .replace(
            "\"threads\": {\"type\": \"integer\", \"default\": 4, \"min\": 1, \"max\": 16}",
            "\"base_url\": {\"type\": \"string\"}, \"model_name\": {\"type\": \"string\"}, \"api_key\": {\"type\": \"string\", \"secret\": true}",
        )
        .replace(
            "\n}",
            ",\n  \"api_model\": {\"params\": [\"base_url\", \"model_name\", \"api_key\"], \"required\": [\"base_url\", \"model_name\"], \"id_from\": \"model_name\", \"url_param\": \"base_url\"}\n}",
        );
    let m = EngineManifest::from_json_str(&with_api).unwrap();
    let api = m.api_model.as_ref().unwrap();
    assert_eq!(
        api.params,
        vec![
            "base_url".to_string(),
            "model_name".to_string(),
            "api_key".to_string()
        ]
    );
    assert_eq!(api.id_from.as_deref(), Some("model_name"));
    assert_eq!(api.url_param.as_deref(), Some("base_url"));
    for bad in [
        "\"api_model\": {\"params\": [\"missing\"]}",
        "\"api_model\": {\"params\": [\"base_url\", \"base_url\"]}",
        "\"api_model\": {\"params\": [\"base_url\"], \"required\": [\"model_name\"]}",
        "\"api_model\": {\"params\": [\"base_url\"], \"id_from\": \"model_name\"}",
    ] {
        let bad_json = GOOD
            .replace(
                "\"threads\": {\"type\": \"integer\", \"default\": 4, \"min\": 1, \"max\": 16}",
                "\"base_url\": {\"type\": \"string\"}, \"model_name\": {\"type\": \"string\"}",
            )
            .replace("\n}", &format!(",\n  {bad}\n}}"));
        assert!(
            matches!(
                EngineManifest::from_json_str(&bad_json),
                Err(ManifestError::Invalid(_))
            ),
            "expected invalid for {bad}"
        );
    }
}

#[test]
fn rejects_invalid_json_and_enum_without_options() {
    assert!(matches!(
        EngineManifest::from_json_str("{bad"),
        Err(ManifestError::Json(_))
    ));
    let s = GOOD.replace(
        "\"threads\": {\"type\": \"integer\", \"default\": 4, \"min\": 1, \"max\": 16}",
        "\"mode\": {\"type\": \"enum\"}",
    );
    assert!(matches!(
        EngineManifest::from_json_str(&s),
        Err(ManifestError::Invalid(_))
    ));
}

#[test]
fn parses_translate_kind_option_labels_and_addons() {
    let s = GOOD
        .replace("\"kind\": \"stt\"", "\"kind\": \"translate\"")
        .replace(
            "\"threads\": {\"type\": \"integer\", \"default\": 4, \"min\": 1, \"max\": 16}",
            "\"source_lang\": {\"type\": \"enum\", \"options\": [\"fa\", \"en\"], \"option_labels\": {\"fa\": \"فارسی\", \"en\": \"English\"}}",
        )
        .replace(
            "\"license\": \"GPL-3.0-or-later\", \"commercial_use\": true",
            "\"license\": \"Apache-2.0\", \"commercial_use\": true, \"addons\": [{\"id\": \"fr\", \"name\": \"Français\", \"files\": [{\"name\": \"fr.ttpack\", \"size\": 1}]}]",
        );
    let m = EngineManifest::from_json_str(&s).unwrap();
    assert_eq!(m.kind, "translate");
    assert_eq!(
        m.params["source_lang"]
            .option_labels
            .as_ref()
            .unwrap()
            .get("en")
            .map(String::as_str),
        Some("English")
    );
    assert_eq!(m.models[0].addons[0].id, "fr");
    assert_eq!(m.models[0].addons[0].files[0].name, "fr.ttpack");
}

#[test]
fn validates_addons_and_option_labels() {
    let base_model = GOOD.replace(
        "\"license\": \"GPL-3.0-or-later\", \"commercial_use\": true",
        "\"license\": \"Apache-2.0\", \"addons\": [{\"id\": \"fr\", \"name\": \"Français\", \"files\": [{\"name\": \"fr.ttpack\"}]}]",
    );
    assert!(EngineManifest::from_json_str(&base_model).is_ok());

    let bad_cases = [
        // addon file collides with a base model file
        GOOD.replace(
            "\"license\": \"GPL-3.0-or-later\", \"commercial_use\": true",
            "\"addons\": [{\"id\": \"fr\", \"name\": \"Français\", \"files\": [{\"name\": \"en-fa.tzf\"}]}]",
        ),
        // duplicate addon id
        GOOD.replace(
            "\"license\": \"GPL-3.0-or-later\", \"commercial_use\": true",
            "\"addons\": [{\"id\": \"fr\", \"name\": \"A\", \"files\": [{\"name\": \"fr.ttpack\"}]}, {\"id\": \"fr\", \"name\": \"B\", \"files\": [{\"name\": \"fr2.ttpack\"}]}]",
        ),
        // same addon file in two addons
        GOOD.replace(
            "\"license\": \"GPL-3.0-or-later\", \"commercial_use\": true",
            "\"addons\": [{\"id\": \"fr\", \"name\": \"A\", \"files\": [{\"name\": \"x.ttpack\"}]}, {\"id\": \"de\", \"name\": \"B\", \"files\": [{\"name\": \"x.ttpack\"}]}]",
        ),
        // empty addon files
        GOOD.replace(
            "\"license\": \"GPL-3.0-or-later\", \"commercial_use\": true",
            "\"addons\": [{\"id\": \"fr\", \"name\": \"A\", \"files\": []}]",
        ),
        // option_labels on non-enum
        GOOD.replace(
            "\"threads\": {\"type\": \"integer\", \"default\": 4, \"min\": 1, \"max\": 16}",
            "\"threads\": {\"type\": \"integer\", \"option_labels\": {\"a\": \"A\"}}",
        ),
        // option_labels key not in options
        GOOD.replace(
            "\"threads\": {\"type\": \"integer\", \"default\": 4, \"min\": 1, \"max\": 16}",
            "\"mode\": {\"type\": \"enum\", \"options\": [\"a\"], \"option_labels\": {\"b\": \"B\"}}",
        ),
    ];
    for bad in bad_cases {
        assert!(
            matches!(
                EngineManifest::from_json_str(&bad),
                Err(ManifestError::Invalid(_))
            ),
            "expected invalid manifest: {bad}"
        );
    }
}
