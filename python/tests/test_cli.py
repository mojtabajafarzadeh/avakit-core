"""Tests for the release CLI entry point and version metadata."""
from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

from avakit import __version__
from avakit.cli import build_parser, run_check

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_versions_are_synchronized():
    version_file = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    pyproject = tomllib.loads(
        (REPO_ROOT / "python" / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert version_file == "0.0.1"
    assert __version__ == version_file
    assert pyproject["project"]["version"] == version_file


def test_parser_version_output(capsys):
    parser = build_parser()
    try:
        parser.parse_args(["--version"])
    except SystemExit as exc:
        assert exc.code == 0
    out = capsys.readouterr().out.strip()
    assert out == f"avakit-core {__version__}"


def test_module_version_entrypoint():
    proc = subprocess.run(
        [sys.executable, "-m", "avakit", "--version"],
        cwd=str(REPO_ROOT / "python"),
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == f"avakit-core {__version__}"


def test_check_reports_failure_without_engines(tmp_path, monkeypatch):
    from avakit.config import Settings

    monkeypatch.setenv("AVAKIT_FFMPEG_BIN", "/nonexistent/ffmpeg")
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    report = run_check(Settings(data_dir=tmp_path / "data"))
    assert report["ok"] is False
    assert any("ffmpeg" in err for err in report["errors"])
    assert any("no engines" in err for err in report["errors"])
    for engine_id in ("tinyasr", "pokka", "dpdfnet", "bina"):
        assert not re.search(engine_id, str(report["engines"]))


def test_check_report_has_expected_keys(tmp_path):
    from avakit.config import Settings

    report = run_check(Settings(data_dir=tmp_path / "data"))
    for key in ("ok", "version", "frozen", "data_dir", "engines", "errors"):
        assert key in report
    assert report["version"] == __version__
