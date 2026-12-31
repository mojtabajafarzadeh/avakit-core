"""Domain tests for engine parameter validation and secret redaction."""
from pathlib import Path

import pytest

from avakit.domain.engine import (
    ApiModelConfig,
    EngineDescriptor,
    EngineManifest,
    redact_secret_params,
    validate_param_value,
)
from avakit.domain.errors import InvalidModelError, InvalidRequestError


def _manifest(params, **extra):
    return EngineManifest.from_dict(
        {
            "protocol": 1,
            "id": "t",
            "version": "0.1.0",
            "kind": "summarize",
            "exec": "engine-t",
            "params": params,
            **extra,
        }
    )


def test_validate_param_value_types_ranges_and_options():
    assert validate_param_value("n", {"type": "integer", "min": 1, "max": 4}, 2) == 2
    assert validate_param_value("x", {"type": "number", "min": 0, "max": 2}, 1.5) == 1.5
    assert validate_param_value("s", {"type": "string"}, "متن") == "متن"
    assert validate_param_value("b", {"type": "boolean"}, True) is True
    assert validate_param_value("e", {"type": "enum", "options": ["a", "b"]}, "b") == "b"
    bad = [
        ("n", {"type": "integer"}, True),
        ("n", {"type": "integer"}, 1.0),
        ("n", {"type": "integer", "min": 1}, 0),
        ("n", {"type": "integer", "max": 4}, 5),
        ("x", {"type": "number"}, "1"),
        ("x", {"type": "number"}, float("nan")),
        ("x", {"type": "number"}, float("inf")),
        ("s", {"type": "string"}, 3),
        ("b", {"type": "boolean"}, 1),
        ("e", {"type": "enum", "options": ["a"]}, "z"),
    ]
    for name, schema, value in bad:
        with pytest.raises(InvalidRequestError):
            validate_param_value(name, schema, value)


def test_manifest_load_flag_is_validated():
    m = _manifest({"threads": {"type": "integer", "load": True}, "language": {"type": "string"}})
    assert m.params["threads"]["load"] is True
    with pytest.raises(InvalidModelError):
        _manifest({"threads": {"type": "integer", "load": "yes"}})


def test_redact_secret_params_masks_only_secret_values():
    m = _manifest(
        {
            "api_key": {"type": "string", "default": "", "secret": True},
            "model_name": {"type": "string", "default": ""},
            "system_prompt": {"type": "string", "default": "", "multiline": True},
        }
    )
    d = EngineDescriptor(manifest=m, engine_dir=Path(m.id))
    params = {"api_key": "sk-123", "model_name": "m", "system_prompt": "خلاصه کن"}
    redacted = redact_secret_params(d, params)
    assert redacted == {"api_key": "***", "model_name": "m", "system_prompt": "خلاصه کن"}
    assert params["api_key"] == "sk-123"
    assert redact_secret_params(d, {"api_key": ""})["api_key"] == ""
    assert redact_secret_params(d, {}) == {}


def test_api_model_manifest_config_is_parsed_and_validated():
    params = {
        "base_url": {"type": "string", "default": "http://127.0.0.1:11434/v1"},
        "model_name": {"type": "string", "default": ""},
        "api_key": {"type": "string", "default": "", "secret": True},
    }
    m = _manifest(
        params,
        api_model={
            "params": ["base_url", "model_name", "api_key"],
            "required": ["base_url", "model_name"],
            "id_from": "model_name",
            "url_param": "base_url",
        },
    )
    assert m.api_model == ApiModelConfig(
        params=("base_url", "model_name", "api_key"),
        required=("base_url", "model_name"),
        id_from="model_name",
        url_param="base_url",
    )
    assert m.api_model.to_dict()["params"] == ["base_url", "model_name", "api_key"]
    for bad in (
        {"params": []},
        {"params": ["missing"]},
        {"params": ["base_url", "base_url"]},
        {"params": ["base_url"], "required": ["model_name"]},
        {"params": ["base_url"], "id_from": "model_name"},
        {"params": ["base_url"], "url_param": "model_name"},
        {"params": "base_url"},
    ):
        with pytest.raises(InvalidModelError):
            _manifest(params, api_model=bad)


def test_summarize_manifests_declare_params():
    import json

    core_root = Path(__file__).resolve().parents[3]
    llm_api = EngineManifest.from_dict(
        json.loads((core_root / "engines" / "llm-api" / "engine.json").read_text("utf-8"))
    )
    assert llm_api.kind == "summarize"
    assert llm_api.params["api_key"]["secret"] is True
    assert llm_api.params["system_prompt"]["multiline"] is True
    assert llm_api.api_model is not None
    assert llm_api.api_model.params == ("base_url", "model_name", "api_key")
    assert llm_api.api_model.required == ("base_url", "model_name")
    assert llm_api.api_model.id_from == "model_name"
    assert llm_api.api_model.url_param == "base_url"
    assert "text" in llm_api.accept_types()
    llama = EngineManifest.from_dict(
        json.loads((core_root / "engines" / "llama" / "engine.json").read_text("utf-8"))
    )
    assert llama.kind == "summarize"
    assert llama.params["system_prompt"]["multiline"] is True
    assert llama.models and llama.models[0].files
    assert llama.models[0].files[0].name.endswith(".gguf")
    assert llama.models[0].files[0].sha256
    assert "text" in llama.accept_types()
