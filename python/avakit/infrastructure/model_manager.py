"""ModelManager: model file status, resumable download, SHA-256 verification, local import.

Storage layout (docs/architecture.md §۱۱):
- Models live under `<data_dir>/models/<engine-id>/<model-id>/` with the file `name` from the
  manifest (which may contain sub-paths like `voices/voices.json` or `assets/en_gb.json.gz`).
- A manifest file may be `.gz`: the downloaded/imported bytes are the gzip stream and `sha256`/
  `size` describe that compressed file. It is kept on disk as-is (engines such as pokka expect
  `assets/*.gz`); if the manifest also has `uncompressed_sha256`/`uncompressed_size`, the
  decompressed content is verified too.
- Downloads only start on explicit API calls (user click). They use HTTP Range to resume an
  existing `.part` file, verify size + SHA-256, and atomically move the file into place.
- Local import copies a user-chosen file (or `.gz`) from disk, verifies it like a download, and
  stores it under the target model directory.
- API models (manifest `api_model`) have no files; their API configuration (endpoint, model
  name, key) is stored in `installed_models.config_json` and they are ready immediately.

All paths are built from validated manifest names (`is_safe_relative_name`) plus validated
engine/model ids; nothing from a request is joined into a path directly.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from ..domain.engine import (
    EngineDescriptor,
    EngineManifest,
    ModelAddon,
    ModelFile,
    ModelSpec,
    is_safe_relative_name,
    redact_secret_params,
    validate_param_value,
)
from ..domain.errors import DomainError, ErrorCode
from .huggingface import (
    DEFAULT_HF_ENDPOINT,
    HfPreview,
    default_client,
    parse_hf_url,
    preview as hf_preview,
)

log = logging.getLogger("avakit.models")

ENGINE_ID_RE = re.compile(r"^[a-z0-9-]+$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
GIT_SHA1_RE = re.compile(r"^[0-9a-fA-F]{40}$")
GZIP_MAGIC = b"\x1f\x8b"
TZF_MAGICS = (b"TZF1", b"TZF2", b"TZF3", b"TZF4", b"TZF5")
CHUNK_SIZE = 256 * 1024
USER_AGENT = "avakit-model-manager/0.1"
# Live download progress (model_state.downloaded_bytes) is written at most this often, so a fast
# local download does not hammer SQLite while the UI still sees the bar move on slow networks.
PROGRESS_MIN_INTERVAL_S = 0.25
PROGRESS_MIN_BYTES = 4 * 1024 * 1024
# Transient network failures (timeouts, dropped connections) are retried this many times per
# file, resuming from the `.part` offset with HTTP Range.
DEFAULT_DOWNLOAD_ATTEMPTS = 3
DEFAULT_RETRY_DELAY_S = 0.5
ZIP_META_NAME = "model.json"
# Model pack (zip) limits: protects against zip bombs and huge packs.
MAX_PACK_FILES = 4096
MAX_PACK_UNCOMPRESSED_BYTES = 16 * 1024 * 1024 * 1024  # 16 GiB
MAX_PACK_FILE_BYTES = 8 * 1024 * 1024 * 1024  # 8 GiB per file
MODEL_ID_CLEAN_RE = re.compile(r"[^A-Za-z0-9._-]+")
MODEL_FILE_NAME_CLEAN_RE = re.compile(r"[^A-Za-z0-9._\-\u0600-\u06FF]+")


def suggest_model_id(file_name: str) -> str:
    """A safe model id derived from a model file name (stem, unsafe chars -> `-`)."""
    stem = Path(str(file_name or "")).stem
    clean = MODEL_ID_CLEAN_RE.sub("-", stem).strip("-._")
    return clean[:120] or "model"


def safe_model_file_name(name: str | None) -> str:
    """A safe single file name inside a model dir (base name, unsafe chars -> `_`)."""
    base = Path(str(name or "model.bin")).name
    suffix = Path(base).suffix
    if suffix and not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix):
        suffix = ""
    stem = base[: -len(suffix)] if suffix else base
    clean_stem = MODEL_FILE_NAME_CLEAN_RE.sub("_", stem).strip("._-") or "model"
    max_stem = max(1, 200 - len(suffix))
    return clean_stem[:max_stem] + suffix


@dataclass
class FileStatus:
    name: str
    present: bool
    verified: bool
    path: str
    size: int | None          # actual size on disk (None when absent)
    expected_size: int | None
    expected_sha256: str | None
    sha256: str | None       # computed only when verified=True or mismatch known
    gz: bool
    partial_bytes: int
    problem: str | None = None


@dataclass
class AddonStatus:
    id: str
    name: str
    installed: bool
    complete: bool
    total_bytes: int
    problem: str | None
    state: dict[str, Any]
    active: bool
    files: list[FileStatus] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "installed": self.installed,
            "complete": self.complete,
            "total_bytes": self.total_bytes,
            "problem": self.problem,
            "state": self.state,
            "active": self.active,
            "files": [
                {
                    "name": f.name,
                    "present": f.present,
                    "verified": f.verified,
                    "size": f.size,
                    "expected_size": f.expected_size,
                    "expected_sha256": f.expected_sha256,
                    "sha256": f.sha256,
                    "gz": f.gz,
                    "partial_bytes": f.partial_bytes,
                    "problem": f.problem,
                }
                for f in self.files
            ],
        }


@dataclass
class ModelStatus:
    engine_id: str
    model_id: str
    name: str | None
    default: bool
    installed: bool
    complete: bool
    license: str | None
    commercial_use: bool | None
    dir: str
    files: list[FileStatus] = field(default_factory=list)
    addons: list[AddonStatus] = field(default_factory=list)
    problem: str | None = None
    source: str = "manifest"
    source_url: str | None = None
    custom: bool = False
    # API model fields from `<data_dir>/avakit.db` (`installed_models.config_json`), with secret
    # values masked; None for file-backed models.
    api_config: dict[str, Any] | None = None

    @property
    def total_bytes(self) -> int:
        return sum(f.expected_size or 0 for f in self.files)

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_id": self.engine_id,
            "model_id": self.model_id,
            "name": self.name,
            "default": self.default,
            "installed": self.installed,
            "complete": self.complete,
            "license": self.license,
            "commercial_use": self.commercial_use,
            "dir": self.dir,
            "total_bytes": self.total_bytes,
            "problem": self.problem,
            "source": self.source,
            "source_url": self.source_url,
            "custom": self.custom,
            "api_config": self.api_config,
            "files": [
                {
                    "name": f.name,
                    "present": f.present,
                    "verified": f.verified,
                    "size": f.size,
                    "expected_size": f.expected_size,
                    "expected_sha256": f.expected_sha256,
                    "sha256": f.sha256,
                    "gz": f.gz,
                    "partial_bytes": f.partial_bytes,
                    "problem": f.problem,
                }
                for f in self.files
            ],
            "addons": [a.to_dict() for a in self.addons],
        }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE * 4)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def is_gzip_file(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(2) == GZIP_MAGIC
    except OSError:
        return False


def _sha256_and_size(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    n = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE * 4)
            if not chunk:
                break
            n += len(chunk)
            h.update(chunk)
    return h.hexdigest(), n


def _uncompressed_digest(path: Path) -> tuple[str, int]:
    u_digest = hashlib.sha256()
    u_size = 0
    with gzip.open(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE * 4)
            if not chunk:
                break
            u_size += len(chunk)
            u_digest.update(chunk)
    return u_digest.hexdigest(), u_size


def _check_sha(actual: str, expected: str | None, actual_size: int, expected_size: int | None,
                prefix: str = "") -> str | None:
    if expected_size is not None and actual_size != expected_size:
        return f"{prefix}size {actual_size} != expected {expected_size}"
    if expected:
        exp = expected.lower()
        if not SHA256_RE.match(exp):
            return f"manifest {prefix}sha256 is not a valid 64-hex digest: {expected!r}"
        if actual != exp:
            return f"{prefix}sha256 {actual} != expected {exp}"
    return None


def _git_blob_sha1(path: Path) -> str:
    """Git blob sha1 (`blob <size>\\0<content>`): what Hugging Face reports as `oid` for LFS-free files."""
    size = path.stat().st_size
    h = hashlib.sha1()
    h.update(f"blob {size}\0".encode("ascii"))
    with open(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK_SIZE * 4)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _check_git_sha1(
    path: Path,
    expected: str | None,
    actual_size: int,
    expected_size: int | None,
    prefix: str = "",
) -> str | None:
    if not expected:
        return None
    if not GIT_SHA1_RE.match(expected):
        return f"manifest {prefix}git_sha1 is not a valid 40-hex digest: {expected!r}"
    if expected_size is not None and actual_size != expected_size:
        return f"{prefix}size {actual_size} != expected {expected_size}"
    actual = _git_blob_sha1(path)
    if actual != expected.lower():
        return f"{prefix}git_sha1 {actual} != expected {expected.lower()}"
    return None


def verify_file(path: Path, spec: ModelFile) -> tuple[bool, str | None, str | None]:
    """Verify `path` as a *source* file (downloaded/imported bytes) against the manifest spec.

    Returns (ok, computed_sha256, problem). When the manifest declares
    `uncompressed_sha256`/`uncompressed_size`, the gzip stream is decompressed and verified as
    well (docs/decisions/009). Files without `sha256` may carry `git_sha1` instead (Hugging Face
    non-LFS files).
    """
    if not path.is_file():
        return False, None, "file missing"
    digest, size = _sha256_and_size(path)
    problem = _check_sha(digest, spec.sha256, size, spec.size)
    if problem is None and spec.sha256 is None and spec.git_sha1:
        problem = _check_git_sha1(path, spec.git_sha1, size, spec.size)
    if problem:
        return False, digest, problem
    if spec.uncompressed_sha256 or spec.uncompressed_size:
        if not is_gzip_file(path):
            return False, digest, "file is not gzip but manifest declares uncompressed_sha256/size"
        try:
            u_digest, u_size = _uncompressed_digest(path)
        except (OSError, EOFError) as e:
            return False, digest, f"gzip decompress failed: {e}"
        problem = _check_sha(
            u_digest, spec.uncompressed_sha256, u_size, spec.uncompressed_size, prefix="uncompressed "
        )
        if problem:
            return False, digest, problem
    return True, digest, None


def verify_stored(path: Path, spec: ModelFile) -> tuple[bool, str | None, str | None]:
    """Verify `path` as stored on disk (after finalization).

    - File names ending in `.gz` are stored compressed: full source verification applies.
    - Other names that declare `uncompressed_sha256`/`uncompressed_size` are stored
      decompressed: the plain content is verified against the uncompressed fields.
    - Everything else is stored verbatim: source verification applies.
    """
    if not path.is_file():
        return False, None, "file missing"
    if not spec.name.lower().endswith(".gz") and (spec.uncompressed_sha256 or spec.uncompressed_size):
        digest, size = _sha256_and_size(path)
        problem = _check_sha(
            digest, spec.uncompressed_sha256, size, spec.uncompressed_size, prefix="uncompressed "
        )
        return problem is None, digest, problem
    return verify_file(path, spec)


def _verify_source(path: Path, spec: ModelFile) -> tuple[str | None, str | None, str | None]:
    """Classify a source file: ("source"|"plain", digest, problem).

    "source" means the file matches the declared source representation (`sha256`/`size`, or
    `git_sha1` when no sha256 is declared); "plain" means it matches
    `uncompressed_sha256`/`uncompressed_size` (already decompressed).
    """
    digest, size = _sha256_and_size(path)
    src_problem = _check_sha(digest, spec.sha256, size, spec.size)
    if src_problem is None and spec.sha256 is None and spec.git_sha1:
        src_problem = _check_git_sha1(path, spec.git_sha1, size, spec.size)
    if src_problem is None:
        return "source", digest, None
    if (spec.uncompressed_sha256 or spec.uncompressed_size) and _check_sha(
        digest, spec.uncompressed_sha256, size, spec.uncompressed_size
    ) is None:
        return "plain", digest, None
    problem = src_problem
    if spec.uncompressed_sha256 or spec.uncompressed_size:
        u = _check_sha(digest, spec.uncompressed_sha256, size, spec.uncompressed_size, prefix="uncompressed ")
        problem = f"{problem}; or {u}" if problem else u
    return None, digest, problem


def finalize_source(part: Path, target: Path, spec: ModelFile) -> str:
    """Validate `part` as a source file and atomically move (or decompress) it to `target`.

    Returns the sha256 of the stored file. Raises DomainError on mismatch.
    """
    kind, digest, problem = _verify_source(part, spec)
    if kind is None:
        raise DomainError(
            ErrorCode.MODEL_LOAD_FAILED,
            f"file `{spec.name}` does not match the manifest: {problem}",
        )
    is_gz_name = spec.name.lower().endswith(".gz")
    if is_gz_name:
        if kind != "source":
            raise DomainError(
                ErrorCode.MODEL_LOAD_FAILED,
                f"file `{spec.name}` must be the gzip source described by sha256/size in the manifest",
            )
        os.replace(part, target)
        return digest
    if kind == "source" and is_gzip_file(part):
        if not (spec.uncompressed_sha256 or spec.uncompressed_size):
            raise DomainError(
                ErrorCode.MODEL_LOAD_FAILED,
                f"source for `{spec.name}` is gzip but the manifest has no uncompressed_sha256/size",
            )
        tmp_out = target.with_name(target.name + ".gunzip.tmp")
        try:
            with gzip.open(part, "rb") as src, open(tmp_out, "wb") as dst:
                shutil.copyfileobj(src, dst, CHUNK_SIZE * 4)
        except (OSError, EOFError) as e:
            tmp_out.unlink(missing_ok=True)
            raise DomainError(
                ErrorCode.MODEL_LOAD_FAILED, f"could not decompress `{spec.name}`: {e}"
            ) from e
        part.unlink(missing_ok=True)
        os.replace(tmp_out, target)
    else:
        os.replace(part, target)
    ok, stored_digest, problem = verify_stored(target, spec)
    if not ok:
        target.unlink(missing_ok=True)
        raise DomainError(
            ErrorCode.MODEL_LOAD_FAILED,
            f"stored `{spec.name}` failed verification: {problem}",
        )
    return stored_digest or digest


class ModelManager:
    def __init__(self, db: Any, models_dir: Path, hf_endpoint: str = DEFAULT_HF_ENDPOINT):
        self.db = db
        self.models_dir = Path(models_dir)
        self.hf_endpoint = (hf_endpoint or DEFAULT_HF_ENDPOINT).rstrip("/")
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._addon_locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self._active: set[tuple[str, str]] = set()
        self._active_addons: set[tuple[str, str, str]] = set()
        self.download_attempts = DEFAULT_DOWNLOAD_ATTEMPTS
        self.retry_delay = DEFAULT_RETRY_DELAY_S
        # Verification cache keyed by file path: (size, mtime_ns, spec hashes/size)
        # -> (ok, digest, problem). Hashing a 150MB model on every /api/models poll or job start
        # made status checks very expensive; a file is re-hashed only when it changes.
        self._verify_cache: dict[
            str,
            tuple[
                tuple[
                    int,
                    int,
                    str | None,
                    str | None,
                    str | None,
                    int | None,
                    int | None,
                ],
                bool,
                str | None,
                str | None,
            ],
        ] = {}

    def _verify_cached(self, path: Path, spec: ModelFile) -> tuple[bool, str | None, str | None]:
        try:
            st = path.stat()
        except OSError:
            self._verify_cache.pop(str(path), None)
            return False, None, "file missing"
        key = (
            st.st_size,
            st.st_mtime_ns,
            spec.sha256,
            spec.uncompressed_sha256,
            spec.git_sha1,
            spec.size,
            spec.uncompressed_size,
        )
        cached = self._verify_cache.get(str(path))
        if cached is not None and cached[0] == key:
            return cached[1], cached[2], cached[3]
        ok, digest, problem = verify_stored(path, spec)
        self._verify_cache[str(path)] = (key, ok, digest, problem)
        return ok, digest, problem

    def _invalidate(self, path: Path) -> None:
        self._verify_cache.pop(str(path), None)

    def _cache_verified(self, path: Path, spec: ModelFile, digest: str) -> None:
        """Record `path` as verified in the cache (after finalize_source already checked it).

        `model_status()` may run in a worker thread right after a file is finalized; without
        this entry it would re-hash the file and could race with a concurrent invalidation.
        """
        try:
            st = path.stat()
        except OSError:
            return
        key = (
            st.st_size,
            st.st_mtime_ns,
            spec.sha256,
            spec.uncompressed_sha256,
            spec.git_sha1,
            spec.size,
            spec.uncompressed_size,
        )
        self._verify_cache[str(path)] = (key, True, digest, None)

    # ---- layout ----
    def model_dir(self, engine_id: str, model_id: str) -> Path:
        if not ENGINE_ID_RE.match(engine_id):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"invalid engine id: {engine_id!r}")
        if not is_safe_relative_name(model_id):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"invalid model id: {model_id!r}")
        return self.models_dir / engine_id / model_id

    def file_path(self, engine_id: str, model_id: str, file_name: str) -> Path:
        if not is_safe_relative_name(file_name):
            raise DomainError(ErrorCode.INVALID_REQUEST, f"invalid model file name: {file_name!r}")
        base = self.model_dir(engine_id, model_id)
        target = (base / file_name).resolve()
        if base.resolve() not in target.parents:
            raise DomainError(ErrorCode.INVALID_REQUEST, "model file escapes the model directory")
        return target

    @staticmethod
    def _part_path(target: Path) -> Path:
        return target.with_name(target.name + ".part")

    # ---- status ----
    def _file_status(self, engine_id: str, model_id: str, spec: ModelFile) -> FileStatus:
        target = self.file_path(engine_id, model_id, spec.name)
        part = self._part_path(target)
        part_bytes = part.stat().st_size if part.is_file() else 0
        gz = spec.name.lower().endswith(".gz")
        if not target.is_file():
            return FileStatus(
                name=spec.name,
                present=False,
                verified=False,
                path=str(target),
                size=None,
                expected_size=spec.size,
                expected_sha256=spec.sha256,
                sha256=None,
                gz=gz,
                partial_bytes=part_bytes,
                problem=None,
            )
        actual = target.stat().st_size
        ok, digest, problem = self._verify_cached(target, spec)
        return FileStatus(
            name=spec.name,
            present=True,
            verified=ok,
            path=str(target),
            size=actual,
            expected_size=spec.size,
            expected_sha256=spec.sha256,
            sha256=digest,
            gz=gz,
            partial_bytes=part_bytes,
            problem=problem,
        )

    def _addon_status(
        self, engine_id: str, model_id: str, addon: ModelAddon
    ) -> AddonStatus:
        files = [self._file_status(engine_id, model_id, f) for f in addon.files]
        installed = bool(files) and all(f.present for f in files)
        complete = bool(files) and all(f.present and f.verified for f in files)
        problems = [f"{f.name}: {f.problem}" for f in files if f.problem]
        problem = "; ".join(problems) if problems else None
        if not files:
            problem = "addon declares no files"
        state = self.addon_state_for(
            engine_id,
            model_id,
            addon.id,
            complete=complete,
            total_bytes=sum(f.expected_size or 0 for f in files),
        )
        return AddonStatus(
            id=addon.id,
            name=addon.name,
            installed=installed,
            complete=complete,
            total_bytes=sum(f.expected_size or 0 for f in files),
            problem=problem,
            state=state,
            active=(engine_id, model_id, addon.id) in self._active_addons,
            files=files,
        )

    def model_status(self, descriptor: EngineDescriptor, model: ModelSpec) -> ModelStatus:
        eid = descriptor.id
        if model.source == "api":
            # API models have no files; their config is stored with the registry row and the
            # model is ready as soon as it is defined.
            return ModelStatus(
                engine_id=eid,
                model_id=model.id,
                name=model.name,
                default=model.default,
                installed=True,
                complete=True,
                license=model.license,
                commercial_use=model.commercial_use,
                dir=str(self.model_dir(eid, model.id)),
                files=[],
                addons=[],
                problem=None,
                source=model.source,
                source_url=model.source_url,
                custom=model.custom,
                api_config=redact_secret_params(descriptor, model.config or {}),
            )
        files = [self._file_status(eid, model.id, f) for f in model.files]
        installed = bool(files) and all(f.present for f in files)
        complete = bool(files) and all(f.present and f.verified for f in files)
        problems = [f"{f.name}: {f.problem}" for f in files if f.problem]
        problem = "; ".join(problems) if problems else None
        if not files:
            problem = "manifest declares no files"
        return ModelStatus(
            engine_id=eid,
            model_id=model.id,
            name=model.name,
            default=model.default,
            installed=installed,
            complete=complete,
            license=model.license,
            commercial_use=model.commercial_use,
            dir=str(self.model_dir(eid, model.id)),
            files=files,
            addons=[self._addon_status(eid, model.id, a) for a in model.addons],
            problem=problem,
            source=model.source,
            source_url=model.source_url,
            custom=model.custom,
        )

    # ---- installed (custom) models: installed from Hugging Face, a zip or a local file ----
    def registered_specs(self, engine_id: str) -> list[ModelSpec]:
        with self.db.lock:
            rows = self.db.conn.execute(
                "SELECT * FROM installed_models WHERE engine_id=? ORDER BY created_at, model_id",
                (engine_id,),
            ).fetchall()
        specs: list[ModelSpec] = []
        for row in rows:
            try:
                raw_files = json.loads(row["files_json"] or "[]")
                files = tuple(
                    ModelFile.from_dict(f) for f in raw_files if isinstance(f, dict)
                )
                config: dict[str, Any] | None = None
                raw_config = row["config_json"]
                if raw_config:
                    loaded_config = json.loads(raw_config)
                    if not isinstance(loaded_config, dict):
                        raise ValueError("config_json is not an object")
                    config = loaded_config
            except (ValueError, TypeError, DomainError) as e:
                log.warning(
                    "ignoring corrupt installed model %s/%s: %s", engine_id, row["model_id"], e
                )
                continue
            commercial = row["commercial_use"]
            specs.append(
                ModelSpec(
                    id=row["model_id"],
                    default=False,
                    files=files,
                    license=row["license"],
                    commercial_use=None if commercial is None else bool(commercial),
                    name=row["name"],
                    source=row["source"] or "zip",
                    source_url=row["source_url"],
                    revision=row["revision"],
                    config=config,
                )
            )
        return specs

    def models_for(self, descriptor: EngineDescriptor) -> list[ModelSpec]:
        """Manifest models first, then models installed from Hugging Face, a zip, a file or an API."""
        manifest = list(descriptor.manifest.models)
        declared = {m.id for m in manifest}
        extra = [m for m in self.registered_specs(descriptor.id) if m.id not in declared]
        return manifest + extra

    def default_model_id(self, descriptor: EngineDescriptor) -> str | None:
        """The manifest default model, or the first API model when the manifest declares none.

        Custom file models are never the default; an API model is the only sensible default for
        an engine whose models are all defined through an API (such as `llm-api`).
        """
        mid = descriptor.manifest.default_model_id()
        if mid is not None:
            return mid
        for spec in self.registered_specs(descriptor.id):
            if spec.source == "api":
                return spec.id
        return None

    def _check_new_model_id(self, descriptor: EngineDescriptor, model_id: str) -> None:
        if not is_safe_relative_name(model_id) or "/" in model_id:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                f"invalid model id: {model_id!r} (use a single folder name, no `/`)",
            )
        declared = {m.id for m in descriptor.manifest.models}
        if model_id in declared:
            raise DomainError(
                ErrorCode.INVALID_MODEL,
                f"model `{model_id}` is declared by the `{descriptor.id}` manifest; choose another model id",
            )

    def register_installed(
        self,
        descriptor: EngineDescriptor,
        model_id: str,
        *,
        name: str | None,
        source: str,
        files: list[ModelFile] | tuple[ModelFile, ...],
        source_url: str | None = None,
        revision: str | None = None,
        license: str | None = None,
        commercial_use: bool | None = None,
        config: dict[str, Any] | None = None,
    ) -> ModelSpec:
        """Create/replace the registry row of a custom installed model."""
        eid = descriptor.id
        self.model_dir(eid, model_id)  # validates engine id and model id
        self._check_new_model_id(descriptor, model_id)
        now = int(time.time())
        files_json = json.dumps([f.to_dict() for f in files], ensure_ascii=False)
        config_json = json.dumps(config, ensure_ascii=False) if config is not None else None
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO installed_models(engine_id, model_id, name, source, source_url, revision, "
                "license, commercial_use, files_json, config_json, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(engine_id, model_id) DO UPDATE SET "
                "name=excluded.name, source=excluded.source, source_url=excluded.source_url, "
                "revision=excluded.revision, license=excluded.license, "
                "commercial_use=excluded.commercial_use, files_json=excluded.files_json, "
                "config_json=excluded.config_json, updated_at=excluded.updated_at",
                (
                    eid,
                    model_id,
                    name or model_id,
                    source,
                    source_url,
                    revision,
                    license,
                    None if commercial_use is None else int(bool(commercial_use)),
                    files_json,
                    config_json,
                    now,
                    now,
                ),
            )
        spec, _ = self.find_model(descriptor, model_id)
        if spec is None:  # pragma: no cover - defensive
            raise DomainError(ErrorCode.INTERNAL, f"could not register model `{model_id}`")
        return spec

    def unregister_installed(self, engine_id: str, model_id: str) -> None:
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "DELETE FROM installed_models WHERE engine_id=? AND model_id=?",
                (engine_id, model_id),
            )
            self.db.conn.execute(
                "DELETE FROM model_state WHERE engine_id=? AND model_id=?",
                (engine_id, model_id),
            )
            self.db.conn.execute(
                "DELETE FROM model_addon_state WHERE engine_id=? AND model_id=?",
                (engine_id, model_id),
            )

    def delete_installed_model(self, descriptor: EngineDescriptor, model_id: str) -> None:
        """Remove a custom installed model: its files on disk, its registry row and its state."""
        spec, _ = self.find_model(descriptor, model_id)
        if spec is None:
            raise DomainError(ErrorCode.INVALID_MODEL, f"unknown model `{model_id}`")
        if not spec.custom:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                f"model `{model_id}` is declared by the `{descriptor.id}` manifest and cannot be removed",
            )
        if (descriptor.id, spec.id) in self._active:
            raise DomainError(ErrorCode.BUSY, f"model `{model_id}` is in use by an install/download")
        target = self.model_dir(descriptor.id, spec.id)
        try:
            if target.exists():
                shutil.rmtree(target)
        except OSError as e:
            raise DomainError(
                ErrorCode.RUNTIME_ERROR, f"could not remove model files: {e}"
            ) from e
        self._verify_cache.clear()
        self.unregister_installed(descriptor.id, spec.id)

    def update_installed_metadata(
        self, descriptor: EngineDescriptor, model_id: str, changes: dict[str, Any]
    ) -> ModelStatus:
        """Update usage-type metadata (commercial_use / license) of a custom installed model."""
        spec, _ = self.find_model(descriptor, model_id)
        if spec is None:
            raise DomainError(ErrorCode.INVALID_MODEL, f"unknown model `{model_id}`")
        if not spec.custom:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                f"model `{model_id}` is declared by the `{descriptor.id}` manifest; "
                "its license comes from the manifest and cannot be edited",
            )
        fields: list[str] = []
        params: list[Any] = []
        if "commercial_use" in changes:
            value = changes["commercial_use"]
            if value is not None and not isinstance(value, bool):
                raise DomainError(ErrorCode.INVALID_INPUT, "commercial_use must be true, false or null")
            fields.append("commercial_use=?")
            params.append(None if value is None else int(value))
        if "license" in changes:
            value = changes["license"]
            if value is not None:
                if not isinstance(value, str):
                    raise DomainError(ErrorCode.INVALID_INPUT, "license must be a string or null")
                value = value.strip()[:200] or None
            fields.append("license=?")
            params.append(value)
        if not fields:
            return self.model_status(descriptor, spec)
        fields.append("updated_at=?")
        params.extend([int(time.time()), descriptor.id, spec.id])
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                f"UPDATE installed_models SET {', '.join(fields)} "
                "WHERE engine_id=? AND model_id=?",
                tuple(params),
            )
        updated, _ = self.find_model(descriptor, spec.id)
        return self.model_status(descriptor, updated or spec)

    def engine_models(self, descriptor: EngineDescriptor) -> list[ModelStatus]:
        return [self.model_status(descriptor, m) for m in self.models_for(descriptor)]

    def find_model(self, descriptor: EngineDescriptor, model_id: str | None) -> tuple[ModelSpec | None, bool]:
        """(ModelSpec, is_default) for `model_id` or the manifest default.

        `model_id=None` always resolves to a manifest model (installed models are never the
        default); an explicit id may also name an installed model.
        """
        m = descriptor.manifest
        manifest_models = list(m.models)
        if model_id is None:
            if not manifest_models:
                return None, False
            for mod in manifest_models:
                if mod.default:
                    return mod, True
            return manifest_models[0], True
        for mod in manifest_models:
            if mod.id == model_id:
                return mod, False
        for mod in self.registered_specs(descriptor.id):
            if mod.id == model_id:
                return mod, False
        return None, False

    def find_addon(
        self, descriptor: EngineDescriptor, model_id: str | None, addon_id: str
    ) -> tuple[ModelSpec, ModelAddon]:
        spec, _ = self.find_model(descriptor, model_id)
        if spec is None:
            raise DomainError(ErrorCode.INVALID_MODEL, f"unknown model `{model_id}`")
        addon = next((a for a in spec.addons if a.id == addon_id), None)
        if addon is None:
            raise DomainError(
                ErrorCode.INVALID_MODEL,
                f"model `{spec.id}` has no addon `{addon_id}`",
            )
        return spec, addon

    def default_model_dir(self, descriptor: EngineDescriptor, model_id: str | None) -> str | None:
        """Storage directory for a model when one is declared in the manifest."""
        spec, _ = self.find_model(descriptor, model_id)
        if spec is None:
            return None
        return str(self.model_dir(descriptor.id, spec.id))

    def model_dir_if_installed(self, descriptor: EngineDescriptor, model_id: str | None) -> str | None:
        """Existing model directory only when the model is completely installed and verified."""
        spec, _ = self.find_model(descriptor, model_id)
        if spec is None or not spec.files:
            return None
        st = self.model_status(descriptor, spec)
        return st.dir if st.complete else None

    # ---- state persistence ----
    def _set_state(
        self,
        engine_id: str,
        model_id: str,
        state: str,
        total: int | None = None,
        downloaded: int | None = None,
        error: str | None = None,
    ) -> None:
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO model_state(engine_id, model_id, state, total_bytes, downloaded_bytes, error, updated_at) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(engine_id, model_id) DO UPDATE SET "
                "state=excluded.state, total_bytes=excluded.total_bytes, "
                "downloaded_bytes=excluded.downloaded_bytes, error=excluded.error, updated_at=excluded.updated_at",
                (engine_id, model_id, state, total, downloaded, error, int(time.time())),
            )

    def get_state(self, engine_id: str, model_id: str) -> dict[str, Any]:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT * FROM model_state WHERE engine_id=? AND model_id=?", (engine_id, model_id)
            ).fetchone()
        if row is None:
            return {"state": "idle", "total_bytes": None, "downloaded_bytes": None, "error": None}
        d = dict(row)
        if d.get("state") in ("downloading", "queued") and (engine_id, model_id) not in self._active:
            # The process that was downloading is gone (e.g. the server was restarted): report
            # idle so the UI stops polling and offers to resume; the `.part` files keep progress.
            d["state"] = "idle"
        return d

    def state_for(self, descriptor: EngineDescriptor, status: ModelStatus) -> dict[str, Any]:
        """The `state` dict for an API response, kept consistent with the file status.

        The state row is written just after the last file is finalized; a poll that runs in
        between can see `complete` files with the row still saying `downloading` (or a stale
        `error`). In that window report the derived state instead.
        """
        d = self.get_state(descriptor.id, status.model_id)
        if status.complete and d.get("state") != "installed":
            # All files are present and verified, so the model is installed even if the
            # state row has not been updated yet by the downloading task.
            d = {
                **d,
                "state": "installed",
                "total_bytes": status.total_bytes,
                "downloaded_bytes": status.total_bytes,
                "error": None,
            }
        return d

    def is_active(self, engine_id: str, model_id: str) -> bool:
        return (engine_id, model_id) in self._active

    def _set_addon_state(
        self,
        engine_id: str,
        model_id: str,
        addon_id: str,
        state: str,
        total: int | None = None,
        downloaded: int | None = None,
        error: str | None = None,
    ) -> None:
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO model_addon_state(engine_id, model_id, addon_id, state, "
                "total_bytes, downloaded_bytes, error, updated_at) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(engine_id, model_id, addon_id) DO UPDATE SET "
                "state=excluded.state, total_bytes=excluded.total_bytes, "
                "downloaded_bytes=excluded.downloaded_bytes, error=excluded.error, "
                "updated_at=excluded.updated_at",
                (
                    engine_id,
                    model_id,
                    addon_id,
                    state,
                    total,
                    downloaded,
                    error,
                    int(time.time()),
                ),
            )

    def get_addon_state(self, engine_id: str, model_id: str, addon_id: str) -> dict[str, Any]:
        with self.db.lock:
            row = self.db.conn.execute(
                "SELECT * FROM model_addon_state WHERE engine_id=? AND model_id=? AND addon_id=?",
                (engine_id, model_id, addon_id),
            ).fetchone()
        if row is None:
            return {"state": "idle", "total_bytes": None, "downloaded_bytes": None, "error": None}
        d = dict(row)
        if d.get("state") in ("downloading", "queued") and (
            engine_id,
            model_id,
            addon_id,
        ) not in self._active_addons:
            d["state"] = "idle"
        return d

    def addon_state_for(
        self,
        engine_id: str,
        model_id: str,
        addon_id: str,
        *,
        complete: bool,
        total_bytes: int,
    ) -> dict[str, Any]:
        d = self.get_addon_state(engine_id, model_id, addon_id)
        if complete and d.get("state") != "installed":
            d = {
                **d,
                "state": "installed",
                "total_bytes": total_bytes,
                "downloaded_bytes": total_bytes,
                "error": None,
            }
        return d

    def is_addon_active(self, engine_id: str, model_id: str, addon_id: str) -> bool:
        return (engine_id, model_id, addon_id) in self._active_addons

    # ---- import from a local file ----
    def import_file(
        self,
        descriptor: EngineDescriptor,
        model_id: str,
        file_name: str,
        source_path: str,
    ) -> FileStatus:
        """Copy a local file into the model dir and verify it against the manifest."""
        spec, _ = self.find_model(descriptor, model_id)
        if spec is None:
            raise DomainError(ErrorCode.INVALID_MODEL, f"unknown model `{model_id}`")
        fspec = next((f for f in spec.files if f.name == file_name), None)
        if fspec is None:
            raise DomainError(
                ErrorCode.INVALID_MODEL, f"model `{model_id}` has no file `{file_name}`"
            )
        src = Path(source_path)
        if not str(source_path).strip():
            raise DomainError(ErrorCode.INVALID_REQUEST, "source_path is required")
        if not src.exists():
            raise DomainError(ErrorCode.INVALID_INPUT, f"source file not found: {src}")
        if not src.is_file():
            raise DomainError(ErrorCode.INVALID_INPUT, f"source is not a regular file: {src}")
        if src.stat().st_size == 0:
            raise DomainError(ErrorCode.INVALID_INPUT, f"source file is empty: {src}")
        # Reject symlinks pointing to something we won't read anyway (we only read regular files).
        try:
            src = src.resolve(strict=True)
        except OSError as e:
            raise DomainError(ErrorCode.INVALID_INPUT, f"cannot resolve source: {e}") from e
        target = self.file_path(descriptor.id, model_id, file_name)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".import.tmp")
        try:
            shutil.copyfile(src, tmp)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            raise DomainError(ErrorCode.ARTIFACT_WRITE_FAILED, f"could not copy file: {e}") from e
        try:
            digest = finalize_source(tmp, target, fspec)
        except DomainError as e:
            tmp.unlink(missing_ok=True)
            raise DomainError(ErrorCode.INVALID_MODEL, e.message) from e
        self._part_path(target).unlink(missing_ok=True)
        self._cache_verified(target, fspec, digest)
        log.info("imported model file %s/%s/%s from %s (sha256=%s)", descriptor.id, model_id, file_name, src, digest)
        return self._file_status(descriptor.id, model_id, fspec)

    # ---- import from a model pack (zip) ----
    def import_zip(
        self,
        descriptor: EngineDescriptor,
        model_id: str,
        zip_path: str,
        max_bytes: int | None = None,
    ) -> ModelStatus:
        """Install a model from a zip "model pack".

        The archive may store each manifest file either at the archive root or inside one
        top-level folder (e.g. `microscopy/reader.onnx`). Entries are matched against the
        model's manifest file names; each file is validated (size/sha256, .gz rules) before it
        is moved into place, and extra/unknown entries are ignored. If any manifest file is
        missing or fails verification the model is reported incomplete by `model_status`.
        """
        spec, _ = self.find_model(descriptor, model_id)
        if spec is None:
            raise DomainError(ErrorCode.INVALID_MODEL, f"unknown model `{model_id}`")
        if not spec.files:
            raise DomainError(ErrorCode.INVALID_MODEL, f"model `{spec.id}` declares no files")
        src = Path(zip_path)
        if not str(zip_path).strip():
            raise DomainError(ErrorCode.INVALID_REQUEST, "zip path is required")
        if not src.is_file():
            raise DomainError(ErrorCode.INVALID_INPUT, f"zip file not found: {src}")
        if max_bytes is not None and src.stat().st_size > max_bytes:
            raise DomainError(
                ErrorCode.RESOURCE_EXHAUSTED,
                f"zip file is larger than the {max_bytes} byte limit",
            )
        try:
            zf = zipfile.ZipFile(src)
        except (zipfile.BadZipFile, OSError) as e:
            raise DomainError(ErrorCode.INVALID_INPUT, f"not a valid zip file: {e}") from e
        with zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > MAX_PACK_FILES:
                raise DomainError(
                    ErrorCode.INVALID_INPUT, f"model pack has too many files ({len(infos)} > {MAX_PACK_FILES})"
                )
            total = sum(i.file_size for i in infos)
            if total > MAX_PACK_UNCOMPRESSED_BYTES:
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    f"model pack is too large uncompressed ({total} bytes)",
                )
            # Split every member into path segments; skip unsafe entries entirely.
            segmented: list[tuple[tuple[str, ...], zipfile.ZipInfo]] = []
            for info in infos:
                parts = tuple(
                    p for p in info.filename.replace("\\", "/").split("/") if p not in ("", ".")
                )
                if not parts or any(p == ".." for p in parts):
                    continue
                if info.flag_bits & 0x1:
                    raise DomainError(
                        ErrorCode.INVALID_INPUT, f"model pack member is encrypted: {info.filename}"
                    )
                segmented.append((parts, info))
            # Map manifest file name -> zip member: exact path at the root, or the same path
            # under exactly one leading folder (e.g. `microscopy/reader.onnx`).
            by_name: dict[str, zipfile.ZipInfo] = {}
            for fspec in spec.files:
                want = tuple(fspec.name.split("/"))
                exact = [info for parts, info in segmented if parts == want]
                nested = [info for parts, info in segmented if len(parts) == len(want) + 1 and parts[1:] == want]
                if exact:
                    by_name[fspec.name] = exact[0]
                elif nested:
                    by_name[fspec.name] = nested[0]
            missing = [f.name for f in spec.files if f.name not in by_name]
            if missing:
                raise DomainError(
                    ErrorCode.INVALID_MODEL,
                    "model pack is missing files: " + ", ".join(missing),
                )
            imported: list[str] = []
            for fspec in spec.files:
                info = by_name[fspec.name]
                if info.file_size > MAX_PACK_FILE_BYTES:
                    raise DomainError(
                        ErrorCode.INVALID_INPUT, f"model pack member is too large: {fspec.name}"
                    )
                if info.file_size == 0:
                    raise DomainError(ErrorCode.INVALID_INPUT, f"model pack member is empty: {fspec.name}")
                target = self.file_path(descriptor.id, spec.id, fspec.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(target.name + ".zip.tmp")
                try:
                    with zf.open(info) as zin, open(tmp, "wb") as zout:
                        shutil.copyfileobj(zin, zout, CHUNK_SIZE)
                except (zipfile.BadZipFile, OSError, RuntimeError) as e:
                    tmp.unlink(missing_ok=True)
                    raise DomainError(
                        ErrorCode.INVALID_INPUT, f"could not extract `{fspec.name}`: {e}"
                    ) from e
                try:
                    digest = finalize_source(tmp, target, fspec)
                except DomainError as e:
                    tmp.unlink(missing_ok=True)
                    raise DomainError(ErrorCode.INVALID_MODEL, e.message) from e
                self._part_path(target).unlink(missing_ok=True)
                self._cache_verified(target, fspec, digest)
                imported.append(f"{fspec.name} (sha256={digest})")
                log.info(
                    "imported model file %s/%s/%s from model pack %s", descriptor.id, spec.id, fspec.name, src
                )
        status = self.model_status(descriptor, spec)
        if status.complete:
            self._set_state(descriptor.id, spec.id, "installed", status.total_bytes, status.total_bytes)
        elif status.problem:
            self._set_state(
                descriptor.id, spec.id, "error", status.total_bytes, None, error=status.problem
            )
        else:
            # Some manifest files are still missing; nothing is wrong with the ones installed.
            self._set_state(descriptor.id, spec.id, "partial", status.total_bytes, None)
        return status

    # ---- install from a Hugging Face URL ----
    async def preview_hf(
        self, url: str, client: httpx.AsyncClient | None = None
    ) -> HfPreview:
        """Parse + resolve a Hugging Face link into a file list (no writes to disk)."""
        ref = parse_hf_url(url, self.hf_endpoint)
        own = client is None
        if own:
            client = default_client()
        try:
            return await hf_preview(client, self.hf_endpoint, ref)
        finally:
            if own:
                await client.aclose()

    async def install_hf(
        self,
        descriptor: EngineDescriptor,
        model_id: str,
        url: str,
        *,
        name: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> ModelSpec:
        """Resolve a Hugging Face link, register the model and return its spec.

        Files are not downloaded here: the caller starts `download_model` (in the background,
        or awaited with `wait=true`), which resumes/retries from the stored file list.
        """
        eid = descriptor.id
        self.model_dir(eid, model_id)
        self._check_new_model_id(descriptor, model_id)
        if (eid, model_id) in self._active:
            raise DomainError(ErrorCode.BUSY, f"model `{model_id}` is already being downloaded")
        info = await self.preview_hf(url, client=client)
        return self.register_installed(
            descriptor,
            model_id,
            name=name or model_id,
            source="hf",
            files=info.files,
            source_url=url.strip(),
            revision=info.commit,
            license=info.license,
            commercial_use=info.commercial_use,
        )

    # ---- install from a zip of the model folder (custom model) ----
    def install_zip_model(
        self,
        descriptor: EngineDescriptor,
        model_id: str | None,
        zip_path: str,
        *,
        name: str | None = None,
        max_bytes: int | None = None,
    ) -> ModelStatus:
        """Install a model from a zip holding its folder (at the root or one top-level folder).

        Unlike the manifest-bound `import_zip`, nothing must match an engine manifest: the
        extracted files become an installed model for `descriptor`, and each file's sha256 is
        recorded during extraction. An optional `model.json` at the model root may carry
        `{"id", "name", "engine", "license", "commercial_use"}`.
        """
        src = Path(zip_path)
        if not str(zip_path).strip():
            raise DomainError(ErrorCode.INVALID_REQUEST, "zip path is required")
        if not src.is_file():
            raise DomainError(ErrorCode.INVALID_INPUT, f"zip file not found: {src}")
        if max_bytes is not None and src.stat().st_size > max_bytes:
            raise DomainError(
                ErrorCode.RESOURCE_EXHAUSTED,
                f"zip file is larger than the {max_bytes} byte limit",
            )
        try:
            zf = zipfile.ZipFile(src)
        except (zipfile.BadZipFile, OSError) as e:
            raise DomainError(ErrorCode.INVALID_INPUT, f"not a valid zip file: {e}") from e
        with zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if len(infos) > MAX_PACK_FILES:
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    f"model pack has too many files ({len(infos)} > {MAX_PACK_FILES})",
                )
            total = sum(i.file_size for i in infos)
            if total > MAX_PACK_UNCOMPRESSED_BYTES:
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    f"model pack is too large uncompressed ({total} bytes)",
                )
            entries: list[tuple[tuple[str, ...], zipfile.ZipInfo]] = []
            for info in infos:
                parts = tuple(
                    p for p in info.filename.replace("\\", "/").split("/") if p not in ("", ".")
                )
                if not parts or any(p == ".." for p in parts):
                    continue
                if any(p.startswith(".") or p == "__MACOSX" for p in parts):
                    continue
                if info.flag_bits & 0x1:
                    raise DomainError(
                        ErrorCode.INVALID_INPUT,
                        f"model pack member is encrypted: {info.filename}",
                    )
                entries.append((parts, info))
            if not entries:
                raise DomainError(ErrorCode.INVALID_INPUT, "zip has no model files")
            meta: dict[str, Any] = {}
            meta_entries = sorted(
                (e for e in entries if e[0][-1] == ZIP_META_NAME and len(e[0]) <= 2),
                key=lambda e: len(e[0]),
            )
            if meta_entries:
                _, meta_info = meta_entries[0]
                if meta_info.file_size > 1024 * 1024:
                    raise DomainError(ErrorCode.INVALID_INPUT, "model.json is too large")
                try:
                    loaded = json.loads(zf.read(meta_info).decode("utf-8"))
                except (
                    UnicodeDecodeError,
                    ValueError,
                    OSError,
                    RuntimeError,
                    zipfile.BadZipFile,
                ) as e:
                    raise DomainError(ErrorCode.INVALID_INPUT, f"invalid model.json: {e}") from e
                if isinstance(loaded, dict):
                    meta = loaded
            # A single top-level folder wraps the model (the zip packs the model folder itself).
            # A root-level model.json does not count as a folder name.
            content_parts = [
                parts
                for parts, _ in entries
                if not (len(parts) == 1 and parts[0] == ZIP_META_NAME)
            ]
            if not content_parts:
                raise DomainError(ErrorCode.INVALID_INPUT, "zip has no model files")
            first_segments = {parts[0] for parts in content_parts}
            strip_top = len(first_segments) == 1 and all(len(parts) > 1 for parts in content_parts)
            top = next(iter(first_segments)) if strip_top else None
            files: list[tuple[str, zipfile.ZipInfo]] = []
            for parts, info in entries:
                rel_parts = parts[1:] if strip_top else parts
                if len(rel_parts) == 1 and rel_parts[0] == ZIP_META_NAME:
                    continue  # metadata file, not part of the model
                rel = "/".join(rel_parts)
                if not rel or not is_safe_relative_name(rel):
                    continue
                files.append((rel, info))
            if not files:
                raise DomainError(ErrorCode.INVALID_INPUT, "zip has no model files")
            chosen = (model_id or "").strip()
            if not chosen and isinstance(meta.get("id"), str):
                chosen = meta["id"].strip()
            if not chosen and top:
                chosen = top
            if not chosen:
                chosen = src.stem
            if not is_safe_relative_name(chosen):
                raise DomainError(ErrorCode.INVALID_REQUEST, f"invalid model id: {chosen!r}")
            declared_engine = meta.get("engine")
            if (
                isinstance(declared_engine, str)
                and declared_engine
                and declared_engine != descriptor.id
            ):
                raise DomainError(
                    ErrorCode.INVALID_INPUT,
                    f"model.json declares engine `{declared_engine}` but this zip is being "
                    f"installed for `{descriptor.id}`",
                )
            self.model_dir(descriptor.id, chosen)
            self._check_new_model_id(descriptor, chosen)
            key = (descriptor.id, chosen)
            if key in self._active:
                raise DomainError(ErrorCode.BUSY, f"model `{chosen}` is being downloaded")
            target_dir = self.model_dir(descriptor.id, chosen)
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            stage = target_dir.with_name(target_dir.name + ".installing")
            shutil.rmtree(stage, ignore_errors=True)
            stage.mkdir(parents=True)
            installed_files: list[ModelFile] = []
            try:
                for rel, info in files:
                    if info.file_size > MAX_PACK_FILE_BYTES:
                        raise DomainError(
                            ErrorCode.INVALID_INPUT, f"model pack member is too large: {rel}"
                        )
                    if info.file_size == 0:
                        raise DomainError(
                            ErrorCode.INVALID_INPUT, f"model pack member is empty: {rel}"
                        )
                    dest = stage / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    h = hashlib.sha256()
                    written = 0
                    try:
                        with zf.open(info) as zin, open(dest, "wb") as zout:
                            while True:
                                chunk = zin.read(CHUNK_SIZE)
                                if not chunk:
                                    break
                                written += len(chunk)
                                h.update(chunk)
                                zout.write(chunk)
                    except (zipfile.BadZipFile, OSError, RuntimeError) as e:
                        raise DomainError(
                            ErrorCode.INVALID_INPUT, f"could not extract `{rel}`: {e}"
                        ) from e
                    installed_files.append(
                        ModelFile(name=rel, sha256=h.hexdigest(), size=written)
                    )
                old = target_dir.with_name(target_dir.name + ".old")
                if target_dir.exists():
                    shutil.rmtree(old, ignore_errors=True)
                    os.replace(target_dir, old)
                    try:
                        os.replace(stage, target_dir)
                    except BaseException:
                        # The swap failed: put the previous model back so it is not lost in
                        # `.old`; the outer handler removes the staged directory.
                        try:
                            if old.exists() and not target_dir.exists():
                                os.replace(old, target_dir)
                        except OSError:
                            log.exception(
                                "could not restore previous model %s from %s", target_dir, old
                            )
                        raise
                    shutil.rmtree(old, ignore_errors=True)
                else:
                    os.replace(stage, target_dir)
            except BaseException:
                shutil.rmtree(stage, ignore_errors=True)
                raise
        self._verify_cache.clear()
        meta_name = meta.get("name") if isinstance(meta.get("name"), str) else None
        meta_license = meta.get("license") if isinstance(meta.get("license"), str) else None
        meta_commercial = (
            meta.get("commercial_use") if isinstance(meta.get("commercial_use"), bool) else None
        )
        spec = self.register_installed(
            descriptor,
            chosen,
            name=(name or "").strip() or meta_name or chosen,
            source="zip",
            files=installed_files,
            license=meta_license,
            commercial_use=meta_commercial,
        )
        status = self.model_status(descriptor, spec)
        self._set_state(
            descriptor.id, spec.id, "installed", status.total_bytes, status.total_bytes
        )
        return status

    # ---- install a single local model file (e.g. a GGUF model) ----
    def install_local_file(
        self,
        descriptor: EngineDescriptor,
        model_id: str | None,
        source_path: str,
        *,
        file_name: str | None = None,
        name: str | None = None,
    ) -> ModelStatus:
        """Install one local model file (e.g. a `.gguf` file) as a custom model.

        `file_name` is the original browser upload name when the source is a temporary upload;
        for a server-side path the source file's base name is used. The file is copied into
        `<models>/<engine>/<model_id>/`, its sha256/size are recorded as the model's file list,
        and it becomes available to every engine/model picker like models installed from a zip.
        """
        if not str(source_path).strip():
            raise DomainError(ErrorCode.INVALID_REQUEST, "source_path is required")
        src = Path(source_path)
        if not src.is_file():
            raise DomainError(ErrorCode.INVALID_INPUT, f"source file not found: {src}")
        try:
            src_size = src.stat().st_size
        except OSError as e:
            raise DomainError(ErrorCode.INVALID_INPUT, f"cannot read source file: {e}") from e
        if src_size == 0:
            raise DomainError(ErrorCode.INVALID_INPUT, f"source file is empty: {src}")
        if src_size > MAX_PACK_FILE_BYTES:
            raise DomainError(
                ErrorCode.INVALID_INPUT,
                f"model file is larger than the {MAX_PACK_FILE_BYTES} byte limit",
            )
        original = (file_name or "").strip() or src.name
        stored_name = safe_model_file_name(original)
        chosen = (model_id or "").strip() or suggest_model_id(original or src.name)
        self.model_dir(descriptor.id, chosen)
        self._check_new_model_id(descriptor, chosen)
        key = (descriptor.id, chosen)
        if key in self._active:
            raise DomainError(ErrorCode.BUSY, f"model `{chosen}` is being downloaded")
        target_dir = self.model_dir(descriptor.id, chosen)
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        stage = target_dir.with_name(target_dir.name + ".installing")
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        digest = hashlib.sha256()
        written = 0
        try:
            dest = stage / stored_name
            try:
                with open(src, "rb") as zin, open(dest, "wb") as zout:
                    while True:
                        chunk = zin.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_PACK_FILE_BYTES:
                            raise DomainError(
                                ErrorCode.INVALID_INPUT,
                                f"model file is larger than the {MAX_PACK_FILE_BYTES} byte limit",
                            )
                        digest.update(chunk)
                        zout.write(chunk)
            except DomainError:
                raise
            except OSError as e:
                raise DomainError(
                    ErrorCode.INVALID_INPUT, f"could not read source file: {e}"
                ) from e
            if written == 0:
                raise DomainError(ErrorCode.INVALID_INPUT, "source file is empty")
            old = target_dir.with_name(target_dir.name + ".old")
            if target_dir.exists():
                shutil.rmtree(old, ignore_errors=True)
                os.replace(target_dir, old)
                try:
                    os.replace(stage, target_dir)
                except BaseException:
                    try:
                        if old.exists() and not target_dir.exists():
                            os.replace(old, target_dir)
                    except OSError:
                        log.exception(
                            "could not restore previous model %s from %s", target_dir, old
                        )
                    raise
                shutil.rmtree(old, ignore_errors=True)
            else:
                os.replace(stage, target_dir)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        self._verify_cache.clear()
        spec = self.register_installed(
            descriptor,
            chosen,
            name=(name or "").strip() or chosen,
            source="local",
            files=[ModelFile(name=stored_name, sha256=digest.hexdigest(), size=written)],
        )
        status = self.model_status(descriptor, spec)
        self._set_state(
            descriptor.id, spec.id, "installed", status.total_bytes, status.total_bytes
        )
        return status

    # ---- define a model available through an API (no files) ----
    def install_api_model(
        self,
        descriptor: EngineDescriptor,
        model_id: str | None,
        config: dict[str, Any],
        *,
        name: str | None = None,
    ) -> ModelStatus:
        """Register a model available through an API, as declared by the engine's `api_model`.

        `config` holds the values of the manifest params listed in `manifest.api_model.params`
        (for example `base_url`, `model_name`, `api_key`). They are validated against the same
        param schemas, stored on the custom model row (secret values are masked in API
        responses) and merged into job params when this model is selected.
        """
        api = descriptor.manifest.api_model
        if api is None:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                f"engine `{descriptor.id}` does not declare API model support (`api_model`)",
            )
        if not isinstance(config, dict):
            raise DomainError(ErrorCode.INVALID_REQUEST, "API model `config` must be an object")
        unknown = sorted(set(config) - set(api.params))
        if unknown:
            raise DomainError(
                ErrorCode.INVALID_REQUEST,
                f"unknown API model field(s) for `{descriptor.id}`: {', '.join(unknown)}",
            )
        stored: dict[str, Any] = {}
        for key in api.params:
            schema = descriptor.manifest.params.get(key) or {}
            if key in config and config[key] is not None:
                stored[key] = validate_param_value(key, schema, config[key])
            elif "default" in schema:
                stored[key] = schema["default"]
        for key in api.required:
            value = stored.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                raise DomainError(
                    ErrorCode.INVALID_REQUEST,
                    f"API model field `{key}` is required and must not be empty",
                )
        chosen = (model_id or "").strip()
        hint = stored.get(api.id_from) if api.id_from else None
        if not chosen and isinstance(hint, str) and hint.strip():
            chosen = suggest_model_id(hint)
        if not chosen:
            raise DomainError(ErrorCode.INVALID_REQUEST, "model_id is required for an API model")
        self.model_dir(descriptor.id, chosen)
        self._check_new_model_id(descriptor, chosen)
        display = (name or "").strip() or None
        if display is None and isinstance(hint, str) and hint.strip():
            display = hint.strip()
        source_url = None
        if api.url_param:
            raw_url = stored.get(api.url_param)
            if isinstance(raw_url, str) and raw_url.strip():
                source_url = raw_url.strip()
        spec = self.register_installed(
            descriptor,
            chosen,
            name=display or chosen,
            source="api",
            files=[],
            source_url=source_url,
            config=stored,
        )
        self._set_state(descriptor.id, spec.id, "installed", 0, 0)
        return self.model_status(descriptor, spec)

    # ---- download with resume ----
    def _lock(self, key: tuple[str, str]) -> asyncio.Lock:
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]

    def _addon_lock(self, key: tuple[str, str, str]) -> asyncio.Lock:
        if key not in self._addon_locks:
            self._addon_locks[key] = asyncio.Lock()
        return self._addon_locks[key]

    async def download_model(
        self,
        descriptor: EngineDescriptor,
        model_id: str | None,
        *,
        file_name: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
    ) -> ModelStatus:
        """Download all files of `model_id` (or one file) with resume + sha256 verification."""
        spec, _ = self.find_model(descriptor, model_id)
        if spec is None:
            raise DomainError(ErrorCode.INVALID_MODEL, f"unknown model `{model_id}`")
        if not spec.files:
            raise DomainError(ErrorCode.INVALID_MODEL, f"model `{spec.id}` declares no files")
        files = list(spec.files)
        if file_name is not None:
            files = [f for f in files if f.name == file_name]
            if not files:
                raise DomainError(ErrorCode.INVALID_MODEL, f"model `{spec.id}` has no file `{file_name}`")
        key = (descriptor.id, spec.id)
        if key in self._active:
            raise DomainError(ErrorCode.BUSY, f"model `{spec.id}` is already being downloaded")
        self._active.add(key)
        total = sum(f.size or 0 for f in files)
        completed_bytes = 0
        try:
            async with self._lock(key):
                own_client = client is None
                if own_client:
                    client = httpx.AsyncClient(
                        follow_redirects=True,
                        headers={"User-Agent": USER_AGENT},
                        timeout=httpx.Timeout(timeout, connect=15.0),
                    )
                try:
                    for fspec in files:
                        base = completed_bytes
                        on_progress = self._progress_reporter(descriptor.id, spec.id, total, base)
                        self._set_state(descriptor.id, spec.id, "downloading", total, base)
                        size = await self._download_one(
                            descriptor.id, spec.id, fspec, client, on_progress=on_progress
                        )
                        completed_bytes += fspec.size if fspec.size is not None else size
                        self._set_state(descriptor.id, spec.id, "downloading", total, completed_bytes)
                except DomainError as e:
                    self._set_state(
                        descriptor.id,
                        spec.id,
                        "error",
                        total,
                        self._bytes_on_disk(descriptor.id, spec.id, files),
                        error=e.message,
                    )
                    raise
                finally:
                    if own_client:
                        await client.aclose()
                status = await asyncio.to_thread(self.model_status, descriptor, spec)
                if status.complete:
                    self._set_state(descriptor.id, spec.id, "installed", total, total)
                elif status.problem:
                    self._set_state(
                        descriptor.id,
                        spec.id,
                        "error",
                        total,
                        completed_bytes,
                        error=status.problem,
                    )
                else:
                    # e.g. a single file was requested and other manifest files are missing.
                    self._set_state(
                        descriptor.id, spec.id, "partial", total, completed_bytes
                    )
                return status
        finally:
            self._active.discard(key)

    async def download_addon(
        self,
        descriptor: EngineDescriptor,
        model_id: str | None,
        addon_id: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 60.0,
    ) -> AddonStatus:
        """Download all files of one manifest add-on into its base model directory."""
        spec, addon = self.find_addon(descriptor, model_id, addon_id)
        if not addon.files:
            raise DomainError(ErrorCode.INVALID_MODEL, f"addon `{addon.id}` declares no files")
        key = (descriptor.id, spec.id, addon.id)
        if key in self._active_addons:
            raise DomainError(ErrorCode.BUSY, f"addon `{addon.id}` is already being downloaded")
        self._active_addons.add(key)
        files = list(addon.files)
        total = sum(f.size or 0 for f in files)
        completed_bytes = 0
        try:
            async with self._addon_lock(key):
                own_client = client is None
                if own_client:
                    client = httpx.AsyncClient(
                        follow_redirects=True,
                        headers={"User-Agent": USER_AGENT},
                        timeout=httpx.Timeout(timeout, connect=15.0),
                    )
                try:
                    for fspec in files:
                        base = completed_bytes
                        on_progress = self._addon_progress_reporter(
                            descriptor.id, spec.id, addon.id, total, base
                        )
                        self._set_addon_state(
                            descriptor.id, spec.id, addon.id, "downloading", total, base
                        )
                        size = await self._download_one(
                            descriptor.id,
                            spec.id,
                            fspec,
                            client,
                            on_progress=on_progress,
                        )
                        completed_bytes += fspec.size if fspec.size is not None else size
                        self._set_addon_state(
                            descriptor.id,
                            spec.id,
                            addon.id,
                            "downloading",
                            total,
                            completed_bytes,
                        )
                except DomainError as e:
                    self._set_addon_state(
                        descriptor.id,
                        spec.id,
                        addon.id,
                        "error",
                        total,
                        self._bytes_on_disk(descriptor.id, spec.id, files),
                        error=e.message,
                    )
                    raise
                finally:
                    if own_client:
                        await client.aclose()
                status = await asyncio.to_thread(
                    self._addon_status, descriptor.id, spec.id, addon
                )
                if status.complete:
                    self._set_addon_state(
                        descriptor.id, spec.id, addon.id, "installed", total, total
                    )
                elif status.problem:
                    self._set_addon_state(
                        descriptor.id,
                        spec.id,
                        addon.id,
                        "error",
                        total,
                        completed_bytes,
                        error=status.problem,
                    )
                else:
                    self._set_addon_state(
                        descriptor.id, spec.id, addon.id, "partial", total, completed_bytes
                    )
                return await asyncio.to_thread(
                    self._addon_status, descriptor.id, spec.id, addon
                )
        finally:
            self._active_addons.discard(key)

    def remove_addon(
        self, descriptor: EngineDescriptor, model_id: str, addon_id: str
    ) -> AddonStatus:
        """Remove an add-on's files and state from the base model directory."""
        spec, addon = self.find_addon(descriptor, model_id, addon_id)
        key = (descriptor.id, spec.id, addon.id)
        if key in self._active_addons:
            raise DomainError(
                ErrorCode.BUSY, f"addon `{addon.id}` is being downloaded"
            )
        for fspec in addon.files:
            target = self.file_path(descriptor.id, spec.id, fspec.name)
            part = self._part_path(target)
            try:
                target.unlink(missing_ok=True)
                part.unlink(missing_ok=True)
            except OSError as e:
                raise DomainError(
                    ErrorCode.RUNTIME_ERROR,
                    f"could not remove addon file `{fspec.name}`: {e}",
                ) from e
            self._invalidate(target)
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "DELETE FROM model_addon_state WHERE engine_id=? AND model_id=? AND addon_id=?",
                (descriptor.id, spec.id, addon.id),
            )
        return self._addon_status(descriptor.id, spec.id, addon)

    def _progress_reporter(
        self, engine_id: str, model_id: str, total: int, base_bytes: int
    ) -> Callable[[int], None]:
        """Throttled writer of `model_state.downloaded_bytes` while a file streams."""

        last = {"bytes": base_bytes, "time": time.monotonic()}

        def on_progress(file_bytes: int) -> None:
            done = base_bytes + file_bytes
            now = time.monotonic()
            if done == last["bytes"]:
                return
            if (
                done - last["bytes"] < PROGRESS_MIN_BYTES
                and now - last["time"] < PROGRESS_MIN_INTERVAL_S
            ):
                return
            last["bytes"] = done
            last["time"] = now
            self._set_state(engine_id, model_id, "downloading", total, done)

        return on_progress

    def _addon_progress_reporter(
        self,
        engine_id: str,
        model_id: str,
        addon_id: str,
        total: int,
        base_bytes: int,
    ) -> Callable[[int], None]:
        """Throttled writer of `model_addon_state.downloaded_bytes` while a file streams."""

        last = {"bytes": base_bytes, "time": time.monotonic()}

        def on_progress(file_bytes: int) -> None:
            done = base_bytes + file_bytes
            now = time.monotonic()
            if done == last["bytes"]:
                return
            if (
                done - last["bytes"] < PROGRESS_MIN_BYTES
                and now - last["time"] < PROGRESS_MIN_INTERVAL_S
            ):
                return
            last["bytes"] = done
            last["time"] = now
            self._set_addon_state(
                engine_id, model_id, addon_id, "downloading", total, done
            )

        return on_progress

    def _bytes_on_disk(self, engine_id: str, model_id: str, files: list[ModelFile]) -> int:
        total = 0
        for f in files:
            target = self.file_path(engine_id, model_id, f.name)
            p = target if target.is_file() else self._part_path(target)
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                pass
        return total

    @staticmethod
    def describe_http_error(e: httpx.HTTPError) -> str:
        """Readable description: httpx exception classes have an empty `str()` for timeouts and
        dropped connections (e.g. `httpx.ReadTimeout('')`), so include the class name."""
        text = str(e).strip()
        name = type(e).__name__
        return f"{name}: {text}" if text else name

    async def _download_one(
        self,
        engine_id: str,
        model_id: str,
        fspec: ModelFile,
        client: httpx.AsyncClient,
        on_progress: Callable[[int], None] | None = None,
    ) -> int:
        """Download one file to its `.part`, verify and move it into place.

        Returns the stored file size. Transient transport errors (timeouts, dropped
        connections) are retried up to `self.download_attempts` times, resuming from the
        `.part` offset.
        """
        target = self.file_path(engine_id, model_id, fspec.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Already present and valid -> nothing to download.
        if target.is_file():
            ok, _, _ = self._verify_cached(target, fspec)
            if ok:
                self._part_path(target).unlink(missing_ok=True)
                return target.stat().st_size
            target.unlink()
        if not fspec.url:
            raise DomainError(
                ErrorCode.MODEL_NOT_FOUND,
                f"file `{fspec.name}` has no url in the manifest; use local import instead",
            )
        if not fspec.url.lower().startswith(("http://", "https://")):
            raise DomainError(
                ErrorCode.INVALID_MODEL, f"unsupported url for `{fspec.name}`: {fspec.url}"
            )
        part = self._part_path(target)
        attempts = max(1, int(self.download_attempts))
        resumed_416 = False
        for attempt in range(1, attempts + 1):
            resumed_416 = False
            existing = part.stat().st_size if part.is_file() else 0
            if fspec.size is not None and existing > fspec.size:
                part.unlink()
                existing = 0
            if on_progress is not None:
                on_progress(existing)
            headers: dict[str, str] = {}
            if existing > 0:
                headers["Range"] = f"bytes={existing}-"
            try:
                async with client.stream("GET", fspec.url, headers=headers) as resp:
                    if resp.status_code in (200, 206):
                        mode = "ab"
                        written = existing
                        if resp.status_code == 200 and existing > 0:
                            # Server ignored Range: restart from scratch.
                            mode = "wb"
                            existing = 0
                            written = 0
                        elif resp.status_code == 206:
                            cr = resp.headers.get("content-range", "")
                            # Verify the server resumes at the requested offset.
                            m = re.match(r"bytes\s+(\d+)-", cr)
                            if m and int(m.group(1)) != existing:
                                raise DomainError(
                                    ErrorCode.PROTOCOL_ERROR,
                                    f"server resumed at {m.group(1)} instead of {existing}",
                                )
                        with open(part, mode) as f:
                            # No chunk_size: yield data as it arrives so a dropped connection
                            # keeps every byte received so far in the .part (and progress is
                            # reported during large files).
                            async for chunk in resp.aiter_bytes():
                                f.write(chunk)
                                written += len(chunk)
                                if on_progress is not None:
                                    on_progress(written)
                    elif resp.status_code == 416 and existing > 0:
                        # Already complete on disk: verify below. If verification fails the
                        # `.part` is removed so the next download does not loop on 416.
                        resumed_416 = True
                    elif resp.status_code == 404:
                        raise DomainError(
                            ErrorCode.MODEL_NOT_FOUND, f"file not found on server (404): {fspec.name}"
                        )
                    else:
                        raise DomainError(
                            ErrorCode.RUNTIME_ERROR,
                            f"download of `{fspec.name}` failed: HTTP {resp.status_code}",
                        )
                break
            except httpx.TransportError as e:
                desc = self.describe_http_error(e)
                if attempt < attempts:
                    delay = min(self.retry_delay * attempt, 5.0)
                    log.warning(
                        "download of %s/%s/%s interrupted (%s); retrying from %d bytes "
                        "(attempt %d/%d) after %.1fs",
                        engine_id,
                        model_id,
                        fspec.name,
                        desc,
                        part.stat().st_size if part.is_file() else 0,
                        attempt + 1,
                        attempts,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise DomainError(
                    ErrorCode.RUNTIME_ERROR,
                    f"download of `{fspec.name}` failed after {attempt} attempts: {desc}",
                ) from e
            except httpx.HTTPError as e:
                raise DomainError(
                    ErrorCode.RUNTIME_ERROR,
                    f"download of `{fspec.name}` failed: {self.describe_http_error(e)}",
                ) from e
        try:
            digest = finalize_source(part, target, fspec)
        except DomainError:
            # Keep the .part only when it is a short transfer that may be resumable. A hash
            # mismatch on a complete file (or with an unknown expected size, where a Range
            # resume of the full file would get 416 forever) deletes it.
            part_size = part.stat().st_size if part.is_file() else 0
            if resumed_416 or fspec.size is None or part_size >= fspec.size:
                part.unlink(missing_ok=True)
            raise
        self._cache_verified(target, fspec, digest)
        final_size = target.stat().st_size if target.is_file() else 0
        log.info(
            "downloaded model file %s/%s/%s (%d bytes, sha256=%s)",
            engine_id, model_id, fspec.name, final_size, digest,
        )
        return final_size

    # ---- helpers for tests / UI ----
    def installed_dir_for(self, manifest: EngineManifest) -> dict[str, str]:
        return {m.id: str(self.model_dir(manifest.id, m.id)) for m in manifest.models}


def parse_manifest_models(raw: dict[str, Any]) -> list[ModelSpec]:
    return [ModelSpec.from_dict(m) for m in (raw.get("models") or [])]


def model_status_json(descriptor: EngineDescriptor, manager: ModelManager) -> list[dict[str, Any]]:
    return [st.to_dict() for st in manager.engine_models(descriptor)]
