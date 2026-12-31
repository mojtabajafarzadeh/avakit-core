"""Engine manifest and descriptor domain models (docs/architecture.md §۹)."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import InvalidModelError, InvalidRequestError

ENGINE_ID_RE = re.compile(r"^[a-z0-9-]+$")
VALID_KINDS = ("stt", "tts", "denoise", "ocr", "summarize", "translate")
VALID_ACCEPTS = ("audio", "text", "image", "pdf")
VALID_PARAM_TYPES = ("integer", "number", "string", "boolean", "enum")
# Upper bound for string parameter values stored as engine defaults (long prompts are allowed).
MAX_PARAM_STRING_CHARS = 200_000


def _check_range(name: str, value: int | float, schema: dict[str, Any]) -> None:
    lo, hi = schema.get("min"), schema.get("max")
    if isinstance(lo, (int, float)) and not isinstance(lo, bool) and value < lo:
        raise InvalidRequestError(f"parameter `{name}` must be >= {lo}")
    if isinstance(hi, (int, float)) and not isinstance(hi, bool) and value > hi:
        raise InvalidRequestError(f"parameter `{name}` must be <= {hi}")


def validate_param_value(name: str, schema: dict[str, Any], value: Any) -> Any:
    """Validate one parameter value against its manifest schema (engine defaults API)."""
    t = schema.get("type")
    if t == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            raise InvalidRequestError(f"parameter `{name}` must be an integer")
        _check_range(name, value, schema)
        return value
    if t == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise InvalidRequestError(f"parameter `{name}` must be a number")
        if not math.isfinite(float(value)):
            raise InvalidRequestError(f"parameter `{name}` must be a finite number")
        _check_range(name, float(value), schema)
        return value
    if t == "boolean":
        if not isinstance(value, bool):
            raise InvalidRequestError(f"parameter `{name}` must be a boolean")
        return value
    if t == "string":
        if not isinstance(value, str):
            raise InvalidRequestError(f"parameter `{name}` must be a string")
        if len(value) > MAX_PARAM_STRING_CHARS:
            raise InvalidRequestError(
                f"parameter `{name}` is too long (> {MAX_PARAM_STRING_CHARS} characters)"
            )
        return value
    if t == "enum":
        options = schema.get("options") or []
        if value not in options:
            raise InvalidRequestError(
                f"parameter `{name}` must be one of {options}, got {value!r}"
            )
        return value
    raise InvalidRequestError(f"parameter `{name}` has unsupported schema type {t!r}")


def redact_secret_params(descriptor: "EngineDescriptor", params: dict[str, Any]) -> dict[str, Any]:
    """Copy `params` with values of manifest params marked `secret: true` replaced by `***`."""
    out = dict(params or {})
    for key, schema in descriptor.manifest.params.items():
        if key in out and isinstance(schema, dict) and schema.get("secret") is True:
            if out[key] not in ("", None):
                out[key] = "***"
            else:
                out[key] = ""
    return out


def is_safe_relative_name(name: object) -> bool:
    """True for a non-empty relative path using `/` separators with no `..`, `.` or drive/backslash."""
    if not isinstance(name, str) or not name or len(name) > 512:
        return False
    if name.startswith("/") or "\\" in name or ":" in name or any(ord(c) < 32 for c in name):
        return False
    parts = name.split("/")
    return all(p not in ("", ".", "..") for p in parts)


@dataclass(frozen=True)
class ModelFile:
    name: str
    url: str | None = None
    sha256: str | None = None
    size: int | None = None
    uncompressed_sha256: str | None = None
    uncompressed_size: int | None = None
    # Git blob sha1 of the content (40 hex): Hugging Face exposes it for small non-LFS files
    # that have no sha256 in the tree API. Verified only when sha256 is absent.
    git_sha1: str | None = None

    @classmethod
    def from_dict(cls, d: Any) -> "ModelFile":
        if not isinstance(d, dict):
            raise InvalidModelError("model file entry must be an object")
        name = d.get("name")
        if not is_safe_relative_name(name):
            raise InvalidModelError(f"invalid model file name: {name!r}")
        size = d.get("size")
        if size is not None and (not isinstance(size, int) or isinstance(size, bool) or size < 0):
            raise InvalidModelError(f"invalid size for {name}")
        git_sha1 = d.get("git_sha1")
        if git_sha1 is not None and not isinstance(git_sha1, str):
            raise InvalidModelError(f"invalid git_sha1 for {name}")
        return cls(
            name=name,
            url=d.get("url"),
            sha256=d.get("sha256"),
            size=size,
            uncompressed_sha256=d.get("uncompressed_sha256"),
            uncompressed_size=d.get("uncompressed_size"),
            git_sha1=git_sha1,
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "url": self.url,
            "sha256": self.sha256,
            "size": self.size,
            "git_sha1": self.git_sha1,
        }
        if self.uncompressed_sha256 is not None:
            out["uncompressed_sha256"] = self.uncompressed_sha256
        if self.uncompressed_size is not None:
            out["uncompressed_size"] = self.uncompressed_size
        return out


@dataclass(frozen=True)
class ApiModelConfig:
    """Declarative support for user-defined API models (no files on disk).

    `params` lists the manifest parameter names that describe one model (for example
    `base_url`, `model_name`, `api_key`); their values are stored per model and merged into the
    job params when that model is selected. `required` names the fields that must be non-empty,
    `id_from` suggests a model id from one field, and `url_param` is shown as the model source.
    """

    params: tuple[str, ...]
    required: tuple[str, ...] = ()
    id_from: str | None = None
    url_param: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "params": list(self.params),
            "required": list(self.required),
            "id_from": self.id_from,
            "url_param": self.url_param,
        }


@dataclass(frozen=True)
class ModelAddon:
    """One downloadable add-on group stored inside the base model directory."""

    id: str
    name: str
    files: tuple[ModelFile, ...] = ()

    @classmethod
    def from_dict(cls, d: Any) -> "ModelAddon":
        if not isinstance(d, dict):
            raise InvalidModelError("model addon entry must be an object")
        aid = d.get("id")
        if not isinstance(aid, str) or not ENGINE_ID_RE.match(aid):
            raise InvalidModelError(f"invalid model addon id: {aid!r}")
        name = d.get("name")
        if not isinstance(name, str) or not name.strip():
            raise InvalidModelError(f"model addon `{aid}` needs a non-empty name")
        raw_files = d.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            raise InvalidModelError(f"model addon `{aid}` must declare files")
        return cls(
            id=aid,
            name=name.strip(),
            files=tuple(ModelFile.from_dict(f) for f in raw_files),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "files": [f.to_dict() for f in self.files],
        }


@dataclass(frozen=True)
class ModelSpec:
    id: str
    default: bool = False
    files: tuple[ModelFile, ...] = ()
    addons: tuple[ModelAddon, ...] = ()
    license: str | None = None
    commercial_use: bool | None = None
    name: str | None = None
    description: str | None = None
    # Where the model comes from: "manifest" (declared in engine.json), "hf" (installed from a
    # Hugging Face URL), "zip" (installed from an uploaded zip model pack), "local" (installed
    # from one local model file) or "api" (defined by an API endpoint/model name, no files).
    source: str = "manifest"
    source_url: str | None = None
    revision: str | None = None
    # Values of the engine's `api_model.params` for models defined through an API (secret
    # values are masked whenever the model is returned through the API).
    config: dict[str, Any] | None = None

    @property
    def custom(self) -> bool:
        """True for models not declared in engine.json (installed or defined via API)."""
        return self.source != "manifest"

    @classmethod
    def from_dict(cls, d: Any) -> "ModelSpec":
        if not isinstance(d, dict):
            raise InvalidModelError("model entry must be an object")
        mid = d.get("id")
        if not isinstance(mid, str) or not mid:
            raise InvalidModelError("model entry needs a string id")
        files = d.get("files") or []
        if not isinstance(files, list):
            raise InvalidModelError(f"model {mid}: files must be a list")
        parsed_files = tuple(ModelFile.from_dict(f) for f in files)
        base_names = {f.name for f in parsed_files}
        raw_addons = d.get("addons") or []
        if not isinstance(raw_addons, list):
            raise InvalidModelError(f"model {mid}: addons must be a list")
        addons: list[ModelAddon] = []
        addon_ids: set[str] = set()
        addon_files: set[str] = set()
        for raw_addon in raw_addons:
            addon = ModelAddon.from_dict(raw_addon)
            if addon.id in addon_ids:
                raise InvalidModelError(f"model {mid}: duplicate addon id `{addon.id}`")
            addon_ids.add(addon.id)
            for f in addon.files:
                if f.name in base_names:
                    raise InvalidModelError(
                        f"model {mid}: addon `{addon.id}` file `{f.name}` collides with a model file"
                    )
                if f.name in addon_files:
                    raise InvalidModelError(
                        f"model {mid}: addon file `{f.name}` is declared more than once"
                    )
                addon_files.add(f.name)
            addons.append(addon)
        return cls(
            id=mid,
            default=bool(d.get("default", False)),
            files=parsed_files,
            addons=tuple(addons),
            license=d.get("license"),
            commercial_use=d.get("commercial_use"),
            name=d.get("name"),
            description=d.get("description"),
        )


@dataclass(frozen=True)
class EngineManifest:
    protocol: int
    id: str
    version: str
    kind: str
    exec: str
    accepts: tuple[dict[str, Any], ...] = ()
    produces: tuple[str, ...] = ()
    streaming: bool = False
    languages: tuple[str, ...] = ()
    models: tuple[ModelSpec, ...] = ()
    params: dict[str, dict[str, Any]] = field(default_factory=dict)
    api_model: ApiModelConfig | None = None

    @classmethod
    def from_dict(cls, d: Any) -> "EngineManifest":
        if not isinstance(d, dict):
            raise InvalidModelError("manifest must be a JSON object")
        for key in ("protocol", "id", "version", "kind", "exec"):
            if key not in d:
                raise InvalidModelError(f"manifest missing required field `{key}`")
        protocol = d["protocol"]
        if not isinstance(protocol, int) or isinstance(protocol, bool) or protocol != 1:
            raise InvalidModelError(f"unsupported protocol version: {protocol!r} (expected 1)")
        eid = d["id"]
        if not isinstance(eid, str) or not ENGINE_ID_RE.match(eid):
            raise InvalidModelError(f"invalid engine id: {eid!r}")
        version = d["version"]
        if not isinstance(version, str) or not version:
            raise InvalidModelError("engine version must be a non-empty string")
        kind = d["kind"]
        if kind not in VALID_KINDS:
            raise InvalidModelError(f"invalid kind: {kind!r} (expected one of {VALID_KINDS})")
        exe = d["exec"]
        if (
            not isinstance(exe, str)
            or not exe
            or "/" in exe
            or "\\" in exe
            or exe in (".", "..")
        ):
            raise InvalidModelError(f"exec must be a file name inside the engine directory: {exe!r}")
        accepts = d.get("accepts") or []
        if not isinstance(accepts, list):
            raise InvalidModelError("accepts must be a list")
        for a in accepts:
            if not isinstance(a, dict) or a.get("type") not in VALID_ACCEPTS:
                raise InvalidModelError(f"invalid accepts entry: {a!r}")
        produces = d.get("produces") or []
        if not isinstance(produces, list) or not all(isinstance(p, str) for p in produces):
            raise InvalidModelError("produces must be a list of strings")
        languages = d.get("languages") or []
        if not isinstance(languages, list) or not all(isinstance(x, str) for x in languages):
            raise InvalidModelError("languages must be a list of strings")
        models = d.get("models") or []
        if not isinstance(models, list):
            raise InvalidModelError("models must be a list")
        params = d.get("params") or {}
        if not isinstance(params, dict):
            raise InvalidModelError("params must be an object")
        for name, schema in params.items():
            if not isinstance(schema, dict) or schema.get("type") not in VALID_PARAM_TYPES:
                raise InvalidModelError(f"invalid param schema for `{name}`")
            if schema.get("type") == "enum" and not schema.get("options"):
                raise InvalidModelError(f"enum param `{name}` has no options")
            load_flag = schema.get("load")
            if load_flag is not None and not isinstance(load_flag, bool):
                raise InvalidModelError(f"param `{name}` load must be a boolean")
            labels = schema.get("option_labels")
            if labels is not None:
                if schema.get("type") != "enum":
                    raise InvalidModelError(
                        f"param `{name}` has option_labels but is not an enum"
                    )
                if not isinstance(labels, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in labels.items()
                ):
                    raise InvalidModelError(
                        f"param `{name}` option_labels must map option strings to labels"
                    )
                options = {str(o) for o in (schema.get("options") or [])}
                for key in labels:
                    if key not in options:
                        raise InvalidModelError(
                            f"param `{name}` option_labels key `{key}` is not an option"
                        )
        api_model = None
        raw_api = d.get("api_model")
        if raw_api is not None:
            if not isinstance(raw_api, dict):
                raise InvalidModelError("api_model must be an object")
            api_params = raw_api.get("params")
            if (
                not isinstance(api_params, list)
                or not api_params
                or not all(isinstance(x, str) and x for x in api_params)
            ):
                raise InvalidModelError("api_model.params must be a non-empty list of param names")
            if len(set(api_params)) != len(api_params):
                raise InvalidModelError("api_model.params contains duplicates")
            for name in api_params:
                if name not in params:
                    raise InvalidModelError(f"api_model refers to unknown param `{name}`")
            api_required = raw_api.get("required") or []
            if not isinstance(api_required, list) or not all(
                isinstance(x, str) for x in api_required
            ):
                raise InvalidModelError("api_model.required must be a list of param names")
            for name in api_required:
                if name not in api_params:
                    raise InvalidModelError(
                        f"api_model.required refers to `{name}`, which is not in api_model.params"
                    )
            id_from = raw_api.get("id_from")
            if id_from is not None and (not isinstance(id_from, str) or id_from not in api_params):
                raise InvalidModelError("api_model.id_from is not in api_model.params")
            url_param = raw_api.get("url_param")
            if url_param is not None and (
                not isinstance(url_param, str) or url_param not in api_params
            ):
                raise InvalidModelError("api_model.url_param is not in api_model.params")
            api_model = ApiModelConfig(
                params=tuple(api_params),
                required=tuple(api_required),
                id_from=id_from,
                url_param=url_param,
            )
        return cls(
            protocol=protocol,
            id=eid,
            version=version,
            kind=kind,
            exec=exe,
            accepts=tuple(accepts),
            produces=tuple(produces),
            streaming=bool(d.get("streaming", False)),
            languages=tuple(languages),
            models=tuple(ModelSpec.from_dict(m) for m in models),
            params=params,
            api_model=api_model,
        )

    def default_model_id(self) -> str | None:
        for m in self.models:
            if m.default:
                return m.id
        return self.models[0].id if self.models else None

    def accept_types(self) -> tuple[str, ...]:
        return tuple(a.get("type") for a in self.accepts if isinstance(a, dict))


@dataclass(frozen=True)
class EngineDescriptor:
    """Manifest plus its location on disk."""

    manifest: EngineManifest
    engine_dir: Path

    @property
    def id(self) -> str:
        return self.manifest.id

    @property
    def exec_path(self) -> Path:
        return self.engine_dir / self.manifest.exec

    def to_dict(self) -> dict[str, Any]:
        m = self.manifest
        return {
            "id": m.id,
            "version": m.version,
            "kind": m.kind,
            "exec": m.exec,
            "accepts": list(m.accepts),
            "produces": list(m.produces),
            "streaming": m.streaming,
            "languages": list(m.languages),
            "default_model": m.default_model_id(),
            "api_model": m.api_model.to_dict() if m.api_model else None,
            "models": [
                {
                    "id": mod.id,
                    "default": mod.default,
                    "license": mod.license,
                    "commercial_use": mod.commercial_use,
                    "files": [
                        {
                            "name": f.name,
                            "url": f.url,
                            "sha256": f.sha256,
                            "size": f.size,
                            "git_sha1": f.git_sha1,
                            "uncompressed_size": f.uncompressed_size,
                        }
                        for f in mod.files
                    ],
                    "addons": [
                        {
                            "id": addon.id,
                            "name": addon.name,
                            "files": [
                                {
                                    "name": f.name,
                                    "url": f.url,
                                    "sha256": f.sha256,
                                    "size": f.size,
                                    "git_sha1": f.git_sha1,
                                    "uncompressed_size": f.uncompressed_size,
                                }
                                for f in addon.files
                            ],
                        }
                        for addon in mod.addons
                    ],
                }
                for mod in m.models
            ],
            "params": m.params,
        }
