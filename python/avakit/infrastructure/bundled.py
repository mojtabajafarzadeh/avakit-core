"""Sync resources embedded in the frozen (PyInstaller) executable into the data directory.

The release binary embeds `bundled/engines/<id>/` (manifest and executable), `bundled/bin/ffmpeg`
and license files. Model files are never bundled. On startup, managed files are copied atomically
to the data directory, executable bits are set, and `bundle_state.json` records the bundle id and
managed file list so later starts skip unchanged files and updates replace old files without
touching custom engines installed by the user.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..domain.engine import ENGINE_ID_RE, is_safe_relative_name

log = logging.getLogger("avakit.bundled")

BUNDLE_DIR_NAME = "bundled"
METADATA_NAME = "bundle.json"
STATE_NAME = "bundle_state.json"
MANAGED_PREFIXES = ("engines/", "bin/", "licenses/")
MAX_BUNDLE_FILES = 4096


def is_frozen() -> bool:
    """True when running from a PyInstaller executable."""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def bundle_root() -> Path | None:
    """The extracted resource folder of a frozen executable, or None in source mode."""
    if not is_frozen():
        return None
    root = Path(getattr(sys, "_MEIPASS")) / BUNDLE_DIR_NAME
    return root if root.is_dir() else None


def bundled_engine_ids(source_dir: Path | None) -> list[str]:
    """Engine ids present in a bundled resources directory (engine.json + valid id)."""
    if source_dir is None:
        return []
    engines_dir = Path(source_dir) / "engines"
    if not engines_dir.is_dir():
        return []
    ids: list[str] = []
    for entry in sorted(engines_dir.iterdir()):
        if (
            entry.is_dir()
            and ENGINE_ID_RE.match(entry.name)
            and (entry / "engine.json").is_file()
        ):
            ids.append(entry.name)
    return ids


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise RuntimeError(f"bundle metadata not found: {path}") from e
    except (OSError, json.JSONDecodeError) as e:
        raise RuntimeError(f"invalid bundle metadata {path}: {e}") from e
    if not isinstance(data, dict):
        raise RuntimeError(f"invalid bundle metadata {path}: expected an object")
    return data


def load_bundle_metadata(source_dir: Path) -> dict[str, Any]:
    """Read and validate `bundle.json` next to the bundled resources."""
    source_dir = Path(source_dir)
    metadata = _read_json(source_dir / METADATA_NAME)
    bundle_id = metadata.get("id")
    if not isinstance(bundle_id, str) or not bundle_id:
        raise RuntimeError(f"invalid bundle metadata {source_dir / METADATA_NAME}: missing id")
    files = metadata.get("files")
    if not isinstance(files, dict):
        raise RuntimeError(
            f"invalid bundle metadata {source_dir / METADATA_NAME}: files must be an object"
        )
    if len(files) > MAX_BUNDLE_FILES:
        raise RuntimeError(
            f"bundle metadata lists too many files ({len(files)} > {MAX_BUNDLE_FILES})"
        )
    for rel, info in files.items():
        if not is_safe_relative_name(rel):
            raise RuntimeError(f"unsafe file path in bundle metadata: {rel!r}")
        if not rel.startswith(MANAGED_PREFIXES):
            raise RuntimeError(f"unsupported path in bundle metadata: {rel!r}")
        if not isinstance(info, dict):
            raise RuntimeError(f"invalid metadata for bundled file {rel!r}")
        size = info.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise RuntimeError(f"invalid size for bundled file {rel!r}")
        sha = info.get("sha256")
        if not isinstance(sha, str) or not sha:
            raise RuntimeError(f"invalid sha256 for bundled file {rel!r}")
        if "executable" in info and not isinstance(info["executable"], bool):
            raise RuntimeError(f"invalid executable flag for bundled file {rel!r}")
    return metadata


def _read_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        if os.name != "nt":
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_copy(source: Path, destination: Path, executable: bool) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent)
    )
    try:
        with open(source, "rb") as src, os.fdopen(fd, "wb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
        if os.name != "nt":
            os.chmod(tmp, 0o755 if executable else 0o644)
        os.replace(tmp, destination)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _is_managed(rel: str) -> bool:
    return (
        isinstance(rel, str)
        and is_safe_relative_name(rel)
        and rel.startswith(MANAGED_PREFIXES)
    )


def ensure_bundled_resources(
    data_dir: Path, source_dir: Path | None = None
) -> dict[str, Any]:
    """Extract/update bundled resources in `data_dir`.

    Returns a summary dict. In source mode (not frozen) with no explicit `source_dir`, this is a
    no-op. Any files under `engines/`, `bin/` and `licenses/` listed in `bundle.json` are copied
    atomically; files of the previous bundle that no longer exist are removed only inside those
    managed prefixes, so user-installed engines and models are untouched.
    """
    data_dir = Path(data_dir)
    if source_dir is None and not is_frozen():
        return {"frozen": False, "synced": False, "copied": 0, "removed": 0, "id": None, "engines": []}
    if source_dir is None:
        source_dir = bundle_root()
        if source_dir is None:
            raise RuntimeError("bundled resources were not found inside this executable")
    source_dir = Path(source_dir)
    metadata = load_bundle_metadata(source_dir)
    bundle_id = metadata["id"]
    files: dict[str, dict[str, Any]] = metadata["files"]

    data_dir.mkdir(parents=True, exist_ok=True)
    stamp_path = data_dir / STATE_NAME
    previous = _read_state(stamp_path)
    previous_id = previous.get("id")
    previous_files = previous.get("files")
    if not isinstance(previous_files, list):
        previous_files = []
    previous_managed = {f for f in previous_files if _is_managed(f)}

    copied = 0
    same_bundle = previous_id == bundle_id
    for rel in sorted(files):
        info = files[rel]
        source = source_dir / rel
        if not source.is_file():
            raise RuntimeError(f"bundled file is missing from the executable: {rel}")
        destination = data_dir / rel
        need_copy = not same_bundle
        if not need_copy:
            try:
                need_copy = (
                    not destination.is_file()
                    or destination.stat().st_size != int(info["size"])
                )
            except OSError:
                need_copy = True
        if need_copy:
            _atomic_copy(source, destination, bool(info.get("executable", False)))
            copied += 1

    removed = 0
    if previous_id and not same_bundle:
        for rel in sorted(previous_managed - set(files)):
            path = data_dir / rel
            try:
                if path.is_file():
                    path.unlink()
                    removed += 1
            except OSError as e:  # noqa: PERF203
                log.warning("could not remove stale bundled file %s: %s", path, e)

    new_state = {
        "id": bundle_id,
        "version": metadata.get("version"),
        "platform": metadata.get("platform"),
        "files": sorted(files),
    }
    if previous != new_state:
        _write_json_atomic(stamp_path, new_state)

    engine_ids = sorted(
        {
            rel.split("/")[1]
            for rel in files
            if rel.startswith("engines/") and len(rel.split("/")) >= 3
        }
    )
    return {
        "frozen": is_frozen(),
        "synced": copied > 0 or removed > 0,
        "copied": copied,
        "removed": removed,
        "id": bundle_id,
        "engines": engine_ids,
    }
