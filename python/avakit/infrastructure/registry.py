"""EngineRegistry: scan ~/.local/share/avakit/engines/<id>/engine.json and validate manifests."""
from __future__ import annotations

import json
from pathlib import Path

from ..domain.engine import EngineDescriptor, EngineManifest
from ..domain.errors import EngineNotFoundError, InvalidModelError


class EngineRegistry:
    def __init__(self, engines_dir: Path):
        self.engines_dir = Path(engines_dir)
        self._engines: dict[str, EngineDescriptor] = {}
        self._errors: dict[str, str] = {}

    def scan(self) -> dict[str, EngineDescriptor]:
        """Scan the engines directory. Invalid manifests are recorded and skipped."""
        self._engines.clear()
        self._errors.clear()
        if not self.engines_dir.is_dir():
            return dict(self._engines)
        for entry in sorted(self.engines_dir.iterdir()):
            if not entry.is_dir():
                continue
            manifest_path = entry / "engine.json"
            if not manifest_path.is_file():
                continue
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest = EngineManifest.from_dict(data)
                self._engines[manifest.id] = EngineDescriptor(manifest=manifest, engine_dir=entry)
            except (OSError, json.JSONDecodeError, InvalidModelError) as e:
                self._errors[entry.name] = str(e)
        return dict(self._engines)

    def list(self) -> list[EngineDescriptor]:
        if not self._engines:
            self.scan()
        return sorted(self._engines.values(), key=lambda d: d.id)

    def get(self, engine_id: str) -> EngineDescriptor:
        if not self._engines:
            self.scan()
        if engine_id not in self._engines:
            raise EngineNotFoundError(engine_id)
        return self._engines[engine_id]

    def errors(self) -> dict[str, str]:
        return dict(self._errors)

    def __contains__(self, engine_id: str) -> bool:
        if not self._engines:
            self.scan()
        return engine_id in self._engines
