import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ECHO_DIR = REPO_ROOT / "engines" / "echo"


@pytest.fixture(scope="session")
def echo_binary() -> Path:
    """Build engines/echo once and return the binary path (uses the cargo cache when present)."""
    subprocess.run(
        ["cargo", "build", "-p", "engine-echo"],
        cwd=str(REPO_ROOT),
        check=True,
        capture_output=True,
        text=True,
    )
    binary = REPO_ROOT / "target" / "debug" / ("engine-echo.exe" if os.name == "nt" else "engine-echo")
    assert binary.is_file(), binary
    return binary


@pytest.fixture()
def echo_engine_dir(tmp_path: Path, echo_binary: Path) -> Path:
    """A copy of the echo engine folder with the built binary inside."""
    d = tmp_path / "engines" / "echo"
    d.mkdir(parents=True)
    shutil.copy(ECHO_DIR / "engine.json", d / "engine.json")
    name = "engine-echo.exe" if os.name == "nt" else "engine-echo"
    shutil.copy(echo_binary, d / name)
    if os.name != "nt":
        os.chmod(d / name, 0o755)
    return d


@pytest.fixture()
def echo_descriptor(echo_engine_dir: Path):
    from avakit.domain.engine import EngineDescriptor, EngineManifest
    import json

    manifest = EngineManifest.from_dict(
        json.loads((echo_engine_dir / "engine.json").read_text(encoding="utf-8"))
    )
    return EngineDescriptor(manifest=manifest, engine_dir=echo_engine_dir)
