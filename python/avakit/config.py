"""Host configuration (paths, bind address, limits, timeouts)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .infrastructure import paths


@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 8765
    data_dir: Path = field(default_factory=paths.data_root)
    max_upload_bytes: int = 512 * 1024 * 1024       # 512 MB input limit
    max_concurrent_jobs: int = 2
    hello_timeout: float = 10.0
    load_timeout: float = 60.0
    cancel_timeout: float = 5.0
    shutdown_timeout: float = 3.0
    # Base URL used to parse Hugging Face model links and to call the HF API / resolve files.
    hf_endpoint: str = "https://huggingface.co"
    # session token: required for mutating API calls when the server is not started in test mode.
    require_token: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        s = cls()
        s.host = os.environ.get("AVAKIT_HOST", s.host)
        s.port = int(os.environ.get("AVAKIT_PORT", s.port))
        if d := os.environ.get("AVAKIT_DATA_DIR"):
            s.data_dir = Path(d) / "avakit"
        if hf := os.environ.get("AVAKIT_HF_ENDPOINT"):
            s.hf_endpoint = hf
        return s
