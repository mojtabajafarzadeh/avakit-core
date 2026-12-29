"""Translate kind, add-on validation and option_labels tests."""
import json
from pathlib import Path

import pytest

from avakit.domain.engine import EngineDescriptor, EngineManifest, ModelAddon, ModelSpec
from avakit.domain.errors import InvalidModelError


def _manifest(models=None, params=None, kind="translate"):
    return EngineManifest.from_dict(
        {
            "protocol": 1,
            "id": "t",
            "version": "0.1.0",
            "kind": kind,
            "exec": "engine-t",
            "models": models or [],
            "params": params or {},
        }
    )


def test_translate_kind_and_option_labels_are_parsed():
    m = _manifest(
        params={
            "source_lang": {
                "type": "enum",
                "options": ["fa", "en"],
                "option_labels": {"fa": "فارسی (Persian)", "en": "English"},
                "default": "fa",
            }
        }
    )
    assert m.kind == "translate"
    assert m.params["source_lang"]["option_labels"]["fa"] == "فارسی (Persian)"
    d = EngineDescriptor(manifest=m, engine_dir=Path("/tmp/t")).to_dict()
    assert d["params"]["source_lang"]["option_labels"]["en"] == "English"


def test_option_labels_validation():
    for labels in (
        {"xx": "Unknown"},
        ["fa"],
        {"fa": 1},
    ):
        with pytest.raises(InvalidModelError):
            _manifest(
                params={
                    "lang": {
                        "type": "enum",
                        "options": ["fa"],
                        "option_labels": labels,
                    }
                }
            )
    with pytest.raises(InvalidModelError):
        _manifest(params={"text": {"type": "string", "option_labels": {"a": "A"}}})


def test_model_addons_validation_and_collisions():
    base = {"name": "core.ttpack", "url": "https://example.invalid/core.ttpack"}
    addon_file = {"name": "xx.ttpack", "url": "https://example.invalid/xx.ttpack"}
    spec = ModelSpec.from_dict(
        {
            "id": "m",
            "files": [base],
            "addons": [{"id": "xx", "name": "XX", "files": [addon_file]}],
        }
    )
    assert isinstance(spec.addons[0], ModelAddon)
    assert spec.addons[0].id == "xx" and spec.addons[0].name == "XX"
    assert spec.addons[0].files[0].name == "xx.ttpack"
    # duplicate addon id
    with pytest.raises(InvalidModelError):
        ModelSpec.from_dict(
            {
                "id": "m",
                "files": [base],
                "addons": [
                    {"id": "xx", "name": "XX", "files": [addon_file]},
                    {"id": "xx", "name": "XX 2", "files": [{"name": "yy.ttpack"}]},
                ],
            }
        )
    # collision with a base file
    with pytest.raises(InvalidModelError):
        ModelSpec.from_dict(
            {"id": "m", "files": [base], "addons": [{"id": "xx", "name": "XX", "files": [base]}]}
        )
    # collision between two addons
    with pytest.raises(InvalidModelError):
        ModelSpec.from_dict(
            {
                "id": "m",
                "files": [base],
                "addons": [
                    {"id": "xx", "name": "XX", "files": [addon_file]},
                    {"id": "yy", "name": "YY", "files": [addon_file]},
                ],
            }
        )
    # empty addon files or invalid id
    for addon in (
        {"id": "xx", "name": "XX", "files": []},
        {"id": "Bad/Id", "name": "XX", "files": [addon_file]},
        {"id": "xx", "name": " ", "files": [addon_file]},
    ):
        with pytest.raises(InvalidModelError):
            ModelSpec.from_dict({"id": "m", "files": [base], "addons": [addon]})
    # descriptor exposes addons
    m = _manifest(models=[{"id": "m", "files": [base], "addons": [{"id": "xx", "name": "XX", "files": [addon_file]}]}])
    d = EngineDescriptor(manifest=m, engine_dir=Path("/tmp/t")).to_dict()
    assert d["models"][0]["addons"][0]["id"] == "xx"
    assert d["models"][0]["addons"][0]["files"][0]["name"] == "xx.ttpack"


def test_tinytranslate_manifest_is_complete():
    core_root = Path(__file__).resolve().parents[3]
    manifest = EngineManifest.from_dict(
        json.loads((core_root / "engines" / "tinytranslate" / "engine.json").read_text("utf-8"))
    )
    assert manifest.id == "tinytranslate"
    assert manifest.kind == "translate"
    assert manifest.accept_types() == ("text",)
    assert manifest.streaming is True
    assert manifest.params["source_lang"]["default"] == "fa"
    assert manifest.params["target_lang"]["default"] == "en"
    labels = manifest.params["source_lang"]["option_labels"]
    assert len(manifest.params["source_lang"]["options"]) == 81
    assert labels["fa"] and labels["de"] and labels["en"]
    assert "formality" in manifest.params and "variant" in manifest.params
    assert "threads" in manifest.params and "html" in manifest.params
    default = manifest.models[0]
    assert default.id == "fa-de-en" and default.default
    file_names = {f.name for f in default.files}
    assert file_names == {
        "core.ttpack",
        "fa.ttpack",
        "fa_in.ttpack",
        "fa_out.ttpack",
        "de.ttpack",
        "de_in.ttpack",
        "de_out.ttpack",
        "en.ttpack",
        "en_in.ttpack",
        "en_out.ttpack",
    }
    assert len(default.addons) == 78
    assert all(len(a.files) == 3 for a in default.addons)
    assert {a.id for a in default.addons} == {
        l for l in manifest.params["source_lang"]["options"] if l not in ("fa", "de", "en")
    }
    for f in list(default.files) + [f for a in default.addons for f in a.files]:
        assert f.name.endswith(".ttpack")
        assert f.url and f.url.endswith(".ttpack.gz")
        assert f.git_sha1 and len(f.git_sha1) == 40
        assert f.size and f.uncompressed_size and f.uncompressed_size > f.size
