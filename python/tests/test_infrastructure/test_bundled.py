"""Tests for bundled resource extraction and release runtime helpers."""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from avakit.infrastructure import audio_io, bundled


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_bundle(source: Path, files: dict[str, bytes], bundle_id: str = "bundle-1") -> Path:
    for rel, data in files.items():
        path = source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    metadata = {
        "version": "0.0.1",
        "platform": "linux-x86_64",
        "id": bundle_id,
        "files": {
            rel: {
                "sha256": _sha(data),
                "size": len(data),
                "executable": rel in ("bin/ffmpeg", "engines/echo/engine-echo"),
            }
            for rel, data in files.items()
        },
    }
    (source / "bundle.json").write_text(json.dumps(metadata), encoding="utf-8")
    return source


def _base_files() -> dict[str, bytes]:
    return {
        "engines/echo/engine.json": b'{"protocol":1,"id":"echo"}',
        "engines/echo/engine-echo": b"#!/bin/sh\necho hi\n",
        "bin/ffmpeg": b"#!/bin/sh\necho ffmpeg\n",
        "licenses/LICENSE": b"license text",
    }


def test_ensure_bundled_resources_extracts_and_is_idempotent(tmp_path):
    source = _make_bundle(tmp_path / "bundle", _base_files())
    data_dir = tmp_path / "data"
    custom = data_dir / "engines" / "custom" / "custom.txt"
    custom.parent.mkdir(parents=True)
    custom.write_text("keep me", encoding="utf-8")

    result = bundled.ensure_bundled_resources(data_dir, source_dir=source)
    assert result["copied"] == 4
    assert result["engines"] == ["echo"]
    assert (data_dir / "engines" / "echo" / "engine.json").is_file()
    assert (data_dir / "bin" / "ffmpeg").read_bytes() == b"#!/bin/sh\necho ffmpeg\n"
    assert (data_dir / "licenses" / "LICENSE").read_text(encoding="utf-8") == "license text"
    assert custom.read_text(encoding="utf-8") == "keep me"
    assert bundled.bundled_engine_ids(source) == ["echo"]
    if os.name != "nt":
        mode = (data_dir / "engines" / "echo" / "engine-echo").stat().st_mode
        assert mode & stat.S_IXUSR
        assert not ((data_dir / "engines" / "echo" / "engine.json").stat().st_mode & stat.S_IXUSR)
    state = json.loads((data_dir / bundled.STATE_NAME).read_text(encoding="utf-8"))
    assert state["id"] == "bundle-1"
    assert set(state["files"]) == set(_base_files())

    second = bundled.ensure_bundled_resources(data_dir, source_dir=source)
    assert second["copied"] == 0
    assert second["synced"] is False


def test_ensure_bundled_resources_updates_and_removes_stale_files_only(tmp_path):
    source = _make_bundle(tmp_path / "bundle", _base_files())
    data_dir = tmp_path / "data"
    custom_engine = data_dir / "engines" / "custom" / "engine.json"
    custom_engine.parent.mkdir(parents=True)
    custom_engine.write_text("{}", encoding="utf-8")
    bundled.ensure_bundled_resources(data_dir, source_dir=source)

    new_files = {
        "engines/echo/engine.json": b'{"protocol":1,"id":"echo","version":"2"}',
        "engines/echo/engine-echo": b"new binary",
        "bin/ffmpeg.exe": b"new ffmpeg",
        "licenses/LICENSE": b"new license",
    }
    source2 = tmp_path / "bundle2"
    _make_bundle(source2, new_files, bundle_id="bundle-2")
    result = bundled.ensure_bundled_resources(data_dir, source_dir=source2)
    assert result["copied"] == 4
    assert result["engines"] == ["echo"]
    assert (data_dir / "engines" / "echo" / "engine-echo").read_bytes() == b"new binary"
    assert (data_dir / "bin" / "ffmpeg.exe").is_file()
    assert not (data_dir / "bin" / "ffmpeg").exists()
    assert custom_engine.is_file()
    assert custom_engine.read_text(encoding="utf-8") == "{}"


def test_ensure_bundled_resources_recopies_missing_or_truncated_file(tmp_path):
    source = _make_bundle(tmp_path / "bundle", _base_files())
    data_dir = tmp_path / "data"
    bundled.ensure_bundled_resources(data_dir, source_dir=source)
    target = data_dir / "engines" / "echo" / "engine-echo"
    target.write_bytes(b"short")
    result = bundled.ensure_bundled_resources(data_dir, source_dir=source)
    assert result["copied"] == 1
    assert target.read_bytes() == b"#!/bin/sh\necho hi\n"


def test_ensure_bundled_resources_rejects_unsafe_metadata(tmp_path):
    source = tmp_path / "bad"
    source.mkdir()
    (source / "bundle.json").write_text(
        json.dumps(
            {
                "id": "x",
                "files": {"../evil": {"sha256": "0" * 64, "size": 1}},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError):
        bundled.ensure_bundled_resources(tmp_path / "data", source_dir=source)


def test_source_mode_is_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(bundled, "is_frozen", lambda: False)
    result = bundled.ensure_bundled_resources(tmp_path / "data")
    assert result == {
        "frozen": False,
        "synced": False,
        "copied": 0,
        "removed": 0,
        "id": None,
        "engines": [],
    }
    assert not (tmp_path / "data").exists()


def _fake_exe(path: Path, name: str = "ffmpeg") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    exe = path / name
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(exe, 0o755)
    return exe


def test_ffmpeg_bin_prefers_env_then_data_dir_then_path(tmp_path, monkeypatch):
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    env_exe = _fake_exe(tmp_path / "env", exe_name)
    data_exe = _fake_exe(tmp_path / "data" / "bin", exe_name)
    monkeypatch.setenv("AVAKIT_FFMPEG_BIN", str(env_exe))
    assert audio_io.ffmpeg_bin(tmp_path / "data") == str(env_exe)

    monkeypatch.delenv("AVAKIT_FFMPEG_BIN")
    assert audio_io.ffmpeg_bin(tmp_path / "data") == str(data_exe)

    path_dir = tmp_path / "pathbin"
    path_exe = _fake_exe(path_dir, exe_name)
    monkeypatch.setenv("PATH", str(path_dir))
    assert audio_io.ffmpeg_bin(tmp_path / "empty") == str(path_exe)

    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    assert audio_io.ffmpeg_bin(tmp_path / "empty") is None
    assert audio_io.ffmpeg_available(tmp_path / "empty") is False


def test_ffmpeg_subprocess_kwargs_hide_windows_console():
    assert audio_io.ffmpeg_subprocess_kwargs(windows=False) == {}
    assert audio_io.ffmpeg_subprocess_kwargs(windows=True)["creationflags"] == 0x08000000
