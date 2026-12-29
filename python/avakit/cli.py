"""Command-line entry point for the avakit core host and bundled executable."""
from __future__ import annotations

import argparse
import io
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __version__

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="avakit-core",
        description="avakit core: local engine host API (Engine Protocol v1).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"avakit-core {__version__}",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="check the packaged runtime (engines, ffmpeg, pypdfium2, Pillow) and exit",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="bind host (default: AVAKIT_HOST or 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="bind port (default: AVAKIT_PORT or 8765)",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        metavar="DIR",
        help="base data directory like AVAKIT_DATA_DIR (data is stored in <DIR>/avakit)",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="API session token (default: AVAKIT_TOKEN or generated at startup)",
    )
    parser.add_argument(
        "--log-level",
        default="info",
        choices=["critical", "error", "warning", "info", "debug", "trace"],
        help="log level (default: info)",
    )
    return parser


def settings_from_args(args: argparse.Namespace):
    from .config import Settings

    settings = Settings.from_env()
    if args.host:
        settings.host = args.host
    if args.port is not None:
        settings.port = args.port
    if args.data_dir:
        settings.data_dir = Path(args.data_dir).expanduser() / "avakit"
    return settings


def _run_ffmpeg_version(ffmpeg: str) -> tuple[bool, str]:
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            timeout=20,
            **kwargs,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, detail[-1] if detail else f"exit code {proc.returncode}"
    lines = (proc.stdout or "").strip().splitlines()
    return True, lines[0] if lines else "ok"


def run_check(settings) -> dict[str, Any]:
    """Verify that this installation can run jobs: libraries, ffmpeg and engines."""
    from .infrastructure import audio_io, bundled
    from .infrastructure.registry import EngineRegistry
    from .infrastructure.supervisor import resolve_engine_executable

    report: dict[str, Any] = {
        "ok": False,
        "version": __version__,
        "frozen": bundled.is_frozen(),
        "data_dir": str(settings.data_dir),
        "engines": [],
        "ffmpeg": None,
        "pypdfium2": None,
        "pillow": None,
        "copied": 0,
        "errors": [],
    }
    errors: list[str] = report["errors"]

    source_dir = bundled.bundle_root()
    if bundled.is_frozen():
        if source_dir is None:
            errors.append("bundled resources folder is missing from this executable")
    if source_dir is not None:
        try:
            result = bundled.ensure_bundled_resources(settings.data_dir, source_dir=source_dir)
            report["copied"] = int(result.get("copied", 0))
        except Exception as e:  # noqa: BLE001
            errors.append(f"failed to prepare bundled resources: {e}")

    try:
        import pypdfium2

        pdfium = getattr(pypdfium2, "PDFIUM_INFO", None)
        report["pypdfium2"] = (
            f"{getattr(pypdfium2, '__version__', 'ok')} "
            f"(PDFium {getattr(pdfium, 'version', 'unknown')})"
        )
        _ = pypdfium2.PdfDocument
    except Exception as e:  # noqa: BLE001
        errors.append(f"pypdfium2 check failed: {e}")

    try:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (1, 1)).save(buf, format="PNG")
        report["pillow"] = str(getattr(__import__("PIL"), "__version__", "ok"))
    except Exception as e:  # noqa: BLE001
        errors.append(f"Pillow check failed: {e}")

    ffmpeg_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    bundled_ffmpeg = Path(settings.data_dir) / "bin" / ffmpeg_name
    if source_dir is not None and not bundled_ffmpeg.is_file():
        errors.append(f"bundled ffmpeg was not extracted: {bundled_ffmpeg}")
    ffmpeg = audio_io.ffmpeg_bin(settings.data_dir)
    report["ffmpeg"] = ffmpeg
    if not ffmpeg:
        errors.append(
            "ffmpeg not found (set AVAKIT_FFMPEG_BIN or install ffmpeg in PATH)"
        )
    else:
        ok, detail = _run_ffmpeg_version(ffmpeg)
        if not ok:
            errors.append(f"ffmpeg could not run: {detail}")
        else:
            report["ffmpeg_version"] = detail

    registry = EngineRegistry(Path(settings.data_dir) / "engines")
    engines = registry.scan()
    report["engines"] = sorted(engines)
    for name, err in sorted(registry.errors().items()):
        errors.append(f"invalid engine manifest `{name}`: {err}")
    if not engines:
        errors.append(f"no engines found in {Path(settings.data_dir) / 'engines'}")

    expected_ids = bundled.bundled_engine_ids(source_dir) if source_dir is not None else []
    if source_dir is not None:
        if not expected_ids:
            errors.append("the executable contains no bundled engines")
        for engine_id in expected_ids:
            descriptor = engines.get(engine_id)
            if descriptor is None:
                errors.append(f"bundled engine `{engine_id}` was not discovered")
                continue
            exec_path = resolve_engine_executable(descriptor.engine_dir, descriptor.manifest.exec)
            if not exec_path.is_file():
                errors.append(f"engine `{engine_id}` executable is missing: {exec_path}")
            elif os.name != "nt" and not os.access(exec_path, os.X_OK):
                errors.append(f"engine `{engine_id}` executable is not executable: {exec_path}")

    report["ok"] = not errors
    return report


def _print_check_report(report: dict[str, Any]) -> None:
    mode = "bundled" if report["frozen"] else "source"
    print(f"avakit-core {report['version']} ({mode})")
    print(f"data dir: {report['data_dir']}")
    print(f"pypdfium2: {report.get('pypdfium2') or 'missing'}")
    print(f"Pillow: {report.get('pillow') or 'missing'}")
    print(f"ffmpeg: {report.get('ffmpeg') or 'missing'}")
    engines = report.get("engines") or []
    print(f"engines ({len(engines)}): {', '.join(engines)}")
    errors = report.get("errors") or []
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
    else:
        print("self-check: ok")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.port is not None and not (1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535")
    settings = settings_from_args(args)

    if args.check:
        report = run_check(settings)
        _print_check_report(report)
        return 0 if report["ok"] else 1

    from .main import create_app

    token = args.token if args.token else None
    app = create_app(settings, token=token, token_provided=token is not None)
    actual_token = getattr(app.state.avakit, "token", None)
    print(f"avakit-core {__version__}")
    print(f"data directory: {settings.data_dir}")
    print(f"listening on http://{settings.host}:{settings.port}")
    if actual_token:
        print(f"token: {actual_token}")
    print("press Ctrl+C to stop", flush=True)

    import uvicorn

    config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        log_level=args.log_level,
    )
    server = uvicorn.Server(config)
    if hasattr(signal, "SIGBREAK"):
        # Windows console break (sent to a new process group) exits cleanly like Ctrl+C.
        try:
            signal.signal(signal.SIGBREAK, lambda _signum, _frame: setattr(server, "should_exit", True))
        except (ValueError, OSError):
            pass
    server.run()
    return 0
